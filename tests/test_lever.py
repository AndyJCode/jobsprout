"""
Tests for the Lever scraper.

Uses a recorded API response fixture (tests/fixtures/lever_spotify.json,
captured live from api.lever.co, trimmed to 2 postings) and patches httpx
so no network is touched. Throttling is disabled so tests are instant.
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path

import httpx
import pytest

from agents.scout import lever
from agents.scout.models import RawJob

FIXTURE = Path(__file__).parent / "fixtures" / "lever_spotify.json"


@pytest.fixture
def postings_payload() -> list:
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
    monkeypatch.setattr(lever.httpx, "get", fake_get)


def test_parses_fixture(monkeypatch, postings_payload):
    _patch_get(monkeypatch, _FakeResponse(200, postings_payload))

    jobs = lever.fetch_jobs("spotify", company_name="Spotify", throttle=False)

    assert len(jobs) == len(postings_payload)
    assert all(isinstance(j, RawJob) for j in jobs)

    first = jobs[0]
    raw_first = postings_payload[0]
    assert first.source == "lever"
    assert first.source_id == str(raw_first["id"])
    assert first.title == raw_first["text"].strip()
    assert first.url == raw_first["hostedUrl"]
    assert first.company == "Spotify"
    assert first.location == raw_first["categories"]["location"]
    # createdAt (epoch ms) must become an ISO UTC string.
    expected = datetime.fromtimestamp(
        raw_first["createdAt"] / 1000, tz=UTC
    ).isoformat()
    assert first.posted_at == expected
    # JD reassembled from description + lists + additional.
    assert len(first.raw_jd_html) > 50
    assert "<" in first.raw_jd_html


def test_company_name_falls_back_to_slug(monkeypatch, postings_payload):
    _patch_get(monkeypatch, _FakeResponse(200, postings_payload))
    jobs = lever.fetch_jobs("spotify", throttle=False)  # no name
    assert jobs[0].company == "spotify"


def test_404_returns_empty(monkeypatch):
    _patch_get(monkeypatch, _FakeResponse(404))
    assert lever.fetch_jobs("nope-bad-slug", throttle=False) == []


def test_network_error_returns_empty(monkeypatch):
    _patch_get(monkeypatch, httpx.ConnectError("boom"))
    assert lever.fetch_jobs("spotify", throttle=False) == []


def test_non_list_shape_returns_empty(monkeypatch):
    # Lever should always return an array; a dict means something is wrong.
    _patch_get(monkeypatch, _FakeResponse(200, {"unexpected": "object"}))
    assert lever.fetch_jobs("spotify", throttle=False) == []


def test_skips_incomplete_postings(monkeypatch):
    payload = [
        {"id": "a"},  # missing text + url -> skipped
        {"id": "b", "text": "Engineer", "hostedUrl": "https://jobs.lever.co/x/b"},
    ]
    _patch_get(monkeypatch, _FakeResponse(200, payload))

    jobs = lever.fetch_jobs("x", company_name="X", throttle=False)

    assert len(jobs) == 1
    assert jobs[0].source_id == "b"
