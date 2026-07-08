"""Tests for the skills-match helper: corpus loading, per-skill detection,
and coverage ratio. The corpus is patched so tests don't depend on
data/resume_facts/*.json on disk."""

from __future__ import annotations

import pytest

import agents.matcher.skills_match as sm


@pytest.fixture(autouse=True)
def fake_corpus(monkeypatch):
    """Patch the corpus to a fixed string. Monkeypatch auto-restores the
    original lru_cached function on teardown — no manual cache_clear
    needed (and it would AttributeError on the plain lambda anyway)."""
    monkeypatch.setattr(
        sm, "_resume_corpus",
        lambda: "python sql tableau dbt mlflow xgboost".lower(),
    )
    yield


def test_skill_matches_case_insensitive_substring():
    out = sm.skill_matches(["Python", "Java", "SQL", "Snowflake"])
    assert out == [("Python", True), ("Java", False),
                   ("SQL", True), ("Snowflake", False)]


def test_skill_matches_handles_empty_and_blanks():
    assert sm.skill_matches([]) == []
    assert sm.skill_matches(["", "  ", "python"]) == [("python", True)]


def test_coverage_ratio_counts_matches():
    have, total = sm.coverage_ratio(["python", "java", "sql"])
    assert have == 2 and total == 3
    have, total = sm.coverage_ratio([])
    assert have == 0 and total == 0


# ── per-variant coverage (attached-resume honesty) ─────────────────


@pytest.fixture
def fake_variants(monkeypatch):
    monkeypatch.setattr(sm, "_variant_corpora", lambda: {
        "Resume_Data_Analyst.pdf": "python sql pandas dashboards",
        "Resume_Marketing_Analytics.pdf": "google analytics seo market research excel",
    })


def test_skill_matches_against_specific_variant(fake_variants):
    out = sm.skill_matches(["SEO", "Python"],
                           variant="Resume_Marketing_Analytics.pdf")
    assert out == [("SEO", True), ("Python", False)]


def test_unknown_variant_falls_back_to_merged(fake_variants):
    out = sm.skill_matches(["python"], variant="Resume_Nope.pdf")
    assert out == [("python", True)]   # merged corpus has it


def test_best_variant_picks_highest_coverage(fake_variants):
    name, hits, total = sm.best_variant(["seo", "market research", "python"])
    assert name == "Resume_Marketing_Analytics.pdf"
    assert hits == 2 and total == 3


def test_best_variant_empty_input(fake_variants):
    assert sm.best_variant([]) == (None, 0, 0)


# ── requirement coverage (Andy's skills found INSIDE requirement phrases) ──


@pytest.fixture
def fake_terms(monkeypatch):
    # Andy's atomic skill vocab; requirement_coverage also adds excel/sql/python.
    monkeypatch.setattr(sm, "andy_skill_vocab",
                        lambda: {"financial modeling": "Financial Modeling",
                                 "pandas": "pandas", "forecasting": "Forecasting"})
    sm._andy_skill_terms.cache_clear()
    yield
    sm._andy_skill_terms.cache_clear()


def test_requirement_coverage_matches_skills_inside_phrases(fake_terms):
    reqs = [
        "Advanced Excel (Power Query, VBA, financial modeling)",   # excel + fin.modeling
        "Python experience (Pandas, PySpark)",                     # python + pandas
        "7-9 years of strategic finance experience",               # no skill named
    ]
    matched, total = sm.requirement_coverage(reqs)
    assert (matched, total) == (2, 3)


def test_requirement_matches_lists_hits(fake_terms):
    out = sm.requirement_matches(["Strong SQL and forecasting skills"])
    req, hits = out[0]
    assert "sql" in hits and "forecasting" in hits


def test_requirement_word_boundary_no_false_hit(fake_terms):
    # 'sql' must not match inside 'PostgreSQL' / 'NoSQL' as a substring.
    matched, total = sm.requirement_coverage(["Experience with PostgreSQL only"])
    assert (matched, total) == (0, 1)
