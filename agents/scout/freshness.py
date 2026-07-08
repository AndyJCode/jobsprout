"""
Daily freshness check — mark expired job postings.

For each scraped ATS job, query the company's public job-board API and
bulk-mark anything no longer listed as `status='expired'`. The UI then
hides expired jobs from the dashboard / Apply / Generate lists so you
never waste time generating a cover letter for a 404.

Sources covered:
  * Greenhouse:  https://boards-api.greenhouse.io/v1/boards/{slug}/jobs
  * Lever:       https://api.lever.co/v0/postings/{slug}?mode=json
  * Ashby:       https://api.ashbyhq.com/posting-api/job-board/{slug}

LinkedIn is skipped (no public list-all API; per-job HEAD requests would
trip rate limits). LinkedIn jobs age out naturally on the next full scrape.

Run via:
    uv run python scripts/check_expired.py        # CLI
or via the "🔄 Check expired" button in the dashboard sidebar
(also auto-fires on dashboard load if the last check is over 24 h old).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from collections.abc import Callable

import httpx
import structlog

from data.db import get_connection, record_freshness_check

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TARGETS_PATH = PROJECT_ROOT / "data" / "target_companies.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# Cap per-API call so a hung server can't stall the whole sweep.
_HTTP_TIMEOUT = 15.0

# In-memory "is a check running right now?" flag for the UI; the durable
# record of WHEN a check last completed lives in the DB.
_check_lock = threading.Lock()
_in_flight: dict[str, bool] = {"running": False}


# ── ATS-specific live-id fetchers ────────────────────────────────────


# A 404 from any of these APIs means "no such job board" — the org's
# entire board was removed (Mistral did exactly this on Ashby). Returning
# an empty set causes every one of our scraped jobs at that slug to be
# marked expired — which is correct. Other failures (5xx, timeout) still
# raise so the conservative "don't mark expired on uncertainty" path fires.


def _greenhouse_live_ids(slug: str) -> set[str]:
    r = httpx.get(
        f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        headers={"User-Agent": UA}, timeout=_HTTP_TIMEOUT,
    )
    if r.status_code == 404:
        return set()
    if r.status_code != 200:
        raise RuntimeError(f"greenhouse status {r.status_code}")
    return {str(j.get("id", "")) for j in r.json().get("jobs", []) if j.get("id")}


def _lever_live_ids(slug: str) -> set[str]:
    r = httpx.get(
        f"https://api.lever.co/v0/postings/{slug}?mode=json",
        headers={"User-Agent": UA}, timeout=_HTTP_TIMEOUT,
    )
    if r.status_code == 404:
        return set()
    if r.status_code != 200:
        raise RuntimeError(f"lever status {r.status_code}")
    return {str(j.get("id", "")) for j in r.json() if j.get("id")}


def _ashby_live_ids(slug: str) -> set[str]:
    r = httpx.get(
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        headers={"User-Agent": UA}, timeout=_HTTP_TIMEOUT,
    )
    if r.status_code == 404:
        return set()
    if r.status_code != 200:
        raise RuntimeError(f"ashby status {r.status_code}")
    out: set[str] = set()
    for j in r.json().get("jobs", []):
        if j.get("id"):
            out.add(str(j["id"]))
        # also accept the trailing path of jobUrl/applyUrl as an alias
        for url_key in ("jobUrl", "applyUrl"):
            u = j.get(url_key) or ""
            if u:
                out.add(u.rstrip("/").split("/")[-1])
    return out


_FETCHERS: dict[str, Callable[[str], set[str]]] = {
    "greenhouse": _greenhouse_live_ids,
    "lever": _lever_live_ids,
    "ashby": _ashby_live_ids,
}


# ── Slug resolution ──────────────────────────────────────────────────


def _slug_from_url(url: str) -> str | None:
    """Pull the company slug from a standard ATS job URL."""
    low = (url or "").lower()
    for marker in ("lever.co/", "ashbyhq.com/", "greenhouse.io/"):
        if marker in low:
            tail = url.split(marker, 1)[1].strip("/")
            first = tail.split("/", 1)[0]
            # 'job-boards.greenhouse.io/{slug}/jobs/{id}' — already the slug.
            return first or None
    return None


def _load_targets_slugs() -> dict[str, dict]:
    """Build {company_name_lower: {ats, slug}} from target_companies.json so
    we can recover slugs for branded URLs (e.g. brex.com/careers/?gh_jid=...)."""
    try:
        data = json.loads(TARGETS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, dict] = {}
    for companies in data.get("buckets", {}).values():
        for c in companies:
            name = (c.get("name") or "").strip().lower()
            if name and c.get("slug"):
                out[name] = {"slug": c["slug"], "ats": c.get("ats")}
    return out


def _resolve_slug(url: str, company: str, source: str,
                  targets: dict[str, dict]) -> str | None:
    """Prefer the URL; fall back to target_companies.json for branded sites."""
    s = _slug_from_url(url)
    if s:
        return s
    info = targets.get((company or "").strip().lower())
    if info and info.get("slug") and info.get("ats") == source:
        return info["slug"]
    return None


# ── Public API ────────────────────────────────────────────────────────


def check_freshness_sync() -> dict:
    """Mark expired ATS jobs across the DB. Records the run in `freshness_checks`.
    Returns {expired_count, companies_checked, api_errors, by_source}."""
    targets = _load_targets_slugs()
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT id, source, url, source_id, company FROM jobs
               WHERE source IN ('greenhouse','lever','ashby')
                 AND status != 'expired'"""
        ).fetchall()

    # Group jobs by (source, slug) so each API gets one call per company.
    groups: dict[tuple[str, str], list[tuple[int, str]]] = {}
    skipped_no_slug = 0
    for r in rows:
        slug = _resolve_slug(r["url"], r["company"], r["source"], targets)
        if not slug:
            skipped_no_slug += 1
            continue
        groups.setdefault((r["source"], slug), []).append(
            (int(r["id"]), str(r["source_id"]))
        )

    expired_ids: list[int] = []
    by_source = {"greenhouse": 0, "lever": 0, "ashby": 0}
    api_errors: list[str] = []

    for (source, slug), entries in groups.items():
        try:
            live = _FETCHERS[source](slug)
        except Exception as e:
            # API down / 404 / rate-limit — be conservative: skip, don't mark
            # everyone expired (a wrong "expired" flag is worse than a stale one).
            log.warning("freshness_api_failed", source=source, slug=slug,
                        error=f"{type(e).__name__}: {e}")
            api_errors.append(f"{source}/{slug}: {type(e).__name__}")
            continue
        for job_id, source_id in entries:
            if source_id not in live:
                expired_ids.append(job_id)
                by_source[source] += 1

    if expired_ids:
        with get_connection() as conn:
            conn.executemany(
                "UPDATE jobs SET status = 'expired' WHERE id = ?",
                [(jid,) for jid in expired_ids],
            )

    summary = {
        "expired_count": len(expired_ids),
        "companies_checked": len(groups),
        "api_errors": api_errors,
        "skipped_no_slug": skipped_no_slug,
        "by_source": by_source,
    }
    record_freshness_check(len(expired_ids))
    log.info("freshness_check_done", **summary)
    return summary


def check_freshness_async() -> bool:
    """Run check_freshness_sync in a background thread. Returns True if a new
    check was started, False if one was already running."""
    if not _check_lock.acquire(blocking=False):
        return False

    def _run() -> None:
        try:
            _in_flight["running"] = True
            check_freshness_sync()
        except Exception:  # pragma: no cover — keep the daemon alive
            log.exception("freshness_async_failed")
        finally:
            _in_flight["running"] = False
            _check_lock.release()

    threading.Thread(
        target=_run, daemon=True, name="jobsprout-freshness",
    ).start()
    return True


def is_check_running() -> bool:
    return _in_flight.get("running", False)
