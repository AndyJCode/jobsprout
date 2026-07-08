"""
Show Budget — prints current month's cloud API spending.

Run anytime:
    uv run python scripts/show_budget.py

In local-only mode (no API key), this will always show $0.00.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# Add project root to path so we can import agents.
sys.path.insert(0, str(PROJECT_ROOT))

from agents.router.budget import budget_remaining, get_month_spend


def main() -> None:
    spent = get_month_spend()
    remaining = budget_remaining()
    limit = spent + remaining
    pct = (spent / limit * 100) if limit > 0 else 0

    print()
    print(f"  Cloud spending this month: ${spent:.2f} / ${limit:.2f}")

    # Simple bar chart.
    bar_width = 30
    filled = int(bar_width * pct / 100)
    bar = "#" * filled + "-" * (bar_width - filled)
    print(f"  [{bar}] {pct:.0f}%")
    print()

    if not os.getenv("ANTHROPIC_API_KEY", "").strip():
        print("  Mode: LOCAL-ONLY (no API key set)")
        print("  All generation runs on your local GPU at $0 cost.")
    elif pct >= 100:
        print("  WARNING: Budget exhausted. Cloud calls disabled until next month.")
    elif pct >= 80:
        print("  NOTE: Approaching budget limit. Consider using local mode.")
    else:
        print("  Budget healthy.")
    print()


if __name__ == "__main__":
    main()
