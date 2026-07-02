from __future__ import annotations

import io

from openpyxl import Workbook
from sqlalchemy.engine import Connection

from opentracker.core.stats import build_chart_payload


def stats_to_xlsx(
    connection: Connection,
    *,
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    group_by: str = "date",
    date_mode: str = "conversion",
) -> bytes:
    """Build an XLSX workbook from the stats chart payload."""
    payload = build_chart_payload(
        connection,
        campaign_id=campaign_id,
        date_from=date_from,
        date_to=date_to,
        group_by=group_by,
        date_mode=date_mode,
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Metric", "Value"])
    for kpi in payload.get("kpis", []):
        ws.append([kpi.get("label"), kpi.get("value")])

    rows_ws = wb.create_sheet("Breakdown")
    table_rows = payload.get("rows", [])
    if table_rows:
        headers = list(table_rows[0].keys())
        rows_ws.append(headers)
        for row in table_rows:
            rows_ws.append([row.get(h) for h in headers])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def rows_to_xlsx(rows: list[dict], *, sheet_name: str = "Data") -> bytes:
    """Generic helper: list of flat dicts → XLSX bytes."""
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]
    if not rows:
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
    headers = list(rows[0].keys())
    ws.append(headers)
    for row in rows:
        ws.append([row.get(h) for h in headers])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
