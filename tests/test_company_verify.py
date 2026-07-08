"""Tests for agents.matcher.company_verify — employer corroboration +
business-index lookup. Network + targets file are mocked."""

from __future__ import annotations

import pytest

import agents.matcher.company_verify as cv


@pytest.fixture(autouse=True)
def fake_targets(monkeypatch, tmp_path):
    p = tmp_path / "targets.json"
    p.write_text(
        '{"buckets": {"b": [{"name": "Datadog"}, {"name": "Justworks, Inc."}]}}',
        encoding="utf-8")
    monkeypatch.setattr(cv, "TARGETS_PATH", p)
    monkeypatch.setattr(cv, "CACHE_PATH", tmp_path / "cache.json")
    cv.reset_cache()
    yield
    cv.reset_cache()


def test_norm_strips_legal_suffixes():
    assert cv.normalize_company("Datadog, Inc.") == "datadog"
    assert cv.normalize_company("  JUSTWORKS LLC ") == "justworks"


def test_known_company_from_targets():
    assert cv.is_known_company("datadog")
    assert cv.is_known_company("Justworks Inc")     # suffix-insensitive
    assert not cv.is_known_company("Totally Unknown Co")


def test_known_company_via_extra_set():
    extra = frozenset({cv.normalize_company("Neuberger Berman")})
    assert cv.is_known_company("Neuberger Berman LLC", extra=extra)
    assert not cv.is_known_company("Neuberger Berman LLC")


class FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else []

    def json(self):
        return self._payload


def test_index_lookup_found_and_cached(monkeypatch):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return FakeResp(200, [{"name": "Datadog", "domain": "datadoghq.com"}])
    monkeypatch.setattr(cv.httpx, "get", fake_get)

    r1 = cv.lookup_business_index("Datadog")
    assert r1 == {"found": True, "domain": "datadoghq.com"}
    r2 = cv.lookup_business_index("Datadog, Inc.")   # same normalized name
    assert r2 == r1
    assert len(calls) == 1                            # second hit from cache


def test_index_lookup_no_match(monkeypatch):
    monkeypatch.setattr(cv.httpx, "get", lambda *a, **k: FakeResp(200, []))
    assert cv.lookup_business_index("Fake Scam Co 91x") == {
        "found": False, "domain": None}


def test_index_lookup_failure_returns_none(monkeypatch):
    def boom(*a, **k):
        raise cv.httpx.ConnectError("offline")
    monkeypatch.setattr(cv.httpx, "get", boom)
    assert cv.lookup_business_index("Datadog") is None   # unknown, not suspicious
