"""
Batch-convert generated .docx files in data/applications/ to .pdf.

Uses reportlab (pure Python) via render_pdf — no Microsoft Word or
LibreOffice required, so it runs anywhere. DOCX files are never modified;
PDFs are written alongside.

Usage:
    uv run python scripts/to_pdf.py                 # convert all .docx in data/applications/
    uv run python scripts/to_pdf.py path/to.docx ...  # convert specific files
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agents.writer.docx_render import APPLICATIONS_DIR, render_pdf  # noqa: E402


def main() -> None:
    args = [Path(a) for a in sys.argv[1:]]
    if args:
        targets = args
    else:
        APPLICATIONS_DIR.mkdir(parents=True, exist_ok=True)
        targets = sorted(APPLICATIONS_DIR.glob("*.docx"))

    if not targets:
        print(f"No .docx files found in {APPLICATIONS_DIR}")
        return

    print(f"Converting {len(targets)} file(s) to PDF...")
    ok, fail = 0, []
    for src in targets:
        pdf = render_pdf(src)
        if pdf:
            print(f"  [OK]  {src.name} -> {pdf.name}")
            ok += 1
        else:
            print(f"  [FAIL] {src.name}  (no PDF produced)")
            fail.append(src.name)

    print(f"\nConverted {ok}/{len(targets)}")
    if fail:
        print("Failed:", ", ".join(fail))
        print("If you see 'Word not installed' style errors, install Microsoft "
              "Word (or LibreOffice) on this machine and re-run.")


if __name__ == "__main__":
    main()
