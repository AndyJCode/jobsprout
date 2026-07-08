"""
Generate ONE job's cover letter on the LOCAL model and render the bundle
into data/applications/ — the same flow as the Streamlit Generate page,
but headless so it runs from the terminal.

The rendered .docx + .pdf are named so scripts/apply.py picks them up
automatically as the cover-letter upload (PDF preferred to match the PDF
resume; reportlab-based, no Word needed).

Usage:
    uv run python scripts/gen_cover_letter.py --job-id 1087
    uv run python scripts/gen_cover_letter.py --job-id 1087 --attempts 2
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agents.applier.prepare import load_job  # noqa: E402
from agents.writer.job_runner import generate_for_job  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-id", type=int, required=True)
    ap.add_argument("--attempts", type=int, default=3,
                    help="Max generate->check passes before flagging (default 3)")
    args = ap.parse_args()

    job = load_job(args.job_id)
    if not job:
        raise SystemExit(f"No job with id {args.job_id}")

    print(f"\nJOB: {job['company']} — {job['title']}")
    print(f"  resume={job['recommended_resume'] or 'Resume_generic.pdf'}")
    print(f"  generating on the local model (up to {args.attempts} attempts, "
          f"~15 min each on this hardware — 24B model)…", flush=True)

    draft, report, failed, paths = asyncio.run(
        generate_for_job(args.job_id, max_attempts=args.attempts)
    )
    if failed:
        print("\n  [FAILED] the model returned no usable draft — nothing written.")
        print("  Re-run to retry (the local model can return empty on a cold "
              "load or a one-off timeout).")
        raise SystemExit(1)

    print(f"\n  quality: {'PASSED' if report.passed else 'FLAGGED'}  ·  "
          f"{report.word_count} words  ·  avg sentence {report.sentence_avg}")
    if report.violations:
        print("  violations: " + "; ".join(report.violations))
    if report.numeric_violations:
        print("  UNVERIFIED NUMBERS: " + "; ".join(report.numeric_violations))
    print("  written:")
    for k, v in paths.items():
        print(f"    {k}: {v if v else '(unavailable)'}")
    print("\n  --- cover letter ---\n")
    print(draft.text)


if __name__ == "__main__":
    main()
