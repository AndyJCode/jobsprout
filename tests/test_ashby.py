"""
Tests for the Ashby scraper.

Uses a recorded API response fixture (tests/fixtures/ashby_runway.json,
captured live from api.ashbyhq.com, trimmed to 2 jobs) and patches httpx
so no network is touched. Throttling is disabled so tests are instant.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from agents.scout import ashby
from agents.scout.models import RawJob

FIXTURE = Path(__file__).parent / "fixtures" / "ashby_runway.json"


@pytest.fixture
def board_payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class _FakeResponse:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


def _patch_get(monkeypatch, response):
    def fake_get(url, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(ashby.httpx, "get", fake_get)


def test_parses_fixture(monkeypatch, board_payload):
    _patch_get(monkeypatch, _FakeResponse(200, board_payload))

    jobs = ashby.fetch_jobs("runway", company_name="Runway", throttle=False)

    listed = [j for j in board_payload["jobs"] if j.get("isListed") is not False]
    assert len(jobs) == len(listed)
    assert all(isinstance(j, RawJob) for j in jobs)

    first = jobs[0]
    raw_first = board_payload["jobs"][0]
    assert first.source == "ashby"
    assert first.source_id == str(raw_first["id"])
    assert first.title == raw_first["title"].strip()
    assert first.url == raw_first["jobUrl"]
    assert first.company == "Runway"
    # publishedAt is already ISO — passed through unchanged.
    assert first.posted_at == raw_first["publishedAt"]
    # descriptionHtml is real HTML, used as-is.
    assert len(first.raw_jd_html) > 50
    assert "<" in first.raw_jd_html
    # unicode (emoji) titles must survive intact.
    assert isinstance(first.title, str) and first.title


def test_company_name_falls_back_to_slug(monkeypatch, board_payload):
    _patch_get(monkeypatch, _FakeResponse(200, board_payload))
    jobs = ashby.fetch_jobs("runway", throttle=False)
    assert jobs[0].company == "runway"


def test_unlisted_jobs_skipped(monkeypatch):
    payload = {
        "apiVersion": "1",
        "jobs": [
            {"id": "a", "title": "Hidden", "jobUrl": "https://x/a", "isListed": False},
            {"id": "b", "title": "Public", "jobUrl": "https://x/b", "isListed": True},
        ],
    }
    _patch_get(monkeypatch, _FakeResponse(200, payload))

    jobs = ashby.fetch_jobs("x", company_name="X", throttle=False)

    assert len(jobs) == 1
    assert jobs[0].source_id == "b"


def test_404_returns_empty(monkeypatch):
    _patch_get(monkeypatch, _FakeResponse(404))
    assert ashby.fetch_jobs("nope-bad-slug", throttle=False) == []


def test_network_error_returns_empty(monkeypatch):
    _patch_get(monkeypatch, httpx.ConnectError("boom"))
    assert ashby.fetch_jobs("cohere", throttle=False) == []


def test_unexpected_shape_returns_empty(monkeypatch):
    _patch_get(monkeypatch, _FakeResponse(200, ["not", "a", "dict"]))
    assert ashby.fetch_jobs("cohere", throttle=False) == []


def test_skips_incomplete_jobs(monkeypatch):
    payload = {"jobs": [{"id": "a"}, {"id": "b", "title": "Eng", "jobUrl": "https://x/b"}]}
    _patch_get(monkeypatch, _FakeResponse(200, payload))

    jobs = ashby.fetch_jobs("x", company_name="X", throttle=False)

    assert len(jobs) == 1
    assert jobs[0].source_id == "b"
