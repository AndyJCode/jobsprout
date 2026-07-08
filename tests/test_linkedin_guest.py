"""
Tests for the LinkedIn guest jobs scraper.

Uses a recorded search-results HTML fixture (tests/fixtures/linkedin_search.html,
captured live, one request). httpx is never touched: the internal _get is
patched. The daily-quota file is redirected to a tmp path so tests never
affect the real 20/day counter.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from agents.scout import linkedin_guest
from agents.scout.models import RawJob

FIXTURE = Path(__file__).parent / "fixtures" / "linkedin_search.html"


@pytest.fixture
def search_html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def tmp_quota(monkeypatch, tmp_path):
    """Redirect the quota + JD cache off the real data/ dir."""
    monkeypatch.setattr(linkedin_guest, "QUOTA_FILE", tmp_path / "quota.json")
    monkeypatch.setattr(linkedin_guest, "JD_CACHE_DIR", tmp_path / "jobs")
    yield


def test_parse_cards_fixture(search_html):
    cards = linkedin_guest._parse_cards(search_html)
    assert len(cards) >= 5
    ids = [c["id"] for c in cards]
    assert all(i.isdigit() for i in ids)
    assert len(set(ids)) == len(ids)  # unique
    first = cards[0]
    assert first["title"]
    assert first["url"] == f"https://www.linkedin.com/jobs/view/{first['id']}"


def test_search_jobs_returns_rawjobs(monkeypatch, search_html):
    calls = {"n": 0}

    def fake_get(url, params=None):
        calls["n"] += 1
        return search_html if calls["n"] == 1 else None  # one page then stop

    monkeypatch.setattr(linkedin_guest, "_get", fake_get)

    jobs = linkedin_guest.search_jobs(
        "Data Analyst", "New York", limit=25,
        fetch_descriptions=False, throttle=False,
    )

    assert jobs and all(isinstance(j, RawJob) for j in jobs)
    j = jobs[0]
    assert j.source == "linkedin"
    assert j.source_id.isdigit()
    assert j.company and j.title and j.url
    # one search consumed exactly one daily slot
    assert linkedin_guest._searches_used_today() == 1


def test_limit_is_respected(monkeypatch, search_html):
    monkeypatch.setattr(linkedin_guest, "_get",
                        lambda url, params=None: search_html)
    jobs = linkedin_guest.search_jobs(
        "x", limit=3, fetch_descriptions=False, throttle=False
    )
    assert len(jobs) == 3


def test_daily_cap_blocks_search(monkeypatch, search_html, tmp_path):
    # Pre-fill today's quota at the cap.
    (tmp_path / "quota.json").write_text(
        json.dumps({date.today().isoformat(): linkedin_guest.DAILY_SEARCH_CAP}),
        encoding="utf-8",
    )

    def fail_get(url, params=None):  # must never be called
        raise AssertionError("network hit despite quota exhausted")

    monkeypatch.setattr(linkedin_guest, "_get", fail_get)

    jobs = linkedin_guest.search_jobs("x", fetch_descriptions=False, throttle=False)
    assert jobs == []


def test_block_backs_off(monkeypatch):
    # _get returning None simulates a 429 / anti-bot wall.
    monkeypatch.setattr(linkedin_guest, "_get", lambda url, params=None: None)
    jobs = linkedin_guest.search_jobs("x", fetch_descriptions=False, throttle=False)
    assert jobs == []
    # the search slot was still consumed (we attempted)
    assert linkedin_guest._searches_used_today() == 1


def test_looks_blocked_detects_walls():
    assert linkedin_guest._looks_blocked(429, "")
    assert linkedin_guest._looks_blocked(999, "")
    assert linkedin_guest._looks_blocked(200, "<html>authwall</html>")
    assert not linkedin_guest._looks_blocked(200, "<li>job</li>")
