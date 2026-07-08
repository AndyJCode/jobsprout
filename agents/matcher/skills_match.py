"""
Skill-by-skill match between a job's required_skills and the user's
resume facts. Used by the dashboard's Details expander to show ✅/⬜
indicators alongside each required skill so you can see at a glance
which ones you actually have.

Heuristic: case-insensitive substring search across the concatenated
_raw_text of every resume_facts/*.json file. Cheap, accurate enough
for triage; not a semantic match (no embeddings here).
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESUME_FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"


@functools.lru_cache(maxsize=1)
def _resume_corpus() -> str:
    """Lazy, cached concatenation of every resume variant's _raw_text.
    Cheap to recompute (small JSON files); cached so per-card lookups
    on the dashboard are free."""
    parts: list[str] = []
    if not RESUME_FACTS_DIR.exists():
        return ""
    for p in sorted(RESUME_FACTS_DIR.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("_raw_text"):
            parts.append(str(data["_raw_text"]))
    return " ".join(parts).lower()


# Skills already handled as first-class "core" signals by the evidence scorer
# (worth +25 each) — excluded from the generalized skill vocab so they are
# never double-counted.
_CORE_EXCLUDE = {"python", "sql", "excel"}


@functools.lru_cache(maxsize=1)
def andy_skill_vocab() -> dict[str, str]:
    """Andy's real skill set, pulled from the ``skills`` arrays of every
    resume_facts/*.json variant. Returns ``{lowercased: display}`` so a caller
    can match a JD against the names Andy actually lists and show nice casing.

    Used by the evidence scorer to give *generalized* skill credit — beyond the
    three hardcoded core skills — so marketing / finance / ops roles get points
    for the tools Andy genuinely has (pandas, Tableau, forecasting, market
    research, financial modeling, …) once those variants are parsed. Core
    skills are excluded to avoid double-counting; very short tokens are skipped
    to avoid the substring-keyword footgun."""
    vocab: dict[str, str] = {}
    if not RESUME_FACTS_DIR.exists():
        return vocab
    for p in sorted(RESUME_FACTS_DIR.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for raw in (data.get("skills") or []):
            disp = str(raw).strip()
            low = disp.lower()
            # Keep atomic skill names; drop too-short tokens, mis-parsed
            # category lines ("Deep Learning & AI: …"), comma-joined lists,
            # and anything that just qualifies a core skill ("Excel (advanced)").
            if not (3 <= len(low) <= 45) or ":" in low or "," in low:
                continue
            if low in _CORE_EXCLUDE:
                continue
            first = re.split(r"[^a-z0-9]+", low, maxsplit=1)[0]
            if first in _CORE_EXCLUDE:
                continue
            vocab.setdefault(low, disp)
    return vocab


def reset_cache() -> None:
    """Tests / a 'reload resumes' button can drop the cache via this."""
    _resume_corpus.cache_clear()
    andy_skill_vocab.cache_clear()
    _variant_corpora.cache_clear()
    _andy_skill_terms.cache_clear()


@functools.lru_cache(maxsize=1)
def _variant_corpora() -> dict[str, str]:
    """Per-variant lowercased _raw_text, keyed by the resume PDF filename
    (e.g. 'Resume_Finance.pdf'). Lets callers check whether the ATTACHED
    resume covers a JD's skills — the merged corpus can claim a skill that
    only lives on a different variant, which the recruiter never sees."""
    corpora: dict[str, str] = {}
    if not RESUME_FACTS_DIR.exists():
        return corpora
    for p in sorted(RESUME_FACTS_DIR.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("_raw_text"):
            corpora[p.stem + ".pdf"] = str(data["_raw_text"]).lower()
    return corpora


def skill_matches(required_skills: list[str],
                  variant: str | None = None) -> list[tuple[str, bool]]:
    """For each required skill, return (skill, True if present). By default
    checks ALL resume variants merged ("do I have this at all"); pass
    `variant` (a resume PDF filename) to check one specific resume's text
    ("does the resume I'm attaching show this"). Empty input -> empty output.
    An unknown variant falls back to the merged corpus."""
    if not required_skills:
        return []
    corpus = _resume_corpus()
    if variant:
        corpus = _variant_corpora().get(variant) or corpus
    out: list[tuple[str, bool]] = []
    for raw in required_skills:
        s = str(raw).strip()
        if not s:
            continue
        out.append((s, s.lower() in corpus))
    return out


@functools.lru_cache(maxsize=1)
def _andy_skill_terms() -> list[str]:
    """Andy's matchable skill terms (his résumé-facts vocab + the 3 core
    skills), lowercased, longest-first so multi-word skills win. Used to find
    Andy's skills INSIDE a JD requirement phrase."""
    terms = set(andy_skill_vocab().keys()) | {"excel", "sql", "python"}
    return sorted((t for t in terms if len(t) >= 3), key=len, reverse=True)


def requirement_matches(requirements: list[str]
                        ) -> list[tuple[str, list[str]]]:
    """For each JD requirement phrase, the Andy skills NAMED INSIDE it.

    The extractor emits required_skills as whole requirement sentences
    ("Advanced Excel (Power Query, VBA, financial modeling)"), not atomic
    skills — so checking the phrase-in-résumé (skill_matches) wrongly reports
    zero. Here we look for Andy's skills WITHIN each requirement (word-bounded),
    which is what "do I have what they ask for" actually means. A requirement
    is covered iff its returned skill list is non-empty."""
    terms = _andy_skill_terms()
    out: list[tuple[str, list[str]]] = []
    for raw in requirements or []:
        req = str(raw).strip()
        if not req:
            continue
        low = req.lower()
        hits = [t for t in terms if re.search(rf"\b{re.escape(t)}\b", low)]
        out.append((req, hits))
    return out


def requirement_coverage(requirements: list[str]) -> tuple[int, int]:
    """(covered, total) JD requirements that name at least one of Andy's
    skills. Replaces the broken whole-phrase coverage_ratio for parsed JDs."""
    m = requirement_matches(requirements)
    return sum(1 for _, hits in m if hits), len(m)


def best_variant(required_skills: list[str]) -> tuple[str | None, int, int]:
    """The resume variant whose text covers the MOST of these skills:
    (variant_filename, matched, total). (None, 0, n) when no facts exist.
    Ties break alphabetically (stable)."""
    skills = [str(s).strip() for s in (required_skills or []) if str(s).strip()]
    if not skills:
        return None, 0, 0
    best_name, best_hits = None, -1
    for name, corpus in sorted(_variant_corpora().items()):
        hits = sum(1 for s in skills if s.lower() in corpus)
        if hits > best_hits:
            best_name, best_hits = name, hits
    return best_name, max(best_hits, 0), len(skills)


def coverage_ratio(required_skills: list[str]) -> tuple[int, int]:
    """Quick (matched, total) counter for headline displays."""
    matches = skill_matches(required_skills)
    return sum(1 for _, hit in matches if hit), len(matches)
