"""
Paste-URL → quick-add a job (Phase 3.7).

Takes any job-posting URL the user found in the wild and inserts a row
into the jobs table so the existing dashboard / Apply / Generate flow
picks it up. Extraction strategy:

  * For known ATSes (Greenhouse / Lever / Ashby) we hit their public JSON
    posting endpoints — clean structured fields.
  * For everything else (Workday, bespoke careers sites, Built In, ...)
    we fetch the HTML and parse best-effort fields from <title> / og:
    meta tags / <h1>. The user can then edit the parsed values on the
    dashboard's quick-add UI before committing.

After insert we run select_resume so the new row immediately has a
recommended_resume + archetype + stretch flag. fit_score is left NULL —
the next pipeline run will cosine-score it.

Pure HTTP + logic. No LLM, no browser.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx
import structlog

from agents.matcher.selector import select_resume
from data.db import get_connection

log = structlog.get_logger()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


@dataclass
class ExtractedJob:
    """What we learned from the URL. Caller can edit before commit."""
    url: str
    source: str = "manual"           # 'greenhouse' | 'lever' | 'ashby' | 'manual'
    source_id: str = ""
    company: str = ""
    title: str = ""
    location: str = ""
    raw_jd_html: str = ""
    warnings: list[str] = field(default_factory=list)


# ── ATS detection by URL host ──────────────────────────────────────


def detect_ats(url: str) -> str:
    """Return one of 'greenhouse', 'lever', 'ashby', 'builtin', 'manual'."""
    host = (urlparse(url or "").hostname or "").lower()
    if "greenhouse.io" in host:
        return "greenhouse"
    if "lever.co" in host:
        return "lever"
    if "ashbyhq.com" in host:
        return "ashby"
    if "builtin.com" in host:
        return "builtin"
    return "manual"


def _path_parts(url: str) -> list[str]:
    return [p for p in (urlparse(url).path or "").split("/") if p]


# Hosts that reliably require JavaScript / block automated fetches. We skip the
# HTTP fetch for these — it would hang behind a redirect/challenge chain for
# tens of seconds and then fail anyway — and prompt a manual paste instead.
_JS_REQUIRED_HOSTS = (
    "icims.com",
    "myworkdayjobs.com",
    "myworkdaysite.com",
    "workday.com",
)


def _is_js_required_host(url: str) -> bool:
    """True if the URL's host is a known JS-required / anti-bot ATS."""
    host = (urlparse(url or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _JS_REQUIRED_HOSTS)


# ── ATS-specific fetchers ──────────────────────────────────────────


def _fetch_greenhouse(url: str) -> ExtractedJob:
    """job-boards.greenhouse.io/{slug}/jobs/{id} or boards.greenhouse.io/...

    Uses the LIST endpoint with `content=true` and filters by id — the
    per-job endpoint isn't always reachable (some boards 404 it). The
    LIST payload is small enough (Greenhouse paginates internally) that
    this is fine."""
    parts = _path_parts(url)
    slug = parts[0] if parts else ""
    cleaned = [p for p in parts if p not in ("jobs", "apply")]
    job_id = cleaned[-1] if cleaned else ""
    api = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    j = ExtractedJob(url=url, source="greenhouse", source_id=str(job_id))
    try:
        r = httpx.get(api, headers={"User-Agent": UA}, timeout=35)
        if r.status_code != 200:
            j.warnings.append(f"Greenhouse API returned {r.status_code}")
            return j
        data = r.json()
        match = next((p for p in (data.get("jobs") or [])
                      if str(p.get("id")) == str(job_id)), None)
        if not match:
            j.warnings.append("Job id not found in Greenhouse board (expired?)")
            return j
        j.title = match.get("title") or ""
        # 'company' isn't always present on individual postings — fall back
        # to the org slug title-cased.
        j.company = ((match.get("company") or {}).get("name")
                     or _titlecase(slug))
        j.location = (match.get("location") or {}).get("name") or ""
        j.raw_jd_html = match.get("content") or ""
    except Exception as e:
        j.warnings.append(f"Greenhouse fetch failed: {type(e).__name__}: {e}")
    return j


def _fetch_lever(url: str) -> ExtractedJob:
    """jobs.lever.co/{slug}/{id}"""
    parts = _path_parts(url)
    slug = parts[0] if parts else ""
    job_id = parts[1] if len(parts) > 1 else ""
    api = f"https://api.lever.co/v0/postings/{slug}/{job_id}?mode=json"
    j = ExtractedJob(url=url, source="lever", source_id=str(job_id))
    try:
        r = httpx.get(api, headers={"User-Agent": UA}, timeout=20)
        if r.status_code != 200:
            j.warnings.append(f"Lever API returned {r.status_code}")
            return j
        data = r.json()
        j.title = data.get("text") or ""
        cats = data.get("categories") or {}
        j.location = cats.get("location") or ""
        j.company = _titlecase(slug)
        j.raw_jd_html = (data.get("descriptionPlain") or
                         data.get("description") or "")
    except Exception as e:
        j.warnings.append(f"Lever fetch failed: {type(e).__name__}: {e}")
    return j


def _fetch_ashby(url: str) -> ExtractedJob:
    """jobs.ashbyhq.com/{slug}/{id}(/application)"""
    parts = _path_parts(url)
    slug = parts[0] if parts else ""
    job_id = parts[1] if len(parts) > 1 else ""
    api = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    j = ExtractedJob(url=url, source="ashby", source_id=str(job_id))
    try:
        # Big boards (Notion, OpenAI) return hundreds of jobs; the payload
        # can take >20s on slow connections.
        r = httpx.get(api, headers={"User-Agent": UA}, timeout=35)
        if r.status_code != 200:
            j.warnings.append(f"Ashby API returned {r.status_code}")
            return j
        data = r.json()
        match = next((p for p in (data.get("jobs") or [])
                      if p.get("id") == job_id), None)
        if not match:
            j.warnings.append("Job id not found in Ashby board (expired?)")
            return j
        j.title = match.get("title") or ""
        j.location = match.get("location") or ""
        j.company = _titlecase(slug)
        j.raw_jd_html = (match.get("descriptionHtml") or
                         match.get("descriptionPlain") or "")
    except Exception as e:
        j.warnings.append(f"Ashby fetch failed: {type(e).__name__}: {e}")
    return j


# ── Generic HTML fallback (Workday, bespoke, Built In, …) ──────────


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_TITLE_RE = re.compile(
    r'<meta\s+property=["\']og:title["\']\s+content=["\']([^"\']+)',
    re.IGNORECASE)
_OG_SITE_RE = re.compile(
    r'<meta\s+property=["\']og:site_name["\']\s+content=["\']([^"\']+)',
    re.IGNORECASE)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)


def _strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


_JS_BLOCK_HINTS = (
    "javascript is disabled",
    "javascript is required",
    "please enable javascript",
    "are you a robot",
    "cf-browser-verification",
    "cloudflare",
)


def _looks_js_blocked(html: str, status_code: int) -> bool:
    """Heuristic: an anti-bot / JS-required page. Short body + status 4xx
    OR an explicit 'JavaScript is disabled' / Cloudflare-challenge banner
    in the body. iCIMS, Workday, and some Lever-embedded company pages
    hit this; the user has to paste the JD manually."""
    low = (html or "").lower()
    if any(h in low for h in _JS_BLOCK_HINTS):
        return True
    # Tiny body on a 4xx is the classic bot-block fingerprint.
    return status_code >= 400 and len(html or "") < 4000


# schema.org JobPosting structured data — most corporate careers platforms
# (Phenom, SmartRecruiters-hosted pages, Workable pages, BoA/JPMC/etc.) embed
# it for Google Jobs. It carries CLEAN title / company / location / description,
# unlike the page HTML, which is 90% nav + scripts. (A BoA page parsed from
# meta tags yielded company='Multiple Locations' and a 95 KB "JD" of page
# chrome that broke scoring and cover-letter generation.)
_LDJSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL)


def _jobposting_ldjson(html: str) -> dict | None:
    """The first schema.org JobPosting object in the page's ld+json blocks
    (handles plain objects, arrays, and @graph containers). None if absent."""
    for m in _LDJSON_RE.finditer(html or ""):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        objs = data if isinstance(data, list) else [data]
        for obj in objs:
            if not isinstance(obj, dict):
                continue
            for cand in (obj.get("@graph") if isinstance(obj.get("@graph"), list)
                         else [obj]):
                if not isinstance(cand, dict):
                    continue
                t = cand.get("@type")
                if t == "JobPosting" or (isinstance(t, list)
                                         and "JobPosting" in t):
                    return cand
    return None


def _ldjson_location(jp: dict) -> str:
    """'City, Region | City, Region' from a JobPosting's jobLocation(s)."""
    locs = jp.get("jobLocation")
    locs = locs if isinstance(locs, list) else [locs]
    out: list[str] = []
    for loc in locs:
        addr = (loc or {}).get("address") if isinstance(loc, dict) else None
        if not isinstance(addr, dict):
            continue
        bits = [addr.get("addressLocality"), addr.get("addressRegion")]
        s = ", ".join(str(b) for b in bits if b)
        if s and s not in out:
            out.append(s)
        if len(out) >= 4:               # keep the field readable
            break
    return " | ".join(out)


def _fetch_generic_html(url: str) -> ExtractedJob:
    """Best-effort: fetch HTML, prefer schema.org JobPosting JSON-LD (clean
    title/company/location/description), fall back to <title>/meta parsing.
    The user can edit before commit in the UI. Bails out clearly if the
    site requires JavaScript / blocks automated fetches (iCIMS, Workday,
    some Cloudflare-fronted careers sites)."""
    source = detect_ats(url)  # 'builtin' or 'manual'
    j = ExtractedJob(url=url, source=source)
    j.source_id = str(_path_parts(url)[-1] if _path_parts(url) else "")
    # Known JS-required / anti-bot ATSes (iCIMS, Workday) block the fetch AND
    # can hang for tens of seconds first. Skip straight to the manual-paste
    # prompt — same end state as a JS-blocked fetch, minus the long wait.
    if _is_js_required_host(url):
        j.warnings.append(
            "This site (iCIMS / Workday) requires JavaScript and blocks "
            "automated fetches. Paste the JD body manually below; title + "
            "company can be typed in too.")
        return j
    try:
        # These pages are either fast or dead — keep the timeout short so a
        # slow / anti-bot site fails quickly instead of spinning.
        r = httpx.get(url, headers={"User-Agent": UA},
                      follow_redirects=True, timeout=10)
        html = r.text or ""
        if _looks_js_blocked(html, r.status_code):
            j.warnings.append(
                f"This site requires JavaScript / blocked our automated "
                f"fetch (HTTP {r.status_code}). Paste the JD body manually "
                f"below; title + company can be typed in too."
            )
            # Leave title/company/raw_jd_html empty so the UI shows clearly
            # there's nothing to commit yet — user must edit before saving.
            return j
        if r.status_code != 200:
            j.warnings.append(f"HTTP {r.status_code} — page may be expired")
        # Structured data first: schema.org JobPosting JSON-LD gives clean
        # fields AND the actual job description instead of the whole page.
        jp = _jobposting_ldjson(html)
        if jp and jp.get("title"):
            j.title = _strip_tags(str(jp.get("title") or ""))
            org = jp.get("hiringOrganization")
            if isinstance(org, dict) and org.get("name"):
                j.company = _strip_tags(str(org["name"]))
            j.location = _ldjson_location(jp)
            desc = str(jp.get("description") or "")
            if len(_strip_tags(desc)) > 200:
                j.raw_jd_html = desc
            else:                       # structured data lacked a real body
                j.raw_jd_html = html[:120_000]
            return j
        # Title: og:title beats <title> tag (cleaner, no site suffix).
        m = _OG_TITLE_RE.search(html) or _H1_RE.search(html) or _TITLE_RE.search(html)
        j.title = _strip_tags(m.group(1)) if m else ""
        # Common pattern: "Job Title — Company" or "Job Title at Company".
        for sep in (" — ", " - ", " | ", " at "):
            if sep in j.title:
                title_part, _, company_part = j.title.rpartition(sep)
                if title_part and company_part:
                    j.title = title_part.strip()
                    j.company = company_part.strip()
                    break
        # Fallback: og:site_name.
        if not j.company:
            m2 = _OG_SITE_RE.search(html)
            if m2:
                j.company = _strip_tags(m2.group(1))
        # Body: keep enough HTML to be useful for the extractor + display.
        j.raw_jd_html = html[:120_000]
    except Exception as e:
        j.warnings.append(f"HTML fetch failed: {type(e).__name__}: {e}")
    return j


# ── Composite entry point ──────────────────────────────────────────


def _titlecase(s: str) -> str:
    """Cosmetic — 'scaleai' -> 'Scaleai'. Caller can edit."""
    return (s or "").replace("-", " ").replace("_", " ").strip().title()


def extract_job(url: str) -> ExtractedJob:
    """Best-effort fetch of a job from any URL."""
    ats = detect_ats(url)
    if ats == "greenhouse":
        return _fetch_greenhouse(url)
    if ats == "lever":
        return _fetch_lever(url)
    if ats == "ashby":
        return _fetch_ashby(url)
    return _fetch_generic_html(url)


def insert_extracted(j: ExtractedJob, *, company_override: str = "",
                     title_override: str = "",
                     location_override: str = "",
                     jd_body_override: str = "") -> int:
    """INSERT the extracted (optionally user-edited) job and run
    select_resume so it has a recommended_resume + stretch flag right
    away. Returns the new job_id. Raises if a row with the same
    (source, source_id) already exists.

    `jd_body_override` lets the UI pass a JD body the user pasted
    manually — needed when the site blocks automated fetches (iCIMS,
    Workday, some Cloudflare-fronted careers pages). When non-empty it
    REPLACES the fetched body entirely; otherwise the original
    `j.raw_jd_html` (possibly empty) is used."""
    company = (company_override or j.company or "Unknown").strip()
    title = (title_override or j.title or "Unknown").strip()
    location = (location_override or j.location or "").strip()
    source_id = j.source_id or _path_parts(j.url)[-1] or j.url[-40:]
    # User-pasted text wins over the fetched body. If the user pasted
    # nothing, we keep whatever the fetcher got (possibly empty).
    jd_body = (jd_body_override.strip() if jd_body_override else "") or j.raw_jd_html

    with get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO jobs
                 (source, source_id, company, title, location, url,
                  raw_jd_html, status, created_at)
               VALUES (?,?,?,?,?,?,?, 'scored', datetime('now'))""",
            (j.source, str(source_id), company, title, location,
             j.url, jd_body),
        )
        job_id = int(cur.lastrowid)
        # Run the cheap selector to set recommended_resume + stretch flag.
        from agents.extractor.extract import clean_html
        clean_jd = clean_html(jd_body or "")
        choice = select_resume(title, company, jd_text=clean_jd)
        conn.execute(
            """UPDATE jobs SET recommended_resume=?, archetype=?,
                   review_required=?, stretch=? WHERE id=?""",
            (choice.resume, choice.archetype,
             1 if choice.review_required else 0,
             1 if choice.stretch else 0, job_id),
        )
        # Evidence-overlap score (Phase 5) — rule-based + offline, so a
        # quick-added job gets a real score right away. Without it the row has
        # evidence_score = NULL and sorts below every scored job, off the bottom
        # of the dashboard (the "I added a job and can't find it" bug).
        import json
        from agents.matcher import company_verify
        from agents.matcher.evidence_score import score_job, to_display_dict
        # Quick-add is where pasted-URL scams arrive, so it gets the full
        # employer check: vetted targets + verified-board corroboration,
        # then ONE cached business-index lookup. Any lookup failure means
        # "unknown" (None), never suspicion.
        _known: bool | None = company_verify.is_known_company(
            company, extra=company_verify.db_corroborated_companies())
        if not _known:
            _idx = company_verify.lookup_business_index(company)
            _known = _idx["found"] if _idx is not None else None
        _res = score_job(title, clean_jd, company=company, source=j.source,
                         url=getattr(j, "url", "") or "",
                         company_known=_known)
        conn.execute(
            "UPDATE jobs SET evidence_score=?, fit_flag=?, evidence_json=? "
            "WHERE id=?",
            (_res.score, _res.flag, json.dumps(to_display_dict(_res)), job_id),
        )
    log.info("quick_add_inserted", job_id=job_id, source=j.source,
             company=company, title=title, stretch=choice.stretch,
             jd_pasted=bool(jd_body_override))
    return job_id


def quick_add_url(url: str, **edits: Any) -> tuple[ExtractedJob, int | None]:
    """Convenience: extract + insert in one call. Returns the extracted
    object (so the UI can show warnings) plus the new job_id (or None
    if extraction yielded nothing usable)."""
    j = extract_job(url)
    if not (edits.get("title_override") or j.title):
        # Refuse to insert if we couldn't even get a title — the user
        # should edit + retry rather than have a row of unknowns.
        return j, None
    job_id = insert_extracted(j, **edits)
    return j, job_id
