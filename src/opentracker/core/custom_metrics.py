from __future__ import annotations

import ast
import math
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

_TOKEN_RE = re.compile(r"#([a-z_]+)")
_ALLOWED_OPS = set("+-*/()")


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def list_custom_metrics(connection: Connection) -> list[dict]:
    metrics = _table(connection, "sys_custom_metrics")
    rows = connection.execute(
        select(metrics).order_by(metrics.c.id)
    ).mappings().all()
    return [dict(r) for r in rows]


def list_conversion_types(connection: Connection) -> list[dict]:
    types = _table(connection, "sys_conversion_types")
    rows = connection.execute(
        select(types).order_by(types.c.id)
    ).mappings().all()
    return [dict(r) for r in rows]


def create_custom_metric(
    connection: Connection,
    *,
    slug: str,
    label: str,
    formula: str,
    format: str = "number",
) -> int:
    metrics = _table(connection, "sys_custom_metrics")
    result = connection.execute(metrics.insert().values(
        slug=slug.strip(),
        label=label.strip(),
        formula=formula.strip(),
        format=format,
        is_builtin=False,
    ))
    return result.inserted_primary_key[0]


def delete_custom_metric(connection: Connection, metric_id: int) -> bool:
    metrics = _table(connection, "sys_custom_metrics")
    row = connection.execute(
        select(metrics.c.is_builtin).where(metrics.c.id == metric_id).limit(1)
    ).first()
    if row is None or row[0]:
        return False
    connection.execute(metrics.delete().where(metrics.c.id == metric_id))
    return True


def evaluate_formula(formula: str, variables: dict[str, float]) -> float | None:
    """Evaluate a metric formula with #token placeholders.

    Supported tokens: #clicks, #unique_clicks, #conversions, #revenue, #cost,
    #profit. Only + - * / and parentheses are allowed; the expression is parsed
    into an AST and walked explicitly (never eval'd), so a formula cannot run
    code or blow up with huge powers like ``9**9**9``.
    """
    if not formula or not formula.strip():
        return None
    unknown = False

    def _substitute(match: re.Match) -> str:
        nonlocal unknown
        name = match.group(1)
        if name not in variables:
            unknown = True
            return "0"
        # Fixed-point text (no exponent) in parentheses so negative values
        # such as #profit stay a single operand.
        return f"({float(variables[name]):.6f})"

    expr = _TOKEN_RE.sub(_substitute, formula.strip())
    if unknown or not _safe_expr(expr):
        return None
    try:
        tree = ast.parse(expr, mode="eval")
        value = float(_eval_node(tree.body))
    except (
        SyntaxError, TypeError, ValueError, ZeroDivisionError, OverflowError,
        RecursionError, MemoryError,
    ):
        return None
    return value if math.isfinite(value) else None


_BINARY_OPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
}


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPS:
        return _BINARY_OPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _eval_node(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    raise ValueError("unsupported expression")


def _safe_expr(expr: str) -> bool:
    cleaned = expr.replace(" ", "")
    if not cleaned:
        return False
    for ch in cleaned:
        if ch.isdigit() or ch in _ALLOWED_OPS or ch == ".":
            continue
        return False
    return True


def format_metric_value(value: float | None, fmt: str) -> str:
    if value is None:
        return "—"
    if fmt == "percent":
        return f"{value:.2f}%"
    if fmt == "currency":
        return f"{value / 100:.2f}"
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}"


def build_custom_kpis(connection: Connection, totals: dict[str, Any]) -> list[dict]:
    """Evaluate all custom metrics against window totals."""
    revenue = float(totals.get("revenue_minor") or 0)
    cost = float(totals.get("cost_minor") or 0)
    variables = {
        "clicks": float(totals.get("clicks") or 0),
        "unique_clicks": float(totals.get("unique_clicks") or 0),
        "conversions": float(totals.get("conversions") or 0),
        "revenue": revenue,
        "cost": cost,
        "profit": revenue - cost,
    }
    kpis = []
    for row in list_custom_metrics(connection):
        val = evaluate_formula(row["formula"], variables)
        kpis.append({
            "label": row["label"],
            "value": format_metric_value(val, row.get("format") or "number"),
            "slug": row["slug"],
        })
    return kpis
