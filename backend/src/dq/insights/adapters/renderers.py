"""Report renderers: HTML (Jinja2), PDF (WeasyPrint), and CSV with formula protection."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from typing import Any

from jinja2 import Environment, select_autoescape

from dq.contracts.enums import ErrorCode
from dq.insights.domain.types import ReportModel
from dq.platform.errors import AppError

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

PdfBackend = Callable[[str, Callable[..., Any]], bytes]

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Data Quality Report — {{ report.version_label }}</title>
  <style>
    body {
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans",
        "Noto Sans Arabic", "Apple Color Emoji", "Segoe UI Emoji", sans-serif;
      color: #0f172a;
      margin: 2rem;
      line-height: 1.5;
    }
    h1, h2 { color: #1e293b; border-bottom: 1px solid #e2e8f0; padding-bottom: 0.25rem; }
    .meta { color: #475569; font-size: 0.875rem; margin-bottom: 1.5rem; }
    .summary { background: #f8fafc; border-left: 4px solid #2563eb; padding: 1rem; margin: 1rem 0; }
    table { width: 100%; border-collapse: collapse; margin: 1rem 0; font-size: 0.875rem; }
    th, td { border: 1px solid #cbd5e1; padding: 0.5rem; text-align: start; }
    th { background: #f1f5f9; font-weight: 600; }
    .note { color: #64748b; font-size: 0.875rem; font-style: italic; }
  </style>
</head>
<body>
  <h1 dir="auto">Data Quality Report: {{ report.version_label }}</h1>
  <div class="meta">
    <div>Report ID: <code>{{ report.report_id }}</code></div>
    <div>
      Dataset ID: <code>{{ report.dataset_id }}</code> |
      Version ID: <code>{{ report.version_id }}</code>
    </div>
    <div>Generated At (UTC): <code>{{ report.generated_at_iso }}</code></div>
    <div>Content Hash: <code>{{ report.content_hash }}</code></div>
  </div>

  <h2>Executive Summary</h2>
  <div class="summary" dir="auto">{{ report.executive_summary }}</div>

  <h2>Quality Dimensions</h2>
  {% if report.dimensions %}
  <table>
    <thead>
      <tr><th>Dimension</th><th>Score</th><th>Rules Evaluated</th></tr>
    </thead>
    <tbody>
      {% for d in report.dimensions %}
      <tr>
        <td dir="auto">{{ d.dimension.value }}</td>
        <td>{{ "%.2f"|format(d.score) }}</td>
        <td>{{ d.rules_evaluated }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p class="note">No quality dimensions recorded.</p>
  {% endif %}

  {% if report.comparison %}
  <h2>Version Comparison</h2>
  <p dir="auto">{{ report.comparison.summary_text }}</p>
  <table>
    <thead>
      <tr><th>Metric</th><th>Baseline</th><th>Current</th><th>Delta</th><th>Unit</th><th>Improved</th></tr>
    </thead>
    <tbody>
      {% for d in report.comparison.result.deltas %}
      <tr>
        <td dir="auto">{{ d.metric }}</td>
        <td>{{ "%.2f"|format(d.baseline) if d.baseline is not none else "N/A" }}</td>
        <td>{{ "%.2f"|format(d.current) if d.current is not none else "N/A" }}</td>
        <td>{{ "%.2f"|format(d.delta) if d.delta is not none else "N/A" }}</td>
        <td>{{ d.unit }}</td>
        <td>{{ d.improved if d.improved is not none else "no change" }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}

  <h2>Issue Register</h2>
  {% if report.issues_truncated_for_pdf %}
  <p class="note">
    Showing top {{ report.pdf_issues|length }} of {{ report.total_issues_count }} issues.
    Export CSV for the full register.
  </p>
  {% endif %}
  {% if report.pdf_issues %}
  <table>
    <thead>
      <tr>
        <th>Issue ID</th><th>Rule</th><th>Column</th><th>Severity</th>
        <th>Status</th><th>Affected Rows</th><th>Summary</th>
      </tr>
    </thead>
    <tbody>
      {% for issue in report.pdf_issues %}
      <tr>
        <td><code>{{ issue.issue_id }}</code></td>
        <td dir="auto">{{ issue.rule_code }}</td>
        <td dir="auto">{{ issue.column if issue.column is not none else "-" }}</td>
        <td>{{ issue.severity.value }}</td>
        <td>{{ issue.status.value }}</td>
        <td>{{ issue.affected_rows }}</td>
        <td dir="auto">{{ issue.summary }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p class="note">No issues recorded.</p>
  {% endif %}

  <h2>Remediations</h2>
  {% if report.remediations %}
  {% for rem in report.remediations %}
  <h3 dir="auto">Plan {{ rem.plan_id }} ({{ rem.state.value }})</h3>
  <p dir="auto">Steps: {{ rem.steps_summary|join(", ") }} | Reason: {{ rem.reason }}</p>
  {% if rem.sample %}
  <table>
    <thead>
      <tr><th>Row Key</th><th>Before</th><th>After</th></tr>
    </thead>
    <tbody>
      {% for row in rem.sample %}
      <tr>
        <td dir="auto">{{ row.key }}</td>
        <td dir="auto">{{ row.before }}</td>
        <td dir="auto">{{ row.after }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}
  {% endfor %}
  {% else %}
  <p class="note">No remediations recorded.</p>
  {% endif %}

  <h2>Audit Trail</h2>
  {% if report.audit_trail %}
  <table>
    <thead>
      <tr><th>Timestamp (UTC)</th><th>Action</th><th>Actor</th><th>Target</th></tr>
    </thead>
    <tbody>
      {% for ev in report.audit_trail %}
      <tr>
        <td><code>{{ ev.at_iso }}</code></td>
        <td dir="auto">{{ ev.action }}</td>
        <td dir="auto">{{ ev.actor_id if ev.actor_id is not none else "system" }}</td>
        <td dir="auto">
          {{ ev.target_type }}:{{ ev.target_id if ev.target_id is not none else "-" }}
        </td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p class="note">No audit events recorded.</p>
  {% endif %}
</body>
</html>
"""

_JINJA_ENV = Environment(
    autoescape=select_autoescape(
        enabled_extensions=("html", "xml"),
        default=True,
        default_for_string=True,
    ),
)
_COMPILED_TEMPLATE = _JINJA_ENV.from_string(_HTML_TEMPLATE)


def sanitize_csv_cell(value: Any) -> str:
    """Prevent CSV formula injection by prefixing dangerous leading characters with ``'``."""
    if value is None:
        return ""
    if isinstance(value, dict):
        text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    else:
        text = str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return f"'{text}"
    return text


def deny_remote_url_fetcher(url: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """WeasyPrint url_fetcher that blocks all external/remote resource fetches."""
    raise ValueError(f"Remote asset fetching is disabled in report PDF rendering: {url}")


def render_html(report: ReportModel) -> str:
    """Render a deterministic, autoescaped HTML report with no remote assets."""
    return _COMPILED_TEMPLATE.render(report=report)


def render_pdf(
    report: ReportModel,
    *,
    pdf_backend: PdfBackend | None = None,
) -> bytes:
    """Render a PDF report via WeasyPrint with remote fetching disabled.

    Raises AppError(INTERNAL) if WeasyPrint native libraries (GTK/Pango) are unavailable.
    """
    html = render_html(report)
    if pdf_backend is not None:
        return pdf_backend(html, deny_remote_url_fetcher)

    try:
        import weasyprint  # type: ignore[import-untyped]  # noqa: PLC0415

        pdf_bytes: bytes = weasyprint.HTML(
            string=html,
            url_fetcher=deny_remote_url_fetcher,
        ).write_pdf()
        return pdf_bytes
    except (OSError, ImportError) as exc:
        raise AppError(
            ErrorCode.INTERNAL,
            "PDF rendering unavailable: WeasyPrint native libraries are not installed",
            {"backend": "weasyprint", "detail": str(exc)},
        ) from exc


def render_issues_csv(report: ReportModel) -> str:
    """Render the full issue register (not capped at 50) as formula-safe CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        ["issue_id", "rule_code", "column", "severity", "status", "affected_rows", "summary"]
    )
    for issue in report.issues:
        writer.writerow(
            [
                sanitize_csv_cell(issue.issue_id),
                sanitize_csv_cell(issue.rule_code),
                sanitize_csv_cell(issue.column),
                sanitize_csv_cell(issue.severity.value),
                sanitize_csv_cell(issue.status.value),
                sanitize_csv_cell(issue.affected_rows),
                sanitize_csv_cell(issue.summary),
            ]
        )
    return buf.getvalue()


def render_remediation_log_csv(report: ReportModel) -> str:
    """Render the row-level remediation log as formula-safe CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["plan_id", "fix_type", "column", "row_key", "before", "after"])
    for entry in report.row_remediation_log:
        writer.writerow(
            [
                sanitize_csv_cell(entry.plan_id),
                sanitize_csv_cell(entry.fix_type),
                sanitize_csv_cell(entry.column),
                sanitize_csv_cell(entry.row_key),
                sanitize_csv_cell(entry.before),
                sanitize_csv_cell(entry.after),
            ]
        )
    return buf.getvalue()
