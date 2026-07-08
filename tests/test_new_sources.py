"""Tests for the NYC Jobs / Workable / SmartRecruiters scrapers.

httpx is mocked from real probe responses; no network.
"""

from __future__ import annotations

from agents.scout import nycjobs, smartrecruiters, workable


class FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


# ── NYC Jobs ───────────────────────────────────────────────────────

NYC_ROW = {
    "job_id": "780346",
    "agency": "DEPT OF HEALTH/MENTAL HYGIENE",
    "business_title": "Public Health Inspector",
    "career_level": "Entry-Level",
    "salary_range_from": "53132",
    "salary_range_to": "61102",
    "salary_frequency": "Annual",
    "work_location": "NYC - All Boroughs",
    "posting_date": "2026-05-12T00:00:00.000",
    "job_description": "Inspect food establishments across the five boroughs.",
    "minimum_qual_requirements": "A baccalaureate degree from an accredited college.",
    "job_category": "Public Safety",
    "posting_type": "External",
}


def test_nycjobs_maps_rows(monkeypatch):
    monkeypatch.setattr(nycjobs.httpx, "get",
                        lambda *a, **k: FakeResp(200, [NYC_ROW]))
    jobs = nycjobs.fetch_jobs()
    assert len(jobs) == 1
    j = jobs[0]
    assert j.source == "nycjobs" and j.source_id == "780346"
    assert j.company == "NYC Dept Of Health/mental Hygiene"
    assert j.url.endswith("/job/780346")
    assert "Salary: $53,132 - $61,102 Annual" in j.raw_jd_html
    assert "Minimum Qualifications" in j.raw_jd_html
    assert "Career Level: Entry-Level" in j.raw_jd_html


def test_nycjobs_failure_returns_empty(monkeypatch):
    def boom(*a, **k):
        raise nycjobs.httpx.ConnectError("down")
    monkeypatch.setattr(nycjobs.httpx, "get", boom)
    assert nycjobs.fetch_jobs() == []


# ── Workable ───────────────────────────────────────────────────────

WK_PAYLOAD = {
    "totalSize": 1,
    "jobs": [{
        "id": "00eecc9e",
        "title": "Business Analyst",
        "state": "published",
        "url": "https://jobs.workable.com/view/x/business-analyst",
        "locations": ["New York, United States"],
        "created": "2026-06-08T12:52:14.247Z",
        "company": {"title": "Neuberger Berman", "website": "https://nb.com"},
        "description": "<p>Analyze client data strategy.</p>",
        "requirementsSection": "Excel and SQL.",
    }],
}


def test_workable_maps_jobs(monkeypatch):
    monkeypatch.setattr(workable.httpx, "get",
                        lambda *a, **k: FakeResp(200, WK_PAYLOAD))
    jobs = workable.search_jobs("business analyst", throttle=False)
    assert len(jobs) == 1
    j = jobs[0]
    assert j.source == "workable" and j.company == "Neuberger Berman"
    assert j.location == "New York, United States"
    assert "Requirements:\nExcel and SQL." in j.raw_jd_html


def test_workable_bad_status_returns_empty(monkeypatch):
    monkeypatch.setattr(workable.httpx, "get",
                        lambda *a, **k: FakeResp(503, {}))
    assert workable.search_jobs("x", throttle=False) == []


# ── SmartRecruiters ────────────────────────────────────────────────

SR_LIST = {
    "totalFound": 3,
    "content": [
        {"id": "1", "name": "Data Analyst",
         "location": {"city": "New York", "region": "NY", "country": "us"},
         "releasedDate": "2026-06-01T00:00:00Z",
         "function": {"label": "Data"}},
        {"id": "2", "name": "Director of Engineering",   # senior -> prefiltered
         "location": {"city": "New York"}},
        {"id": "3", "name": "Marketing Coordinator",
         "location": {"remote": True}},
    ],
}
SR_DETAIL = {
    "jobAd": {"sections": {
        "jobDescription": {"text": "Analyze data."},
        "qualifications": {"text": "Bachelor's degree. Excel, SQL."},
    }},
}


def test_smartrecruiters_prefilters_senior_and_fetches_details(monkeypatch):
    calls = []

    def fake_get_json(url, params=None):
        calls.append(url)
        if url.endswith("/postings"):
            return SR_LIST
        return SR_DETAIL
    monkeypatch.setattr(smartrecruiters, "_get_json", fake_get_json)

    jobs = smartrecruiters.fetch_jobs("AcmeCo", company_name="Acme")
    titles = [j.title for j in jobs]
    assert titles == ["Data Analyst", "Marketing Coordinator"]
    assert all(j.source == "smartrecruiters" and j.company == "Acme"
               for j in jobs)
    assert jobs[0].location == "New York, NY, us"
    assert jobs[1].location == "Remote"
    assert "Excel, SQL." in jobs[0].raw_jd_html
    # 1 list call + 2 detail calls (Director skipped, no wasted request).
    assert len(calls) == 3


def test_smartrecruiters_max_details_caps_requests(monkeypatch):
    def fake_get_json(url, params=None):
        if url.endswith("/postings"):
            return SR_LIST
        return SR_DETAIL
    monkeypatch.setattr(smartrecruiters, "_get_json", fake_get_json)
    jobs = smartrecruiters.fetch_jobs("AcmeCo", max_details=1)
    assert len(jobs) == 1
