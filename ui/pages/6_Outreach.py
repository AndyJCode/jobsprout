"""
Phase 4 — LinkedIn Outreach (Streamlit page).

The manual-click outreach workflow, end to end:
  1. Pick a target company (from your scored jobs, or type any name).
  2. Open ready-made LinkedIn People-search links in YOUR logged-in browser
     and decide who is worth reaching out to.
  3. Paste one person back, draft three connection notes in your voice, edit,
     and save the one you'll send.
  4. After you send it BY HAND on LinkedIn, mark it sent here so the daily cap
     counter stays honest.

JobSprout never clicks, connects, or sends on LinkedIn (CLAUDE.md rule 11).
Every link opens in your own browser; "Mark as sent" only RECORDS a send you
already made. Because it opens your real, logged-in browser, run this UI on
your own machine:

    uv run streamlit run ui/app.py      (this is the 6th page)
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

# pages/ live one level deeper than app.py, so go up three to the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from agents.extractor.extract import clean_html  # noqa: E402
from agents.outreach.discovery import (  # noqa: E402
    DEFAULT_ROLE_KEYWORDS,
    build_people_links,
)
from agents.outreach.notes import MAX_NOTE_CHARS, draft_notes_sync  # noqa: E402
from agents.outreach.analytics import outreach_funnel  # noqa: E402
from agents.outreach.targets import (  # noqa: E402
    list_targets,
    mark_sent,
    save_note,
    save_target,
    set_outcome,
)
from agents.writer.queue_widget import render_queue_sidebar  # noqa: E402
from data.db import (  # noqa: E402
    can_send_linkedin_note,
    get_connection,
    get_today_counts,
    get_week_counts,
    outreach_status_counts,
)

# Notes are grounded in ONE résumé's facts (rule 4). Same list app.py uses,
# minus the "All" sentinel — a note needs a single concrete fact set.
RESUME_CHOICES = [
    "Resume_Data_Analyst.pdf",
    "Resume_AI_Engineer.pdf",
    "Resume_Business_Analyst.pdf",
    "Resume_Finance.pdf",
    "Resume_generic.pdf",
]

# CLAUDE.md quality gate — "Before drafting any LinkedIn note". All three must
# be confirmed before the Draft button turns on.
PRE_DRAFT_CHECKLIST = [
    "I'd actually want to know this person professionally",
    "Their role is relevant to my search",
    "My LinkedIn profile is presentable",
]

st.set_page_config(page_title="JobSprout · Outreach", page_icon="🤝",
                   layout="wide")
render_queue_sidebar()
st.title("🤝 LinkedIn Outreach")
st.caption(
    "Discover people at your target companies, draft connection notes in your "
    "voice, then copy-paste-connect yourself. JobSprout never clicks or sends "
    "on LinkedIn — it drafts and recommends; you click (rule 11).")

# Daily / weekly note budget (rule 6: 15/day, 75/week).
_today, _week = get_today_counts(), get_week_counts()
st.caption(
    f"Connection notes today: **{_today['linkedin_notes']}/15** · "
    f"this week: **{_week['linkedin_notes']}/75**")

# Response analytics (Phase 5) — of the notes sent by hand, how many drew a
# reply. Acceptance rate is over notes actually sent (drafts excluded).
_outreach = outreach_funnel(outreach_status_counts())
if _outreach.sent:
    st.caption(
        f"📬 Sent **{_outreach.sent}** · accepted **{_outreach.accepted}** "
        f"(**{_outreach.acceptance_rate:.0f}%** acceptance) · "
        f"awaiting **{_outreach.awaiting}**")


# ── data helpers ───────────────────────────────────────────────────


def load_scored_jobs(limit: int = 100) -> list[dict]:
    """Scored, non-expired jobs (best fit first) to ground the notes."""
    q = ("SELECT id, company, title, fit_score FROM jobs "
         "WHERE fit_score IS NOT NULL AND status != 'expired' "
         "ORDER BY fit_score DESC LIMIT ?")
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(q, (limit,)).fetchall()]


def jd_excerpt_for_job(job_id: int | None) -> str:
    """Plain-text JD for one job (or '' if none). The note drafter only uses
    the first ~800 chars, but we hand it the cleaned body and let it trim."""
    if not job_id:
        return ""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT raw_jd_html FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
    return clean_html(row["raw_jd_html"] or "") if row else ""


# ── 1 · pick a target company ──────────────────────────────────────

st.subheader("1 · Pick a target company")
_jobs = load_scored_jobs()
_options: list[dict | None] = [None, *_jobs]


def _fmt_company(i: int) -> str:
    j = _options[i]
    if j is None:
        return "— type a company manually below —"
    return f"{j['company']} — {j['title']}  ({(j['fit_score'] or 0) * 100:.0f}%)"


_sel_idx = st.selectbox(
    "Ground the notes in a scored job (recommended)",
    range(len(_options)), format_func=_fmt_company, key="outreach_job_idx",
    help="Picking a scored job pulls in the role title + JD so the drafted "
         "notes are better grounded. Or skip it and type any company below.")
_sel_job = _options[_sel_idx]

_manual_company = st.text_input(
    "…or type any company name", key="outreach_manual_company",
    placeholder="Stripe",
    help="Use this for a company not in your dashboard. A typed name here "
         "takes priority over the job picker (but without a JD to ground on).")

# Resolve what we'll actually draft against. A typed company wins, but then we
# have no title/JD; picking a scored job gives all three.
if _manual_company.strip():
    company, title, job_id = _manual_company.strip(), "", None
elif _sel_job is not None:
    company, title, job_id = _sel_job["company"], _sel_job["title"], _sel_job["id"]
else:
    company, title, job_id = "", "", None

if not company:
    st.info("Pick a scored job above or type a company name to begin.")
    st.stop()


# ── 2 · discovery deep-links ───────────────────────────────────────

st.subheader(f"2 · Find people at {company}")
st.caption(
    "These open LinkedIn People search in your logged-in browser — you decide "
    "who's worth reaching out to. Heads up: LinkedIn limits logged-in guests "
    "to ~50 profile views/day (rule 10), so browse deliberately.")
_links = build_people_links(company, DEFAULT_ROLE_KEYWORDS)
if not _links:
    st.caption("No links to build for this company.")
else:
    _lcols = st.columns(2)
    for _i, _link in enumerate(_links):
        _lcols[_i % 2].link_button(_link.label, _link.url, width="stretch")


# ── 3 · draft a connection note ────────────────────────────────────

st.subheader("3 · Draft a connection note")
st.caption(
    "Paste one person you found above. The local writer drafts three short "
    "variants (each under "
    f"{MAX_NOTE_CHARS} chars) in your voice, grounded in your résumé facts "
    "(rule 4). Edit any of them, then save the one you'll send.")

_pc1, _pc2 = st.columns(2)
person_name = _pc1.text_input("Their name", key="outreach_person_name",
                              placeholder="Jordan Lee")
person_url = _pc2.text_input("Their LinkedIn profile URL",
                             key="outreach_person_url",
                             placeholder="https://www.linkedin.com/in/...")
person_headline = st.text_input(
    "Their headline (optional)", key="outreach_person_headline",
    placeholder="Senior Data Analyst at …")
resume_choice = st.selectbox(
    "Voice / facts résumé", RESUME_CHOICES, index=0, key="outreach_resume",
    help="Notes cite only facts from this résumé (rule 4 — no invented "
         "numbers or employers).")

st.markdown("**Before drafting — confirm:**")
_checks = [st.checkbox(item, key=f"outreach_chk_{i}")
           for i, item in enumerate(PRE_DRAFT_CHECKLIST)]
_checklist_ok = all(_checks)

# Spell out exactly why Draft is disabled (same pattern as Quick-add, so a
# greyed-out button never looks like "nothing happens").
_missing = []
if not person_name.strip():
    _missing.append("their name")
if not person_url.strip():
    _missing.append("their profile URL")
_draft_disabled = bool(_missing) or not _checklist_ok
if _draft_disabled:
    _why = []
    if _missing:
        _why.append("add " + " and ".join(_missing))
    if not _checklist_ok:
        _why.append("check all three boxes above")
    st.caption("⏸ **Draft 3 notes** is disabled — " + "; ".join(_why) + ".")

if st.button("✍️ Draft 3 notes  (local model, ~10–30 s each)",
             disabled=_draft_disabled, width="stretch", key="outreach_draft"):
    with st.spinner("Drafting three note variants on the local model…"):
        variants = draft_notes_sync(
            company=company, title=title, jd_text=jd_excerpt_for_job(job_id),
            person_name=person_name.strip(),
            person_headline=person_headline.strip(),
            resume_filename=resume_choice,
        )
    if not variants:
        st.error("Drafting failed (or produced nothing). Click Draft again "
                 "to retry — the local model occasionally returns empty.")
    else:
        # Remember WHO these drafts are for, so saving stays correct even if
        # the person fields are edited afterwards.
        st.session_state["outreach_variants"] = variants
        st.session_state["outreach_ctx"] = {
            "url": person_url.strip(), "name": person_name.strip(),
            "headline": person_headline.strip(), "company": company,
        }

_variants = st.session_state.get("outreach_variants") or []
_ctx = st.session_state.get("outreach_ctx") or {}
if _variants and _ctx:
    st.caption(f"Drafts for **{_ctx['name']}** at **{_ctx['company']}** — "
               "edit any note, then save the one you'll send.")
    for v in _variants:
        with st.container(border=True):
            _head = f"**{v.angle}** · {v.char_count}/{MAX_NOTE_CHARS} chars"
            if v.trimmed:
                _head += " · ✂️ trimmed to fit"
            st.markdown(_head)
            if v.warnings:
                st.warning("⚠️ Verify before sending — possible invented "
                           "fact: " + "; ".join(v.warnings))
            _edited = st.text_area(
                "note", value=v.text, height=120,
                key=f"outreach_note_{v.content_hash}",
                label_visibility="collapsed")
            if st.button(f"💾 Save this note for {_ctx['name']}",
                         key=f"outreach_save_{v.content_hash}",
                         width="stretch"):
                # save_target first (so the person exists), then attach the
                # edited text. save_note enforces the rule-8 no-duplicates
                # guard and returns (ok, reason).
                try:
                    save_target(_ctx["url"], _ctx["name"],
                                headline=_ctx.get("headline", ""),
                                company=_ctx.get("company", ""))
                    _ok, _reason = save_note(_ctx["url"], _edited)
                except ValueError as e:
                    _ok, _reason = False, str(e)
                if _ok:
                    st.success("Saved. Copy it below, open their profile, and "
                               "paste it into the connection request yourself.")
                    st.code(_edited, language=None)   # built-in copy button
                else:
                    st.warning(_reason)


# ── 4 · saved people & mark-as-sent ────────────────────────────────

st.subheader("4 · Saved people")
st.caption(
    "Everyone you've saved a note for. After you send a request BY HAND on "
    "LinkedIn, mark it here — that only records the send and bumps your daily "
    "counter (rule 11: JobSprout never sends).")

_targets = list_targets()
if not _targets:
    st.caption("No saved people yet — draft and save a note above.")
else:
    _can_send, _cap_reason = can_send_linkedin_note()
    if not _can_send:
        st.caption(f"⏸ Mark-as-sent is disabled — {_cap_reason} (rule 6). "
                   "Counts reset tomorrow.")
    for t in _targets:
        with st.container(border=True):
            _line = f"**{t['name']}**"
            if t.get("company"):
                _line += f" · {t['company']}"
            if t.get("headline"):
                _line += f" · {t['headline']}"
            st.markdown(_line)

            _status = t["status"]
            _c1, _c2 = st.columns([3, 1])
            if _status == "sent":
                _c1.markdown(f"✓ **sent** {(t.get('sent_at') or '')[:10]} · "
                             "awaiting reply")
            elif _status == "accepted":
                _c1.markdown("🎉 **accepted / replied**")
            elif _status == "ignored":
                _c1.markdown("— **no response**")
            else:
                _c1.markdown(f"_status: {_status}_")
            if t.get("profile_url"):
                _c2.link_button("Open profile ↗", t["profile_url"],
                                width="stretch")

            if t.get("generated_note"):
                st.code(t["generated_note"], language=None)

            if _status == "drafted":
                if t.get("generated_note"):
                    if st.button("✅ I sent this by hand — mark as sent",
                                 key=f"outreach_sent_{t['id']}",
                                 disabled=not _can_send, width="stretch"):
                        _ok, _reason = mark_sent(t["profile_url"])
                        if _ok:
                            st.toast(f"Marked sent: {t['name']}", icon="✅")
                            st.rerun()
                        else:
                            st.warning(_reason)
                else:
                    st.caption("Save a note for this person before marking "
                               "sent.")
            else:
                # Already sent — record what happened. Rule 11: this only logs
                # Andy's own observation; it never touches LinkedIn. Switching
                # between the two is allowed so a misclick can be fixed.
                _o1, _o2 = st.columns(2)
                if _o1.button(
                        "🎉 Accepted / replied"
                        + (" ✓" if _status == "accepted" else ""),
                        key=f"outreach_accepted_{t['id']}", width="stretch"):
                    set_outcome(t["profile_url"], "accepted")
                    st.toast(f"Marked accepted: {t['name']}", icon="🎉")
                    st.rerun()
                if _o2.button(
                        "🚫 No response"
                        + (" ✓" if _status == "ignored" else ""),
                        key=f"outreach_ignored_{t['id']}", width="stretch"):
                    set_outcome(t["profile_url"], "ignored")
                    st.toast(f"No response: {t['name']}", icon="🚫")
                    st.rerun()
