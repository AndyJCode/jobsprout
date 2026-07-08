"""
Unified scraper runner.

Fans out to every ATS scraper based on data/target_companies.json, plus
optional LinkedIn guest keyword searches. Then:

  * skips companies flagged scrape=false / ats_unverified (the
    workday/bespoke/no-board entries from Phase 1.7),
  * deduplicates across all sources by (company, title, location),
  * writes new jobs into the SQLite `jobs` table (existing rows are left
    untouched so downstream scoring/status survives a re-scrape).

Usage:
    from agents.scout.run import run_all
    summary = run_all()                       # full run
    summary = run_all(max_companies=3,        # quick bounded run
                      include_linkedin=False)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import structlog

from agents.scout import (
    ashby,
    builtin,
    greenhouse,
    lever,
    nycjobs,
    smartrecruiters,
    usajobs,
    workable,
)
from agents.scout.linkedin_guest import search_jobs as linkedin_search
from agents.scout.models import RawJob
from data.db import upsert_jobs

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TARGETS_PATH = PROJECT_ROOT / "data" / "target_companies.json"

# ATS name -> scraper entry point. LinkedIn is handled separately
# because it is keyword-based, not company-based.
ATS_SCRAPERS = {
    "greenhouse": greenhouse.fetch_jobs,
    "lever": lever.fetch_jobs,
    "ashby": ashby.fetch_jobs,
    "smartrecruiters": smartrecruiters.fetch_jobs,
}


def _normalize(text: str) -> str:
    """Lowercase, strip, collapse whitespace — for dedupe keys."""
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _dedupe_key(job: RawJob) -> tuple[str, str, str]:
    return (_normalize(job.company), _normalize(job.title), _normalize(job.location))


def _should_scrape(company: dict) -> bool:
    """True only for companies with a live, slug-verifiable ATS board."""
    if company.get("scrape") is False:
        return False
    if company.get("ats_unverified") is True:
        return False
    return company.get("ats") in ATS_SCRAPERS


def _iter_companies(data: dict):
    """Yield every company dict across every bucket."""
    for companies in data.get("buckets", {}).values():
        yield from companies


def scrape_ats(data: dict, max_companies: int | None = None) -> list[RawJob]:
    """Scrape every eligible ATS company.

    No company-level cooldown: we want to keep surfacing a company's roles
    even after applying, since applying to multiple different roles at the
    same company is allowed. (Jobs already in the DB are skipped by the
    UNIQUE(source, source_id) constraint, so re-scraping is cheap.)
    """
    jobs: list[RawJob] = []
    scraped = 0
    for company in _iter_companies(data):
        if max_companies is not None and scraped >= max_companies:
            break
        if not _should_scrape(company):
            continue

        name = company.get("name", company.get("slug", "?"))
        ats = company["ats"]
        slug = company["slug"]
        fetch = ATS_SCRAPERS[ats]
        try:
            found = fetch(slug, company_name=name)
        except Exception as e:  # one bad board must not abort the run
            log.error("scrape_company_failed", company=name, ats=ats, error=str(e))
            found = []
        jobs.extend(found)
        scraped += 1

    log.info("scrape_ats_done", companies=scraped, jobs=len(jobs))
    return jobs


def scrape_linkedin(
    data: dict, n_searches: int = 5, location: str = "New York"
) -> list[RawJob]:
    """
    Run up to n_searches LinkedIn guest keyword searches using the target
    file's search_terms. JD HTML is fetched lazily later (fetch_descriptions
    is off here) to stay well under LinkedIn's rate limits.
    """
    # Public authorities (MTA / Port Authority / CUNY / H+H / NY State) block
    # bulk scraping of their own portals but cross-post to LinkedIn — their
    # dedicated terms always ride along after the general keyword slice.
    terms = (data.get("search_terms", [])[:n_searches]
             + data.get("authority_search_terms", []))
    jobs: list[RawJob] = []
    for term in terms:
        found = linkedin_search(
            term, location, limit=25, fetch_descriptions=False
        )
        jobs.extend(found)
        if not found:
            # Quota exhausted or LinkedIn backed us off — stop early.
            break
    log.info("scrape_linkedin_done", searches=len(terms), jobs=len(jobs))
    return jobs


def scrape_nycjobs() -> list[RawJob]:
    """NYC government postings from the official Open Data dataset — one
    cheap JSON request, so it's on by default."""
    try:
        jobs = nycjobs.fetch_jobs()
    except Exception as e:
        log.error("scrape_nycjobs_failed", error=f"{type(e).__name__}: {e}")
        return []
    log.info("scrape_nycjobs_done", jobs=len(jobs))
    return jobs


def scrape_workable(
    data: dict, n_searches: int = 6, location: str = "New York"
) -> list[RawJob]:
    """Keyword searches across every Workable-hosted company board (paid ATS
    -> real employers). One request per term, 3s apart."""
    terms = data.get("search_terms", [])[:n_searches]
    jobs: list[RawJob] = []
    for term in terms:
        jobs.extend(workable.search_jobs(term, location))
    log.info("scrape_workable_done", searches=len(terms), jobs=len(jobs))
    return jobs


def scrape_usajobs(
    data: dict, n_searches: int = 8, location: str = "New York"
) -> list[RawJob]:
    """Run up to n_searches USAJOBS keyword searches (federal gov jobs incl.
    NYC-located agencies) using the target file's search_terms. Returns empty
    (logged once) if USAJOBS credentials aren't configured, so the rest of the
    run still proceeds."""
    terms = data.get("search_terms", [])[:n_searches]
    jobs: list[RawJob] = []
    for term in terms:
        jobs.extend(usajobs.search_jobs(term, location, results_per_page=25))
    log.info("scrape_usajobs_done", searches=len(terms), jobs=len(jobs))
    return jobs


def scrape_builtin(
    experience: str = "entry-level", max_jobs: int = 80,
) -> list[RawJob]:
    """Scrape builtin.com (server-rendered HTML, no API). Defaults to the
    'entry-level' filter — Built In's biggest value-add over the direct
    ATS scrapers is its explicit junior tag. Set experience='' for all
    levels."""
    try:
        jobs = builtin.fetch_jobs(experience=experience, max_jobs=max_jobs)
    except Exception as e:
        log.error("scrape_builtin_failed", error=f"{type(e).__name__}: {e}")
        return []
    log.info("scrape_builtin_done", jobs=len(jobs), experience=experience or "all")
    return jobs


def score_unscored_jobs() -> int:
    """Evidence-score AND resume-select every job row that isn't enriched yet.

    Runs right after a scrape inserts new rows: both the scorer and the resume
    selector are rule-based and offline (~150 jobs/s), so fresh postings rank
    correctly on the dashboard immediately instead of sorting below every scored
    job until the next manual rescore — the bulk-scrape version of the quick-add
    "I added a job and can't find it" bug.

    Historically this only set evidence_score, which left every bulk-scraped
    row with recommended_resume = NULL — so the Generate page's
    `job["recommended_resume"] or "Resume_generic.pdf"` fallback showed the
    generic resume for almost every job (only quick-adds and the nightly
    pipeline ran the selector). Running select_resume here fixes that at the
    source. Idempotent: WHERE evidence_score IS NULL OR recommended_resume
    IS NULL, so it also backfills legacy rows scored before this change.
    """
    import json as _json

    from agents.extractor.extract import clean_html
    from agents.matcher import company_verify
    from agents.matcher.evidence_score import score_job, to_display_dict
    from agents.matcher.selector import select_resume
    from data.db import get_connection

    corroborated = company_verify.db_corroborated_companies()
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, title, company, source, url, raw_jd_html,"
            " parsed_jd_json, evidence_score, recommended_resume FROM jobs"
            " WHERE evidence_score IS NULL OR recommended_resume IS NULL"
        ).fetchall()
        for r in rows:
            jd_skills = None
            if r["parsed_jd_json"]:
                try:
                    jd_skills = _json.loads(
                        r["parsed_jd_json"]).get("required_skills")
                except (ValueError, AttributeError):
                    jd_skills = None
            clean_jd = clean_html(r["raw_jd_html"] or "")
            title = r["title"] or ""
            company = r["company"] or ""
            # Evidence score (only if missing — don't re-score enriched rows).
            if r["evidence_score"] is None:
                res = score_job(
                    title, clean_jd,
                    company=company, source=r["source"] or "",
                    url=r["url"] or "", jd_skills=jd_skills,
                    company_known=company_verify.is_known_company(
                        company, extra=corroborated),
                )
                conn.execute(
                    "UPDATE jobs SET evidence_score=?, fit_flag=?,"
                    " evidence_json=? WHERE id=?",
                    (res.score, res.flag, _json.dumps(to_display_dict(res)),
                     r["id"]),
                )
            # Resume selection (only if missing — never clobber a quick-add's
            # or the user's chosen recommended_resume).
            if r["recommended_resume"] is None:
                choice = select_resume(
                    title, company, jd_text=clean_jd, required_skills=jd_skills,
                )
                conn.execute(
                    "UPDATE jobs SET recommended_resume=?, archetype=?,"
                    " review_required=?, stretch=? WHERE id=?",
                    (choice.resume, choice.archetype,
                     1 if choice.review_required else 0,
                     1 if choice.stretch else 0, r["id"]),
                )
    if rows:
        log.info("scored_new_jobs", count=len(rows))
    return len(rows)


def dedupe(jobs: list[RawJob]) -> list[RawJob]:
    """Drop cross-source duplicates, keeping the first (ATS) occurrence."""
    seen: set[tuple[str, str, str]] = set()
    unique: list[RawJob] = []
    for job in jobs:
        key = _dedupe_key(job)
        if key in seen:
            continue
        seen.add(key)
        unique.append(job)
    return unique


def run_all(
    target_path: Path | None = None,
    *,
    include_linkedin: bool = True,
    linkedin_searches: int = 5,
    linkedin_location: str = "New York",
    max_companies: int | None = None,
    include_builtin: bool = False,
    builtin_experience: str = "entry-level",
    builtin_max_jobs: int = 80,
    include_usajobs: bool = False,
    usajobs_searches: int = 8,
    usajobs_location: str = "New York",
    include_nycjobs: bool = True,
    include_workable: bool = True,
    # 10 terms x 1 request (3s apart): Workable is paid-ATS startups — real,
    # small companies where entry applicants convert far better than at
    # mega-brands, so it earns a deeper keyword sweep.
    workable_searches: int = 10,
    workable_location: str = "New York",
) -> dict:
    """
    Full scrape pass. Returns a summary dict:
        {scraped, deduped, inserted, skipped, sources}

    `include_builtin` is opt-in because the Built In scraper hits
    builtin.com via throttled HTML fetches and adds ~2-3 min to a run.
    """
    path = target_path or TARGETS_PATH
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    raw: list[RawJob] = scrape_ats(data, max_companies=max_companies)
    if include_linkedin:
        raw += scrape_linkedin(data, linkedin_searches, linkedin_location)
    if include_builtin:
        raw += scrape_builtin(experience=builtin_experience,
                              max_jobs=builtin_max_jobs)
    if include_usajobs:
        raw += scrape_usajobs(data, usajobs_searches, usajobs_location)
    if include_nycjobs:
        raw += scrape_nycjobs()
    if include_workable:
        raw += scrape_workable(data, workable_searches, workable_location)

    unique = dedupe(raw)
    result = upsert_jobs([j.model_dump() for j in unique])
    # Score the fresh rows immediately so they rank instead of sinking
    # (rule-based + offline; adds ~a second per few hundred new jobs).
    scored = score_unscored_jobs()

    by_source: dict[str, int] = {}
    for j in unique:
        by_source[j.source] = by_source.get(j.source, 0) + 1

    summary = {
        "scraped": len(raw),
        "deduped": len(unique),
        "inserted": result["inserted"],
        "skipped": result["skipped"],
        "scored": scored,
        "sources": by_source,
    }
    log.info("scrape_run_complete", **summary)
    return summary


def main() -> None:
    summary = run_all()
    print("\n==================== SCRAPE RUN ====================")
    print(f"  Scraped (raw):     {summary['scraped']}")
    print(f"  After dedupe:      {summary['deduped']}")
    print(f"  New in DB:         {summary['inserted']}")
    print(f"  Already had:       {summary['skipped']}")
    print(f"  By source:         {summary['sources']}")
    print("===================================================\n")


if __name__ == "__main__":
    main()
