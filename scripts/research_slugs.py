"""
ATS slug research — auto-discovers the correct board for unverified companies.

For every company flagged `ats_unverified` in target_companies_verified.json,
this probes the three slug-verifiable ATS APIs (greenhouse, lever, ashby)
using a small set of sensible slug variants derived from the company name
and the existing slug. The FIRST candidate that returns a live board with
jobs becomes the proposed correction.

Nothing is guessed blindly — every proposed (ats, slug) is confirmed against
the live API before it is written. Workday/bespoke companies have no public
slug-based API, so they are reported as "manual only" rather than fixed.

Output: data/target_companies_proposals.json + a console summary.
The canonical data/target_companies.json is NOT modified by this script.

Reuses the live-check logic from verify_slugs.py so the verification rules
(and the 3s/host throttle, hard rule 9) stay identical.

Usage:
    uv run python scripts/research_slugs.py
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, UTC
from pathlib import Path

import structlog

# Reuse the exact same live-verification + throttle logic.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_slugs import _verify_one  # noqa: E402

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VERIFIED_INPUT = PROJECT_ROOT / "data" / "target_companies_verified.json"
PROPOSALS_OUTPUT = PROJECT_ROOT / "data" / "target_companies_proposals.json"

# Only these ATSes can be probed from a slug.
PROBE_ATSES = ("greenhouse", "lever", "ashby")


def _slug_variants(name: str, existing_slug: str) -> list[str]:
    """
    Build a short, ordered list of plausible slugs for a company.
    Most-likely first so we early-exit fast.
    """
    # Drop parentheticals and common corporate suffixes.
    cleaned = re.sub(r"\(.*?\)", "", name)
    cleaned = re.sub(
        r"\b(inc|llc|ltd|corp|corporation|company|co|group|the)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    words = re.findall(r"[A-Za-z0-9]+", cleaned.lower())

    variants: list[str] = []

    def add(s: str) -> None:
        s = s.strip("-")
        if s and s not in variants:
            variants.append(s)

    add(existing_slug)               # maybe right slug, wrong ATS
    add("".join(words))              # "twosigma", "bankofamerica"
    add("-".join(words))             # "two-sigma", "bank-of-america"
    if len(words) > 1:
        add("".join(w[0] for w in words))   # acronym: "hrt"
        add(words[0])                       # first word: "hudson"
    return variants


def research_company(company: dict) -> dict:
    """
    Try to find a working board for one unverified company.
    Returns a proposal dict (does not mutate the input).
    """
    name = company.get("name", "")
    orig_ats = company.get("ats", "")
    orig_slug = company.get("slug", "")

    proposal = {
        "name": name,
        "original": {"ats": orig_ats, "slug": orig_slug},
        "found": False,
        "proposed_ats": None,
        "proposed_slug": None,
        "job_count": None,
        "detail": "",
    }

    # Workday/bespoke have no slug-based public API — don't pretend.
    if orig_ats not in PROBE_ATSES:
        proposal["detail"] = (
            f"{orig_ats}: no public slug-based API - manual apply only"
        )
        log.info("research_skip_manual", company=name, ats=orig_ats)
        return proposal

    variants = _slug_variants(name, orig_slug)

    # Probe order: original ATS first (slug may just be wrong), then the
    # other two slug-verifiable ATSes.
    ats_order = [orig_ats] + [a for a in PROBE_ATSES if a != orig_ats]

    for ats in ats_order:
        for slug in variants:
            # Skip the exact pair we already know 404'd.
            if ats == orig_ats and slug == orig_slug:
                continue
            res = _verify_one(ats, slug)
            if res["result"] == "verified":
                proposal.update(
                    found=True,
                    proposed_ats=ats,
                    proposed_slug=slug,
                    job_count=res["job_count"],
                    detail=f"verified {res['job_count']} jobs via {ats}/{slug}",
                )
                log.info("research_hit", company=name, ats=ats, slug=slug,
                         jobs=res["job_count"])
                return proposal

    proposal["detail"] = "no working board found across greenhouse/lever/ashby"
    log.info("research_miss", company=name)
    return proposal


def main() -> None:
    raw = json.loads(VERIFIED_INPUT.read_text(encoding="utf-8"))
    buckets = raw.get("buckets", {})

    proposals: list[dict] = []
    fixed = 0
    manual = 0
    still_missing = 0

    for companies in buckets.values():
        for company in companies:
            if not company.get("ats_unverified"):
                continue
            p = research_company(company)
            proposals.append(p)
            if p["found"]:
                fixed += 1
            elif company.get("ats") not in PROBE_ATSES:
                manual += 1
            else:
                still_missing += 1

    out = {
        "_researched_at": datetime.now(UTC).isoformat(),
        "_summary": {
            "fixable_found": fixed,
            "manual_only": manual,
            "still_missing": still_missing,
        },
        "proposals": proposals,
    }
    PROPOSALS_OUTPUT.write_text(
        json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print("\n==================== SLUG RESEARCH ====================")
    print(f"  Fixable (verified new board):  {fixed}")
    print(f"  Manual-only (workday/bespoke): {manual}")
    print(f"  Still missing (no board):      {still_missing}")
    print("======================================================")
    if fixed:
        print("\n  Proposed corrections (verified live):")
        for p in proposals:
            if p["found"]:
                o = p["original"]
                print(f"    - {p['name']}: {o['ats']}/{o['slug']}  ->  "
                      f"{p['proposed_ats']}/{p['proposed_slug']}  "
                      f"({p['job_count']} jobs)")
    if still_missing:
        print("\n  No public board found (likely bespoke/closed):")
        for p in proposals:
            if not p["found"] and p["original"]["ats"] in PROBE_ATSES:
                print(f"    - {p['name']} [{p['original']['ats']}/{p['original']['slug']}]")
    print(f"\n  Wrote: {PROPOSALS_OUTPUT}")
    print("  No files auto-edited. Review before applying.\n")


if __name__ == "__main__":
    main()
