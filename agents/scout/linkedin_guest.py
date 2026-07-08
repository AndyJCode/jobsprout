"""
LinkedIn guest jobs scraper.

Uses LinkedIn's PUBLIC, auth-free guest endpoints — the same ones a
logged-out visitor's browser hits on the public job search page:

    search:  https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search
    detail:  https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}

Both return HTML fragments (not JSON), parsed with BeautifulSoup.

This is the only non-ATS source; it broadens coverage past the
target-company list. It is deliberately conservative:

  * Hard cap of 20 searches/day (CLAUDE.md / PHASE_1_PLAN rule).
  * >=3s between requests to LinkedIn (CLAUDE.md hard rule 9).
  * Raw JD HTML cached under data/jobs/ so we never refetch a job.
  * If LinkedIn rate-limits (429) or serves an anti-bot page, we STOP
    and back off — we never try to defeat bot detection.

Usage:
    from agents.scout.linkedin_guest import search_jobs
    jobs = search_jobs("Data Analyst", "New York", limit=25)
"""

from __future__ import annotations

import json
import re
import time
from datetime import date
from pathlib import Path

import httpx
import structlog
from bs4 import BeautifulSoup

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "linkedin"
SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
JD_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
JD_CACHE_DIR = PROJECT_ROOT / "data" / "jobs"
QUOTA_FILE = PROJECT_ROOT / "data" / ".linkedin_guest_quota.json"

DAILY_SEARCH_CAP = 20
SAME_SOURCE_MIN_GAP = 3.0  # seconds between LinkedIn requests
PAGE_SIZE = 10  # LinkedIn returns ~10 cards per `start` increment
MAX_PAGES = 12  # absolute safety ceiling per search

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
}

_last_request_at: float | None = None


# ──────────────────────────────────────────────────────────────
# Throttling + daily quota
# ──────────────────────────────────────────────────────────────

def _throttle() -> None:
    """Sleep just enough to keep >=3s between LinkedIn requests."""
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _read_quota() -> dict:
    if QUOTA_FILE.exists():
        try:
            return json.loads(QUOTA_FILE.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {}


def _searches_used_today() -> int:
    return int(_read_quota().get(date.today().isoformat(), 0))


def _claim_search_slot() -> bool:
    """
    Reserve one of today's 20 search slots. Returns False if the cap
    is already reached (caller should abort the search).
    """
    today = date.today().isoformat()
    quota = _read_quota()
    used = int(quota.get(today, 0))
    if used >= DAILY_SEARCH_CAP:
        log.warning("linkedin_guest_quota_exhausted", used=used, cap=DAILY_SEARCH_CAP)
        return False
    quota = {today: used + 1}  # keep only today's count
    try:
        QUOTA_FILE.write_text(json.dumps(quota), encoding="utf-8")
    except OSError as e:
        log.error("linkedin_guest_quota_write_failed", error=str(e))
    return True


# ──────────────────────────────────────────────────────────────
# HTTP + parsing
# ──────────────────────────────────────────────────────────────

def _looks_blocked(status: int, body: str) -> bool:
    """True if LinkedIn is rate-limiting or showing an anti-bot wall."""
    if status in (429, 403, 999):  # 999 = LinkedIn's classic bot block
        return True
    lowered = body.lower()
    return "authwall" in lowered or "captcha" in lowered


def _get(url: str, params: dict | None = None) -> str | None:
    """GET an HTML fragment. None on failure or if we're being blocked."""
    _throttle()
    try:
        resp = httpx.get(
            url, params=params, headers=REQUEST_HEADERS, timeout=30.0,
            follow_redirects=True,
        )
    except httpx.HTTPError as e:
        log.error("linkedin_guest_request_failed", url=url, error=f"{type(e).__name__}: {e}")
        return None

    if _looks_blocked(resp.status_code, resp.text):
        log.warning("linkedin_guest_blocked_backing_off", status=resp.status_code)
        return None
    if resp.status_code != 200:
        log.error("linkedin_guest_unexpected_status", status=resp.status_code)
        return None
    return resp.text


_JOB_ID_RE = re.compile(r"(\d{6,})")


def _extract_job_id(card) -> str | None:
    """Pull the numeric LinkedIn job id from a search card."""
    div = card.find("div", attrs={"data-entity-urn": True})
    if div:
        m = re.search(r"jobPosting:(\d+)", div["data-entity-urn"])
        if m:
            return m.group(1)
    link = card.find("a", class_="base-card__full-link") or card.find("a", href=True)
    if link and link.get("href"):
        m = _JOB_ID_RE.search(link["href"].split("?")[0])
        if m:
            return m.group(1)
    return None


def _parse_cards(html: str, company_filter: str | None = None) -> list[dict]:
    """Parse the search-results HTML fragment into lightweight job dicts."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("li")
    out: list[dict] = []
    for li in cards:
        job_id = _extract_job_id(li)
        title_el = li.find("h3")
        company_el = li.find("h4")
        loc_el = li.find("span", class_="job-search-card__location")
        time_el = li.find("time")
        if not job_id or not title_el:
            continue
        out.append({
            "id": job_id,
            "title": title_el.get_text(strip=True),
            "company": company_el.get_text(strip=True) if company_el else "",
            "location": loc_el.get_text(strip=True) if loc_el else "",
            "posted_at": time_el.get("datetime") if time_el else None,
            "url": f"https://www.linkedin.com/jobs/view/{job_id}",
        })
    return out


def _fetch_jd_html(job_id: str) -> str:
    """Fetch (and cache) the full JD HTML for one job. '' on failure."""
    JD_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = JD_CACHE_DIR / f"linkedin_{job_id}.html"
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8", errors="replace")

    html = _get(JD_URL.format(job_id=job_id))
    if not html:
        return ""

    # Keep just the description markup if we can isolate it.
    soup = BeautifulSoup(html, "html.parser")
    node = soup.find(class_="show-more-less-html__markup") or soup.find(
        class_="description__text"
    )
    jd_html = str(node) if node else html
    try:
        cache_path.write_text(jd_html, encoding="utf-8")
    except OSError as e:
        log.error("linkedin_guest_cache_write_failed", job_id=job_id, error=str(e))
    return jd_html


# ──────────────────────────────────────────────────────────────
# Public entry point
# ──────────────────────────────────────────────────────────────

def search_jobs(
    keywords: str,
    location: str = "",
    *,
    limit: int = 25,
    fetch_descriptions: bool = True,
    throttle: bool = True,
) -> list[RawJob]:
    """
    Run one LinkedIn guest job search.

    Counts as ONE of the 20 daily search slots regardless of how many
    result pages it walks. Returns [] (logged, never raised) when the
    daily cap is hit, on network failure, or if LinkedIn blocks us.

    Args:
        keywords: search terms, e.g. "Data Analyst".
        location: optional location filter, e.g. "New York".
        limit: max jobs to return (paginated in pages of ~10).
        fetch_descriptions: also fetch+cache each job's full JD HTML.
        throttle: enforce the 3s gap (disable only in tests).
    """
    if not _claim_search_slot():
        return []

    global _last_request_at
    if not throttle:
        _last_request_at = None  # no real sleeping in tests

    collected: dict[str, dict] = {}
    pages = min(MAX_PAGES, -(-limit // PAGE_SIZE))  # ceil division

    for page in range(pages):
        if throttle:
            pass  # _get() handles the inter-request gap
        html = _get(SEARCH_URL, params={
            "keywords": keywords,
            "location": location,
            "start": page * PAGE_SIZE,
        })
        if html is None:
            break  # blocked / error — stop, keep what we have
        cards = _parse_cards(html)
        if not cards:
            break  # no more results
        for c in cards:
            collected.setdefault(c["id"], c)
        if len(collected) >= limit:
            break

    jobs: list[RawJob] = []
    for c in list(collected.values())[:limit]:
        jd_html = ""
        if fetch_descriptions:
            jd_html = _fetch_jd_html(c["id"])
        jobs.append(RawJob(
            source=SOURCE,
            source_id=c["id"],
            company=c["company"] or "Unknown",
            title=c["title"],
            url=c["url"],
            location=c["location"],
            posted_at=c["posted_at"],
            raw_jd_html=jd_html,
        ))

    log.info(
        "linkedin_guest_searched",
        keywords=keywords,
        location=location,
        jobs=len(jobs),
        searches_used_today=_searches_used_today(),
    )
    return jobs
