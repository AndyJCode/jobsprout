"""
Budget tracker — logs cloud API usage and enforces monthly caps.

Uses the central database at data/jobsprout.db (initialized by data/db).
Currently dormant (no API key = no cloud calls = no spending).
"""

from __future__ import annotations

import os
from datetime import date

import structlog

from data.db import get_connection

log = structlog.get_logger()

# Default monthly budget in USD. Override via .env: MONTHLY_BUDGET_USD=10
_DEFAULT_BUDGET = 10.0


def _get_budget_limit() -> float:
    """Read the monthly budget cap from environment or use default."""
    raw = os.getenv("MONTHLY_BUDGET_USD", "")
    try:
        return float(raw) if raw.strip() else _DEFAULT_BUDGET
    except ValueError:
        return _DEFAULT_BUDGET


def get_month_spend() -> float:
    """Total estimated USD spent this calendar month."""
    first_of_month = date.today().replace(day=1).isoformat()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(est_cost_usd), 0) FROM cloud_usage WHERE date >= ?",
            (first_of_month,),
        ).fetchone()
    return row[0]


def budget_ok() -> bool:
    """True if we're under the monthly budget cap."""
    return get_month_spend() < _get_budget_limit()


def budget_remaining() -> float:
    """How much budget is left this month, in USD."""
    return max(0.0, _get_budget_limit() - get_month_spend())


def log_usage(
    task_type: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    est_cost_usd: float,
) -> None:
    """Record a cloud API call in the database."""
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO cloud_usage (date, task_type, model, input_tokens, output_tokens, est_cost_usd)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (date.today().isoformat(), task_type, model, input_tokens, output_tokens, est_cost_usd),
        )

    log.info(
        "cloud_usage_logged",
        task_type=task_type,
        model=model,
        cost=est_cost_usd,
        month_total=get_month_spend(),
    )
