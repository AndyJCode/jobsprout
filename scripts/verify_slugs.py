"""
ATS slug verification — confirms each target company's job board is reachable.

Reads data/target_companies.json and, for every company, checks whether its
ATS slug actually resolves to a live public job board:

    greenhouse -> https://boards-api.greenhouse.io/v1/boards/{slug}/jobs
    lever      -> https://api.lever.co/v0/postings/{slug}?mode=json
    ashby      -> https://api.ashbyhq.com/posting-api/job-board/{slug}
    workday    -> cannot be verified from a slug (per-tenant URLs) -> manual
    bespoke    -> custom career site -> manual

Results are written to data/target_companies_verified.json as an ANNOTATED
COPY. The original file is never modified — Andy reviews and decides.

Rate limiting: a minimum 3 seconds between requests to the same host
(CLAUDE.md hard rule 9).

Usage:
    uv run python scripts/verify_slugs.py
    uv run python scripts/verify_slugs.py --limit 5   # quick test
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, UTC
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import structlog

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = PROJECT_ROOT / "data" / "target_companies.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "target_companies_verified.json"

# Minimum seconds between requests to the same host (hard rule 9).
SAME_HOST_MIN_GAP = 3.0

REQUEST_HEADERS = {
    "User-Agent": "JobSprout/1.0 (personal job search; slug verification)",
    "Accept": "application/json",
}

# Tracks the last request time per host so we can throttle politely.
_last_request_at: dict[str, float] = {}


def _throttle(url: str) -> None:
    """Sleep just enough to keep >=3s between hits to the same host."""
    host = urlsplit(url).netloc
    last = _last_request_at.get(host)
    if last is not None:
        elapsed = time.monotonic() - last
        if elapsed < SAME_HOST_MIN_GAP:
            time.sleep(SAME_HOST_MIN_GAP - elapsed)
    _last_request_at[host] = time.monotonic()


def _get(url: str) -> tuple[httpx.Response | None, str]:
    """
    GET a URL once, with per-host throttling. Returns (response, error_detail).
    response is None when the request itself failed (network/timeout).
    """
    _throttle(url)
    try:
        resp = httpx.get(url, headers=REQUEST_HEADERS, timeout=20.0, follow_redirects=True)
        return resp, ""
    except httpx.HTTPError as e:
        return None, f"{type(e).__name__}: {e}"


def _verify_one(ats: str, slug: str) -> dict:
    """
    Verify a single (ats, slug) pair against its public job board API.

    Returns a dict:
        {result, http_status, job_count, method, detail}

    result is one of:
        verified    - board resolved and returned jobs data
        not_found   - board API returned 404 (bad/closed slug)
        unsupported - ATS can't be verified from a slug (workday/bespoke)
        error       - inconclusive (timeout, 403, 5xx, parse failure)
    """
    if not slug:
        return {"result": "error", "http_status": None, "job_count": None,
                "method": ats, "detail": "no slug in entry"}

    if ats == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
        json_key = "jobs"
    elif ats == "lever":
        url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
        json_key = None  # Lever returns a top-level JSON array.
    elif ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
        json_key = "jobs"
    else:
        # workday tenants and bespoke sites have no slug-derivable board API.
        return {"result": "unsupported", "http_status": None, "job_count": None,
                "method": ats, "detail": "ATS not slug-verifiable; manual review"}

    resp, err = _get(url)

    if resp is None:
        return {"result": "error", "http_status": None, "job_count": None,
                "method": ats, "detail": err}
    if resp.status_code == 404:
        return {"result": "not_found", "http_status": 404, "job_count": None,
                "method": ats, "detail": "board API returned 404"}
    if resp.status_code != 200:
        return {"result": "error", "http_status": resp.status_code, "job_count": None,
                "method": ats, "detail": f"unexpected HTTP {resp.status_code}"}

    # 200 — parse the body we already have and count jobs to confirm
    # this is a real, populated board (not a soft "not found" page).
    try:
        data = resp.json()
        if json_key is None:
            jobs = data if isinstance(data, list) else []
        else:
            jobs = data.get(json_key, []) if isinstance(data, dict) else []
        return {"result": "verified", "http_status": 200, "job_count": len(jobs),
                "method": ats, "detail": f"{len(jobs)} open postings"}
    except ValueError as e:
        return {"result": "error", "http_status": 200, "job_count": None,
                "method": ats, "detail": f"200 but unparseable: {e}"}


def verify_company(company: dict) -> dict:
    """
    Verify a single company entry, trying alt_ats as a fallback.
    Returns a new dict (original is not mutated).
    """
    entry = dict(company)
    ats = entry.get("ats", "")
    slug = entry.get("slug", "")

    verify = _verify_one(ats, slug)

    # If the primary ATS slug 404'd but the entry lists an alternative,
    # try that too so Andy sees the better option.
    if verify["result"] == "not_found" and entry.get("alt_ats"):
        alt = _verify_one(entry["alt_ats"], slug)
        if alt["result"] == "verified":
            alt["detail"] += f" (via alt_ats={entry['alt_ats']})"
            verify = alt

    verify["checked_at"] = datetime.now(UTC).isoformat()
    entry["verify"] = verify
    entry["ats_unverified"] = verify["result"] != "verified"

    log.info(
        "slug_checked",
        company=entry.get("name"),
        ats=ats,
        slug=slug,
        result=verify["result"],
        jobs=verify.get("job_count"),
    )
    return entry


def verify_all(input_path: Path, output_path: Path, limit: int | None = None) -> dict:
    """Walk every company in every bucket, verify, write the annotated copy."""
    raw = json.loads(input_path.read_text(encoding="utf-8"))
    buckets = raw.get("buckets", {})

    summary = {"verified": 0, "not_found": 0, "unsupported": 0, "error": 0}
    unverified_names: list[str] = []
    checked = 0

    for bucket_name, companies in buckets.items():
        new_list = []
        for company in companies:
            if limit is not None and checked >= limit:
                new_list.append(company)
                continue
            annotated = verify_company(company)
            checked += 1
            result = annotated["verify"]["result"]
            summary[result] = summary.get(result, 0) + 1
            if annotated["ats_unverified"]:
                unverified_names.append(
                    f"{annotated.get('name')} [{annotated.get('ats')}/{annotated.get('slug')}] -> {result}"
                )
            new_list.append(annotated)
        buckets[bucket_name] = new_list

    raw["_verified_at"] = datetime.now(UTC).isoformat()
    raw["_verify_summary"] = summary
    raw["_verify_note"] = (
        "Annotated copy. Each company now has 'ats_unverified' and a 'verify' "
        "block. Original data/target_companies.json was NOT modified."
    )

    output_path.write_text(
        json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    return {"summary": summary, "unverified": unverified_names, "checked": checked}


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify ATS slugs in target_companies.json")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=None,
                        help="Only check the first N companies (for testing)")
    args = parser.parse_args()

    if not args.input.exists():
        raise SystemExit(f"Input not found: {args.input}")

    log.info("verify_slugs_start", input=str(args.input), limit=args.limit)
    report = verify_all(args.input, args.output, limit=args.limit)

    s = report["summary"]
    print("\n==================== SLUG VERIFICATION ====================")
    print(f"  Checked:      {report['checked']}")
    print(f"  Verified:     {s.get('verified', 0)}")
    print(f"  Not found:    {s.get('not_found', 0)}")
    print(f"  Unsupported:  {s.get('unsupported', 0)}  (workday/bespoke - manual)")
    print(f"  Errors:       {s.get('error', 0)}  (inconclusive - re-check later)")
    print("===========================================================")
    if report["unverified"]:
        print("\n  Needs your review (not auto-verified):")
        for name in report["unverified"]:
            print(f"    - {name}")
    print(f"\n  Wrote: {args.output}")
    print("  Original target_companies.json untouched.\n")


if __name__ == "__main__":
    main()
