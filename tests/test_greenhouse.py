"""
Tests for the Greenhouse scraper.

Uses one recorded API response fixture (tests/fixtures/greenhouse_recidiviz.json,
captured live from boards-api.greenhouse.io, trimmed to 2 jobs) and patches
httpx so no network is touched. Throttling is disabled so tests are instant.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from agents.scout import greenhouse
from agents.scout.models import RawJob

FIXTURE = Path(__file__).parent / "fixtures" / "greenhouse_recidiviz.json"


@pytest.fixture
def board_payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


def _patch_get(monkeypatch, response):
    """Replace greenhouse's httpx.get with a stub returning `response`."""
    def fake_get(url, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(greenhouse.httpx, "get", fake_get)


def test_parses_fixture(monkeypatch, board_payload):
    _patch_get(monkeypatch, _FakeResponse(200, board_payload))

    jobs = greenhouse.fetch_jobs("recidiviz", company_name="Recidiviz", throttle=False)

    assert len(jobs) == len(board_payload["jobs"])
    assert all(isinstance(j, RawJob) for j in jobs)

    first = jobs[0]
    raw_first = board_payload["jobs"][0]
    assert first.source == "greenhouse"
    assert first.source_id == str(raw_first["id"])
    assert first.title == raw_first["title"].strip()
    assert first.url == raw_first["absolute_url"]
    assert first.company == "Recidiviz"
    assert first.location  # non-empty
    # content arrives entity-escaped; we must have unescaped it.
    assert "&lt;" not in first.raw_jd_html
    assert "<" in first.raw_jd_html
    # posted_at prefers first_published when present.
    assert first.posted_at == (
        raw_first.get("first_published") or raw_first.get("updated_at")
    )


def test_company_name_falls_back_to_api(monkeypatch, board_payload):
    _patch_get(monkeypatch, _FakeResponse(200, board_payload))

    jobs = greenhouse.fetch_jobs("recidiviz", throttle=False)  # no name given

    expected = board_payload["jobs"][0].get("company_name") or "recidiviz"
    assert jobs[0].company == expected


def test_404_returns_empty(monkeypatch):
    _patch_get(monkeypatch, _FakeResponse(404))
    assert greenhouse.fetch_jobs("nope-bad-slug", throttle=False) == []


def test_network_error_returns_empty(monkeypatch):
    _patch_get(monkeypatch, httpx.ConnectError("boom"))
    assert greenhouse.fetch_jobs("anthropic", throttle=False) == []


def test_skips_incomplete_jobs(monkeypatch):
    payload = {"jobs": [{"id": 1}, {"id": 2, "title": "Eng", "absolute_url": "https://x/y"}]}
    _patch_get(monkeypatch, _FakeResponse(200, payload))

    jobs = greenhouse.fetch_jobs("x", company_name="X", throttle=False)

    assert len(jobs) == 1
    assert jobs[0].source_id == "2"
