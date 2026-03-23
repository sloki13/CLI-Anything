"""Output formatting for CLI — human-readable tables and JSON."""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from tabulate import tabulate


def _serialize(obj: Any) -> Any:
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    return str(obj)


def as_json(data: Any) -> str:
    return json.dumps(data, indent=2, default=_serialize)


def as_table(rows: list[dict], columns: list[str] | None = None,
             max_width: int = 40) -> str:
    """Format rows as a readable table."""
    if not rows:
        return "  (no data)"

    if columns:
        filtered = [{k: r.get(k, "") for k in columns} for r in rows]
    else:
        filtered = rows

    # Truncate long values
    for row in filtered:
        for k, v in row.items():
            if isinstance(v, str) and len(v) > max_width:
                row[k] = v[:max_width - 3] + "..."

    return tabulate(filtered, headers="keys", tablefmt="simple")


def format_currency(amount: float | None) -> str:
    if amount is None:
        return "N/A"
    return f"${amount:,.2f}"


def urgency_indicator(urgency: str) -> str:
    indicators = {
        "CRITICAL": "[!!!]",
        "HIGH": "[!! ]",
        "MEDIUM": "[!  ]",
        "LOW": "[   ]",
    }
    return indicators.get(urgency, "[   ]")
