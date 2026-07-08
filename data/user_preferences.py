"""
User-editable JobSprout preferences (Phase 3.6).

Backed by `data/user_preferences.json`. The Settings page (Streamlit
page 5) reads + writes through here; the dashboard / Generate / Apply
pages read at query time via `data.db`'s wrapper helpers.

Layout:
    {
      "location_buckets": {
          "NYC": ["new york", "nyc"],
          "Remote": ["remote"],
          "Hybrid": ["hybrid"]
      },
      "senior_keywords": ["senior", "staff", ...],
      "junior_keywords": ["junior", "jr.", ...],
      "max_years_experience": null,         # null = no filter
      "employment_types": []                # empty = no filter
    }

Missing keys fall back to DEFAULTS — adding a new pref to DEFAULTS is
safe and immediately picked up by loaders.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PREFS_PATH = PROJECT_ROOT / "data" / "user_preferences.json"

# Canonical employment-type options. Used by the Settings multiselect and
# (when parsed JDs contain the field) by the runtime filter.
EMPLOYMENT_TYPE_OPTIONS: list[str] = [
    "full-time", "part-time", "contract", "internship", "temporary",
]

# Friendly experience-level presets. Mapped to a max_years_experience cap
# at the lower bound + 1 (a small stretch margin: 0 YOE candidates see up
# to '1+' jobs, 1 YOE candidates see up to '2+', etc.).
EXPERIENCE_LEVELS: list[tuple[str, int | None]] = [
    ("Internships only",          0),
    ("0 years (entry-level)",     1),
    ("1 year",                    2),
    ("2 years",                   3),
    ("3 years",                   4),
    ("4+ years",                  None),
    ("No limit",                  None),
]


def experience_level_label() -> str:
    """Reverse-lookup the friendly label for the current max_years pref."""
    cur = max_years_experience()
    for label, cap in EXPERIENCE_LEVELS:
        if cap == cur:
            return label
    return "No limit"

DEFAULTS: dict[str, Any] = {
    "location_buckets": {
        "NYC":    ["new york", "nyc"],
        "Remote": ["remote"],
        "Hybrid": ["hybrid"],
    },
    "senior_keywords": [
        "senior", "staff", "principal", "lead", "director",
        "manager", "head of", " iii", " iv",
    ],
    "junior_keywords": [
        "junior", "jr.", "entry", "early career", "new grad",
        "graduate", "internship",
    ],
    "max_years_experience": None,
    "employment_types": [],
}


def _merge_with_defaults(loaded: dict[str, Any]) -> dict[str, Any]:
    """Return a dict that has every DEFAULTS key, with `loaded` overrides
    layered on top. Keeps DEFAULTS as the source of truth for the schema
    so adding a new pref doesn't break existing files."""
    out: dict[str, Any] = {}
    for k, v in DEFAULTS.items():
        if k in loaded and loaded[k] is not None:
            out[k] = loaded[k]
        else:
            out[k] = (v.copy() if isinstance(v, (dict, list)) else v)
    return out


def load_preferences() -> dict[str, Any]:
    """Read user prefs from disk, falling back to DEFAULTS for any missing
    keys. Creates the file from DEFAULTS on first call so the user has
    something to edit in the Settings UI."""
    if not PREFS_PATH.exists():
        save_preferences(DEFAULTS)
        return _merge_with_defaults({})
    try:
        loaded = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            loaded = {}
    except (OSError, ValueError):
        loaded = {}
    return _merge_with_defaults(loaded)


def save_preferences(prefs: dict[str, Any]) -> None:
    """Persist `prefs` to disk. Caller is responsible for sanitising the
    inputs (e.g. lowercasing keywords) — `_sanitise_*` helpers below
    handle the common cases."""
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PREFS_PATH.write_text(
        json.dumps(prefs, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


# ── Convenience getters ─────────────────────────────────────────────


def location_buckets() -> dict[str, list[str]]:
    """{'NYC': ['new york', 'nyc'], ...} — lowercase keyword lists."""
    raw = load_preferences().get("location_buckets") or {}
    return {
        str(k): [str(v).strip().lower() for v in (vals or []) if str(v).strip()]
        for k, vals in raw.items()
    }


def senior_keywords() -> list[str]:
    return [str(k).strip().lower() for k in
            (load_preferences().get("senior_keywords") or []) if str(k).strip()]


def junior_keywords() -> list[str]:
    return [str(k).strip().lower() for k in
            (load_preferences().get("junior_keywords") or []) if str(k).strip()]


def max_years_experience() -> int | None:
    """None means 'no filter'."""
    v = load_preferences().get("max_years_experience")
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def employment_types() -> list[str]:
    return [str(t).strip().lower() for t in
            (load_preferences().get("employment_types") or []) if str(t).strip()]


# ── Sanitisers for the Settings UI ─────────────────────────────────


def sanitise_keyword_list(text: str) -> list[str]:
    """One keyword per line, blanks/duplicates stripped, lowercased."""
    seen: set[str] = set()
    out: list[str] = []
    for line in (text or "").splitlines():
        kw = line.strip().lower()
        if kw and kw not in seen:
            seen.add(kw)
            out.append(kw)
    return out


def sanitise_location_buckets(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Convert a list of {'Bucket': 'NYC', 'Keywords': 'new york, nyc'} rows
    (from st.data_editor) into the canonical dict-of-lists."""
    out: dict[str, list[str]] = {}
    for row in rows or []:
        name = str(row.get("Bucket") or "").strip()
        kws_raw = str(row.get("Keywords") or "")
        if not name or not kws_raw.strip():
            continue
        kws = [k.strip().lower() for k in kws_raw.split(",") if k.strip()]
        if kws:
            out[name] = kws
    return out
