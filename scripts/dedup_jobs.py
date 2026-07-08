"""Dedup duplicate job postings (Phase 5 QA).

Marks all-but-one row in each (company, title, location) group as
status='expired' — reversible (the dashboard hides 'expired'; nothing is
deleted). Keeps the best-scored row (highest evidence_score, tie-break lowest
id). Safe to re-run after a scrape.

    .venv\\Scripts\\python.exe scripts\\dedup_jobs.py
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data.db as db  # noqa: E402


def main() -> None:
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT id, LOWER(TRIM(company)) co, LOWER(TRIM(title)) ti, "
            "LOWER(TRIM(COALESCE(location,''))) lo, "
            "COALESCE(evidence_score, -1) es "
            "FROM jobs WHERE status != 'expired'").fetchall()

        groups: dict[tuple, list] = defaultdict(list)
        for r in rows:
            groups[(r["co"], r["ti"], r["lo"])].append((r["id"], r["es"]))

        to_expire: list[int] = []
        dup_groups = 0
        for members in groups.values():
            if len(members) > 1:
                dup_groups += 1
                # Keep the best-scored row; tie-break on the oldest (lowest id).
                members.sort(key=lambda m: (-m[1], m[0]))
                to_expire.extend(m[0] for m in members[1:])

        for jid in to_expire:
            conn.execute("UPDATE jobs SET status = 'expired' WHERE id = ?", (jid,))

    print(f"Deduped {dup_groups} group(s) -> marked {len(to_expire)} duplicate "
          f"row(s) expired (kept the best-scored of each).")


if __name__ == "__main__":
    main()
