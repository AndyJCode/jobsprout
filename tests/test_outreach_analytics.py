"""Tests for agents.outreach.analytics.outreach_funnel (Phase 5).

Pure functions over a {status: count} dict — no DB, no fixtures.
"""

from __future__ import annotations

from agents.outreach.analytics import OutreachFunnel, outreach_funnel


def test_empty_all_zero():
    assert outreach_funnel({}) == OutreachFunnel(0, 0, 0, 0, 0, 0.0)


def test_typical_acceptance_rate():
    # 8 sent: 2 still awaiting, 4 accepted, 2 ignored. 3 drafts not sent.
    f = outreach_funnel({"drafted": 3, "sent": 2, "accepted": 4, "ignored": 2})
    assert f.drafted == 3
    assert f.sent == 8               # sent + accepted + ignored
    assert f.awaiting == 2
    assert f.accepted == 4
    assert f.ignored == 2
    assert f.acceptance_rate == 50.0


def test_accepted_and_ignored_imply_sent():
    f = outreach_funnel({"accepted": 1, "ignored": 1})
    assert f.sent == 2
    assert f.awaiting == 0


def test_drafts_only_no_divide_by_zero():
    f = outreach_funnel({"drafted": 5})
    assert f.sent == 0
    assert f.acceptance_rate == 0.0


def test_case_insensitive_and_none_safe():
    f = outreach_funnel({"Sent": 2, "ACCEPTED": None})
    assert f.sent == 2               # ACCEPTED None -> 0, awaiting 2
    assert f.accepted == 0


def test_rate_rounds_to_one_decimal():
    # 1 accepted of 3 sent -> 33.333...% -> 33.3
    f = outreach_funnel({"sent": 2, "accepted": 1})
    assert f.sent == 3
    assert f.acceptance_rate == 33.3
