"""
Tests for the unified scraper runner.

Scrapers are mocked (no network). The SQLite DB is redirected to a tmp
file so tests never touch data/jobsprout.db.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import data.db as db
from agents.scout import run
from agents.scout.models import RawJob


@pytest.fixture(autouse=True)
def tmp_db(monkeypatch, tmp_path):
    """Point the DB module at a throwaway database, and stub the
    default-on network sources (NYC Jobs / Workable) — tests must never
    hit the live APIs."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()
    monkeypatch.setattr(run.nycjobs, "fetch_jobs", lambda *a, **k: [])
    monkeypatch.setattr(run.workable, "search_jobs", lambda *a, **k: [])
    yield


def _job(source, sid, company, title, loc="New York, NY") -> RawJob:
    return RawJob(
        source=source, source_id=sid, company=company, title=title,
        url=f"https://x/{sid}", location=loc, raw_jd_html="<p>jd</p>",
    )


def _targets_file(tmp_path: Path) -> Path:
    payload = {
        "buckets": {
            "b1": [
                {"name": "GoodCo", "ats": "greenhouse", "slug": "goodco"},
                {"name": "SkipMe", "ats": "greenhouse", "slug": "s", "scrape": False},
                {"name": "Unverified", "ats": "lever", "slug": "u", "ats_unverified": True},
                {"name": "WorkdayCo", "ats": "workday", "slug": "w"},
            ]
        },
        "search_terms": ["Data Analyst"],
    }
    p = tmp_path / "targets.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


# ---- pure helpers -------------------------------------------------

def test_should_scrape_filter():
    assert run._should_scrape({"ats": "greenhouse", "slug": "x"})
    assert run._should_scrape({"ats": "ashby", "slug": "x"})
    assert not run._should_scrape({"ats": "greenhouse", "scrape": False})
    assert not run._should_scrape({"ats": "lever", "ats_unverified": True})
    assert not run._should_scrape({"ats": "workday", "slug": "x"})
    assert not run._should_scrape({"ats": "bespoke", "slug": "x"})


def test_dedupe_cross_source():
    jobs = [
        _job("greenhouse", "1", "Acme", "Data Analyst"),
        _job("linkedin", "999", "ACME ", "  data analyst "),  # same after norm
        _job("lever", "2", "Acme", "ML Engineer"),
    ]
    unique = run.dedupe(jobs)
    assert len(unique) == 2
    assert unique[0].source == "greenhouse"  # first kept


# ---- run_all ------------------------------------------------------

def test_run_all_scrapes_only_eligible(monkeypatch, tmp_path):
    calls = []

    def fake_gh(slug, company_name=None):
        calls.append(slug)
        return [_job("greenhouse", "a1", company_name, "Data Analyst"),
                _job("greenhouse", "a2", company_name, "BI Analyst")]

    monkeypatch.setitem(run.ATS_SCRAPERS, "greenhouse", fake_gh)

    summary = run.run_all(_targets_file(tmp_path), include_linkedin=False)

    assert calls == ["goodco"]  # only the eligible company hit
    assert summary["scraped"] == 2
    assert summary["deduped"] == 2
    assert summary["inserted"] == 2
    assert summary["sources"] == {"greenhouse": 2}

    with db.get_connection() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
    assert n == 2


def test_run_all_scrapes_company_even_after_applying(monkeypatch, tmp_path):
    # Record a prior application to a GoodCo role. The scraper must STILL
    # scrape GoodCo afterwards — applying to multiple different roles at the
    # same company is allowed, so there's no company-level skip anymore.
    with db.get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO jobs (source, source_id, company, title, url, status)
               VALUES ('greenhouse','old','GoodCo','Old Role','https://x/old','applied')"""
        )
        job_id = int(cur.lastrowid)
        conn.execute(
            """INSERT INTO applications (job_id, applied_at, resume_used, status)
               VALUES (?, datetime('now'), 'r.pdf', 'submitted')""",
            (job_id,),
        )

    calls = []

    def fake_gh(slug, company_name=None):
        calls.append(slug)
        return [_job("greenhouse", "new1", company_name, "New Role")]

    monkeypatch.setitem(run.ATS_SCRAPERS, "greenhouse", fake_gh)

    summary = run.run_all(_targets_file(tmp_path), include_linkedin=False)
    assert calls == ["goodco"]        # still scraped despite the prior application
    assert summary["scraped"] == 1


def test_rescrape_does_not_clobber(monkeypatch, tmp_path):
    monkeypatch.setitem(
        run.ATS_SCRAPERS, "greenhouse",
        lambda slug, company_name=None: [_job("greenhouse", "dup", company_name, "Data Analyst")],
    )
    t = _targets_file(tmp_path)

    run.run_all(t, include_linkedin=False)
    # Simulate downstream enrichment.
    with db.get_connection() as conn:
        conn.execute("UPDATE jobs SET status='applied', fit_score=0.9 WHERE source_id='dup'")

    second = run.run_all(t, include_linkedin=False)
    assert second["inserted"] == 0
    assert second["skipped"] == 1

    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT status, fit_score FROM jobs WHERE source_id='dup'"
        ).fetchone()
    assert row["status"] == "applied"
    assert row["fit_score"] == 0.9


def test_run_all_scores_new_rows_immediately(monkeypatch, tmp_path):
    # Freshly scraped rows must get an evidence score in the same run —
    # NULL scores sort below everything and "disappear" off the dashboard.
    def fake_gh(slug, company_name=None):
        j = _job("greenhouse", "s1", company_name, "Junior Data Analyst")
        j.raw_jd_html = ("<p>Recent grads welcome. Bachelor's in Economics. "
                         "Requirements: Excel, SQL, Python. $80,000.</p>")
        return [j]

    monkeypatch.setitem(run.ATS_SCRAPERS, "greenhouse", fake_gh)
    summary = run.run_all(_targets_file(tmp_path), include_linkedin=False)
    assert summary["scored"] == 1

    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT evidence_score, fit_flag FROM jobs WHERE source_id='s1'"
        ).fetchone()
    assert row["evidence_score"] is not None and row["evidence_score"] > 0
    assert row["fit_flag"] == "Strong fit"
    # Idempotent: a second pass finds nothing left to score.
    assert run.score_unscored_jobs() == 0


def test_linkedin_included(monkeypatch, tmp_path):
    monkeypatch.setitem(
        run.ATS_SCRAPERS, "greenhouse",
        lambda slug, company_name=None: [],
    )
    monkeypatch.setattr(
        run, "linkedin_search",
        lambda term, loc, limit=25, fetch_descriptions=False: [
            _job("linkedin", "L1", "SomeCo", "Data Analyst")
        ],
    )
    summary = run.run_all(_targets_file(tmp_path), include_linkedin=True)
    assert summary["sources"].get("linkedin") == 1
