"""
SmartRecruiters scraper — the 4th company-board ATS (after Greenhouse,
Lever, Ashby). Used by large employers (ServiceNow, NBCUniversal, Experian,
Equinox, Visa, …).

Public, auth-free API:

    list:   https://api.smartrecruiters.com/v1/companies/{slug}/postings
    detail: https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}

Unlike Greenhouse, the LIST call doesn't include the JD body — each posting
needs a detail call. Big boards have hundreds of postings (mostly senior), so
we prefilter by TITLE (drop the senior tiers the evidence scorer would drop
anyway) and fetch details for at most `max_details` survivors. That keeps a
670-posting board to a handful of useful requests.

Rate limiting: >=3s between requests (hard rule 9).

Usage:
    from agents.scout.smartrecruiters import fetch_jobs
    jobs = fetch_jobs("NBCUniversal3", company_name="NBCUniversal")
"""

from __future__ import annotations

import re
import time

import httpx
import structlog

from agents.scout.models import RawJob

log = structlog.get_logger()

SOURCE = "smartrecruiters"
LIST_API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
DETAIL_API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{pid}"
SAME_SOURCE_MIN_GAP = 3.0
PAGE_LIMIT = 100          # list page size
MAX_LIST_PAGES = 5        # safety cap (500 titles scanned per board)

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search)",
    "Accept": "application/json",
}

# Titles the evidence scorer hard-drops anyway — don't spend a detail
# request on them. (Senior stays: it can be a Stretch.)
_TITLE_SKIP = re.compile(
    r"\b(staff|principal|lead|manager|director|vp|vice president|head of|"
    r"architect|distinguished|fellow|iii|iv)\b", re.I)

_last_request_at: float | None = None


def _throttle() -> None:
    global _last_request_at
    if _last_request_at is not None:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < SAME_SOURCE_MIN_GAP:
            time.sleep(SAME_SOURCE_MIN_GAP - elapsed)
    _last_request_at = time.monotonic()


def _get_json(url: str, params: dict | None = None) -> dict | None:
    _throttle()
    try:
        resp = httpx.get(url, params=params, headers=REQUEST_HEADERS,
                         timeout=30.0)
    except httpx.HTTPError as e:
        log.error("smartrecruiters_request_failed", url=url,
                  error=f"{type(e).__name__}: {e}")
        return None
    if resp.status_code != 200:
        log.warning("smartrecruiters_status", url=url, status=resp.status_code)
        return None
    try:
        return resp.json()
    except ValueError as e:
        log.error("smartrecruiters_bad_json", url=url, error=str(e))
        return None


def _list_postings(slug: str) -> list[dict]:
    """All posting summaries for a company (paged)."""
    out: list[dict] = []
    offset = 0
    for _ in range(MAX_LIST_PAGES):
        data = _get_json(LIST_API.format(slug=slug),
                         {"limit": PAGE_LIMIT, "offset": offset})
        if not data:
            break
        page = data.get("content") or []
        out.extend(p for p in page if isinstance(p, dict))
        offset += len(page)
        if len(page) < PAGE_LIMIT or offset >= int(data.get("totalFound", 0)):
            break
    return out


def _detail_jd(slug: str, posting_id: str) -> str:
    """JD text from the detail endpoint's jobAd sections."""
    data = _get_json(DETAIL_API.format(slug=slug, pid=posting_id))
    if not data:
        return ""
    sections = ((data.get("jobAd") or {}).get("sections") or {})
    parts: list[str] = []
    for key in ("companyDescription", "jobDescription", "qualifications",
                "additionalInformation"):
        sec = sections.get(key)
        if isinstance(sec, dict) and sec.get("text"):
            parts.append(str(sec["text"]))
    return "\n\n".join(parts).strip()


def _posting_location(p: dict) -> str:
    loc = p.get("location")
    if not isinstance(loc, dict):
        return ""
    if loc.get("remote"):
        return "Remote"
    bits = [loc.get("city"), loc.get("region"), loc.get("country")]
    return ", ".join(str(b) for b in bits if b)


# Andy is NYC / US-remote only, but these enterprise boards post globally
# (Staines, São Paulo, Heredia, …) — including "remote" roles that are remote
# *within* another country (Experian's remote postings are mostly Brazil/LATAM).
# So we trust the country field, NOT the remote flag: if a country is named it
# must be the US; a missing country is kept and left to the scorer. Filtering on
# the summary location drops roles he can't take BEFORE we spend a throttled
# detail request on them — keeping the DB relevant and the scrape cheap.
_US_COUNTRIES = {"us", "usa", "united states", "u.s.", "u.s.a."}


def _is_us_based(p: dict) -> bool:
    loc = p.get("location")
    if not isinstance(loc, dict):
        return True  # unknown location -> keep, let the scorer decide
    country = str(loc.get("country") or "").strip().lower()
    if country:
        return country in _US_COUNTRIES  # known country: US only (even if remote)
    return True  # country omitted (incl. country-less remote) -> keep


def fetch_jobs(company_slug: str, company_name: str | None = None, *,
               max_details: int = 40) -> list[RawJob]:
    """Fetch postings for one SmartRecruiters company.

    Title-prefilters out the senior tiers, then fetches JD details for at
    most `max_details` remaining postings (3s apart). Returns [] on failure.
    """
    company = company_name or company_slug
    summaries = _list_postings(company_slug)
    non_senior = [p for p in summaries
                  if p.get("id") and p.get("name")
                  and not _TITLE_SKIP.search(str(p["name"]))]
    keep = [p for p in non_senior if _is_us_based(p)]
    senior_skipped = len(summaries) - len(non_senior)
    intl_skipped = len(non_senior) - len(keep)
    keep = keep[:max_details]

    jobs: list[RawJob] = []
    for p in keep:
        pid = str(p["id"])
        jd = _detail_jd(company_slug, pid)
        url = f"https://jobs.smartrecruiters.com/{company_slug}/{pid}"
        jobs.append(RawJob(
            source=SOURCE,
            source_id=pid,
            company=company,
            title=str(p["name"]).strip(),
            url=url,
            location=_posting_location(p),
            posted_at=p.get("releasedDate"),
            raw_jd_html=jd,
            departments=[d for d in
                         ((p.get("function") or {}).get("label"),) if d]
            if isinstance(p.get("function"), dict) else [],
        ))
    log.info("smartrecruiters_scraped", slug=company_slug, company=company,
             listed=len(summaries), senior_skipped=senior_skipped,
             intl_skipped=intl_skipped, jobs=len(jobs))
    return jobs
