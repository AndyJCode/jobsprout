"""
Phase 2 — Generate Documents (Streamlit page).

Pick a scored job and queue a voice-matched cover letter for generation.
Generation runs in a BACKGROUND worker (~15 min on local hardware) — the
click returns immediately and the result lands on disk when ready. Track
progress in the sidebar's 🛠 Generation queue; you can browse other pages
while it runs.

Filesystem is the source of truth: if a letter already exists for the
selected job, the page shows it (with downloads) and offers a Regenerate
button. Navigating away and back never loses the work.

Run via:  uv run streamlit run ui/app.py   (this is the 2nd page)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import asyncio  # noqa: E402

from agents.applier.prepare import resolve_cover_letter  # noqa: E402
from agents.extractor.extract import clean_html  # noqa: E402
from agents.writer.docx_render import (  # noqa: E402
    APPLICATIONS_DIR,
    _sanitize,
    read_tailored_resume_text,
    save_edited_cover_letter,
    save_tailored_resume,
)
from agents.writer.queue import GenerationQueue  # noqa: E402
from agents.writer.resume_tailor import tailor_resume  # noqa: E402
from agents.writer.resume_tailor import to_text as resume_to_text  # noqa: E402
from ui._preview import application_preview  # noqa: E402
from ui._filters import area_clause, area_controls  # noqa: E402
from agents.writer.queue_widget import render_queue_sidebar  # noqa: E402
from data.db import (  # noqa: E402
    employment_type_clause,
    get_connection,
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

RESUMES = [
    "Resume_Data_Analyst.pdf", "Resume_AI_Engineer.pdf",
    "Resume_Business_Analyst.pdf", "Resume_Finance.pdf", "Resume_generic.pdf",
    "Resume_Healthcare.pdf", "Resume_Marketing_Analytics.pdf",
    "Resume_Operations_Risk.pdf", "Resume_Product_Analyst.pdf",
    "Resume_Public_Sector.pdf", "Resume_Surveillance.pdf",
]
MIME = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}

st.set_page_config(page_title="JobSprout · Generate", page_icon="📝",
                   layout="wide")
render_queue_sidebar()
st.title("📝 Generate Application Documents")


def load_scored_jobs(limit: int = 60,
                     locations: list[str] | None = None,
                     hide_senior: bool = True,
                     entry_only: bool = False,
                     search: str = "",
                     area: str = "Any",
                     radius_miles: int = 50,
                     include_remote: bool = True,
                     added_only: bool = False) -> list[dict]:
    # Eligibility = the evidence score (every scored job has one), NOT the old
    # embedding fit_score that quick-add / bulk-score never set. Keeps this page
    # consistent with the dashboard and the Apply page.
    clauses = ["evidence_score IS NOT NULL", "status != 'expired'"]
    params: list = []
    if added_only:
        clauses.append("source = 'manual'")   # just your URL-added jobs
    search = (search or "").strip()
    if search:
        clauses.append("(LOWER(company) LIKE ? OR LOWER(title) LIKE ?)")
        like = f"%{search.lower()}%"
        params.extend([like, like])
    loc_sql = location_where_clause(locations)
    if loc_sql:
        clauses.append(f"({loc_sql} OR source = 'manual')")
    # Jobs added by URL bypass the senior/entry/years filters — added on purpose.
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
    q = ("SELECT id, company, title, location, fit_score, evidence_score, "
         "fit_flag, source, recommended_resume, archetype FROM jobs WHERE "
         + " AND ".join(clauses)
         + " ORDER BY (source != 'manual'),"
         " CASE fit_flag WHEN 'Strong fit' THEN 0 WHEN 'Stretch'"
         " THEN 1 WHEN 'Skip' THEN 2 ELSE 3 END, evidence_score DESC,"
         " created_at DESC LIMIT ?")
    params.append(limit)
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def _bundle_paths(company: str, title: str) -> dict[str, Path | None]:
    base = f"{_sanitize(company)}_{_sanitize(title)}_cover_letter"
    docx = APPLICATIONS_DIR / f"{base}.docx"
    pdf = APPLICATIONS_DIR / f"{base}.pdf"
    res_base = f"{_sanitize(company)}_{_sanitize(title)}_resume"
    resume = None
    for ext in (".pdf", ".docx"):   # never the .txt source sidecar
        cand = APPLICATIONS_DIR / f"{res_base}{ext}"
        if cand.exists():
            resume = cand
            break
    return {
        "cover_letter": docx if docx.exists() else None,
        "cover_letter_pdf": pdf if pdf.exists() else None,
        "resume": resume,
    }


def _download(label: str, p: Path, key: str) -> None:
    st.download_button(
        f"⬇️ {label}", data=p.read_bytes(), file_name=p.name,
        mime=MIME.get(p.suffix.lower(), "application/octet-stream"), key=key,
    )


# Jump-from-dashboard: a card's "✍️ Generate" stashes the job id + company. Seed
# the search and clear the distance filter BEFORE those widgets are created so
# the picked job is in the list regardless of where it is.
_jump_co = st.session_state.pop("gen_jump_company", None)
if _jump_co is not None:
    st.session_state["gen_search"] = _jump_co
    st.session_state["gen_area"] = "Any (no distance filter)"

_added_only = st.checkbox(
    "📌 Show only jobs I added by URL",
    value=False, key="gen_added_only",
    help="Turn the picker into a clean list of just the jobs you quick-added "
         "from a URL, so you can go straight to generating documents.",
)
_search = st.text_input(
    "🔎 Find a job", placeholder="company or title — e.g. a job you added by URL",
    key="gen_search",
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
         "manager / head of / III / IV. (Jobs you added by URL are always shown.)",
)
_entry_only = _fcol3.checkbox(
    "Entry/junior only", value=False,
    help="Show only entry-level / junior / intern / new-grad / 'I' suffix titles.",
)
_area, _radius, _remote = area_controls(st, "gen")
jobs = load_scored_jobs(locations=_loc_filter, hide_senior=_hide_senior,
                        entry_only=_entry_only, search=_search,
                        area=_area, radius_miles=_radius, include_remote=_remote,
                        added_only=_added_only)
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


def _gen_label(j: dict) -> str:
    flag = j.get("fit_flag") or "—"
    score = j.get("evidence_score")
    score_txt = f" {score}" if score is not None else ""
    added = "  📌 added by you" if j.get("source") == "manual" else ""
    return f"{j['company']} — {j['title']}  [{flag}{score_txt}]{added}"


labels = [_gen_label(j) for j in jobs]
# Jump-from-dashboard: select the requested job in the picker (search was seeded
# above so it's present in the list).
_target = st.session_state.pop("gen_jump_to_job", None)
if _target is not None:
    for i, _j in enumerate(jobs):
        if _j["id"] == _target:
            st.session_state["gen_job_idx"] = i
            break
idx = st.selectbox("Pick a job", range(len(jobs)),
                   format_func=lambda i: labels[i], key="gen_job_idx")
job = jobs[idx]

default_resume = job["recommended_resume"] or "Resume_generic.pdf"
default_arch = job["archetype"] or "TECH_DATA"

c1, c2 = st.columns(2)
resume = c1.selectbox(
    "Resume variant (auto-selected; override allowed)", RESUMES,
    index=RESUMES.index(default_resume) if default_resume in RESUMES else 0,
    key=f"gen_resume_{job['id']}",
)
c2.text_input("Archetype", value=default_arch, disabled=True,
              key=f"gen_arch_{job['id']}")
st.caption(f"{job['company']} · {job['title']} · {job['location'] or '—'}")

# ── State ──────────────────────────────────────────────────────────
q = GenerationQueue.get()
is_in_queue = q.is_active(job["id"])
existing_path, existing_text = resolve_cover_letter(job["company"], job["title"])
on_disk = bool(existing_path)


def _enqueue(force_label: str) -> None:
    if q.enqueue(job["id"], job["company"], job["title"],
                 resume_override=resume):
        st.toast(f"Queued: {job['company']} — {job['title'][:40]}", icon="🛠")
    st.rerun()


# ── Action / status row ───────────────────────────────────────────
if is_in_queue:
    st.info("⏳ This job is currently in the **🛠 Generation queue** "
            "(see the sidebar). You can navigate to any other page — the "
            "letter will appear here when it's done.")
elif on_disk:
    if st.button("🔄 Regenerate cover letter  (~15 min)",
                 width="stretch"):
        _enqueue("regenerate")
else:
    if st.button("✍️ Generate cover letter  (~15 min)",
                 width="stretch"):
        _enqueue("generate")

# ── Result display: existing letter from disk ─────────────────────
if on_disk:
    st.success(f"✅ Already generated — {existing_path.name}")
    # Show the quality report from the sidecar (written when this letter
    # was generated). The sidecar is dropped on edit so what's shown here
    # always corresponds to the current text on disk OR is absent.
    qa_path = existing_path.with_suffix(".qa.json")
    if qa_path.exists():
        try:
            qa = json.loads(qa_path.read_text(encoding="utf-8"))
        except Exception:
            qa = None
        if qa:
            stamp = (qa.get("generated_at") or "")[:16]
            if qa.get("passed"):
                st.success(
                    f"Quality gate PASSED · {qa['word_count']} words · "
                    f"avg sentence {qa['sentence_avg']:.1f}"
                    + (f"  (generated {stamp})" if stamp else "")
                )
            else:
                st.warning("Quality gate flagged: "
                           + "; ".join(qa.get("violations") or []))
            if qa.get("numeric_violations"):
                st.error("Unverified numbers: "
                         + "; ".join(qa["numeric_violations"]))
            # Advisory voice score from the judge agent (when it ran).
            if qa.get("voice_score") is not None:
                vs = qa["voice_score"]
                line = f"🗣️ Voice match {vs}/10 (advisory)"
                if qa.get("voice_issues"):
                    line += " — " + "; ".join(qa["voice_issues"])
                (st.success if vs >= 7 else st.warning)(line)
    else:
        st.caption("(no quality report — letter was edited or generated "
                   "before the QA-sidecar feature)")
    st.subheader("Cover letter  (editable)")
    edited = st.text_area("cover_letter", existing_text, height=380,
                          label_visibility="collapsed",
                          key=f"gen_edit_{job['id']}")
    if edited != existing_text:
        if st.button("💾 Save changes", key=f"gen_save_{job['id']}",
                     width="stretch"):
            save_edited_cover_letter(
                job["company"], job["title"], resume, edited)
            st.toast("Cover letter saved", icon="💾")
            st.rerun()
    else:
        st.caption("No unsaved changes.")
    bundle = _bundle_paths(job["company"], job["title"])
    st.subheader("Download")
    if bundle["cover_letter_pdf"]:
        _download("Cover letter (.pdf)", bundle["cover_letter_pdf"],
                  f"dl_pdf_{job['id']}")
    if bundle["cover_letter"]:
        _download("Cover letter (.docx)", bundle["cover_letter"],
                  f"dl_docx_{job['id']}")
    if bundle["resume"]:
        _download(f"Resume ({bundle['resume'].suffix.lstrip('.')})",
                  bundle["resume"], f"dl_resume_{job['id']}")
elif not is_in_queue:
    st.caption("No cover letter generated yet for this job.")

# ── Tailored résumé (conservative; edit → save → PDF) ──────────────
st.divider()
st.subheader("🎯 Tailored résumé")
st.caption(
    "Reorders the skills you ALREADY have to surface this job's keywords and "
    "rewrites only the summary line — every skill is validated against your "
    f"résumé facts ({resume}); nothing is invented. Edit anything, then Save "
    "to PDF (this becomes the résumé attached on the Apply page)."
)
_rkey = f"resume_text_{job['id']}"
_existing_resume = read_tailored_resume_text(job["company"], job["title"])
_btn = ("🔄 Re-tailor (discards edits)" if _existing_resume
        else f"🎯 Tailor résumé from {resume}")
if st.button(_btn, key=f"tailor_btn_{job['id']}", width="stretch"):
    with st.spinner("Tailoring résumé…"):
        with get_connection() as _c:
            _row = _c.execute(
                "SELECT raw_jd_html, parsed_jd_json FROM jobs WHERE id=?",
                (job["id"],)).fetchone()
        _jd = clean_html((_row["raw_jd_html"] if _row else "") or "")
        _jd_skills = None
        if _row and _row["parsed_jd_json"]:
            try:
                _jd_skills = json.loads(
                    _row["parsed_jd_json"]).get("required_skills")
            except (ValueError, AttributeError):
                _jd_skills = None
        _t = asyncio.run(tailor_resume(resume, job["company"], job["title"],
                                       _jd, _jd_skills))
        _text = resume_to_text(_t)
        _saved = save_tailored_resume(job["company"], job["title"], _text)
        if _saved.get("pages", 1) > 1:
            st.warning("⚠️ The tailored résumé overflows one page — trim a "
                       "bullet or two in the editor below, then Save.")
        st.session_state[_rkey] = _text
        st.session_state[f"{_rkey}_matched"] = _t.matched_skills
        st.session_state[f"{_rkey}_gap"] = _t.gap_skills
        st.session_state[f"{_rkey}_tailored"] = _t.summary_tailored
    st.rerun()

_resume_text = st.session_state.get(_rkey) or _existing_resume
if _resume_text:
    _matched = st.session_state.get(f"{_rkey}_matched")
    if _matched:
        st.caption("✅ Surfaced your matching skills: " + ", ".join(_matched))
    _gap = st.session_state.get(f"{_rkey}_gap")
    if _gap:
        st.warning("⚠️ This job also asks for skills NOT on your résumé — "
                   "left OUT on purpose (adding them would be a fabrication): "
                   + ", ".join(_gap))
    if st.session_state.get(f"{_rkey}_tailored") is False:
        st.caption("(summary kept as-is — the tailored rewrite didn't pass the "
                   "no-hallucination check, so the original was preserved)")
    _r_edited = st.text_area("tailored_resume", _resume_text, height=440,
                             label_visibility="collapsed",
                             key=f"resume_edit_{job['id']}")
    if _r_edited != _resume_text:
        if st.button("💾 Save résumé → PDF", key=f"resume_save_{job['id']}",
                     width="stretch"):
            _saved = save_tailored_resume(job["company"], job["title"],
                                          _r_edited)
            if _saved.get("pages", 1) > 1:
                st.warning("⚠️ Still over one page — trim more before "
                           "attaching.")
            st.session_state[_rkey] = _r_edited
            st.toast("Résumé saved", icon="💾")
            st.rerun()
    else:
        st.caption("No unsaved changes.")
    _rb = _bundle_paths(job["company"], job["title"])
    if _rb["resume"]:
        _download(f"Tailored résumé ({_rb['resume'].suffix.lstrip('.')})",
                  _rb["resume"], f"dl_tailored_resume_{job['id']}")

# ── Formatted preview (exactly as submitted) ───────────────────────
_pv = _bundle_paths(job["company"], job["title"])
if _pv["cover_letter_pdf"] or (_pv["resume"] and _pv["resume"].suffix == ".pdf"):
    st.divider()
    with st.expander("📄 Preview (exactly as it will be submitted)"):
        application_preview(
            _pv["cover_letter_pdf"],
            _pv["resume"] if _pv["resume"] and _pv["resume"].suffix == ".pdf"
            else None,
        )
