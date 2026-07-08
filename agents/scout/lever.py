"""
Lever scraper.

Lever exposes an auth-free public postings API:

    https://api.lever.co/v0/postings/{slug}?mode=json

It returns a top-level JSON ARRAY of postings (not an object). Each posting
splits its description across `description` (HTML intro), `lists` (an array
of {text, content} HTML sections), and `additional` (HTML closing). We
stitch those back into one raw_jd_html. Lever's HTML is NOT entity-escaped
(unlike Greenhouse), so no unescaping is needed. `createdAt` is epoch
milliseconds.

Rate limiting: minimum 3 seconds between Lever requests (CLAUDE.md rule 9).

Usage:
    from agents.scout.lever import fetch_jobs
    jobs = fetch_jobs("spotify", company_name="Spotify")
"""

from __future__ import annotations

import time
from datetime import datetime, UTC

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "lever"
POSTINGS_API = "https://api.lever.co/v0/postings/{slug}?mode=json"
SAME_SOURCE_MIN_GAP = 3.0  # seconds between Lever requests

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search)",
    "Accept": "application/json",
}

_last_request_at: float | None = None


def _throttle() -> None:
    """Sleep just enough to keep >=3s between Lever requests."""
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _fetch_postings(slug: str) -> list | None:
    """
    GET the postings array. Returns the parsed list, or None on any
    failure (logged, never silently swallowed).
    """
    url = POSTINGS_API.format(slug=slug)
    try:
        resp = httpx.get(url, headers=REQUEST_HEADERS, timeout=30.0, follow_redirects=True)
    except httpx.HTTPError as e:
        log.error("lever_request_failed", slug=slug, error=f"{type(e).__name__}: {e}")
        return None

    if resp.status_code == 404:
        log.warning("lever_board_not_found", slug=slug)
        return None
    if resp.status_code != 200:
        log.error("lever_unexpected_status", slug=slug, status=resp.status_code)
        return None

    try:
        data = resp.json()
    except ValueError as e:
        log.error("lever_bad_json", slug=slug, error=str(e))
        return None

    if not isinstance(data, list):
        log.error("lever_unexpected_shape", slug=slug, got=type(data).__name__)
        return None
    return data


def _build_jd_html(raw: dict) -> str:
    """Reassemble Lever's split description into one HTML blob."""
    parts: list[str] = []
    if raw.get("description"):
        parts.append(raw["description"])
    for section in raw.get("lists", []):
        if not isinstance(section, dict):
            continue
        heading = section.get("text", "")
        content = section.get("content", "")
        if heading:
            parts.append(f"<h3>{heading}</h3>")
        if content:
            parts.append(f"<ul>{content}</ul>")
    if raw.get("additional"):
        parts.append(raw["additional"])
    return "\n".join(parts)


def _epoch_ms_to_iso(value) -> str | None:
    """Lever's createdAt is epoch milliseconds; convert to ISO UTC."""
    if not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _parse_posting(raw: dict, company: str) -> RawJob | None:
    """Map one Lever posting into a RawJob. None if it's unusable."""
    posting_id = raw.get("id")
    title = raw.get("text")
    url = raw.get("hostedUrl") or raw.get("applyUrl")
    if not posting_id or not title or not url:
        log.warning("lever_skip_incomplete_job", id=posting_id, title=title)
        return None

    categories = raw.get("categories") or {}
    location = categories.get("location", "") or ""
    department = categories.get("department", "") or ""

    return RawJob(
        source=SOURCE,
        source_id=str(posting_id),
        company=company,
        title=title.strip(),
        url=url,
        location=location.strip(),
        posted_at=_epoch_ms_to_iso(raw.get("createdAt")),
        raw_jd_html=_build_jd_html(raw),
        departments=[department] if department else [],
    )


def fetch_jobs(
    company_slug: str,
    company_name: str | None = None,
    *,
    throttle: bool = True,
) -> list[RawJob]:
    """
    Fetch all open postings for one Lever company.

    Args:
        company_slug: the Lever account slug (e.g. "spotify").
        company_name: human-readable name; falls back to the slug.
        throttle: enforce the 3s same-source gap (disable only in tests).

    Returns a list of RawJob (empty on any failure — logged, not raised).
    """
    if throttle:
        _throttle()

    company = company_name or company_slug
    postings = _fetch_postings(company_slug)
    if not postings:
        return []

    jobs: list[RawJob] = []
    for raw in postings:
        if not isinstance(raw, dict):
            continue
        parsed = _parse_posting(raw, company)
        if parsed is not None:
            jobs.append(parsed)

    log.info("lever_scraped", slug=company_slug, company=company, jobs=len(jobs))
    return jobs
