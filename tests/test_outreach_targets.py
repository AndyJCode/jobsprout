"""Tests for agents.outreach.targets — the thin DB layer behind the Outreach
page (Phase 4 Step 4).

Pure DB logic, so every test runs against a fresh throwaway SQLite file. The
`tmp_db` fixture mirrors test_quick_add.py: it monkeypatches db.DB_PATH to a
temp file and calls init_db(). Because get_connection() reads DB_PATH at call
time, the functions imported into targets.py pick up the temp DB too.

We exercise the REAL content_hash and the REAL cap helpers (can_send_linkedin_
note / increment_linkedin_count) so the rule-8 dedup and rule-6 caps are tested
end-to-end, not mocked.
"""

from __future__ import annotations

import pytest

import agents.outreach.targets as targets
import data.db as db
from agents.applier.application import content_hash

URL_A = "https://www.linkedin.com/in/jordan-lee"
URL_B = "https://www.linkedin.com/in/sam-rivera"


@pytest.fixture
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "outreach.db")
    db.init_db()
    yield


# ── save_target ────────────────────────────────────────────────────


def test_save_target_inserts_and_returns_id(tmp_db):
    tid = targets.save_target(URL_A, "Jordan Lee", headline="Data Analyst",
                              company="Stripe")
    assert isinstance(tid, int) and tid > 0
    row = targets.get_target(URL_A)
    assert row is not None
    assert row["name"] == "Jordan Lee"
    assert row["headline"] == "Data Analyst"
    assert row["company"] == "Stripe"
    assert row["status"] == "drafted"      # schema default
    assert row["generated_note"] is None
    assert row["sent_at"] is None


def test_save_target_strips_whitespace(tmp_db):
    tid = targets.save_target("  " + URL_A + "  ", "  Jordan Lee  ",
                              headline="  Analyst  ", company="  Stripe  ")
    # The stored row uses the trimmed URL as its key.
    row = targets.get_target(URL_A)
    assert row is not None and row["id"] == tid
    assert row["name"] == "Jordan Lee"
    assert row["headline"] == "Analyst"
    assert row["company"] == "Stripe"


def test_save_target_upsert_preserves_note_status_sent_at(tmp_db):
    # First save, attach a note, then record a manual send.
    targets.save_target(URL_A, "Jordan Lee", headline="Analyst",
                        company="Stripe")
    assert targets.save_note(URL_A, "I am eager to connect.") == (True, "OK")
    assert targets.mark_sent(URL_A)[0] is True
    before = targets.get_target(URL_A)
    assert before["status"] == "sent" and before["sent_at"] is not None

    # Re-saving the same person updates their profile fields but must NOT
    # reset the note / status / sent_at (re-discovery never wipes state).
    same_id = targets.save_target(URL_A, "Jordan Lee", headline="Senior Analyst",
                                  company="Stripe Inc")
    after = targets.get_target(URL_A)
    assert same_id == before["id"]                 # same row, not a new one
    assert after["headline"] == "Senior Analyst"   # profile fields updated
    assert after["company"] == "Stripe Inc"
    assert after["generated_note"] == "I am eager to connect."  # note kept
    assert after["note_hash"] == before["note_hash"]
    assert after["status"] == "sent"               # send state kept
    assert after["sent_at"] == before["sent_at"]


def test_save_target_blank_url_raises(tmp_db):
    with pytest.raises(ValueError):
        targets.save_target("   ", "Jordan Lee")


def test_save_target_blank_name_raises(tmp_db):
    with pytest.raises(ValueError):
        targets.save_target(URL_A, "   ")


# ── save_note (rule 8 dedup) ───────────────────────────────────────


def test_save_note_attaches_text_and_canonical_hash(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    note = "I believe in your team's mission and I am eager to connect."
    ok, reason = targets.save_note(URL_A, note)
    assert (ok, reason) == (True, "OK")
    row = targets.get_target(URL_A)
    assert row["generated_note"] == note
    assert row["note_hash"] == content_hash(note)   # canonical rule-8 hash


def test_save_note_empty_rejected(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    assert targets.save_note(URL_A, "   ") == (False, "Note is empty")


def test_save_note_unknown_target_rejected(tmp_db):
    ok, reason = targets.save_note(URL_A, "I am eager to connect.")
    assert ok is False
    assert "No target saved" in reason


def test_save_note_blocks_identical_across_different_targets(tmp_db):
    note = "I am eager to connect and learn from your data team."
    targets.save_target(URL_A, "Jordan Lee")
    targets.save_target(URL_B, "Sam Rivera")
    assert targets.save_note(URL_A, note) == (True, "OK")
    ok, reason = targets.save_note(URL_B, note)        # same text, other person
    assert ok is False
    assert "rule 8" in reason.lower()


def test_save_note_idempotent_for_same_target(tmp_db):
    note = "I am eager to connect and learn from your data team."
    targets.save_target(URL_A, "Jordan Lee")
    assert targets.save_note(URL_A, note) == (True, "OK")
    # Re-saving the SAME text to the SAME person must not trip the dedup guard.
    assert targets.save_note(URL_A, note) == (True, "OK")


# ── mark_sent (rule 6 caps + rule 11 record-only) ──────────────────


def test_mark_sent_sets_status_and_bumps_counter(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    assert db.get_today_counts()["linkedin_notes"] == 0   # nothing sent yet
    ok, reason = targets.mark_sent(URL_A)
    assert (ok, reason) == (True, "OK")
    row = targets.get_target(URL_A)
    assert row["status"] == "sent" and row["sent_at"] is not None
    assert db.get_today_counts()["linkedin_notes"] == 1


def test_mark_sent_idempotent_no_double_count(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    assert targets.mark_sent(URL_A) == (True, "OK")
    assert targets.mark_sent(URL_A) == (True, "Already marked as sent")
    # Second call must not bump the daily counter again.
    assert db.get_today_counts()["linkedin_notes"] == 1


def test_mark_sent_respects_daily_cap(tmp_db):
    # Fill today's note budget right up to the 15/day cap (rule 6).
    for _ in range(db.MAX_LINKEDIN_NOTES_PER_DAY):
        db.increment_linkedin_count()
    targets.save_target(URL_A, "Jordan Lee")
    ok, reason = targets.mark_sent(URL_A)
    assert ok is False
    assert reason == f"Daily cap reached ({db.MAX_LINKEDIN_NOTES_PER_DAY}/day)"
    # Refused -> status stays 'drafted' and the counter does not move past 15.
    assert targets.get_target(URL_A)["status"] == "drafted"
    assert db.get_today_counts()["linkedin_notes"] == db.MAX_LINKEDIN_NOTES_PER_DAY


def test_mark_sent_unknown_target_rejected(tmp_db):
    ok, reason = targets.mark_sent(URL_A)
    assert ok is False
    assert "No target saved" in reason


# ── list_targets ───────────────────────────────────────────────────


def test_list_targets_newest_first_and_status_filter(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    targets.save_target(URL_B, "Sam Rivera")
    targets.save_target("https://www.linkedin.com/in/pat-kim", "Pat Kim")

    rows = targets.list_targets()
    assert [r["name"] for r in rows] == ["Pat Kim", "Sam Rivera", "Jordan Lee"]

    targets.mark_sent(URL_B)
    sent = targets.list_targets(status="sent")
    assert [r["name"] for r in sent] == ["Sam Rivera"]
    drafted = targets.list_targets(status="drafted")
    assert {r["name"] for r in drafted} == {"Jordan Lee", "Pat Kim"}


# ── set_outcome (response tracking, rule 11 record-only) ───────────


def test_set_outcome_records_accepted_after_sent(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    assert targets.mark_sent(URL_A)[0] is True
    assert targets.set_outcome(URL_A, "accepted") == (True, "OK")
    assert targets.get_target(URL_A)["status"] == "accepted"


def test_set_outcome_ignored_then_switch_back(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    targets.mark_sent(URL_A)
    assert targets.set_outcome(URL_A, "ignored") == (True, "OK")
    assert targets.get_target(URL_A)["status"] == "ignored"
    # A misclick can be corrected — switching between outcomes is allowed.
    assert targets.set_outcome(URL_A, "accepted") == (True, "OK")
    assert targets.get_target(URL_A)["status"] == "accepted"


def test_set_outcome_requires_sent_first(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")          # still 'drafted'
    ok, reason = targets.set_outcome(URL_A, "accepted")
    assert ok is False
    assert "sent first" in reason.lower()
    assert targets.get_target(URL_A)["status"] == "drafted"


def test_set_outcome_unknown_status_rejected(tmp_db):
    targets.save_target(URL_A, "Jordan Lee")
    targets.mark_sent(URL_A)
    ok, reason = targets.set_outcome(URL_A, "maybe")
    assert ok is False
    assert "unknown outcome" in reason.lower()


def test_set_outcome_unknown_target_rejected(tmp_db):
    ok, reason = targets.set_outcome(URL_A, "accepted")
    assert ok is False
    assert "no target saved" in reason.lower()


def test_set_outcome_does_not_bump_note_counter(tmp_db):
    # Recording a reply is not a send — the daily cap counter must not move.
    targets.save_target(URL_A, "Jordan Lee")
    targets.mark_sent(URL_A)
    assert db.get_today_counts()["linkedin_notes"] == 1
    targets.set_outcome(URL_A, "accepted")
    assert db.get_today_counts()["linkedin_notes"] == 1
