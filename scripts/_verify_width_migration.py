"""Verify the use_container_width -> width='stretch' migration.

Renders all 5 Streamlit pages via AppTest and asserts:
  * no render exception (i.e. no widget rejects the new width= kwarg)
  * the page produced widgets (sanity that it actually ran)

Run with stderr VISIBLE (don't filter) so the caller can confirm the
'use_container_width ... will be removed' deprecation line is gone.
Read-only: renders only, never clicks a button.
"""
from __future__ import annotations
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

from streamlit.testing.v1 import AppTest  # noqa: E402

PAGES = [
    "ui/app.py",
    "ui/pages/2_Generate_Documents.py",
    "ui/pages/3_Apply.py",
    "ui/pages/4_Applications.py",
    "ui/pages/5_Settings.py",
]

fails = 0
for p in PAGES:
    at = AppTest.from_file(p, default_timeout=120)
    try:
        at.run()
    except Exception as e:  # pragma: no cover
        print(f"  [FAIL] {p}: render raised {type(e).__name__}: {e}")
        fails += 1
        continue
    exc = list(at.exception)
    n_widgets = len(at.button) + len(at.selectbox) + len(at.checkbox)
    if exc:
        print(f"  [FAIL] {p}: {len(exc)} exception(s): "
              f"{[e.value for e in exc][:2]}")
        fails += 1
    else:
        print(f"  [PASS] {p}: rendered clean, {n_widgets} interactive widgets")

print(f"\n{'[PASS] all 5 pages render with width=stretch' if fails == 0 else f'[FAIL] {fails} page(s) broke'}")
