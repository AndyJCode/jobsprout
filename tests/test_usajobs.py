"""Tests for agents.scout.usajobs — federal job search mapping + credential gating.

httpx is mocked; no network. Credentials are injected via env vars.
"""

from __future__ import annotations

from agents.scout import usajobs

SAMPLE = {
    "SearchResult": {
        "SearchResultItems": [
            {
                "MatchedObjectId": "123456",
                "MatchedObjectDescriptor": {
                    "PositionID": "BLS-2026-0042",
                    "PositionTitle": "Economist",
                    "PositionURI": "https://www.usajobs.gov/job/123456",
                    "OrganizationName": "Bureau of Labor Statistics",
                    "DepartmentName": "Department of Labor",
                    "PositionLocationDisplay": "New York, New York",
                    "PositionRemuneration": [
                        {"MinimumRange": "72000", "MaximumRange": "93000",
                         "RateIntervalCode": "Per Year"}
                    ],
                    "PublicationStartDate": "2026-05-01",
                    "QualificationSummary": "Analyze economic data and labor trends.",
                    "UserArea": {"Details": {
                        "JobSummary": "Support BLS economic research.",
                        "MajorDuties": ["Collect and analyze data",
                                        "Build economic models"],
                        "WhoMayApply": {"Name": "United States Citizens"},
                    }},
                },
            }
        ]
    }
}


class FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def _with_creds(monkeypatch):
    monkeypatch.setenv("USAJOBS_EMAIL", "test@example.com")
    monkeypatch.setenv("USAJOBS_API_KEY", "test-key")


def test_search_jobs_parses_items(monkeypatch):
    _with_creds(monkeypatch)
    monkeypatch.setattr(usajobs.httpx, "get",
                        lambda *a, **k: FakeResp(200, SAMPLE))

    jobs = usajobs.search_jobs("Economist", "New York", throttle=False)
    assert len(jobs) == 1
    j = jobs[0]
    assert j.source == "usajobs"
    assert j.source_id == "123456"
    assert j.company == "Bureau of Labor Statistics"
    assert j.title == "Economist"
    assert j.url.endswith("/123456")
    assert j.location == "New York, New York"
    assert j.posted_at == "2026-05-01"
    # JD blob carries the real text the extractor/scorer need.
    assert "Collect and analyze data" in j.raw_jd_html
    assert "Who May Apply: United States Citizens" in j.raw_jd_html
    assert "Salary: $72000 - $93000 Per Year" in j.raw_jd_html


def test_no_credentials_returns_empty(monkeypatch):
    monkeypatch.setattr(usajobs, "_credentials", lambda: (None, None))
    # httpx.get must never be called without creds.
    def _boom(*a, **k):  # pragma: no cover
        raise AssertionError("httpx.get called without credentials")
    monkeypatch.setattr(usajobs.httpx, "get", _boom)
    assert usajobs.search_jobs("Data Analyst", throttle=False) == []


def test_unauthorized_returns_empty(monkeypatch):
    _with_creds(monkeypatch)
    monkeypatch.setattr(usajobs.httpx, "get",
                        lambda *a, **k: FakeResp(401, {}))
    assert usajobs.search_jobs("Data Analyst", throttle=False) == []


def test_has_credentials(monkeypatch):
    monkeypatch.setattr(usajobs, "_credentials", lambda: ("e@x.com", "k"))
    assert usajobs.has_credentials() is True
    monkeypatch.setattr(usajobs, "_credentials", lambda: (None, None))
    assert usajobs.has_credentials() is False
