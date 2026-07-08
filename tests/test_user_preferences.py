"""Tests for the user-preferences module: load/save round-trip, default
fallback for missing keys, sanitisers, and the live wiring into the SQL
helpers (changing prefs changes senior_title_clause output)."""

from __future__ import annotations

import json

import pytest

import data.user_preferences as up


@pytest.fixture(autouse=True)
def tmp_prefs(monkeypatch, tmp_path):
    """Redirect PREFS_PATH to a tmp file so tests don't touch the real one."""
    monkeypatch.setattr(up, "PREFS_PATH", tmp_path / "prefs.json")
    yield


def test_first_load_seeds_defaults_and_writes_file():
    assert not up.PREFS_PATH.exists()
    prefs = up.load_preferences()
    assert up.PREFS_PATH.exists()
    assert prefs["location_buckets"] == up.DEFAULTS["location_buckets"]
    assert prefs["senior_keywords"] == up.DEFAULTS["senior_keywords"]
    assert prefs["max_years_experience"] is None
    assert prefs["employment_types"] == []


def test_partial_file_falls_back_to_defaults_for_missing_keys():
    up.PREFS_PATH.write_text(
        json.dumps({"senior_keywords": ["foo", "bar"]}), encoding="utf-8")
    prefs = up.load_preferences()
    assert prefs["senior_keywords"] == ["foo", "bar"]
    # Missing keys still come from DEFAULTS.
    assert prefs["junior_keywords"] == up.DEFAULTS["junior_keywords"]
    assert prefs["location_buckets"] == up.DEFAULTS["location_buckets"]


def test_save_then_load_round_trip():
    up.save_preferences({
        "location_buckets": {"LA": ["los angeles", "la"]},
        "senior_keywords": ["vp"],
        "junior_keywords": ["new grad"],
        "max_years_experience": 2,
        "employment_types": ["full-time", "internship"],
    })
    assert up.location_buckets() == {"LA": ["los angeles", "la"]}
    assert up.senior_keywords() == ["vp"]
    assert up.junior_keywords() == ["new grad"]
    assert up.max_years_experience() == 2
    assert up.employment_types() == ["full-time", "internship"]


def test_sanitise_keyword_list_dedups_and_lowercases():
    text = "Senior\n\nstaff\nSENIOR\n  manager  \n\n"
    assert up.sanitise_keyword_list(text) == ["senior", "staff", "manager"]


def test_sanitise_location_buckets_from_editor_rows():
    rows = [
        {"Bucket": "NYC", "Keywords": "New York, NYC"},
        {"Bucket": "", "Keywords": "ignored"},          # missing bucket
        {"Bucket": "London", "Keywords": ""},            # empty keywords
        {"Bucket": "Remote", "Keywords": "remote, wfh"},
    ]
    assert up.sanitise_location_buckets(rows) == {
        "NYC":    ["new york", "nyc"],
        "Remote": ["remote", "wfh"],
    }


def test_db_helpers_pick_up_prefs_live():
    """senior_title_clause / location_where_clause read prefs every call,
    so editing the prefs file flips the generated SQL."""
    from data.db import (location_where_clause, senior_title_clause,
                         junior_title_clause)

    up.save_preferences({**up.DEFAULTS, "senior_keywords": ["vp_unique"]})
    sql = senior_title_clause(exclude=True)
    assert "vp_unique" in sql and "senior" not in sql  # only the new keyword

    up.save_preferences({
        **up.DEFAULTS,
        "location_buckets": {"LA": ["los angeles"]},
    })
    loc_sql = location_where_clause(["LA"])
    assert "los angeles" in loc_sql.lower()
    # Bucket not in prefs -> empty fragment.
    assert location_where_clause(["NYC"]) == ""

    # And junior_title_clause still sees its own prefs.
    up.save_preferences({**up.DEFAULTS, "junior_keywords": ["new_grad_unique"]})
    j_sql = junior_title_clause(include_only=True)
    assert "new_grad_unique" in j_sql
