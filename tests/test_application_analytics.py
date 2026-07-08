"""Tests for agents.applier.analytics.application_funnel (Phase 5).

Pure functions over a {status: count} dict — no DB, no fixtures needed.
"""

from __future__ import annotations

from agents.applier.analytics import (
    Funnel,
    application_funnel,
    funnel_by_resume,
)


def test_empty_counts_all_zero():
    assert application_funnel({}) == Funnel(0, 0, 0, 0, 0, 0.0, 0.0, 0.0)


def test_typical_funnel_rates():
    # 10 filed: 5 awaiting, 2 interviewing, 1 offer, 2 rejected.
    f = application_funnel(
        {"submitted": 5, "interview": 2, "offer": 1, "rejected": 2})
    assert f.sent == 10
    assert f.responded == 5          # interview + offer + rejected
    assert f.interviewed == 3        # interview + offer
    assert f.offers == 1
    assert f.response_rate == 50.0
    assert f.interview_rate == 30.0
    assert f.offer_rate == 10.0


def test_draft_ready_not_counted_as_sent():
    f = application_funnel({"draft": 3, "ready": 2, "submitted": 5})
    assert f.not_sent == 5
    assert f.sent == 5
    assert f.response_rate == 0.0    # nobody has responded yet


def test_withdrawn_is_sent_but_not_a_response():
    f = application_funnel({"submitted": 3, "withdrawn": 1})
    assert f.sent == 4
    assert f.responded == 0
    assert f.response_rate == 0.0


def test_zero_sent_no_divide_by_zero():
    f = application_funnel({"draft": 4})
    assert f.sent == 0
    assert (f.response_rate, f.interview_rate, f.offer_rate) == (0.0, 0.0, 0.0)


def test_status_keys_case_insensitive():
    f = application_funnel({"Submitted": 2, "OFFER": 1, "Interview": 1})
    assert f.sent == 4
    assert f.interviewed == 2        # interview + offer
    assert f.offers == 1


def test_rate_rounds_to_one_decimal():
    # 1 offer out of 3 sent = 33.333...% -> 33.3
    f = application_funnel({"submitted": 2, "offer": 1})
    assert f.sent == 3
    assert f.offer_rate == 33.3


def test_unknown_status_ignored_and_none_safe():
    f = application_funnel({"submitted": 2, "ghosted": 5, "offer": None})
    assert f.sent == 2               # 'ghosted' ignored, offer None -> 0
    assert f.offers == 0


def test_funnel_by_resume_splits_and_rates_each():
    by_resume = funnel_by_resume({
        "Resume_A.pdf": {"submitted": 1, "offer": 1},   # 2 sent, 1 offer
        "Resume_B.pdf": {"submitted": 4},               # 4 sent, no response
    })
    assert set(by_resume) == {"Resume_A.pdf", "Resume_B.pdf"}
    assert by_resume["Resume_A.pdf"].offer_rate == 50.0
    assert by_resume["Resume_B.pdf"].response_rate == 0.0


def test_funnel_by_resume_omits_resumes_with_nothing_sent():
    by_resume = funnel_by_resume({
        "Resume_A.pdf": {"submitted": 2},
        "Resume_Draft.pdf": {"draft": 3},               # nothing sent yet
    })
    assert set(by_resume) == {"Resume_A.pdf"}           # draft-only dropped
