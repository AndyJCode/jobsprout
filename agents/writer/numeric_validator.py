"""
Numeric anti-hallucination validator.

CLAUDE.md hard rule 4: every number in a generated draft must trace back
to repo_facts/ or resume_facts/. An invented metric triggers an automatic
rewrite.

How it works:
  1. Regex-extract every digit-based number from the draft.
  2. Build the set of allowed numbers from the source facts (numeric
     values AND numbers embedded in strings, walked recursively).
  3. A draft number is OK if it equals an allowed number, OR an allowed
     number rounds to it at the draft's own precision (so "0.86" is fine
     when the source says 0.8551, but "0.95" is not).
  4. Qualitative phrasing has no digits, so it always passes.

Pure logic — no model, no network. Returns (passed, violations).

Usage:
    from agents.writer.numeric_validator import validate_numbers
    passed, violations = validate_numbers(draft_text)            # vs corpus
    passed, violations = validate_numbers(draft, allowed={0.85}) # explicit
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REPO_FACTS_DIR = PROJECT_ROOT / "data" / "repo_facts"
RESUME_FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"

# Digit run with optional thousands separators and decimal part.
# Excludes a leading word/dot so "v2" / version-ish noise is less likely,
# while still catching "1,000", "0.8551", "2026", "4.6".
_NUMBER_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")

_EPS = 1e-9


class InvalidNumber(BaseModel):
    """One number in the draft that cannot be traced to the sources."""

    value: str          # raw token as written, e.g. "0.95"
    normalized: float    # parsed numeric value
    context: str         # short snippet around the number


def _to_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def _decimals(raw: str) -> int:
    """Decimal places in the raw token (drives rounding tolerance)."""
    if "." in raw:
        return len(raw.split(".", 1)[1])
    return 0


def collect_allowed(obj) -> set[float]:
    """
    Recursively pull every number out of a facts object — numeric values
    plus numbers embedded in any string.
    """
    found: set[float] = set()

    def walk(node):
        if isinstance(node, bool):
            return  # bool is an int subclass; never a metric
        if isinstance(node, (int, float)):
            found.add(float(node))
        elif isinstance(node, str):
            for m in _NUMBER_RE.finditer(node):
                v = _to_float(m.group())
                if v is not None:
                    found.add(v)
        elif isinstance(node, dict):
            # Walk values only — keys are field labels ("F1 Score"), not
            # facts. The metric is the value 0.65, not a "1" in the label.
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple, set)):
            for item in node:
                walk(item)

    walk(obj)
    return found


def load_corpus_numbers() -> set[float]:
    """All numbers across data/repo_facts/ + data/resume_facts/."""
    allowed: set[float] = set()
    for d in (REPO_FACTS_DIR, RESUME_FACTS_DIR):
        if not d.exists():
            continue
        for jf in sorted(d.glob("*.json")):
            try:
                allowed |= collect_allowed(json.loads(jf.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                continue
    return allowed


def _is_traceable(value: float, decimals: int, allowed: set[float]) -> bool:
    """
    True if `value` equals an allowed number, or some allowed number
    rounds to `value` at the draft's stated precision.
    """
    for a in allowed:
        if abs(a - value) < _EPS:
            return True
        if round(a, decimals) == round(value, decimals) and abs(
            round(a, decimals) - value
        ) < _EPS:
            return True
    return False


def validate_numbers(
    draft: str, allowed: set[float] | None = None
) -> tuple[bool, list[InvalidNumber]]:
    """
    Check every number in `draft` against the allowed set (defaults to the
    whole repo_facts + resume_facts corpus).

    Returns (passed, violations). passed is True iff violations is empty.
    """
    if allowed is None:
        allowed = load_corpus_numbers()

    violations: list[InvalidNumber] = []
    for m in _NUMBER_RE.finditer(draft):
        raw = m.group()
        value = _to_float(raw)
        if value is None:
            continue
        if _is_traceable(value, _decimals(raw), allowed):
            continue
        start = max(0, m.start() - 25)
        end = min(len(draft), m.end() + 25)
        snippet = draft[start:end].replace("\n", " ").strip()
        violations.append(
            InvalidNumber(value=raw, normalized=value, context=f"...{snippet}...")
        )

    return (len(violations) == 0, violations)
