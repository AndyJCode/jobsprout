"""
Re-run the resume selector over existing jobs and update their
recommended_resume / archetype / review flags in place.

Resume selection is pure logic (title + JD signals), independent of the
fit_score, so this is fast (no model, no embeddings) and safe to run
anytime the selector mapping changes — e.g. after adding resume variants.
fit_score and status are left untouched.

Usage:
    uv run python scripts/reselect_resumes.py
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agents.extractor.extract import clean_html  # noqa: E402
from agents.matcher.selector import select_resume  # noqa: E402
from data.db import get_connection  # noqa: E402


def main() -> None:
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, company, title, raw_jd_html, parsed_jd_json FROM jobs"
        ).fetchall()]

    if not rows:
        print("No jobs to re-select.")
        return

    print(f"Re-selecting resumes + stretch flag for {len(rows)} jobs...")
    by_resume: collections.Counter = collections.Counter()
    by_arch: collections.Counter = collections.Counter()
    stretch_n = 0
    updated = 0

    with get_connection() as conn:
        for r in rows:
            clean = clean_html(r["raw_jd_html"] or "")
            # Pass parsed seniority/years when available so the senior-
            # detection in _finalize_stretch can use the strongest signals.
            seniority = ""
            years_req = None
            if r.get("parsed_jd_json"):
                try:
                    pj = json.loads(r["parsed_jd_json"])
                    seniority = pj.get("seniority") or ""
                    years_req = pj.get("years_experience")
                except Exception:
                    pass
            choice = select_resume(
                r["title"], r["company"], jd_text=clean,
                seniority=seniority, years_required=years_req,
            )
            conn.execute(
                """UPDATE jobs SET recommended_resume = ?, archetype = ?,
                       review_required = ?, stretch = ? WHERE id = ?""",
                (choice.resume, choice.archetype,
                 1 if choice.review_required else 0,
                 1 if choice.stretch else 0, r["id"]),
            )
            by_resume[choice.resume] += 1
            by_arch[choice.archetype] += 1
            if choice.stretch:
                stretch_n += 1
            updated += 1

    print(f"\nUpdated {updated} jobs.")
    print(f"  Flagged stretch: {stretch_n}")
    print("\nBy resume variant:")
    for name, n in by_resume.most_common():
        print(f"  {n:>5}  {name}")
    print("\nBy archetype:")
    for name, n in by_arch.most_common():
        print(f"  {n:>5}  {name}")


if __name__ == "__main__":
    main()
