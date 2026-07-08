"""
Apply researched slug fixes to the canonical data/target_companies.json.

Decision rule (deterministic, conservative):

  APPLY a researched board when it was verified live AND either
    - it returns >0 jobs, OR
    - the proposed slug equals the original slug (same company, the
      seed just had the wrong ATS) even if the board is currently empty.

  REJECT (treat as manual) a researched board that returns 0 jobs AND
  whose slug differs from the original — that is a low-confidence
  name-derived guess (e.g. an acronym) and may point at an unrelated org.

  Companies with no discoverable public board (workday/bespoke/closed)
  are marked: scrape=false, manual_apply=true, ats_unverified=true,
  with a reason — so downstream scrapers skip them instead of erroring.

A timestamped backup already exists at data/target_companies.backup.json.
This script also writes data/target_companies.prefix.json before changing
anything, and prints a full before/after diff.

Usage:
    uv run python scripts/apply_slug_fixes.py
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path

import structlog

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CANONICAL = PROJECT_ROOT / "data" / "target_companies.json"
PROPOSALS = PROJECT_ROOT / "data" / "target_companies_proposals.json"
PRECHANGE_SNAPSHOT = PROJECT_ROOT / "data" / "target_companies.prechange.json"


def _should_apply(p: dict) -> bool:
    """True only for high-confidence verified boards (see module docstring)."""
    if not p.get("found"):
        return False
    same_slug = p["proposed_slug"] == p["original"]["slug"]
    has_jobs = (p.get("job_count") or 0) > 0
    return has_jobs or same_slug


def main() -> None:
    data = json.loads(CANONICAL.read_text(encoding="utf-8"))
    proposals = json.loads(PROPOSALS.read_text(encoding="utf-8"))["proposals"]

    # Snapshot the exact pre-change state for easy rollback/diff.
    PRECHANGE_SNAPSHOT.write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Index proposals by company name for quick lookup.
    by_name = {p["name"]: p for p in proposals}

    applied: list[str] = []
    manual: list[str] = []
    now = datetime.now(UTC).strftime("%Y-%m-%d")

    for companies in data.get("buckets", {}).values():
        for c in companies:
            name = c.get("name")
            p = by_name.get(name)
            if p is None:
                continue  # company was already verified — leave it alone

            if _should_apply(p):
                old = f"{c.get('ats')}/{c.get('slug')}"
                c["ats"] = p["proposed_ats"]
                c["slug"] = p["proposed_slug"]
                c["status"] = "verified"
                c.pop("ats_unverified", None)
                c["verify"] = {
                    "result": "verified",
                    "job_count": p.get("job_count"),
                    "checked_at": now,
                    "fixed_from": old,
                    "note": "auto-fixed by research_slugs + apply_slug_fixes",
                }
                applied.append(
                    f"{name}: {old} -> {c['ats']}/{c['slug']} ({p.get('job_count')} jobs)"
                )
            else:
                # No trustworthy board — flag so scrapers skip it.
                c["status"] = "manual_only"
                c["ats_unverified"] = True
                c["scrape"] = False
                c["manual_apply"] = True
                reason = (
                    p.get("detail", "no public board")
                    if p.get("original", {}).get("ats") not in ("greenhouse", "lever", "ashby")
                    else "no public ATS board found across greenhouse/lever/ashby"
                )
                if p.get("found") and not _should_apply(p):
                    reason = (
                        f"low-confidence match {p['proposed_ats']}/{p['proposed_slug']} "
                        f"(0 jobs, derived slug) — left for manual review"
                    )
                c["verify"] = {
                    "result": "manual_only",
                    "checked_at": now,
                    "reason": reason,
                }
                manual.append(f"{name} [{c.get('ats')}/{c.get('slug')}] — {reason}")

    data["version"] = now
    data["_slug_fix_log"] = {
        "applied_at": datetime.now(UTC).isoformat(),
        "applied_count": len(applied),
        "manual_count": len(manual),
        "applied": applied,
        "manual": manual,
    }

    CANONICAL.write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print("\n==================== APPLIED SLUG FIXES ====================")
    print(f"  Corrected boards:  {len(applied)}")
    for line in applied:
        print(f"    [OK] {line}")
    print(f"\n  Flagged manual-only (scraper will skip): {len(manual)}")
    for line in manual:
        print(f"    -  {line}")
    print("===========================================================")
    print(f"  Updated:  {CANONICAL}")
    print("  Rollback: data/target_companies.backup.json (original seed)")
    print("            data/target_companies.prechange.json (pre-this-run)\n")


if __name__ == "__main__":
    main()
