"""
JobSprout dashboard — Phase 1 single-page Streamlit UI.

Shows scraped + scored jobs from data/jobsprout.db, sorted by fit.
Sidebar: resume filter, scrape button, last pipeline run, cloud budget
meter, Local-only toggle, daily/weekly spam-cap counters.

Heavy LLM scoring + JD extraction run via the nightly pipeline
(`uv run python pipeline.py`), not from this UI — on local hardware
those take minutes per job. The Refresh button does the fast part
(scrape new jobs); the table shows whatever the pipeline has scored.

Run:
    uv run streamlit run ui/app.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import streamlit as st

# Make the project importable when Streamlit runs this file directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.applier.analytics import (  # noqa: E402
    application_funnel,
    funnel_by_resume,
)
from agents.router.budget import budget_remaining, get_month_spend  # noqa: E402
from agents.router.model_registry import registry  # noqa: E402
from agents.scout.freshness import (  # noqa: E402
    check_freshness_async,
    is_check_running,
)
from agents.scout.run import run_all  # noqa: E402
from agents.scout import usajobs  # noqa: E402
from agents.writer.queue_widget import render_queue_sidebar  # noqa: E402
from agents.matcher.skills_match import requirement_matches  # noqa: E402
from ui._filters import area_clause, area_controls  # noqa: E402
from ui._competition import HINT as _competition_hint  # noqa: E402
from ui._competition import is_high_competition  # noqa: E402
from agents.scout.quick_add import (  # noqa: E402
    detect_ats,
    extract_job,
    insert_extracted,
)
from data.db import (  # noqa: E402
    application_status_counts,
    application_status_counts_by_resume,
    employment_type_clause,
    get_connection,
    get_last_freshness_check,
    get_last_pipeline_run,
    get_today_counts,
    get_week_counts,
    is_entry_level_title,
    junior_title_clause,
    location_buckets_list,
    location_where_clause,
    max_years_clause,
    senior_title_clause,
    set_job_starred,
)
from data.user_preferences import (  # noqa: E402
    employment_types as _pref_emp_types,
    max_years_experience as _pref_max_years,
)
from datetime import UTC

def resume_filter_options() -> list[str]:
    """'All' + every resume variant actually assigned to a job. Derived from
    the DB (not hardcoded) so the dropdown tracks the selector's variants —
    it silently dropped Marketing/Ops/Public-Sector when those were added."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT recommended_resume FROM jobs"
            " WHERE recommended_resume IS NOT NULL AND recommended_resume != ''"
            " ORDER BY recommended_resume").fetchall()
    return ["All"] + [r["recommended_resume"] for r in rows]

st.set_page_config(page_title="JobSprout", page_icon="🌱", layout="wide")
render_queue_sidebar()


# The area/distance filter lives in ui/_filters (area_clause / area_controls)
# so the dashboard, Generate, and Apply pages all behave identically.


def load_jobs(resume_filter: str, only_scored: bool,
              search: str = "", locations: list[str] | None = None,
              hide_senior: bool = True,
              entry_only: bool = False,
              starred_only: bool = False,
              strong_only: bool = False,
              area: str = "Any",
              radius_miles: int = 50,
              include_remote: bool = True,
              limit: int = 50) -> list[dict]:
    # Always hide expired postings (the daily freshness check marks them).
    clauses = ["status != 'expired'"]
    params: list = []
    if resume_filter != "All":
        clauses.append("recommended_resume = ?")
        params.append(resume_filter)
    if only_scored:
        clauses.append("status = 'scored'")
    if starred_only:
        clauses.append("starred = 1")
    if strong_only:
        clauses.append("fit_flag = 'Strong fit'")
    search = (search or "").strip()
    if search:
        # Case-insensitive substring across company and title.
        clauses.append("(LOWER(company) LIKE ? OR LOWER(title) LIKE ?)")
        like = f"%{search.lower()}%"
        params.extend([like, like])
    loc_sql = location_where_clause(locations)
    if loc_sql:
        clauses.append(loc_sql)
    area_sql, area_params = area_clause(area, radius_miles, include_remote)
    if area_sql:
        clauses.append(area_sql)
        params.extend(area_params)
    if hide_senior:
        clauses.append(senior_title_clause(exclude=True))
    if entry_only:
        clauses.append(junior_title_clause(include_only=True))
    yrs = max_years_clause(_pref_max_years())
    if yrs:
        clauses.append(yrs)
    emp = employment_type_clause(_pref_emp_types())
    if emp:
        clauses.append(emp)
    with get_connection() as conn:
        # Select every column, but truncate the big raw_jd_html blob to what the
        # card snippet uses (first 2500 chars) — pulling full ~120 KB JD bodies
        # for every row was wasteful. PRAGMA keeps this robust to schema
        # migrations (e.g. the added 'starred' column) without hardcoding names.
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(jobs)")]
        sel = ", ".join(
            "substr(raw_jd_html, 1, 2500) AS raw_jd_html" if c == "raw_jd_html"
            else c for c in cols)
        q = ("SELECT " + sel + " FROM jobs WHERE " + " AND ".join(clauses)
             # Rank by fit flag (Strong > Stretch > Skip > unscored), then by
             # evidence score within each band, newest first as the tiebreak.
             + " ORDER BY CASE fit_flag WHEN 'Strong fit' THEN 0"
             + " WHEN 'Stretch' THEN 1 WHEN 'Skip' THEN 2 ELSE 3 END,"
             + " evidence_score DESC, created_at DESC"
             + " LIMIT ?")
        return [dict(r) for r in conn.execute(q, [*params, limit]).fetchall()]


def counts() -> dict:
    with get_connection() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
        scored = conn.execute(
            "SELECT COUNT(*) c FROM jobs WHERE status='scored'"
        ).fetchone()["c"]
    return {"total": total, "scored": scored}


# ──────────────────────────────────────────────────────────────
# Sidebar
# ──────────────────────────────────────────────────────────────

# After a successful Quick-add we stage the new job's company here and apply it
# to the Search box BEFORE that widget is created (Streamlit forbids changing a
# widget's value after instantiation) — so the list filters straight to the job
# you just added instead of losing it among thousands of rows.
_pending_search = st.session_state.pop("quick_add_pending_search", None)
if _pending_search is not None:
    st.session_state["dash_search"] = _pending_search

with st.sidebar:
    st.title("🌱 JobSprout")

    resume_filter = st.selectbox("Resume", resume_filter_options(), index=0,
                                 help="Filter jobs by the auto-recommended resume")
    only_scored = st.checkbox("Only scored jobs", value=False)
    search_term = st.text_input(
        "Search", placeholder="company or title (case-insensitive)",
        key="dash_search",
        help="Filter jobs whose company or title contains this substring.",
    )
    location_filter = st.multiselect(
        "Location", location_buckets_list(), default=[],
        help="Show only jobs matching ANY chosen bucket. Empty = all "
             "locations. NYC matches 'New York' / 'NYC' variants; Remote "
             "matches any 'remote' mention; Hybrid is rare (scrapers "
             "usually put hybrid in the JD body, not the location).",
    )
    area, radius_miles, include_remote = area_controls(st.sidebar, "dash")
    hide_senior = st.checkbox(
        "Hide senior+ roles", value=True,
        help="Hide jobs whose title contains senior / staff / principal / "
             "lead / director / manager / head of / III / IV — recommended "
             "for early-career candidates. Untick to see them all.",
    )
    entry_only = st.checkbox(
        "Entry/junior only", value=False,
        help="Show ONLY jobs explicitly seeking entry-level / junior / "
             "intern / new-grad candidates (or with the 'I' suffix). "
             "The strictest filter for early-career applicants.",
    )
    starred_only = st.checkbox(
        "⭐ Starred only", value=False,
        help="Show only jobs you've starred. Click the ⭐ on any card to "
             "add it to your shortlist.",
    )
    strong_only = st.checkbox(
        "🟢 Strong fit only", value=False,
        help="Show only jobs the evidence scorer marked Strong fit — the "
             "roles that best match your actual experience. Stretch jobs "
             "stay reachable by unticking.",
    )

    st.divider()
    max_companies = st.number_input(
        "Companies to scrape", min_value=1, max_value=60, value=5,
        help="Bounded so the UI stays responsive",
    )
    include_li = st.checkbox("Include LinkedIn (uses daily quota)", value=False)
    include_bi = st.checkbox(
        "Include Built In (entry-level focus, ~2-3 min)", value=False,
        help="Scrape builtin.com via throttled HTML fetches (default: "
             "entry-level filter, ≤80 jobs). Net-new value over the direct "
             "ATS scrapers comes from Built In's explicit junior tag — "
             "duplicates with companies we already scrape are deduped.",
    )
    include_uj = st.checkbox(
        "Include USAJOBS (federal gov jobs)", value=False,
        help="Federal government jobs (incl. agencies hiring in NYC) via the "
             "USAJOBS API. No-op until you set USAJOBS_EMAIL + USAJOBS_API_KEY "
             "(env vars or keyring service 'jobsprout-usajobs'); free key at "
             "developer.usajobs.gov/apirequest.",
    )
    if include_uj:
        # Live feedback so a missing/typo'd key is obvious before the scrape,
        # instead of USAJOBS silently returning nothing.
        if usajobs.has_credentials():
            st.caption("✅ USAJOBS key detected.")
        else:
            st.caption("⚠️ No USAJOBS key found — this source will be skipped. "
                       "Free key at developer.usajobs.gov/apirequest, then store "
                       "it in keyring service `jobsprout-usajobs`.")
    include_nyc = st.checkbox(
        "Include NYC government jobs", value=True,
        help="Official NYC Open Data postings (DOHMH, DOT, Parks, …) — one "
             "cheap API call, external-applicant postings only.",
    )
    include_wk = st.checkbox(
        "Include Workable startups", value=True,
        help="Keyword search across every company hiring through the "
             "Workable ATS (paid boards = real employers). A few seconds.",
    )

    if st.button("🔄 Refresh (scrape new jobs)", width="stretch"):
        with st.spinner("Scraping… (a few seconds per company"
                        + (", + 2-3 min Built In" if include_bi else "")
                        + ")"):
            summary = run_all(
                include_linkedin=include_li,
                max_companies=int(max_companies),
                include_builtin=include_bi,
                include_usajobs=include_uj,
                include_nycjobs=include_nyc,
                include_workable=include_wk,
            )
        st.success(
            f"Scraped {summary['scraped']} · "
            f"new {summary['inserted']} · had {summary['skipped']}"
        )
    st.caption("Scoring + JD parsing run nightly: `uv run python pipeline.py`")

    st.divider()
    last = get_last_pipeline_run()
    if last:
        st.markdown("**Last pipeline run**")
        st.caption(f"{last['status']} · {(last['finished_at'] or last['started_at'])[:19]}")
        if last.get("summary"):
            sc = last["summary"].get("score", {})
            ex = last["summary"].get("extract", {})
            st.caption(
                f"scored {sc.get('total', 0)} · LLM {sc.get('llm_scored', 0)} · "
                f"extracted {ex.get('extracted', 0)}"
            )
    else:
        st.caption("No pipeline run yet — `uv run python pipeline.py`")

    st.divider()
    last_fresh = get_last_freshness_check()
    st.markdown("**Job freshness**")
    if last_fresh:
        ts = (last_fresh["checked_at"] or "")[:19]
        try:
            from datetime import datetime
            now_utc = datetime.now(UTC).replace(tzinfo=None)
            hours_since = (now_utc - datetime.fromisoformat(ts)).total_seconds() / 3600
        except Exception:
            hours_since = 999.0
        st.caption(f"last check: {ts}  ·  marked expired: "
                   f"{last_fresh['expired_count']}")
    else:
        st.caption("never checked")
        hours_since = 999.0
    if is_check_running():
        st.caption("🔄 checking now in the background…")
    elif st.button("🔄 Check expired now", width="stretch"):
        check_freshness_async()
        st.rerun()
    # Silent auto-trigger when the last check is over 24 h old (safe: the
    # async call no-ops if a check is already running).
    if hours_since > 24 and not is_check_running():
        check_freshness_async()

    st.divider()
    spend = get_month_spend()
    limit = spend + budget_remaining()
    st.markdown("**Cloud budget (this month)**")
    st.progress(min(1.0, spend / limit) if limit else 0.0)
    st.caption(f"${spend:.2f} / ${limit:.2f}")

    cloud_on = registry.cloud_enabled()
    st.toggle("Local-only mode", value=not cloud_on, disabled=not cloud_on,
              help="Cloud is disabled (no ANTHROPIC_API_KEY)" if not cloud_on else "")
    if not cloud_on:
        st.caption("☁️ Cloud disabled — all generation is local")

    st.divider()
    today, week = get_today_counts(), get_week_counts()
    st.markdown("**Caps**")
    st.caption(
        f"Applications: {today['applications']}/5 today · "
        f"{week['applications']}/30 week"
    )
    st.caption(f"LinkedIn notes: {today['linkedin_notes']}/15 today")


# ──────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────

c = counts()
st.title("Matched Jobs")
st.caption(
    f"{c['scored']} scored of {c['total']} scraped · ranked by fit "
    f"(🟢 Strong · 🟡 Stretch · ⚪ Skip) · ⭐ starred · 🌱 entry · "
    f"✅ applied · ⚠️ needs review · 🚀 stretch"
)

# Confirmation for a just-added job: a banner with a direct link to the posting,
# plus a note that the list below is filtered to it (the Search box was set to
# its company on the rerun, so it's the top card instead of lost among
# thousands). Shown once.
_qa_added = st.session_state.pop("quick_add_added", None)
if _qa_added:
    _ac1, _ac2 = st.columns([4, 1])
    _ac1.success(
        f"✅ Added **{_qa_added['title']}** @ **{_qa_added['company']}** — the "
        "list below is filtered to it. Clear the Search box to see all jobs.")
    if _qa_added.get("url"):
        _ac2.link_button("Open posting ↗", _qa_added["url"], width="stretch")


def _jd_snippet(raw_html: str, max_chars: int = 220) -> str:
    """Quick regex strip of HTML tags for a card-level snippet. Fast
    enough to run per-card without a perf hit (no BeautifulSoup)."""
    if not raw_html:
        return ""
    import re
    text = re.sub(r"<[^>]+>", " ", raw_html[:2500])
    text = re.sub(r"\s+", " ", text).strip()
    text = text[:max_chars] + ("…" if len(text) > max_chars else "")
    # Two bare $ signs in one markdown block (e.g. a quoted salary range)
    # flip Streamlit into KaTeX math mode and garble the line — escape them.
    return text.replace("$", "\\$")

# ── Outcomes at a glance ─────────────────────────────────────────
_app_counts = application_status_counts()
_total_apps = sum(_app_counts.values())
if _total_apps:
    s1, s2, s3, s4, s5 = st.columns(5)
    s1.metric("Submitted", _app_counts.get("submitted", 0))
    s2.metric("Interview", _app_counts.get("interview", 0))
    s3.metric("Offer",     _app_counts.get("offer", 0))
    s4.metric("Rejected",  _app_counts.get("rejected", 0))
    s5.metric("Withdrawn", _app_counts.get("withdrawn", 0))
    # Phase 5 — response-rate analytics. Rates are taken over applications
    # actually sent (draft/ready excluded) so they answer "of what I sent,
    # how much came back?". Logic + tests in agents.applier.analytics.
    _funnel = application_funnel(_app_counts)
    if _funnel.sent:
        r1, r2, r3 = st.columns(3)
        r1.metric("Response rate", f"{_funnel.response_rate:.0f}%",
                  help=f"{_funnel.responded} of {_funnel.sent} sent drew a "
                       "reply (interview, offer, or rejection).")
        r2.metric("Interview rate", f"{_funnel.interview_rate:.0f}%",
                  help=f"{_funnel.interviewed} of {_funnel.sent} sent reached "
                       "an interview or beyond.")
        r3.metric("Offer rate", f"{_funnel.offer_rate:.0f}%",
                  help=f"{_funnel.offers} of {_funnel.sent} sent became offers.")
    st.caption("Application outcomes + response rates (over apps actually "
               "sent) — manage on the 📋 Applications page.")
    # Per-résumé performance — which variant draws the best response. Only
    # résumés with at least one sent application are listed.
    _by_resume = funnel_by_resume(application_status_counts_by_resume())
    if _by_resume:
        with st.expander("📊 Response rate by résumé"):
            _rows = [
                {"Résumé": Path(_name).name, "Sent": _fn.sent,
                 "Response %": _fn.response_rate,
                 "Interview %": _fn.interview_rate,
                 "Offer %": _fn.offer_rate}
                for _name, _fn in sorted(
                    _by_resume.items(),
                    key=lambda kv: (kv[1].response_rate, kv[1].sent),
                    reverse=True)
            ]
            st.dataframe(_rows, hide_index=True, width="stretch")
            st.caption("Rates are over applications actually sent with each "
                       "résumé — pick the variant that's working.")

_SHOW_STEP = 25
_show = int(st.session_state.get("dash_show_n", _SHOW_STEP))
# Fetch one extra row to detect whether a "Show more" button is needed, then
# render only `_show` cards — rendering hundreds of cards at once was the main
# reason the dashboard felt slow.
jobs = load_jobs(resume_filter, only_scored, search_term,
                 location_filter, hide_senior, entry_only, starred_only,
                 strong_only=strong_only,
                 area=area, radius_miles=radius_miles,
                 include_remote=include_remote, limit=_show + 1)
_has_more = len(jobs) > _show
jobs = jobs[:_show]


# ── Quick-add a job from any URL ─────────────────────────────────
with st.expander("➕ Quick-add a job from any URL "
                 "(Greenhouse / Lever / Ashby / Workday / Built In / any link)"):
    st.caption(
        "Paste any job-posting URL you found in the wild. JobSprout fetches "
        "title / company / JD (clean fields from Greenhouse, Lever, Ashby; "
        "best-effort from the HTML for everything else), then you can edit "
        "and commit. Once added, it shows up in the dashboard and feeds the "
        "normal Apply / Generate flow.")
    _qa_url = st.text_input(
        "Job URL", placeholder="https://jobs.lever.co/spotify/...",
        key="quick_add_url",
    )
    cb1, cb2 = st.columns([1, 4])
    if cb1.button("🔍 Fetch", disabled=not _qa_url.strip(),
                  key="quick_add_fetch", width="stretch"):
        with st.spinner(f"Fetching ({detect_ats(_qa_url)})…"):
            try:
                st.session_state["quick_add_extracted"] = extract_job(
                    _qa_url.strip())
                # Reset the editable fields so the freshly-fetched values
                # populate them. A Streamlit widget keeps its prior keyed value
                # and IGNORES the `value=` arg, so without this a SECOND fetch
                # in the same session commits the PREVIOUS job's title/company
                # onto the new posting (verified live: a Scale AI URL got added
                # as "Claude Corps Fellow").
                for _k in ("qa_title", "qa_company", "qa_loc", "qa_jd_body"):
                    st.session_state.pop(_k, None)
            except Exception as e:
                st.session_state["quick_add_extracted"] = None
                st.error(f"Fetch failed: {type(e).__name__}: {e}")
    cb2.caption("Greenhouse / Lever / Ashby use their public JSON APIs · "
                "everything else parses meta tags + `<title>`")

    _ej = st.session_state.get("quick_add_extracted")
    if _ej:
        st.markdown(f"**Detected source:** `{_ej.source}` "
                    f"·  **id:** `{_ej.source_id or '—'}`")
        if _ej.warnings:
            for w in _ej.warnings:
                st.warning(w)
        ec1, ec2, ec3 = st.columns(3)
        title_in = ec1.text_input("Title", value=_ej.title, key="qa_title")
        company_in = ec2.text_input("Company", value=_ej.company, key="qa_company")
        location_in = ec3.text_input("Location", value=_ej.location, key="qa_loc")
        # Editable JD body. Sites like iCIMS / Workday block our automated
        # fetch (see _looks_js_blocked); the user can paste the JD text
        # straight in here so the row still gets a usable body for
        # selector + cover-letter generation. When the fetch succeeded we
        # show it collapsed by default so the form stays compact.
        _fetched_body = _ej.raw_jd_html or ""
        _has_body = len(_fetched_body.strip()) > 200
        # Did the fetcher already explain why the body is empty? If so, don't
        # repeat the warning above the paste box — the fetcher's message is
        # more specific (mentions JS / Cloudflare / HTTP status).
        _fetcher_already_warned = any(
            ("javascript" in (w or "").lower() or "blocked" in (w or "").lower()
             or "paste" in (w or "").lower())
            for w in (_ej.warnings or [])
        )
        if _has_body:
            st.caption(
                f"JD body fetched: **{len(_fetched_body)} chars**. "
                "Usually fine as-is — expand below only if you need to "
                "replace it with text you've pasted yourself.")
            with st.expander("✏️ Replace JD body (paste your own)"):
                jd_body_in = st.text_area(
                    "JD body (paste here to override the fetched text)",
                    value="", height=220, key="qa_jd_body",
                    placeholder="Paste the full job description here…",
                    help="Leave blank to keep the fetched body. Anything "
                         "you paste here REPLACES the fetched text.")
        else:
            if not _fetcher_already_warned:
                st.warning(
                    "No JD body was fetched (the site likely blocks "
                    "automated requests). Paste the job description text "
                    "below — without it, the selector can only match on "
                    "the title.")
            jd_body_in = st.text_area(
                "JD body",
                value="", height=240, key="qa_jd_body",
                placeholder="Paste the full job description here…")
        # Spell out WHY the button is disabled. The previous version just
        # greyed it out, and on a JS-blocked iCIMS fetch (where Title +
        # Company come back empty) the user clicked an unlabelled disabled
        # button → looked like "nothing happens". Tell them what to fill.
        _missing = []
        if not title_in.strip():
            _missing.append("Title")
        if not company_in.strip():
            _missing.append("Company")
        commit_disabled = bool(_missing)
        if commit_disabled:
            st.caption(
                f"⏸ **Add to dashboard** is disabled — fill in "
                f"{' and '.join(_missing)} above to enable it.")
        if st.button("✅ Add to dashboard",
                     disabled=commit_disabled,
                     key="quick_add_commit",
                     width="stretch"):
            new_id = None
            try:
                new_id = insert_extracted(
                    _ej,
                    company_override=company_in,
                    title_override=title_in,
                    location_override=location_in,
                    jd_body_override=jd_body_in,
                )
            except Exception as e:
                # SQLite UNIQUE constraint = same (source, source_id) already
                # in the table. Translate the gnarly error into something the
                # user can act on.
                msg = str(e)
                if "UNIQUE constraint failed" in msg and "jobs.source" in msg:
                    st.warning(
                        f"This job is already in your dashboard "
                        f"({company_in} · {title_in}). Search for it in "
                        f"the sidebar instead of adding a duplicate.")
                else:
                    st.error(f"Insert failed: {type(e).__name__}: {e}")
            # Only on success: confirm + refresh. The rerun lives OUTSIDE the
            # try so it can't be swallowed by `except`, and is gated on new_id
            # so a duplicate/error keeps its warning instead of being wiped.
            if new_id is not None:
                # A successful add must never read as "nothing happened" AND the
                # job must be findable. So: an instant toast, a confirmation
                # banner with a link to the posting (rendered at the top after
                # the rerun), and we filter the Search box to this job so it's
                # the top card instead of lost among thousands of rows.
                st.toast(f"Added Job #{new_id}: {title_in}", icon="✅")
                st.session_state["quick_add_added"] = {
                    "id": new_id, "title": title_in, "company": company_in,
                    "url": _ej.url or "",
                }
                st.session_state["quick_add_pending_search"] = company_in
                st.session_state.pop("quick_add_extracted", None)
                st.session_state.pop("quick_add_url", None)
                # Rerun so the freshly inserted row shows in the dashboard
                # immediately. The job list above is queried BEFORE this insert,
                # so without a rerun the new row would only appear on the user's
                # next interaction (the QA "row doesn't show until I click
                # something" gap).
                st.rerun()
if not jobs:
    st.info("No jobs yet. Use **Refresh** in the sidebar, then run the pipeline.")
    st.stop()

for j in jobs:
    _flag = j.get("fit_flag") or "—"
    _escore = j.get("evidence_score")
    _ev = {}
    if j.get("evidence_json"):
        try:
            _ev = json.loads(j["evidence_json"])
        except (ValueError, TypeError):
            _ev = {}
    _flag_icon = {"Strong fit": "🟢", "Stretch": "🟡", "Skip": "⚪"}.get(_flag, "·")
    _flag_disp = f"{_flag_icon} **{_flag}**"
    if _escore is not None:
        _flag_disp += f" ({_escore})"
    review = bool(j.get("review_required"))
    stretch = bool(j.get("stretch"))
    applied = j.get("status") == "applied"
    entry = is_entry_level_title(j.get("title") or "")
    starred = bool(j.get("starred"))
    badges = ""
    if starred:
        badges += " ⭐"
    if entry:
        badges += " 🌱"
    if applied:
        badges += " ✅"
    if review:
        badges += " ⚠️"
    if stretch:
        badges += " 🚀"

    with st.container(border=True):
        head_cols = st.columns([10, 1])
        head_cols[0].markdown(
            f"**{j['title']}** — {j['company']}  ·  {_flag_disp}{badges}"
        )
        # Inline star toggle: solid when starred, outline when not.
        star_icon = "★" if starred else "☆"
        if head_cols[1].button(star_icon, key=f"star_{j['id']}",
                               help=("Unstar" if starred else
                                     "Star — add to shortlist")):
            set_job_starred(j["id"], not starred)
            st.rerun()
        meta = [j.get("location") or "—", j.get("source", ""),
                j.get("archetype") or "—",
                j.get("recommended_resume") or "—"]
        st.caption("  ·  ".join(str(m) for m in meta))
        # Visibility only — the evidence score is unchanged. Famous-brand
        # entry roles draw 400+ applicants; referrals take ~72% of interviews.
        if is_high_competition(j.get("company")):
            st.caption(_competition_hint)
        # The "why" behind the flag — concrete parsed signals (rule-based).
        if _ev:
            _ry = _ev.get("required_years")
            _sm, _sx = _ev.get("salary_min"), _ev.get("salary_max")
            _sk = (_ev.get("required_skills") or []) + (_ev.get("bonus_skills") or [])
            _fam = _ev.get("role_family")
            _why = [
                f"exp req: {_ry}+ yrs" if _ry else "exp req: —",
                f"degree: {_ev.get('degree_required') or '—'}",
                # \$ so the $…$ pair isn't parsed as KaTeX math by st.caption.
                (f"salary: \\${_sm:,}–\\${_sx:,}" if _sm and _sx
                 else f"salary: \\${_sm:,}+" if _sm else "salary: —"),
                f"your skills in reqs: {', '.join(_sk) if _sk else '—'}",
            ]
            if _fam:
                _why.append(f"fit: {_fam}")
            # Coverage of the JD's OWN parsed requirements (when extracted) —
            # the most direct "do I qualify" signal.
            _cov = _ev.get("skill_coverage")
            if _cov and len(_cov) == 2 and _cov[1]:
                _why.append(f"qualifies: {_cov[0]}/{_cov[1]} required skills")
            st.caption("🔎  " + "   ·   ".join(_why))
            if _ev.get("dropped") and _ev.get("drop_reasons"):
                st.caption("🚫 filtered: " + "; ".join(_ev["drop_reasons"]))
            # Legitimacy heads-up for kept-but-flagged postings (scam DROPS
            # already show under "filtered" above).
            elif _ev.get("legit_flag") == "Caution" and _ev.get("scam_signals"):
                st.caption("⚠️ heads-up: " + "; ".join(_ev["scam_signals"]))
        # JD body snippet — 2-3 lines stripped of HTML for quick triage.
        snip = _jd_snippet(j.get("raw_jd_html") or "")
        if snip:
            st.caption(snip)

        if review:
            st.warning("Review required before applying — read the JD and "
                       "confirm the resume fit.")

        with st.expander("Details"):
            if _ev.get("breakdown"):
                st.markdown("**Why this score (evidence overlap):**")
                for _reason, _pts in _ev["breakdown"]:
                    st.markdown(f"- `{_pts:+d}`  {_reason}")
            if j.get("match_explanation"):
                st.markdown("**Why this matches:** "
                            + j["match_explanation"].replace("$", "\\$"))
            parsed = j.get("parsed_jd_json")
            if parsed:
                try:
                    pj = json.loads(parsed)
                    if pj.get("summary"):
                        st.markdown("**JD summary:** "
                                    + pj["summary"].replace("$", "\\$"))
                    if pj.get("required_skills"):
                        # The extractor lists requirement SENTENCES, not atomic
                        # skills — so mark a requirement ✅ when one of your
                        # résumé skills is named INSIDE it (showing which), ⬜
                        # when none is. (Checking the whole phrase against the
                        # résumé wrongly showed everything as missing.)
                        req = pj["required_skills"][:12]
                        rmatches = requirement_matches(req)
                        have = sum(1 for _, hits in rmatches if hits)
                        st.markdown(f"**Requirements you have a skill for "
                                    f"({have}/{len(rmatches)}):**")
                        for r_text, hits in rmatches:
                            mark = "✅" if hits else "⬜"
                            note = f"  _({', '.join(hits[:4])})_" if hits else ""
                            r_safe = r_text.replace("$", "\\$")
                            st.markdown(f"- {mark} {r_safe}{note}")
                    if pj.get("seniority"):
                        st.caption(
                            f"seniority: {pj['seniority']} · "
                            f"years: {pj.get('years_experience') or 'n/a'}"
                        )
                except (ValueError, TypeError):
                    pass
            st.markdown(f"**Recommended resume:** {j.get('recommended_resume') or '—'}")
            st.markdown(f"**Archetype:** {j.get('archetype') or '—'}")

        # Card-level actions: go straight from this job to generating its
        # documents or applying — no re-finding it in a dropdown. We stash the
        # target id + the company so the destination page surfaces it first.
        _ca, _cg, _co = st.columns(3)
        if _cg.button("✍️ Generate", key=f"go_gen_{j['id']}", width="stretch",
                      help="Tailor a résumé + cover letter for this job"):
            st.session_state["gen_jump_to_job"] = j["id"]
            st.session_state["gen_jump_company"] = j["company"]
            st.switch_page("pages/2_Generate_Documents.py")
        if _ca.button("📨 Apply", key=f"go_apply_{j['id']}", width="stretch",
                      help="Open this job on the Apply page"):
            st.session_state["apply_jump_to_job"] = j["id"]
            st.session_state["apply_jump_company"] = j["company"]
            st.switch_page("pages/3_Apply.py")
        if j.get("url"):
            _co.link_button("Open ↗", j["url"], width="stretch")

if _has_more:
    if st.button(f"⬇️  Show {_SHOW_STEP} more  (showing {_show} so far)",
                 width="stretch", key="dash_show_more"):
        st.session_state["dash_show_n"] = _show + _SHOW_STEP
        st.rerun()
