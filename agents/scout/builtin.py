"""
Built In bulk scraper (Phase 3.8).

builtin.com is a third-party job aggregator. Unlike the other ATSes in
this project, it doesn't expose a JSON API — listings are server-rendered
HTML. The scraper is therefore two-stage:

  1. Fetch listing pages (`/jobs?page=N&experience=...`) and regex out
     the unique job links (`/job/{slug}/{id}`).
  2. For each new job, fetch its detail page and parse
       <title> = "<role> - <company> | Built In"
     into the (title, company) pair the rest of the pipeline expects.

Throttled at 1.5 s between requests (well under typical scraper-bot
heuristics; still finishes ~26 jobs / page comfortably). De-duped against
existing rows via the standard upsert in scout/run.py — many Built In
postings link to companies we already scrape directly via Greenhouse /
Lever / Ashby, so duplicates are expected and harmless.

`fetch_jobs(experience='entry-level', max_jobs=80)` is the typical call
for Andy's entry-level focus.
"""

from __future__ import annotations

import re
import time

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
BASE_URL = "https://builtin.com"
LISTING_URL = BASE_URL + "/jobs"
DEFAULT_THROTTLE_SECONDS = 1.5
MAX_DETAIL_HTML_BYTES = 120_000

# Built In's listing pages embed job permalinks as href="/job/{slug}/{numeric-id}".
_JOB_LINK_RE = re.compile(r'href="(/job/[^"\s]+?/(\d+))"')
_TITLE_RE = re.compile(r"<title[^>]*>(.+?)</title>", re.IGNORECASE | re.DOTALL)


def _parse_title_tag(html: str) -> tuple[str, str]:
    """Pull (title, company) out of a Built In detail-page <title>.

    Format observed: 'Allocation Analyst, Wholesale Planning - WHOOP | Built In'
    Strategy: strip the ' | Built In' suffix, then rpartition on ' - '
    so commas inside the role name (very common) don't get mis-split."""
    m = _TITLE_RE.search(html or "")
    if not m:
        return ("", "")
    raw = re.sub(r"\s+", " ", m.group(1)).strip()
    if raw.endswith(" | Built In"):
        raw = raw[: -len(" | Built In")].rstrip()
    if " - " in raw:
        title, _, company = raw.rpartition(" - ")
        return (title.strip(), company.strip())
    return (raw, "")


def _detail_url(path: str) -> str:
    return BASE_URL + path


def fetch_jobs(
    experience: str = "",
    *,
    max_jobs: int = 80,
    max_pages: int = 5,
    throttle: float = DEFAULT_THROTTLE_SECONDS,
    client: httpx.Client | None = None,
) -> list[RawJob]:
    """Scrape Built In and return a list of RawJob with full detail HTML.

    Parameters
    ----------
    experience : '' for all roles; 'entry-level' for the junior filter.
    max_jobs   : stop once we've collected this many unique jobs.
    max_pages  : guard against runaway pagination.
    throttle   : seconds between HTTP requests.
    client     : optional injectable httpx.Client (used by tests).
    """
    owned = client is None
    if client is None:
        client = httpx.Client(headers={"User-Agent": UA}, timeout=30,
                              follow_redirects=True)
    seen_ids: set[str] = set()
    jobs: list[RawJob] = []
    page = 0
    try:
        for page in range(1, max_pages + 1):
            params: dict[str, str | int] = {"page": page}
            if experience:
                params["experience"] = experience
            try:
                r = client.get(LISTING_URL, params=params)
            except Exception as e:
                log.warning("builtin_listing_failed",
                            page=page, error=f"{type(e).__name__}: {e}")
                break
            if r.status_code != 200:
                log.warning("builtin_listing_status",
                            page=page, status=r.status_code)
                break
            # De-dupe both across pages AND within a page (the same job
            # can appear twice in a listing if it's promoted).
            new_links: list[tuple[str, str]] = []
            seen_in_page: set[str] = set()
            for path, jid in _JOB_LINK_RE.findall(r.text):
                if jid in seen_ids or jid in seen_in_page:
                    continue
                seen_in_page.add(jid)
                new_links.append((path, jid))
            if not new_links:
                # Reached the end of pagination (or hit a duplicate-only page).
                break
            for path, jid in new_links:
                if len(jobs) >= max_jobs:
                    break
                seen_ids.add(jid)
                url = _detail_url(path)
                time.sleep(throttle)
                try:
                    rd = client.get(url)
                except Exception as e:
                    log.warning("builtin_detail_failed",
                                url=url, error=f"{type(e).__name__}: {e}")
                    continue
                if rd.status_code != 200:
                    continue
                title, company = _parse_title_tag(rd.text)
                if not title:
                    continue
                jobs.append(RawJob(
                    source="builtin", source_id=str(jid),
                    company=company or "Unknown",
                    title=title, location="",
                    url=url,
                    raw_jd_html=rd.text[:MAX_DETAIL_HTML_BYTES],
                ))
            if len(jobs) >= max_jobs:
                break
            # Brief pause before the next listing page.
            time.sleep(throttle)
        log.info("builtin_scraped", jobs=len(jobs), pages_visited=page,
                 experience=experience or "all")
    finally:
        if owned:
            client.close()
    return jobs
