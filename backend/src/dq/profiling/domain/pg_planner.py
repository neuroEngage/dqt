"""Pure SQL query planner for PostgreSQL profiling using sqlglot."""

from __future__ import annotations

from collections.abc import Sequence

from sqlglot import exp

from dq.contracts.models import ColumnInfo, SamplingPolicy
from dq.profiling.domain.disguised_nulls import normalize_placeholders
from dq.profiling.domain.stats import DEFAULT_PLACEHOLDERS

_COMPLEX_PG_TYPES: frozenset[str] = frozenset(
    {
        "json",
        "jsonb",
        "geometry",
        "geography",
        "bytea",
        "tsvector",
        "tsquery",
        "xml",
    }
)
_NUMERIC_PG_TOKENS: tuple[str, ...] = (
    "int",
    "serial",
    "numeric",
    "decimal",
    "real",
    "double",
    "float",
)
_TEMPORAL_PG_TOKENS: tuple[str, ...] = ("date", "time")
_BOOL_PG_TOKENS: tuple[str, ...] = ("bool",)


def is_complex_pg_type(data_type: str) -> bool:
    """Return True for json/array/geometry/binary types (null count only)."""
    lower = data_type.lower().strip()
    return (
        lower in _COMPLEX_PG_TYPES
        or lower.endswith("[]")
        or lower.startswith("array")
        or lower.startswith("struct")
    )


def is_numeric_pg_type(data_type: str) -> bool:
    """Return True for numeric SQL types."""
    lower = data_type.lower()
    return any(tok in lower for tok in _NUMERIC_PG_TOKENS)


def is_temporal_pg_type(data_type: str) -> bool:
    """Return True for date/time SQL types."""
    lower = data_type.lower()
    return any(tok in lower for tok in _TEMPORAL_PG_TOKENS)


def is_bool_pg_type(data_type: str) -> bool:
    """Return True for boolean SQL types."""
    lower = data_type.lower()
    return any(tok in lower for tok in _BOOL_PG_TOKENS)


def should_sample(row_estimate: int | None, sampling: SamplingPolicy) -> tuple[bool, float | None]:
    """Decide whether to use TABLESAMPLE SYSTEM based on row_estimate and policy."""
    if row_estimate is None or row_estimate < 0:
        return False, None
    if row_estimate <= sampling.max_exact_rows:
        return False, None
    pct = min(100.0, max(0.01, 100.0 * sampling.target_sample_rows / row_estimate))
    return True, round(pct, 4)


def chunk_columns(columns: Sequence[ColumnInfo], chunk_size: int = 40) -> list[list[ColumnInfo]]:
    """Split columns into chunks of at most ``chunk_size`` (default 40)."""
    if chunk_size < 1:
        raise ValueError("chunk_size must be >= 1")
    return [list(columns[i : i + chunk_size]) for i in range(0, len(columns), chunk_size)]


def _table_expr(
    schema: str,
    table: str,
    *,
    sample_pct: float | None = None,
    seed: int = 42,
) -> exp.Table:
    tbl = exp.table_(table, db=schema, quoted=True)
    if sample_pct is not None:
        tbl.set(
            "sample",
            exp.TableSample(
                method=exp.var("SYSTEM"),
                percent=exp.Literal.number(sample_pct),
                seed=exp.Literal.number(seed),
            ),
        )
    return tbl


def _col_ident(name: str) -> exp.Column:
    return exp.Column(this=exp.to_identifier(name, quoted=True))


def _cast_text(col: exp.Expression) -> exp.Cast:
    return exp.Cast(this=col, to=exp.DataType.build("TEXT"))


def _finite_numeric_expr(col: exp.Column) -> exp.Case:
    """Return an expression yielding col when finite (excluding NaN and +/-Inf)."""
    bad_vals = [exp.Literal.string(tok) for tok in ("nan", "infinity", "-infinity", "inf", "-inf")]
    cond = exp.And(
        this=exp.Not(this=exp.Is(this=col, expression=exp.Null())),
        expression=exp.Not(
            this=exp.In(
                this=exp.Lower(this=_cast_text(col)),
                expressions=bad_vals,
            )
        ),
    )
    return exp.Case(ifs=[exp.If(this=cond, true=col)], default=exp.Null())


class PostgresProfilePlanner:
    """Pure sqlglot SQL builder for PostgreSQL profiling."""

    def build_metadata_query(self, schema: str, table: str) -> str:
        """Build query reading pg_class.reltuples for (schema, table)."""
        c_tbl = exp.table_("pg_class", db="pg_catalog", alias="c", quoted=True)
        n_tbl = exp.table_("pg_namespace", db="pg_catalog", alias="n", quoted=True)
        stmt = (
            exp.select(
                exp.Cast(
                    this=exp.column("reltuples", table="c"),
                    to=exp.DataType.build("BIGINT"),
                ).as_("reltuples")
            )
            .from_(c_tbl)
            .join(
                n_tbl,
                on=exp.EQ(
                    this=exp.column("oid", table="n"),
                    expression=exp.column("relnamespace", table="c"),
                ),
            )
            .where(
                exp.And(
                    this=exp.EQ(
                        this=exp.column("nspname", table="n"),
                        expression=exp.Literal.string(schema),
                    ),
                    expression=exp.EQ(
                        this=exp.column("relname", table="c"),
                        expression=exp.Literal.string(table),
                    ),
                )
            )
        )
        return stmt.sql(dialect="postgres")

    def build_row_count_query(self, schema: str, table: str, *, dialect: str = "postgres") -> str:
        """Build exact ``SELECT COUNT(*)`` query."""
        tbl = _table_expr(schema, table)
        return (
            exp.select(exp.Count(this=exp.Star()).as_("row_count")).from_(tbl).sql(dialect=dialect)
        )

    def build_chunk_agg_query(
        self,
        schema: str,
        table: str,
        columns: Sequence[ColumnInfo],
        *,
        sample_pct: float | None = None,
        seed: int = 42,
        placeholders: Sequence[str] = DEFAULT_PLACEHOLDERS,
        dialect: str = "postgres",
    ) -> str:
        """Build one conditional-aggregation SELECT for a chunk of <= 40 columns."""
        norm_ph = sorted(normalize_placeholders(placeholders))
        projections: list[exp.Expr] = [exp.Count(this=exp.Star()).as_("__row_count")]

        for idx, col_info in enumerate(columns):
            prefix = f"__c{idx}_"
            col = _col_ident(col_info.name)
            null_case = exp.Sum(
                this=exp.Case(
                    ifs=[
                        exp.If(
                            this=exp.Is(this=col, expression=exp.Null()),
                            true=exp.Literal.number(1),
                        )
                    ],
                    default=exp.Literal.number(0),
                )
            ).as_(f"{prefix}nulls")
            projections.append(null_case)

            if is_complex_pg_type(col_info.data_type):
                continue

            projections.append(
                exp.Count(this=exp.Distinct(expressions=[col])).as_(f"{prefix}distinct")
            )

            if is_bool_pg_type(col_info.data_type):
                continue

            if is_numeric_pg_type(col_info.data_type):
                fin = _finite_numeric_expr(col)
                fin_double = exp.Cast(this=fin, to=exp.DataType.build("DOUBLE PRECISION"))
                projections.extend(
                    [
                        exp.Min(this=fin).as_(f"{prefix}min"),
                        exp.Max(this=fin).as_(f"{prefix}max"),
                        exp.Avg(this=fin_double).as_(f"{prefix}mean"),
                        exp.StddevSamp(this=fin_double).as_(f"{prefix}std"),
                        exp.WithinGroup(
                            this=exp.PercentileCont(this=exp.Literal.number(0.25)),
                            expression=exp.Order(expressions=[exp.Ordered(this=fin_double)]),
                        ).as_(f"{prefix}p25"),
                        exp.WithinGroup(
                            this=exp.PercentileCont(this=exp.Literal.number(0.5)),
                            expression=exp.Order(expressions=[exp.Ordered(this=fin_double)]),
                        ).as_(f"{prefix}median"),
                        exp.WithinGroup(
                            this=exp.PercentileCont(this=exp.Literal.number(0.75)),
                            expression=exp.Order(expressions=[exp.Ordered(this=fin_double)]),
                        ).as_(f"{prefix}p75"),
                        exp.WithinGroup(
                            this=exp.PercentileCont(this=exp.Literal.number(0.95)),
                            expression=exp.Order(expressions=[exp.Ordered(this=fin_double)]),
                        ).as_(f"{prefix}p95"),
                    ]
                )
            elif is_temporal_pg_type(col_info.data_type):
                projections.extend(
                    [
                        exp.Min(this=col).as_(f"{prefix}min"),
                        exp.Max(this=col).as_(f"{prefix}max"),
                    ]
                )
            else:
                txt = _cast_text(col)
                trimmed = exp.Trim(this=txt)
                not_null = exp.Not(this=exp.Is(this=col, expression=exp.Null()))
                is_blank = exp.And(
                    this=not_null,
                    expression=exp.EQ(this=trimmed, expression=exp.Literal.string("")),
                )
                projections.append(
                    exp.Sum(
                        this=exp.Case(
                            ifs=[exp.If(this=is_blank, true=exp.Literal.number(1))],
                            default=exp.Literal.number(0),
                        )
                    ).as_(f"{prefix}blanks")
                )

                if norm_ph:
                    is_ph = exp.And(
                        this=exp.And(
                            this=not_null,
                            expression=exp.NEQ(this=trimmed, expression=exp.Literal.string("")),
                        ),
                        expression=exp.In(
                            this=exp.Lower(this=trimmed),
                            expressions=[exp.Literal.string(p) for p in norm_ph],
                        ),
                    )
                    ph_expr: exp.Expr = exp.Sum(
                        this=exp.Case(
                            ifs=[exp.If(this=is_ph, true=exp.Literal.number(1))],
                            default=exp.Literal.number(0),
                        )
                    )
                else:
                    ph_expr = exp.Literal.number(0)
                projections.append(ph_expr.as_(f"{prefix}placeholders"))

                projections.extend(
                    [
                        exp.Min(this=exp.Length(this=txt)).as_(f"{prefix}min_len"),
                        exp.Max(this=exp.Length(this=txt)).as_(f"{prefix}max_len"),
                        exp.Min(this=txt).as_(f"{prefix}min"),
                        exp.Max(this=txt).as_(f"{prefix}max"),
                    ]
                )

        tbl = _table_expr(schema, table, sample_pct=sample_pct, seed=seed)
        return exp.select(*projections).from_(tbl).sql(dialect=dialect)

    def build_top_k_query(
        self,
        schema: str,
        table: str,
        column: str,
        *,
        limit: int = 50,
        sample_pct: float | None = None,
        seed: int = 42,
        dialect: str = "postgres",
    ) -> str:
        """Build top-k frequency query for a single column."""
        col = _col_ident(column)
        tbl = _table_expr(schema, table, sample_pct=sample_pct, seed=seed)
        stmt = (
            exp.select(
                _cast_text(col).as_("val"),
                exp.Count(this=exp.Star()).as_("cnt"),
            )
            .from_(tbl)
            .where(exp.Not(this=exp.Is(this=col, expression=exp.Null())))
            .group_by(exp.Literal.number(1))
            .order_by(
                exp.Ordered(this=exp.to_identifier("cnt"), desc=True),
                exp.Ordered(this=exp.to_identifier("val"), desc=False),
            )
            .limit(limit)
        )
        return stmt.sql(dialect=dialect)

    def build_histogram_query(
        self,
        schema: str,
        table: str,
        column: str,
        *,
        min_val: float,
        max_val: float,
        bins: int = 20,
        sample_pct: float | None = None,
        seed: int = 42,
        dialect: str = "postgres",
    ) -> str:
        """Build width_bucket histogram query for a numeric column."""
        col = _col_ident(column)
        tbl = _table_expr(schema, table, sample_pct=sample_pct, seed=seed)
        fin = _finite_numeric_expr(col)
        fin_double = exp.Cast(this=fin, to=exp.DataType.build("DOUBLE PRECISION"))
        if dialect == "postgres":
            wb = exp.Anonymous(
                this="width_bucket",
                expressions=[
                    fin_double,
                    exp.Literal.number(min_val),
                    exp.Literal.number(max_val),
                    exp.Literal.number(bins),
                ],
            )
            clamped = exp.Case(
                ifs=[
                    exp.If(
                        this=exp.GT(this=wb, expression=exp.Literal.number(bins)),
                        true=exp.Literal.number(bins),
                    )
                ],
                default=wb,
            ).as_("bucket")
        else:
            width = (max_val - min_val) / bins
            raw_idx = exp.Add(
                this=exp.Cast(
                    this=exp.Floor(
                        this=exp.Div(
                            this=exp.Sub(this=fin_double, expression=exp.Literal.number(min_val)),
                            expression=exp.Literal.number(width),
                        )
                    ),
                    to=exp.DataType.build("INTEGER"),
                ),
                expression=exp.Literal.number(1),
            )
            clamped = exp.Least(
                this=exp.Literal.number(bins),
                expressions=[exp.Greatest(this=exp.Literal.number(1), expressions=[raw_idx])],
            ).as_("bucket")
        stmt = (
            exp.select(clamped, exp.Count(this=exp.Star()).as_("cnt"))
            .from_(tbl)
            .where(exp.Not(this=exp.Is(this=fin, expression=exp.Null())))
            .group_by(exp.Literal.number(1))
            .order_by(exp.Ordered(this=exp.to_identifier("bucket")))
        )
        return stmt.sql(dialect=dialect)

    def build_sample_text_query(
        self,
        schema: str,
        table: str,
        column: str,
        *,
        limit: int = 10_000,
        sample_pct: float | None = None,
        seed: int = 42,
        dialect: str = "postgres",
    ) -> str:
        """Build a 10k-row non-null text sample query for semantic detection."""
        col = _col_ident(column)
        tbl = _table_expr(schema, table, sample_pct=sample_pct, seed=seed)
        stmt = (
            exp.select(_cast_text(col).as_("val"))
            .from_(tbl)
            .where(exp.Not(this=exp.Is(this=col, expression=exp.Null())))
            .limit(limit)
        )
        return stmt.sql(dialect=dialect)


__all__ = [
    "PostgresProfilePlanner",
    "chunk_columns",
    "is_bool_pg_type",
    "is_complex_pg_type",
    "is_numeric_pg_type",
    "is_temporal_pg_type",
    "should_sample",
]
