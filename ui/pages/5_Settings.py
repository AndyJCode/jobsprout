"""
Phase 3.6 — Settings (Streamlit page).

Edit JobSprout's filter preferences without touching source code:

  * Location buckets (NYC / Remote / Hybrid + your own)
  * Senior-title keywords (what counts as "senior" for the 🚀 badge / hide)
  * Junior-title keywords (what counts as "entry-level" for the 🌱 badge)
  * Max years of experience the JD can demand
  * Employment types you'll consider

All changes are written to `data/user_preferences.json` and picked up
immediately on the next page render of the dashboard / Generate / Apply.
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from agents.writer.queue_widget import render_queue_sidebar  # noqa: E402
from data.file_management import (  # noqa: E402
    delete_resume,
    delete_voice_sample,
    list_resumes,
    list_voice_samples,
    reembed_voice_samples,
    save_resume,
    save_voice_sample,
)
from data.user_preferences import (  # noqa: E402
    DEFAULTS,
    EMPLOYMENT_TYPE_OPTIONS,
    EXPERIENCE_LEVELS,
    experience_level_label,
    load_preferences,
    sanitise_keyword_list,
    sanitise_location_buckets,
    save_preferences,
)

st.set_page_config(page_title="JobSprout · Settings", page_icon="⚙️",
                   layout="wide")
render_queue_sidebar()
st.title("⚙️ Settings")
st.caption("Tune which jobs show up across the dashboard, Generate, and "
           "Apply pages. Saves to `data/user_preferences.json`.")

prefs = load_preferences()


# ── Location buckets ───────────────────────────────────────────────
st.subheader("📍 Location buckets")
st.caption("Each bucket maps a name (e.g. 'NYC') to one or more keyword "
           "substrings. A job matches the bucket if its `location` field "
           "contains any of the keywords (case-insensitive). Add a row at "
           "the bottom to define a new bucket. Empty rows are dropped.")

_loc_rows = [
    {"Bucket": name, "Keywords": ", ".join(kws)}
    for name, kws in (prefs.get("location_buckets") or {}).items()
]
edited_loc = st.data_editor(
    _loc_rows,
    num_rows="dynamic", width="stretch",
    column_config={
        "Bucket":   st.column_config.TextColumn(width="small"),
        "Keywords": st.column_config.TextColumn(
            "Keywords (comma-separated, lowercased)", width="large"),
    },
    key="loc_buckets_editor",
)


# ── Senior / junior keywords ──────────────────────────────────────
st.subheader("🚀 Senior-title keywords  /  🌱 Junior-title keywords")
st.caption("One keyword per line, lowercased. Senior keywords flag jobs "
           "as 🚀 stretch + hide-by-default. Junior keywords flag jobs as "
           "🌱 entry-level (+ are required for the 'Entry/junior only' "
           "filter). 'intern' as a word is handled separately to avoid "
           "matching 'international' / 'internal' — you don't need to "
           "list it explicitly.")
sk_col, jk_col = st.columns(2)
sk_text = sk_col.text_area(
    "Senior keywords (one per line)",
    value="\n".join(prefs.get("senior_keywords") or []),
    height=240, key="senior_kw_editor",
)
jk_text = jk_col.text_area(
    "Junior keywords (one per line)",
    value="\n".join(prefs.get("junior_keywords") or []),
    height=240, key="junior_kw_editor",
)


# ── Experience level ──────────────────────────────────────────────
st.subheader("📊 Your experience level")
st.caption("Pick the level you're applying at. Jobs whose parsed JD "
           "requires MORE years than this cap are hidden (jobs without a "
           "parsed JD are kept — we'd rather show a maybe than hide a "
           "real fit). The presets give a 1-year stretch margin so an "
           "entry-level candidate still sees '1+ year' roles.")
_labels = [label for label, _ in EXPERIENCE_LEVELS]
_current_label = experience_level_label()
_chosen_label = st.radio(
    "Experience level", _labels,
    index=_labels.index(_current_label) if _current_label in _labels else 0,
    key="experience_level_choice", horizontal=False,
)
new_max_years = next(cap for label, cap in EXPERIENCE_LEVELS
                     if label == _chosen_label)
if new_max_years is None:
    st.caption("✓ No experience cap — all jobs shown.")
else:
    st.caption(f"✓ Hiding jobs whose JD demands more than **{new_max_years}** year(s).")


# ── Employment types ──────────────────────────────────────────────
st.subheader("⏱️ Employment types you'll consider")
st.caption("Empty = no filter (show everything). When set, jobs whose "
           "parsed JD names an employment type outside this list are "
           "hidden; jobs without a parsed type are kept.")
new_emp_types = st.multiselect(
    "Employment types", EMPLOYMENT_TYPE_OPTIONS,
    default=[e for e in (prefs.get("employment_types") or [])
             if e in EMPLOYMENT_TYPE_OPTIONS],
    key="employment_types_editor",
)


# ── Save / reset ──────────────────────────────────────────────────
st.divider()
b1, b2 = st.columns([3, 1])
if b1.button("💾 Save preferences", type="primary",
             width="stretch"):
    prefs["location_buckets"] = sanitise_location_buckets(edited_loc)
    prefs["senior_keywords"] = sanitise_keyword_list(sk_text)
    prefs["junior_keywords"] = sanitise_keyword_list(jk_text)
    prefs["max_years_experience"] = new_max_years
    prefs["employment_types"] = new_emp_types
    save_preferences(prefs)
    st.success("Preferences saved. They take effect on the next page "
               "render of the dashboard / Generate / Apply.")
if b2.button("Reset to defaults", width="stretch"):
    save_preferences(DEFAULTS)
    st.success("Reset to defaults. Refresh the page to see the values.")

with st.expander("Current preferences JSON"):
    import json as _json
    st.code(_json.dumps(load_preferences(), indent=2), language="json")


# ── Résumé variants ───────────────────────────────────────────────
st.divider()
st.subheader("📄 Résumé variants  (data/resumes/)")
st.caption("Pre-generated PDF résumés used by the selector. The dashboard "
           "picks one per job via archetype + title rules. Filenames "
           "matter — RESUME_SELECTION_RULES.md and the matcher refer to "
           "them by name (e.g. `Resume_Data_Analyst.pdf`).")

_resumes = list_resumes()
if _resumes:
    for rf in _resumes:
        rcols = st.columns([4, 2, 1])
        rcols[0].markdown(f"📄 **{rf.name}**")
        rcols[1].caption(f"{rf.size/1024:.1f} KB · "
                         f"{rf.modified.replace('T',' ').replace('+00:00',' UTC')}")
        if rcols[2].button("Delete", key=f"del_resume_{rf.name}",
                           width="stretch"):
            ok = delete_resume(rf.name)
            if ok:
                st.toast(f"Removed {rf.name}", icon="🗑️")
                st.rerun()
            else:
                st.error(f"Couldn't delete {rf.name}.")
else:
    st.info("No PDF résumés in `data/resumes/` yet — upload one below.")

uploaded_resume = st.file_uploader(
    "Upload a new résumé PDF",
    type=["pdf"], accept_multiple_files=False,
    key="resume_uploader",
)
if uploaded_resume is not None:
    if st.button("💾 Save uploaded résumé", key="save_uploaded_resume",
                 width="stretch"):
        try:
            saved = save_resume(uploaded_resume.name,
                                uploaded_resume.getvalue())
            st.success(f"Saved {saved.name} ({saved.stat().st_size:,} bytes). "
                       "Re-run `scripts/reselect_resumes.py` so the matcher "
                       "considers it for new jobs.")
            st.rerun()
        except ValueError as e:
            st.error(str(e))
        except Exception as e:
            st.error(f"Save failed: {type(e).__name__}: {e}")


# ── Voice anchors (real_samples) ──────────────────────────────────
st.divider()
st.subheader("🎙️ Voice anchors  (data/voice_anchors/real_samples/)")
st.caption("Your own unassisted writing — drives the **default** voice "
           "for cover letters + application answers. Add markdown or "
           "plain-text files. After save, click **Re-embed** so the "
           "Qdrant `voice_anchors_real` collection picks up the change. "
           "(Don't mix in AI-polished writing — those go in "
           "`polished_examples/` and are only used in Premium mode.)")

_samples = list_voice_samples()
if _samples:
    for vf in _samples:
        vcols = st.columns([4, 2, 1])
        vcols[0].markdown(f"📝 **{vf.name}**  ·  {vf.preview or '(empty)'}")
        vcols[1].caption(f"{vf.size:,} B · "
                         f"{vf.modified.replace('T',' ').replace('+00:00',' UTC')}")
        if vcols[2].button("Delete", key=f"del_voice_{vf.name}",
                           width="stretch"):
            ok = delete_voice_sample(vf.name)
            if ok:
                st.toast(f"Removed {vf.name}", icon="🗑️")
                st.rerun()
            else:
                st.error(f"Couldn't delete {vf.name}.")
else:
    st.info("No voice samples yet — add a markdown or .txt file below.")

uploaded_voice = st.file_uploader(
    "Upload a new voice sample (.md or .txt)",
    type=["md", "markdown", "txt"], accept_multiple_files=False,
    key="voice_uploader",
)
if uploaded_voice is not None:
    if st.button("💾 Save voice sample", key="save_uploaded_voice",
                 width="stretch"):
        try:
            saved = save_voice_sample(uploaded_voice.name,
                                      uploaded_voice.getvalue())
            st.success(f"Saved {saved.name}. Click **Re-embed** below so "
                       "the writer model retrieves the new sample.")
            st.rerun()
        except ValueError as e:
            st.error(str(e))
        except Exception as e:
            st.error(f"Save failed: {type(e).__name__}: {e}")

if st.button("🔄 Re-embed voice anchors into Qdrant",
             key="reembed_voice", width="stretch"):
    with st.spinner("Re-embedding via bge-m3…"):
        ok, msg = reembed_voice_samples()
    (st.success if ok else st.error)(msg)
