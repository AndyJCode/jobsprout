"""
agents/outreach/targets.py — persistence for LinkedIn outreach (Phase 4).

The thin DB layer behind the Outreach page. It stores the people Andy decides
to reach out to, the connection note he picks for each, and records when he
manually sends one. It does NOTHING on LinkedIn itself — CLAUDE.md rule 11
("No auto-clicks on LinkedIn. Tool drafts and recommends; user clicks.") means
`mark_sent` only RECORDS a send Andy already made by hand; it never sends.

It reuses the plumbing Phase 1 already built so the safety caps and dedup stay
consistent with the rest of the app:
  * the existing `linkedin_targets` table (data/db.py)
  * the canonical content_hash() used for cover-letter dedup (rule 8)
  * can_send_linkedin_note() / increment_linkedin_count() for the 15/day +
    75/week note caps (rule 6)

Pure DB logic. No network, no LLM, no browser.
"""

from __future__ import annotations

import structlog

from agents.applier.application import content_hash
from data.db import (
    can_send_linkedin_note,
    get_connection,
    increment_linkedin_count,
)

log = structlog.get_logger()


def save_target(profile_url: str, name: str, *, headline: str = "",
                company: str = "") -> int:
    """Insert (or update) one person in linkedin_targets; return their id.

    `profile_url` is the unique key. Re-saving the same person UPDATES their
    name/headline/company but leaves any note, status and sent_at untouched —
    so re-discovering someone Andy already messaged never resets their state.

    Raises ValueError if profile_url or name is blank (both are NOT NULL in the
    schema, and a blank URL would collide on the UNIQUE constraint). The UI
    gates these fields, so this is a defensive backstop.
    """
    profile_url = (profile_url or "").strip()
    name = (name or "").strip()
    if not profile_url:
        raise ValueError("profile_url is required")
    if not name:
        raise ValueError("name is required")
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO linkedin_targets (profile_url, name, headline, company)
               VALUES (?,?,?,?)
               ON CONFLICT(profile_url) DO UPDATE SET
                   name=excluded.name,
                   headline=excluded.headline,
                   company=excluded.company""",
            (profile_url, name, headline.strip(), company.strip()),
        )
        row = conn.execute(
            "SELECT id FROM linkedin_targets WHERE profile_url = ?",
            (profile_url,),
        ).fetchone()
    target_id = int(row["id"])
    log.info("outreach_target_saved", target_id=target_id, name=name,
             company=company)
    return target_id


def is_duplicate_note(text: str, *, exclude_profile_url: str = "") -> bool:
    """True if this exact note text is already stored on another target.

    Mirrors agents.applier.application.is_duplicate_cover_letter — same
    normalized SHA-256 (rule 8). `exclude_profile_url` lets save_note re-save
    the identical note to the SAME person idempotently without tripping on
    itself.
    """
    h = content_hash(text)
    with get_connection() as conn:
        row = conn.execute(
            """SELECT 1 FROM linkedin_targets
               WHERE note_hash = ? AND profile_url != ? LIMIT 1""",
            (h, (exclude_profile_url or "").strip()),
        ).fetchone()
    return row is not None


def save_note(profile_url: str, note_text: str) -> tuple[bool, str]:
    """Attach the connection note Andy chose to an already-saved target.

    Returns (ok, reason). Refuses (ok=False) when:
      * the note is blank,
      * an identical note is already used on a DIFFERENT target (rule 8), or
      * the target hasn't been saved yet (call save_target first).
    Re-saving the same text to the same person is allowed (idempotent).
    """
    profile_url = (profile_url or "").strip()
    note_text = (note_text or "").strip()
    if not note_text:
        return False, "Note is empty"
    if is_duplicate_note(note_text, exclude_profile_url=profile_url):
        return False, "Identical note already used (rule 8: no duplicates)"
    with get_connection() as conn:
        cur = conn.execute(
            "UPDATE linkedin_targets SET generated_note = ?, note_hash = ? "
            "WHERE profile_url = ?",
            (note_text, content_hash(note_text), profile_url),
        )
        if cur.rowcount == 0:
            return False, f"No target saved for {profile_url} (save it first)"
    log.info("outreach_note_saved", profile_url=profile_url,
             chars=len(note_text))
    return True, "OK"


def mark_sent(profile_url: str) -> tuple[bool, str]:
    """Record that Andy MANUALLY sent the connection note, and bump the daily
    note counter. Does NOT touch LinkedIn (rule 11) — it only logs a send he
    already made by hand.

    Gated by can_send_linkedin_note() (rule 6: 15/day, 75/week): if the cap is
    reached it refuses and does not bump the counter. Idempotent — marking an
    already-sent target again is a no-op (no double counting).

    Returns (ok, reason).
    """
    profile_url = (profile_url or "").strip()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM linkedin_targets WHERE profile_url = ?",
            (profile_url,),
        ).fetchone()
    if row is None:
        return False, f"No target saved for {profile_url}"
    if row["status"] == "sent":
        return True, "Already marked as sent"
    ok, reason = can_send_linkedin_note()
    if not ok:
        return False, reason
    with get_connection() as conn:
        conn.execute(
            "UPDATE linkedin_targets SET status = 'sent', "
            "sent_at = datetime('now') WHERE profile_url = ?",
            (profile_url,),
        )
    increment_linkedin_count()
    log.info("outreach_marked_sent", profile_url=profile_url)
    return True, "OK"


def get_target(profile_url: str) -> dict | None:
    """One target by profile_url, or None if not saved."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM linkedin_targets WHERE profile_url = ?",
            ((profile_url or "").strip(),),
        ).fetchone()
    return dict(row) if row else None


def list_targets(status: str = "") -> list[dict]:
    """All targets, newest first (the table has no created_at, so id order).
    Pass `status` ('drafted' / 'sent' / 'accepted' / 'ignored') to filter."""
    q = "SELECT * FROM linkedin_targets"
    params: list = []
    if status:
        q += " WHERE status = ?"
        params.append(status)
    q += " ORDER BY id DESC"
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(q, params).fetchall()]


# Post-send outcomes Andy can record by hand (rule 11 — recording only, never
# touching LinkedIn). 'accepted' = they accepted the connection / replied;
# 'ignored' = no response.
OUTCOME_STATUSES = ("accepted", "ignored")


def set_outcome(profile_url: str, status: str) -> tuple[bool, str]:
    """Record what happened after a note was sent: 'accepted' or 'ignored'.

    Only valid once the target is sent — you can't get a response to a note you
    never sent. Like mark_sent this only RECORDS Andy's manual observation
    (rule 11); it never touches LinkedIn and never moves the daily cap counter
    (that tracks sends, not replies). Switching between accepted and ignored is
    allowed so a misclick can be fixed. Returns (ok, reason).
    """
    profile_url = (profile_url or "").strip()
    status = (status or "").strip().lower()
    if status not in OUTCOME_STATUSES:
        return False, f"Unknown outcome {status!r} (use accepted/ignored)"
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM linkedin_targets WHERE profile_url = ?",
            (profile_url,),
        ).fetchone()
        if row is None:
            return False, f"No target saved for {profile_url}"
        if row["status"] not in ("sent", *OUTCOME_STATUSES):
            return False, "Mark it sent first, then record the outcome"
        conn.execute(
            "UPDATE linkedin_targets SET status = ? WHERE profile_url = ?",
            (status, profile_url),
        )
    log.info("outreach_outcome_set", profile_url=profile_url, status=status)
    return True, "OK"
