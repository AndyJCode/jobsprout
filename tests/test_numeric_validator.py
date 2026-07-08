"""
Tests for the numeric anti-hallucination validator.

Includes the PHASE_1_PLAN checkpoint:
  - reject "ROC-AUC of 0.95" when the source only has 0.8551
  - accept qualitative "strong performance" framing
Pure logic — no mocks needed.
"""

from __future__ import annotations

from agents.writer.numeric_validator import (
    collect_allowed,
    load_corpus_numbers,
    validate_numbers,
)


# ---- collect_allowed ----------------------------------------------

def test_collect_allowed_walks_everything():
    obj = {
        "summary": "Served 1,000+ customers, GPA 3.107",
        "metrics": {"F1 Score": 0.65, "ROC-AUC": 0.79},
        "projects": [{"name": "X", "metrics": {"roc_auc": "0.8551"}}],
        "flag": True,  # bool must be ignored
    }
    nums = collect_allowed(obj)
    assert 1000.0 in nums
    assert 3.107 in nums
    assert 0.65 in nums and 0.79 in nums
    assert 0.8551 in nums
    assert 1.0 not in nums  # the True bool didn't leak in as 1


# ---- qualitative always passes ------------------------------------

def test_qualitative_framing_passes():
    draft = "I delivered strong performance and significant, measurable impact."
    passed, violations = validate_numbers(draft, allowed={0.8551})
    assert passed is True
    assert violations == []


# ---- the plan checkpoint ------------------------------------------

def test_checkpoint_rejects_invented_metric():
    draft = "My model achieved an ROC-AUC of 0.95 on the test set."
    passed, violations = validate_numbers(draft, allowed={0.8551})
    assert passed is False
    assert len(violations) == 1
    assert violations[0].value == "0.95"
    assert violations[0].normalized == 0.95


def test_checkpoint_real_corpus():
    # Against the actual repo_facts/resume_facts corpus.
    corpus = load_corpus_numbers()
    assert 0.8551 in corpus  # from diabetes-prediction-model.json

    ok, _ = validate_numbers("ROC-AUC of 0.8551", corpus)
    assert ok is True

    bad, viols = validate_numbers("ROC-AUC of 0.95", corpus)
    assert bad is False
    assert any(v.value == "0.95" for v in viols)


# ---- rounding tolerance -------------------------------------------

def test_legitimate_rounding_accepted():
    # 0.8551 -> "0.86" at 2 dp is a faithful rounding, not invention.
    ok, _ = validate_numbers("roughly 0.86 ROC-AUC", allowed={0.8551})
    assert ok is True


def test_overstated_rounding_rejected():
    ok, viols = validate_numbers("an ROC-AUC of 0.90", allowed={0.8551})
    # 0.8551 does NOT round to 0.90 at 2 dp -> violation
    assert ok is False
    assert viols[0].value == "0.90"


# ---- exact / integer / multi --------------------------------------

def test_exact_integer_with_separators_passes():
    ok, _ = validate_numbers("served 1,000+ customers", allowed={1000.0})
    assert ok is True


def test_invented_years_experience_flagged():
    ok, viols = validate_numbers(
        "I bring 5 years of experience.", allowed={0.65, 0.79}
    )
    assert ok is False
    assert viols[0].value == "5"


def test_multiple_violations_all_reported():
    draft = "Hit 0.99 accuracy across 12 projects in 8 months."
    passed, violations = validate_numbers(draft, allowed={0.65})
    assert passed is False
    assert {v.value for v in violations} == {"0.99", "12", "8"}


def test_violation_carries_context():
    _, viols = validate_numbers("we reached 0.95 there", allowed={0.10})
    assert "0.95" in viols[0].context
