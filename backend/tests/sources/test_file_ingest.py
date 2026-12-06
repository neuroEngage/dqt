"""Tests for streaming file ingestion, encoding/delimiter detection, and Parquet output (T2.8)."""

from __future__ import annotations

import errno
import zipfile
from pathlib import Path

import polars as pl
import pytest

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError
from dq.sources.adapters.file_ingest import IngestOptions, ingest_file


def _build_minimal_xlsx(
    path: Path,
    *,
    sheets: list[tuple[str, bool, list[list[tuple[str, str | None]]]]],
) -> None:
    """Create a valid minimal .xlsx archive with optional hidden sheets and formula cells.

    Each cell is ``(kind, value)`` where kind is ``'s'`` (inline string), ``'n'`` (number),
    or ``'f:FORMULA'`` (formula with cached numeric value).
    """
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sheet.main+xml"/>',
    ]
    wb_sheets = []
    wb_rels = []
    for idx, (name, hidden, _rows) in enumerate(sheets, start=1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        state_attr = ' state="hidden"' if hidden else ""
        wb_sheets.append(f'<sheet name="{name}" sheetId="{idx}" r:id="rId{idx}"{state_attr}/>')
        wb_rels.append(
            f'<Relationship Id="rId{idx}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
        )
    content_types.append("</Types>")

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{''.join(wb_sheets)}</sheets>"
        "</workbook>"
    )
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{''.join(wb_rels)}"
        "</Relationships>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "".join(content_types))
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        for idx, (_name, _hidden, rows) in enumerate(sheets, start=1):
            row_xml_parts = []
            for r_idx, row in enumerate(rows, start=1):
                cell_parts = []
                for c_idx, (kind, val) in enumerate(row):
                    col_letter = chr(ord("A") + c_idx)
                    ref = f"{col_letter}{r_idx}"
                    if val is None:
                        continue
                    if kind == "s":
                        cell_parts.append(f'<c r="{ref}" t="inlineStr"><is><t>{val}</t></is></c>')
                    elif kind.startswith("f:"):
                        formula = kind[2:]
                        cell_parts.append(f'<c r="{ref}"><f>{formula}</f><v>{val}</v></c>')
                    else:
                        cell_parts.append(f'<c r="{ref}"><v>{val}</v></c>')
                row_xml_parts.append(f'<row r="{r_idx}">{"".join(cell_parts)}</row>')
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_xml_parts)}</sheetData>"
                "</worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)


@pytest.mark.unit
def test_csv_preserves_leading_zeros_19_digit_ints_and_quoted_newlines(tmp_path: Path) -> None:
    payload = (
        "zip_code,big_id,note\n"
        '00123,1234567890123456789,"line1\nline2"\n'
        "00456,9223372036854775807,ok\n"
    ).encode("utf-8-sig")

    res = ingest_file(
        filename="../../evil/customers_ü.csv",
        chunks=[payload[:15], payload[15:]],
        output_dir=tmp_path,
        upload_id="u1",
    )
    assert res.filename == "customers_ü.csv"
    assert res.row_count == 2
    df = pl.read_parquet(res.parquet_path)
    assert df.schema["zip_code"] == pl.Utf8
    assert df["zip_code"].to_list() == ["00123", "00456"]
    assert df["big_id"].to_list() == ["1234567890123456789", "9223372036854775807"]
    assert df["note"][0] == "line1\nline2"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("encoding", "delim"),
    [
        ("utf-16", ";"),
        ("latin-1", "\t"),
        ("cp1252", "|"),
    ],
)
def test_csv_encodings_and_delimiters(tmp_path: Path, encoding: str, delim: str) -> None:
    raw = f"id{delim}city\n1{delim}München\n2{delim}São Paulo\n"
    if encoding == "cp1252":
        raw = f"id{delim}city\n1{delim}Café €\n"
    data = raw.encode(encoding)
    res = ingest_file(
        filename="data.csv",
        chunks=[data],
        output_dir=tmp_path,
        upload_id=f"u_{encoding}",
    )
    df = pl.read_parquet(res.parquet_path)
    assert df.columns == ["id", "city"]
    assert df.height >= 1


@pytest.mark.unit
def test_csv_duplicate_empty_headers_ragged_rows_and_header_row(tmp_path: Path) -> None:
    content = b"Metadata banner\nid, ,id,name\n1,a,x,Alice,extra\n2,b\n"

    res = ingest_file(
        filename="messy.csv",
        chunks=[content],
        output_dir=tmp_path,
        upload_id="u_messy",
        options=IngestOptions(header_row=2),
    )
    df = pl.read_parquet(res.parquet_path)
    assert df.columns == ["id", "col", "id_2", "name"]
    assert df.height == 2
    assert df["name"].to_list() == ["Alice", None]


@pytest.mark.unit
def test_header_only_and_one_column_and_empty_file(tmp_path: Path) -> None:
    # Header-only
    res_hdr = ingest_file(
        filename="hdr.csv",
        chunks=[b"only_col\n"],
        output_dir=tmp_path,
        upload_id="u_hdr",
    )
    assert res_hdr.row_count == 0
    assert res_hdr.columns == ["only_col"]

    # One-column
    res_one = ingest_file(
        filename="one.csv",
        chunks=[b"col1\nv1\nv2\n"],
        output_dir=tmp_path,
        upload_id="u_one",
    )
    assert res_one.row_count == 2
    assert res_one.column_count == 1

    # Empty file -> error & no leftover temp files
    with pytest.raises(AppError) as exc_info:
        ingest_file(
            filename="empty.csv",
            chunks=[b""],
            output_dir=tmp_path,
            upload_id="u_empty",
        )
    assert exc_info.value.code == ErrorCode.FILE_PARSE_FAILED
    assert list(tmp_path.glob("dq_upload_*")) == []


@pytest.mark.unit
def test_extension_magic_mismatch_and_streaming_size_limit(tmp_path: Path) -> None:
    # Fake .xlsx with CSV content
    with pytest.raises(AppError) as exc_xlsx:
        ingest_file(
            filename="fake.xlsx",
            chunks=[b"a,b\n1,2\n"],
            output_dir=tmp_path,
            upload_id="u_bad1",
        )
    assert exc_xlsx.value.code == ErrorCode.UNSUPPORTED_FORMAT

    # Fake .csv with ELF binary magic
    with pytest.raises(AppError) as exc_elf:
        ingest_file(
            filename="evil.csv",
            chunks=[b"\x7fELF\x02\x01\x01\x00"],
            output_dir=tmp_path,
            upload_id="u_bad2",
        )
    assert exc_elf.value.code == ErrorCode.UNSUPPORTED_FORMAT

    # Streaming size limit enforced before full file is buffered
    big_chunk = b"x" * (1024 * 1024)
    with pytest.raises(AppError) as exc_big:
        ingest_file(
            filename="big.csv",
            chunks=[big_chunk, big_chunk],
            output_dir=tmp_path,
            upload_id="u_big",
            options=IngestOptions(max_upload_mb=1),
        )
    assert exc_big.value.code == ErrorCode.FILE_TOO_LARGE
    assert list(tmp_path.glob("dq_upload_*")) == []


@pytest.mark.unit
def test_excel_sheets_formulas_and_zip_bomb_protection(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "book.xlsx"
    _build_minimal_xlsx(
        xlsx_path,
        sheets=[
            (
                "Summary",
                False,
                [
                    [("s", "item"), ("s", "total")],
                    [("s", "A"), ("f:10+20", "30")],
                ],
            ),
            (
                "HiddenData",
                True,
                [
                    [("s", "secret"), ("s", "val")],
                    [("s", "k1"), ("n", "99")],
                ],
            ),
        ],
    )
    res = ingest_file(
        filename="book.xlsx",
        chunks=[xlsx_path.read_bytes()],
        output_dir=tmp_path / "out",
        upload_id="u_xlsx",
        options=IngestOptions(sheet_name="Summary"),
    )
    df = pl.read_parquet(res.parquet_path)
    assert df.columns == ["item", "total"]
    assert df["total"].to_list() == ["30"]

    # Zip-bomb simulation: highly compressed >1MB zeros inside xlsx
    bomb_path = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", b"\x00" * (2 * 1024 * 1024))
    with pytest.raises(AppError) as exc_bomb:
        ingest_file(
            filename="bomb.xlsx",
            chunks=[bomb_path.read_bytes()],
            output_dir=tmp_path / "out2",
            upload_id="u_bomb",
        )
    assert exc_bomb.value.code == ErrorCode.FILE_TOO_LARGE


@pytest.mark.unit
def test_json_ndjson_and_parquet_ingest(tmp_path: Path) -> None:
    ndjson_bytes = b'{"id": 1, "code": "007"}\n{"id": 2, "code": "008"}\n'
    res_nd = ingest_file(
        filename="events.ndjson",
        chunks=[ndjson_bytes],
        output_dir=tmp_path,
        upload_id="u_nd",
    )
    df_nd = pl.read_parquet(res_nd.parquet_path)
    assert df_nd["code"].to_list() == ["007", "008"]

    # Parquet passthrough
    pq_src = tmp_path / "src.parquet"
    pl.DataFrame({"id": ["1", "2"]}).write_parquet(pq_src)
    res_pq = ingest_file(
        filename="src.parquet",
        chunks=[pq_src.read_bytes()],
        output_dir=tmp_path,
        upload_id="u_pq",
    )
    assert res_pq.row_count == 2


@pytest.mark.unit
def test_disk_full_returns_clean_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_enospc(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pl.DataFrame, "write_parquet", raise_enospc)
    with pytest.raises(AppError) as exc_info:
        ingest_file(
            filename="ok.csv",
            chunks=[b"a\n1\n"],
            output_dir=tmp_path,
            upload_id="u_enospc",
        )
    assert exc_info.value.code == ErrorCode.INTERNAL
    assert "disk space" in exc_info.value.message.lower()
