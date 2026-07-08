"""Tests for agents.scout.smartrecruiters — title prefilter, US/remote location
filter, and JD assembly.

``_get_json`` is patched so there is no network and no throttle sleep (the 3s
gap lives inside the real ``_get_json``).
"""

from __future__ import annotations

from agents.scout import smartrecruiters as sr

# One list page with three postings: a keepable NYC role, a senior role the
# title filter drops, and an international role the location filter drops.
_LIST = {
    "totalFound": 3,
    "content": [
        {"id": "1", "name": "Data Analyst",
         "location": {"city": "New York", "region": "NY", "country": "us"}},
        {"id": "2", "name": "Senior Staff Architect",          # title-skipped
         "location": {"city": "New York", "region": "NY", "country": "us"}},
        {"id": "3", "name": "Data Scientist",                  # intl-skipped
         "location": {"city": "London", "country": "gb"}},
    ],
}

_DETAIL = {
    "jobAd": {"sections": {
        "jobDescription": {"text": "Build dashboards and analyze data."},
        "qualifications": {"text": "SQL, Python, Excel."},
    }}
}


def _fake_get_json(url, params=None):
    # LIST_API ends in /postings; DETAIL_API ends in /postings/{id}.
    return _LIST if url.endswith("/postings") else _DETAIL


def test_fetch_jobs_filters_senior_and_international(monkeypatch):
    monkeypatch.setattr(sr, "_get_json", _fake_get_json)
    jobs = sr.fetch_jobs("Acme", company_name="Acme")

    # Only the NYC, non-senior posting survives both filters.
    assert len(jobs) == 1
    j = jobs[0]
    assert j.source == "smartrecruiters"
    assert j.source_id == "1"
    assert j.company == "Acme"
    assert j.title == "Data Analyst"
    assert j.location == "New York, NY, us"
    assert "Build dashboards" in j.raw_jd_html
    assert "SQL, Python, Excel" in j.raw_jd_html


def test_is_us_based():
    assert sr._is_us_based({"location": {"country": "us"}})
    assert sr._is_us_based({"location": {"remote": True, "country": "us"}})  # US-remote
    assert sr._is_us_based({"location": {"country": "United States"}})
    assert sr._is_us_based({"location": {"country": ""}})        # unknown -> keep
    assert sr._is_us_based({})                                   # no location -> keep
    assert not sr._is_us_based({"location": {"country": "gb"}})
    assert not sr._is_us_based({"location": {"city": "Riyadh", "country": "sa"}})
    # Regression: 'remote' must NOT override a non-US country (Experian's
    # remote postings are mostly Brazil/LATAM).
    assert not sr._is_us_based({"location": {"remote": True, "country": "br"}})
    assert not sr._is_us_based({"location": {"remote": True, "country": "cr"}})
