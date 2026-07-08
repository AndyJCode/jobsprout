"""
Company-legitimacy helpers — "is this employer a real company?"

Two layers, used by the legitimacy screen as a safety net against postings
that impersonate or invent an employer:

1. **Offline corroboration** (free, used for every posting):
   `known_employers()` — every company named in data/target_companies.json
   (Andy's vetted list). Callers can union in companies already seen on a
   verified ATS board in the DB. A posting from an UNVERIFIED source whose
   company nobody has ever corroborated is worth a caution flag.

2. **Business-index lookup** (one tiny network call, cached forever):
   `lookup_business_index(name)` asks Clearbit's free autocomplete index
   whether the company resolves to a real registered domain. Used only on
   the high-risk path (Quick-add — pasted URLs are where scams arrive),
   never in bulk loops. Results are cached on disk so each distinct company
   is looked up at most once; ANY failure degrades to "unknown" (None) and
   never blocks scoring.

Nothing here drops a posting by itself — these are signals the legitimacy
screen folds into its flag/caution decision.
"""

from __future__ import annotations

import functools
import json
import re
import time
from pathlib import Path

import httpx
import structlog

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TARGETS_PATH = PROJECT_ROOT / "data" / "target_companies.json"
CACHE_PATH = PROJECT_ROOT / "data" / "company_verify_cache.json"

INDEX_API = "https://autocomplete.clearbit.com/v1/companies/suggest"
REQUEST_HEADERS = {"User-Agent": "JobSprout/1.0 (personal job search)"}
_MIN_GAP = 1.0
_last_request_at: float | None = None


def _norm(name: str) -> str:
    """Normalize a company name for matching: lowercase, strip legal
    suffixes and punctuation ('Datadog, Inc.' == 'datadog')."""
    low = (name or "").strip().lower()
    low = re.sub(r"[.,]", " ", low)
    low = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|plc|gmbh|limited)\b",
                 " ", low)
    return re.sub(r"\s+", " ", low).strip()


@functools.lru_cache(maxsize=1)
def known_employers() -> frozenset[str]:
    """Normalized names of every company in Andy's vetted targets file."""
    try:
        data = json.loads(TARGETS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    names = {_norm(c.get("name", ""))
             for bucket in data.get("buckets", {}).values()
             for c in bucket if isinstance(c, dict)}
    return frozenset(n for n in names if n)


def is_known_company(name: str, extra: set[str] | frozenset[str] | None = None
                     ) -> bool:
    """True when `name` matches the vetted targets (or the caller-supplied
    `extra` set of normalized names, e.g. companies seen on verified boards)."""
    n = _norm(name)
    if not n:
        return False
    if n in known_employers():
        return True
    return bool(extra) and n in extra


def normalize_company(name: str) -> str:
    """Public alias of the normalizer so callers build `extra` sets the
    same way matching happens."""
    return _norm(name)


def db_corroborated_companies() -> frozenset[str]:
    """Normalized names of companies whose postings we've ALREADY pulled from
    a verified source (their own paid ATS board / a government feed) — solid
    evidence the employer exists. Used to corroborate the same employer when
    it shows up via an unverified source (LinkedIn, Built In, pasted URLs)."""
    from agents.matcher.legitimacy import TRUSTED_SOURCES
    from data.db import get_connection

    likes = " OR ".join(["source LIKE ?"] * len(TRUSTED_SOURCES))
    try:
        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT company FROM jobs WHERE {likes}",
                [f"%{t}%" for t in TRUSTED_SOURCES]).fetchall()
    except Exception:  # missing table/db — corroboration is best-effort
        return frozenset()
    return frozenset(n for n in (_norm(r["company"] or "") for r in rows) if n)


def reset_cache() -> None:
    known_employers.cache_clear()


# ── business-index lookup (cached, quick-add path only) ────────────


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict) -> None:
    try:
        CACHE_PATH.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    except OSError:
        pass  # cache is a nicety; never break scoring over it


def lookup_business_index(name: str) -> dict | None:
    """Does `name` resolve in a public business index?

    Returns {"found": bool, "domain": str|None} or None when the check
    couldn't run (offline, API gone) — callers must treat None as "unknown",
    not as suspicious. Cached on disk per normalized name.
    """
    global _last_request_at
    n = _norm(name)
    if not n:
        return None
    cache = _load_cache()
    if n in cache:
        return cache[n]

    if _last_request_at is not None:
        gap = time.monotonic() - _last_request_at
        if gap < _MIN_GAP:
            time.sleep(_MIN_GAP - gap)
    _last_request_at = time.monotonic()

    try:
        resp = httpx.get(INDEX_API, params={"query": name},
                         headers=REQUEST_HEADERS, timeout=10.0)
        if resp.status_code != 200:
            return None
        hits = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        log.warning("company_index_unavailable", error=f"{type(e).__name__}: {e}")
        return None

    target = n.replace(" ", "")
    found = None
    for h in hits if isinstance(hits, list) else []:
        hname = _norm(str(h.get("name", "")))
        if hname.replace(" ", "") == target:
            found = h
            break
    result = {"found": found is not None,
              "domain": (found or {}).get("domain")}
    cache[n] = result
    _save_cache(cache)
    log.info("company_index_lookup", company=name, **result)
    return result
