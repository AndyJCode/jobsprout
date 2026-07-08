"""
Semi-auto apply (Phase 3) — RUN THIS ON ANDY'S MACHINE (visible browser).

Flow for one job:
  1. Load the job + its recommended resume variant + (optional) the
     already-generated cover letter from data/applications/.
  2. Preflight gates: daily/weekly caps, duplicate-same-job block,
     identical-cover-letter block. Aborts if blocked. (Multiple different
     roles at the same company are allowed.)
  3. Quality checklist — you confirm each item.
  4. Opens a VISIBLE browser, navigates to the apply URL, pre-fills the
     form, and STOPS at the review screen. It never clicks Submit.
  5. You review, fix anything, and click Submit yourself.
  6. Confirm here; only then is the application recorded (daily counter +
     cover-letter hash + job marked applied).

Usage:
    uv run python scripts/apply.py --job-id 123
    uv run python scripts/apply.py --job-id 123 --dry-run   # plan only, no browser
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agents.applier import form_fill  # noqa: E402
from agents.applier.application import (  # noqa: E402
    QUALITY_CHECKLIST,
    load_profile,
    preflight,
    record_submitted_application,
)
from agents.applier.prepare import build_application, load_job  # noqa: E402


def _confirm(prompt: str) -> bool:
    return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-id", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true",
                    help="Print the fill plan + gates; do not open a browser")
    ap.add_argument("--test", action="store_true",
                    help="Form-fill test: skip the checklist, NEVER record. "
                         "Use this to iterate on recipes without submitting.")
    args = ap.parse_args()

    job = load_job(args.job_id)
    if not job:
        raise SystemExit(f"No job with id {args.job_id}")
    app = build_application(args.job_id)
    resume_name = job["recommended_resume"] or "Resume_generic.pdf"

    print(f"\nJOB: {app.company} — {app.title}")
    print(f"  url:    {app.url}")
    print(f"  resume: {resume_name} ({'found' if app.resume_path else 'MISSING'})")
    print(f"  letter: "
          f"{Path(app.cover_letter_path).name if app.cover_letter_path else '(none generated yet)'}")

    # --- preflight gates ---
    pf = preflight(app.company, app.cover_letter_text, app.job_id)
    if not pf.ok:
        print("\n[BLOCKED] " + "; ".join(pf.blockers))
        raise SystemExit(1)
    for w in pf.warnings:
        print(f"[warn] {w}")
    print("[OK] preflight passed (caps, duplicate-job, duplicate-letter check)")

    plan = form_fill.build_plan(app, load_profile())
    if plan is None:
        print(f"\n[MANUAL] {job['source']} has no auto-fill recipe — apply by hand at:")
        print(f"  {job['url']}")
        raise SystemExit(0)

    print(f"\nFill plan ({plan.ats}): " + ", ".join(f.name for f in plan.fields))
    for n in plan.notes:
        print(f"  note: {n}")

    if args.dry_run:
        print("\n[dry-run] no browser opened.")
        return

    # --- quality checklist (human-confirmed; skipped in --test) ---
    if args.test:
        print("\n[test mode] skipping checklist; this run will NEVER be recorded.")
    else:
        # Only ask cover-letter items when a cover letter actually exists.
        has_cl = bool(app.cover_letter_text.strip())
        cl_keywords = ("cover letter", "personalized", "sounds like me")
        items = [
            it for it in QUALITY_CHECKLIST
            if has_cl or not any(k in it.lower() for k in cl_keywords)
        ]
        if not has_cl:
            print("\n(No cover letter generated for this job — cover-letter "
                  "checklist items skipped.)")
        print("\nQuality checklist — confirm each:")
        for item in items:
            if not _confirm(f"  - {item}"):
                print("Checklist not fully confirmed — aborting.")
                raise SystemExit(1)

    # --- live pre-fill (visible browser, never submits) ---
    print("\nOpening browser and pre-filling… review the form when it stops.")
    report = form_fill.prefill_live(app, load_profile())
    print(f"  filled : {report.get('filled')}")
    print(f"  skipped: {report.get('skipped')}")
    if report.get("missing_files"):
        print(f"  missing files: {report['missing_files']}")
    if report.get("warning"):
        print(f"  [warning] {report['warning']}")

    if args.test:
        input("\n[test mode] Inspect the filled form, then press Enter to close. "
              "Nothing will be recorded. ")
        submitted = False
    else:
        print("\nReview the form in the browser, complete any remaining fields, "
              "and click Submit yourself.")
        submitted = _confirm("Did you submit this application?")
    # Tidy up: close just the tab we opened (CDP mode) OR the whole
    # context we own (legacy mode). close_report_handles handles both.
    form_fill.close_report_handles(report)

    if submitted:
        record_submitted_application(app)
        print("[recorded] application logged (daily counter + dedup hash).")
    else:
        print("Not recorded. Re-run when ready.")


if __name__ == "__main__":
    main()
