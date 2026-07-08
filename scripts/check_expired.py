"""
Daily expiry check: query each ATS company's public job-board API and mark
any of our scraped jobs that are no longer listed as `status='expired'`.

LinkedIn is skipped (no public list-all API). API errors per company are
treated as inconclusive — we never mark expired on uncertainty.

Usage:
    uv run python scripts/check_expired.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agents.scout.freshness import check_freshness_sync  # noqa: E402


def main() -> None:
    summary = check_freshness_sync()
    print("\n==================== FRESHNESS CHECK ====================")
    print(f"  Companies checked:  {summary['companies_checked']}")
    print(f"  Marked expired:     {summary['expired_count']}")
    print(f"    by source:        {summary['by_source']}")
    print(f"  Skipped (no slug):  {summary['skipped_no_slug']}")
    if summary["api_errors"]:
        print(f"  API errors:         {len(summary['api_errors'])}")
        for e in summary["api_errors"][:5]:
            print(f"    {e}")
    print("=========================================================\n")


if __name__ == "__main__":
    main()
