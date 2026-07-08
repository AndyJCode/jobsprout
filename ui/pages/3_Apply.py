"""
Phase 3 — Apply (Streamlit page).

Drive the semi-auto apply flow from the dashboard: pick a scored job, see
the preflight gates (caps + duplicate-job + duplicate-letter), read the
cover letter, confirm the quality checklist, then open a VISIBLE browser
that pre-fills the form and STOPS at the review screen. You review, click
Submit yourself, then confirm here to record it.

The tool NEVER submits for you (CLAUDE.md rules 12-13). The pre-fill opens
a real Chrome window, so run this UI on your own machine:

    uv run streamlit run ui/app.py      (this is the 3rd page)
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from agents.applier import form_fill  # noqa: E402
from agents.applier.application import (  # noqa: E402
    QUALITY_CHECKLIST,
    load_profile,
    preflight,
    record_submitted_application,
)
from agents.applier.prepare import build_application  # noqa: E402
from agents.writer.docx_render import save_edited_cover_letter  # noqa: E402
from agents.writer.queue import GenerationQueue  # noqa: E402
from agents.writer.queue_widget import render_queue_sidebar  # noqa: E402
from ui._preview import application_preview  # noqa: E402
from ui._filters import area_clause, area_controls  # noqa: E402
from ui._downloads import bundle_paths, file_download  # noqa: E402
from ui._competition import HINT as _competition_hint  # noqa: E402
from ui._competition import is_high_competition  # noqa: E402
from data.db import (  # noqa: E402
    employment_type_clause,
    get_connection,
    get_today_counts,
    get_week_counts,
    junior_title_clause,
    location_buckets_list,
    location_where_clause,
    max_years_clause,
    senior_title_clause,
)
from data.user_preferences import (  # noqa: E402
    employment_types as _pref_emp_types,
    max_years_experience as _pref_max_years,
)

st.set_page_config(page_title="JobSprout · Apply", page_icon="📨", layout="wide")
render_queue_sidebar()
st.title("📨 Apply")

# Checklist items that only make sense when a cover letter exists.
CL_KEYWORDS = ("cover letter", "personalized", "sounds like me")


def load_applyable_jobs(limit: int = 80,
                        locations: list[str] | None = None,
                        hide_senior: bool = True,
                        entry_only: bool = False,
                        search: str = "",
                        area: str = "Any",
                        radius_miles: int = 50,
                        include_remote: bool = True,
                        added_only: bool = False) -> list[dict]:
    # Eligibility is the evidence score (every scored job has one), NOT the old
    # embedding fit_score — which the quick-add + bulk-score paths never set, so
    # those jobs (incl. anything you add by URL) were invisible here.
    clauses = ["evidence_score IS NOT NULL", "status != 'expired'"]
    params: list = []
    if added_only:
        # The picker becomes a clean list of just your URL-added jobs.
        clauses.append("source = 'manual'")
    search = (search or "").strip()
    if search:
        clauses.append("(LOWER(company) LIKE ? OR LOWER(title) LIKE ?)")
        like = f"%{search.lower()}%"
        params.extend([like, like])
    loc_sql = location_where_clause(locations)
    if loc_sql:
        clauses.append(f"({loc_sql} OR source = 'manual')")
    # Jobs you added by URL bypass the senior/entry/years filters — you added
    # them on purpose, so they always remain reachable here.
    if hide_senior:
        clauses.append(f"({senior_title_clause(exclude=True)} OR source = 'manual')")
    if entry_only:
        clauses.append(f"({junior_title_clause(include_only=True)} OR source = 'manual')")
    yrs = max_years_clause(_pref_max_years())
    if yrs:
        clauses.append(f"({yrs} OR source = 'manual')")
    emp = employment_type_clause(_pref_emp_types())
    if emp:
        clauses.append(f"({emp} OR source = 'manual')")
    area_sql, area_params = area_clause(area, radius_miles, include_remote)
    if area_sql:
        clauses.append(f"({area_sql} OR source = 'manual')")
        params.extend(area_params)
    # Same ranking as the dashboard so the three pages agree: applied last,
    # then Strong > Stretch > Skip, then evidence score, newest first.
    q = ("SELECT id, company, title, location, fit_score, evidence_score, "
         "fit_flag, status, recommended_resume, source, url FROM jobs WHERE "
         + " AND ".join(clauses)
         + " ORDER BY (status = 'applied'), (source != 'manual'),"
         " CASE fit_flag WHEN 'Strong fit' THEN 0 WHEN 'Stretch' THEN 1"
         " WHEN 'Skip' THEN 2 ELSE 3 END, evidence_score DESC,"
         " created_at DESC LIMIT ?")
    params.append(limit)
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def _reset_apply_state() -> None:
    st.session_state.pop("apply", None)


def _close_browser(report: dict) -> None:
    """Best-effort close. In CDP mode this closes only the apply tab; the
    user's other Chrome tabs stay open. In legacy mode it closes the
    whole launched window. Wrapped because Playwright sync handles may
    not close cleanly from a later Streamlit rerun — if so, the recording
    already happened and the user can close the tab/window manually."""
    try:
        form_fill.close_report_handles(report)
    except Exception:
        pass


def _job_label(j: dict) -> str:
    flag = j.get("fit_flag") or "—"
    score = j.get("evidence_score")
    score_txt = f" {score}" if score is not None else ""
    tag = "  ✓ applied" if j["status"] == "applied" else ""
    added = "  📌 added by you" if j.get("source") == "manual" else ""
    return f"{j['company']} — {j['title']}  [{flag}{score_txt}]{added}{tag}"


# Jump-from-dashboard: a card's "📨 Apply" stashes the job id + company. Seed
# the search (so the job is in the list) and clear the distance filter (so a
# non-NYC pick isn't filtered out) BEFORE those widgets are created.
_jump_co = st.session_state.pop("apply_jump_company", None)
if _jump_co is not None:
    st.session_state["apply_search"] = _jump_co
    st.session_state["apply_area"] = "Any (no distance filter)"

_added_only = st.checkbox(
    "📌 Show only jobs I added by URL",
    value=False, key="apply_added_only",
    help="Turn the picker below into a clean list of just the jobs you "
         "quick-added from a URL, so you can go straight to applying.",
)
_search = st.text_input(
    "🔎 Find a job", placeholder="company or title — e.g. a job you added by URL",
    key="apply_search",
    help="Filter by company or title. Jobs you added by URL are tagged "
         "“📌 added by you”.",
)
_fcol1, _fcol2, _fcol3 = st.columns([2, 1, 1])
_loc_filter = _fcol1.multiselect(
    "Location filter", location_buckets_list(), default=[],
    help="Show only jobs matching any chosen bucket. Empty = all.",
)
_hide_senior = _fcol2.checkbox(
    "Hide senior+ roles", value=True,
    help="Hide titles with senior / staff / principal / lead / director / "
         "manager / head of / III / IV. (A job you added by URL is always "
         "shown — search for it above if it's senior.)",
)
_entry_only = _fcol3.checkbox(
    "Entry/junior only", value=False,
    help="Show only entry-level / junior / intern / new-grad / 'I' suffix titles.",
)
_area, _radius, _remote = area_controls(st, "apply")
jobs = load_applyable_jobs(locations=_loc_filter, hide_senior=_hide_senior,
                           entry_only=_entry_only, search=_search,
                           area=_area, radius_miles=_radius,
                           include_remote=_remote, added_only=_added_only)
if not jobs:
    if _added_only:
        st.info("You haven't added any jobs by URL yet. Use **➕ Quick-add a job "
                "from any URL** on the dashboard, then come back here.")
    elif _search or _loc_filter:
        st.info("No jobs match the current search/filters. Clear them to see all "
                "scored jobs.")
    else:
        st.info("No scored jobs yet. Run the pipeline first "
                "(`uv run python pipeline.py`).")
    st.stop()

today, week = get_today_counts(), get_week_counts()
st.caption(f"Applications today: **{today['applications']}/5** · "
           f"this week: **{week['applications']}/30**")

# Handle a jump-to-job request from the queue sidebar's "→ Open on Apply"
# button. We set the selectbox's stored index BEFORE creating the widget,
# and clear any stale pre-fill state from a previous selection.
_target = st.session_state.pop("apply_jump_to_job", None)
if _target is not None:
    for i, _j in enumerate(jobs):
        if _j["id"] == _target:
            st.session_state["apply_job_idx"] = i
            st.session_state.pop("apply", None)
            break

idx = st.selectbox("Pick a job", range(len(jobs)),
                   key="apply_job_idx",
                   format_func=lambda i: _job_label(jobs[i]),
                   on_change=_reset_apply_state)
job = jobs[idx]

# Assemble the application (resume + cover letter resolved, PDF preferred).
app = build_application(job["id"])
try:
    profile = load_profile()
except FileNotFoundError:
    st.error(
        "No applicant profile found. Copy "
        "`data/applicant_profile.example.json` to "
        "`data/applicant_profile.json` and fill in your details "
        "(it stays local — the file is gitignored)."
    )
    st.stop()
has_cl = bool(app.cover_letter_text.strip())

# Post-record referral nudge (survives the st.rerun after recording).
# Referrals take ~72% of interviews while being ~7% of applicants — the
# single highest-leverage follow-up to any application.
_recorded_co = st.session_state.pop("apply_just_recorded", None)
if _recorded_co:
    st.success(f"Recorded your application to **{_recorded_co}**. ✅")
    st.info(f"**Next 5 minutes, highest-leverage move:** referrals get 4-10× "
            f"the interviews of cold applications. Draft 2-3 LinkedIn notes "
            f"to people at {_recorded_co} now, while it's fresh:")
    try:
        st.page_link("pages/6_Outreach.py", label="🤝 Open the Outreach page")
    except Exception:
        # Standalone runs (AppTest) have no multipage registry.
        st.caption("Open the 🤝 Outreach page from the sidebar.")

st.caption(f"{job['company']} · {job['title']} · {job.get('location') or '—'}")
if is_high_competition(job.get("company")):
    st.caption(_competition_hint)
c1, c2 = st.columns(2)
c1.markdown(f"**Resume:** {job['recommended_resume'] or 'Resume_generic.pdf'} "
            + ("✅" if app.resume_path else "❌ MISSING"))
# The static variants are now date-correct (TripleTen "Completed 04/2026"),
# so this is just an optional nudge to tailor for the JD's keywords — not a
# warning about a stale date.
if app.resume_path and Path(app.resume_path).name.startswith("Resume_"):
    st.caption(
        "ℹ️ This attaches your **static** résumé (date is correct). Optional: "
        "tailor it on the 📝 Generate page to surface this job's keywords."
    )
if app.cover_letter_path:
    kind = "PDF ✅" if app.cover_letter_path.lower().endswith(".pdf") else "DOCX"
    c2.markdown(f"**Cover letter:** {Path(app.cover_letter_path).name}  ({kind})")
    # Quick regenerate when the existing letter feels off — re-uses the
    # same background queue so the page never blocks.
    _q_regen = GenerationQueue.get()
    if _q_regen.is_active(job["id"]):
        c2.caption("⏳ regenerating in background — see sidebar")
    else:
        if c2.button("🔄 Regenerate cover letter  (~15 min)",
                     key=f"regen_cl_{job['id']}", width="stretch"):
            if _q_regen.enqueue(job["id"], job["company"], job["title"]):
                st.toast(f"Regenerating: {job['company']}", icon="🔄")
            st.rerun()
else:
    _q = GenerationQueue.get()
    if _q.is_active(job["id"]):
        c2.markdown("**Cover letter:** ⏳ _generating in the background — "
                    "track it in the 🛠 sidebar queue_")
    else:
        c2.markdown("**Cover letter:** _none generated yet_")
        if c2.button("✍️ Generate now  (~15 min, runs in background)",
                     key=f"gen_cl_{job['id']}", width="stretch"):
            if _q.enqueue(job["id"], job["company"], job["title"]):
                st.toast(
                    f"Queued: {job['company']} — {job['title'][:40]}", icon="🛠")
            st.rerun()
st.link_button("Open job posting ↗", job["url"])

if has_cl:
    with st.expander("📝 Read / edit the cover letter"):
        edited = st.text_area(
            "cover_letter_edit", app.cover_letter_text, height=400,
            label_visibility="collapsed", key=f"cl_edit_{job['id']}",
        )
        if edited != app.cover_letter_text:
            if st.button("💾 Save changes", key=f"cl_save_{job['id']}",
                         width="stretch"):
                save_edited_cover_letter(
                    app.company, app.title,
                    job["recommended_resume"] or "Resume_generic.pdf",
                    edited,
                )
                st.toast("Cover letter saved", icon="💾")
                st.rerun()
        else:
            st.caption("No unsaved changes.")

# ── Formatted preview (exactly as submitted) ──────────────────────
_res_pdf = (app.resume_path if app.resume_path
            and app.resume_path.lower().endswith(".pdf") else None)
_cl_pdf = (app.cover_letter_path if app.cover_letter_path
           and app.cover_letter_path.lower().endswith(".pdf") else None)
if _res_pdf or _cl_pdf:
    with st.expander("📄 Preview (exactly as it will be submitted)"):
        application_preview(_cl_pdf, _res_pdf)

# ── Download your copies of the actual files ───────────────────────
_dlb = bundle_paths(app.company, app.title)
_d1, _d2, _d3 = st.columns(3)
_any_dl = file_download(_d1, "Résumé (as attached)", app.resume_path,
                        f"dl_res_{job['id']}")
_any_dl |= file_download(_d2, "Cover letter (PDF)",
                         app.cover_letter_path or _dlb["cover_letter_pdf"],
                         f"dl_clp_{job['id']}")
_any_dl |= file_download(_d3, "Cover letter (DOCX, editable)",
                         _dlb["cover_letter_docx"], f"dl_cld_{job['id']}")
if _any_dl:
    st.caption("⬇️ Personal copies of the exact files this application uses.")

# ── Custom application questions ──────────────────────────────────
with st.expander("❓ Draft answers to custom application questions"):
    st.caption("Paste the application's custom questions (one per line). "
               "Local writer drafts each answer in your voice, grounded "
               "in the JD + your résumé facts. Word caps mentioned in the "
               "question (e.g. 'in 200 words') are auto-detected.")
    _q_key = f"q_text_{job['id']}"
    _ans_key = f"q_answers_{job['id']}"
    questions_text = st.text_area(
        "Questions (one per line)",
        value=st.session_state.get(_q_key, ""),
        height=140, key=_q_key,
        placeholder=("What interests you about this role?\n"
                     "Tell us about yourself (200 words max).\n"
                     "Why this company?"),
    )
    _draft_disabled = not bool(questions_text.strip())
    if st.button("✍️ Draft answers  (qwen3:14b, ~30-90 s per question)",
                 disabled=_draft_disabled, width="stretch",
                 key=f"draft_q_{job['id']}"):
        from agents.extractor.extract import clean_html as _ch
        from agents.writer.application_answers import draft_answers_sync
        from data.db import get_connection as _gc
        with _gc() as _c:
            _row = _c.execute(
                "SELECT raw_jd_html FROM jobs WHERE id=?", (job["id"],)
            ).fetchone()
        _jd_text = _ch((_row["raw_jd_html"] or "") if _row else "")
        _qs = [q.strip() for q in questions_text.splitlines() if q.strip()]
        with st.spinner(f"Drafting {len(_qs)} answer(s) on the local model…"):
            answers = draft_answers_sync(
                _qs, company=app.company, title=app.title,
                jd_text=_jd_text,
                resume_filename=(job["recommended_resume"]
                                 or "Resume_generic.pdf"),
            )
        st.session_state[_ans_key] = answers

    answers = st.session_state.get(_ans_key) or []
    if answers:
        st.markdown("**Drafted answers:**")
        for i, item in enumerate(answers):
            # Backward-compat: old runs returned 3-tuples; new ones return 4.
            q, a, wc = item[:3]
            warns = item[3] if len(item) > 3 else []
            st.markdown(f"**Q{i+1}:** {q}")
            if not a:
                st.error("Generation failed for this question — click "
                         "Draft answers again to retry.")
                continue
            if warns:
                st.warning("⚠️ Possible hallucination — verify before "
                           "submitting: " + "; ".join(warns))
            st.text_area(
                f"Answer {i+1} ({wc} words)", value=a, height=140,
                key=f"ans_show_{job['id']}_{i}",
                label_visibility="collapsed",
            )

# ── Preflight gates ────────────────────────────────────────────────
pf = preflight(app.company, app.cover_letter_text, app.job_id)
if pf.ok:
    st.success("Preflight passed — within caps, not a duplicate job, letter not reused.")
else:
    st.error("Blocked: " + " · ".join(pf.blockers))
for w in pf.warnings:
    st.info(w)

# ── Fill plan ──────────────────────────────────────────────────────
plan = form_fill.build_plan(app, profile)
if plan is None:
    st.warning(f"**{job['source']}** has no auto-fill recipe (Workday or a "
               "bespoke careers site). Open the posting in your browser, "
               "complete it yourself, then come back here to record it so "
               "it appears in your Applications history.")
    with st.expander("✅ Mark as applied (after submitting on the company site)"):
        st.caption(
            "JobSprout records the application + bumps the daily/weekly "
            "counter + stores the cover-letter hash for dedup, even though "
            "we couldn't auto-fill the form."
        )
        if not pf.ok:
            st.error("Preflight is blocking — fix the reason above first.")
        elif st.button("✅ I applied to this — record it",
                       key=f"manual_record_{job['id']}",
                       width="stretch"):
            record_submitted_application(app)
            st.session_state["apply_just_recorded"] = job["company"]
            st.rerun()
    st.stop()
st.markdown("**Fields the form-fill will populate:**  "
            + ", ".join(f.name for f in plan.fields))
for n in plan.notes:
    st.caption("· " + n)

# ── Quality checklist ──────────────────────────────────────────────
st.subheader("Quality checklist")
st.caption("Confirm each item before opening the browser. "
           "(Cover-letter items are skipped when no letter exists.)")
items = [it for it in QUALITY_CHECKLIST
         if has_cl or not any(k in it.lower() for k in CL_KEYWORDS)]
checks = [st.checkbox(it, key=f"chk_{job['id']}_{i}") for i, it in enumerate(items)]
checklist_ok = all(checks)

# ── Pre-fill action (visible browser, never submits) ───────────────
st.divider()
prefill_disabled = (not pf.ok) or (not checklist_ok)
if prefill_disabled and pf.ok:
    st.caption("Confirm every checklist item to enable pre-fill.")

# Tell the user which browser path will be used, and offer one-click
# setup when CDP isn't active. Cache the CDP probe in session_state for
# a few seconds so we don't hit the localhost:9222 endpoint on every
# widget interaction (each interaction triggers a full page rerun).
def _cdp_status_cached(ttl_seconds: float = 5.0) -> bool:
    import time
    entry = st.session_state.get("_cdp_status")
    now = time.time()
    if entry and (now - entry["t"]) < ttl_seconds:
        return entry["v"]
    v = form_fill.is_cdp_available()
    st.session_state["_cdp_status"] = {"t": now, "v": v}
    return v


if _cdp_status_cached():
    st.caption("✅ **Automation Chrome connected** (debug port 9222) — pre-fill "
               "opens as a **new tab there**. Your everyday Chrome is untouched.")
else:
    cc1, cc2 = st.columns([3, 2])
    cc1.caption("ℹ️ Pre-fill opens a **dedicated automation Chrome** (its own "
                "profile + debug port) — your everyday browser stays open and "
                "untouched. Click → to start it. Most ATS forms need no login; "
                "if one does, sign in once in that window and it's remembered.")
    if cc2.button("🌐 Connect automation Chrome",
                  key="connect_chrome",
                  width="stretch",
                  help="Opens a SEPARATE Chrome window with the remote-"
                       "debugging port so JobSprout can attach. Does not close "
                       "or touch your main browser."):
        with st.spinner("Starting the automation Chrome…"):
            ok, msg = form_fill.launch_debug_chrome()
        if ok:
            st.session_state.pop("_cdp_status", None)  # invalidate cache
            st.success("Automation Chrome connected. Pre-fill opens a tab "
                       "there — your main browser is untouched.")
            st.rerun()
        else:
            st.error(f"Couldn't connect: {msg}")
if st.button("🌐 Open browser & pre-fill  (it never clicks Submit)",
             disabled=prefill_disabled, width="stretch"):
    with st.spinner("Opening a visible browser and filling the form…"):
        report = form_fill.prefill_live(app, profile)
    st.session_state["apply"] = {"job_id": job["id"], "report": report}

# ── Post-prefill: review → record ──────────────────────────────────
state = st.session_state.get("apply")
if state and state["job_id"] == job["id"]:
    report = state["report"]
    st.success("Form pre-filled — the browser is open at the review screen.")
    st.markdown("**Filled:** " + (", ".join(report.get("filled") or []) or "—"))
    st.markdown("**Skipped:** " + (", ".join(report.get("skipped") or []) or "—"))
    if report.get("missing_files"):
        st.warning("Missing files: " + ", ".join(report["missing_files"]))
    if report.get("warning"):
        st.warning(report["warning"])
    st.info("Review the form, complete anything left (EEO / custom questions), "
            "and click **Submit** in the browser yourself.")

    b1, b2 = st.columns(2)
    if b1.button("✅ I submitted it — record", width="stretch"):
        record_submitted_application(app)
        _close_browser(report)
        _reset_apply_state()
        st.session_state["apply_just_recorded"] = job["company"]
        st.rerun()
    if b2.button("✖ Cancel (close, don't record)", width="stretch"):
        _close_browser(report)
        _reset_apply_state()
        st.info("Closed without recording.")
        st.rerun()
