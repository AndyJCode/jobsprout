"""Tests for the daily freshness check — slug extraction, conservative
behavior on API errors, end-to-end marking via a tmp SQLite DB, and the
freshness_checks DB helpers."""

from __future__ import annotations

import pytest

import agents.scout.freshness as fr
import data.db as db


@pytest.fixture(autouse=True)
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "f.db")
    db.init_db()
    yield


def _seed_job(source: str, source_id: str, company: str, url: str,
              status: str = "scored") -> int:
    with db.get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO jobs (source, source_id, company, title, url, status)
               VALUES (?, ?, ?, 'role', ?, ?)""",
            (source, source_id, company, url, status))
        return int(cur.lastrowid)


# ---- slug extraction ----------------------------------------------

def test_slug_from_url_variants():
    assert fr._slug_from_url("https://jobs.lever.co/spotify/abc") == "spotify"
    assert fr._slug_from_url("https://jobs.ashbyhq.com/notion/x/application") == "notion"
    assert fr._slug_from_url("https://job-boards.greenhouse.io/scaleai/jobs/1") == "scaleai"
    assert fr._slug_from_url("https://boards.greenhouse.io/datadog/jobs/9") == "datadog"
    # Branded URLs (no ATS host) — caller falls back to target_companies.json.
    assert fr._slug_from_url("https://www.brex.com/careers/123") is None


# ---- marking expired ----------------------------------------------

def test_marks_jobs_no_longer_in_live_list(monkeypatch):
    a = _seed_job("greenhouse", "alive", "Scale AI",
                  "https://job-boards.greenhouse.io/scaleai/jobs/alive")
    g = _seed_job("greenhouse", "gone", "Scale AI",
                  "https://job-boards.greenhouse.io/scaleai/jobs/gone")

    monkeypatch.setitem(fr._FETCHERS, "greenhouse", lambda slug: {"alive"})
    summary = fr.check_freshness_sync()
    assert summary["expired_count"] == 1
    assert summary["by_source"]["greenhouse"] == 1
    with db.get_connection() as c:
        rows = {r["id"]: r["status"]
                for r in c.execute("SELECT id, status FROM jobs").fetchall()}
    assert rows[a] == "scored"
    assert rows[g] == "expired"


def test_api_error_is_conservative(monkeypatch):
    # If the API call fails we MUST NOT mass-mark expired — a stale row
    # beats a false-positive expiry that hides a real apply opportunity.
    _seed_job("lever", "x", "Acme", "https://jobs.lever.co/acme/x")

    def boom(slug: str):
        raise RuntimeError("api down")

    monkeypatch.setitem(fr._FETCHERS, "lever", boom)
    summary = fr.check_freshness_sync()
    assert summary["expired_count"] == 0
    assert summary["api_errors"]
    with db.get_connection() as c:
        status = c.execute("SELECT status FROM jobs").fetchone()["status"]
    assert status != "expired"


def test_404_means_board_removed_returns_empty_live_set(monkeypatch):
    """A 404 from the ATS API means the org's board was removed (e.g. Mistral
    on Ashby). The fetcher returns an empty set so every scraped job at
    that slug gets marked expired."""
    import httpx

    class _Fake404:
        status_code = 404

        def json(self):
            return {}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Fake404())
    assert fr._ashby_live_ids("dead") == set()
    assert fr._greenhouse_live_ids("dead") == set()
    assert fr._lever_live_ids("dead") == set()


def test_marks_all_expired_when_board_gone(monkeypatch):
    """End-to-end: a 404 board → all our scraped jobs at that slug expire."""
    _seed_job("ashby", "x1", "Mistral AI",
              "https://jobs.ashbyhq.com/mistral/x1")
    _seed_job("ashby", "x2", "Mistral AI",
              "https://jobs.ashbyhq.com/mistral/x2")
    monkeypatch.setitem(fr._FETCHERS, "ashby", lambda slug: set())
    summary = fr.check_freshness_sync()
    assert summary["expired_count"] == 2
    with db.get_connection() as c:
        rows = c.execute("SELECT status FROM jobs").fetchall()
    assert all(r["status"] == "expired" for r in rows)


def test_skips_unknown_source_no_slug(monkeypatch):
    # LinkedIn jobs are out-of-scope for the freshness check (no listing API).
    _seed_job("linkedin", "L1", "Whoever", "https://linkedin.com/jobs/view/123")
    summary = fr.check_freshness_sync()
    # The job stays as-is; LinkedIn is never queried.
    assert summary["expired_count"] == 0
    assert summary["by_source"] == {"greenhouse": 0, "lever": 0, "ashby": 0}


# ---- DB helpers ---------------------------------------------------

def test_record_and_get_last_freshness_check():
    assert db.get_last_freshness_check() is None
    db.record_freshness_check(expired_count=4)
    r = db.get_last_freshness_check()
    assert r is not None
    assert r["expired_count"] == 4 and r["checked_at"]
    # The newest record wins.
    db.record_freshness_check(expired_count=0)
    assert db.get_last_freshness_check()["expired_count"] == 0
