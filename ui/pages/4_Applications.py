"""
Phase 3.4 — Applications (Streamlit page).

A history of everything you've submitted: company, title, when, which
resume, and current status (update it as you hear back). Each card has a
follow-up notes field that auto-saves on change. Filter by status to
focus on what's open. Plus the daily / weekly caps at a glance.

Read + status/notes updates only — no LLM, no browser.

Run:  uv run streamlit run ui/app.py      (this is the 4th page)
"""

from __future__ import annotations

import csv
import io
import sys
from datetime import datetime, UTC
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from agents.writer.queue_widget import render_queue_sidebar  # noqa: E402
from ui._downloads import bundle_paths, file_download  # noqa: E402
from data.db import (  # noqa: E402
    get_today_counts,
    get_week_counts,
    list_applications,
    update_application_notes,
    update_application_status,
)

st.set_page_config(page_title="JobSprout · Applications", page_icon="📋",
                   layout="wide")
render_queue_sidebar()
st.title("📋 Applications")

STATUSES = ["submitted", "interview", "offer", "rejected", "withdrawn"]


FOLLOWUP_DAYS = 7  # nudge to follow up on 'submitted' apps older than this


def _on_status_change(app_id: int) -> None:
    update_application_status(app_id, st.session_state[f"status_{app_id}"])


def _on_notes_change(app_id: int) -> None:
    update_application_notes(app_id, st.session_state[f"notes_{app_id}"])


def _days_since(iso_str: str | None) -> int | None:
    if not iso_str:
        return None
    try:
        # SQLite datetime('now') returns naive UTC; compare with naive UTC now.
        dt = datetime.fromisoformat(iso_str.replace("Z", "")[:19])
        now_naive = datetime.now(UTC).replace(tzinfo=None,
                                                       microsecond=0)
        return (now_naive - dt).days
    except Exception:
        return None


def _apps_to_csv(apps: list[dict]) -> str:
    """Build a CSV string from the applications list — useful for external
    spreadsheets / follow-up tracking outside JobSprout."""
    buf = io.StringIO()
    cols = ["applied_at", "company", "title", "status", "resume_used",
            "cover_letter_path", "source", "url", "notes"]
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    for a in apps:
        w.writerow({k: (a.get(k) or "") for k in cols})
    return buf.getvalue()


apps = list_applications()
today, week = get_today_counts(), get_week_counts()

c1, c2, c3, c4 = st.columns([1, 1, 1, 1])
c1.metric("Total submitted", len(apps))
c2.metric("Today", f"{today['applications']} / 5")
c3.metric("This week", f"{week['applications']} / 30")
if apps:
    c4.download_button(
        "⬇️ Export CSV",
        data=_apps_to_csv(apps).encode("utf-8"),
        file_name="jobsprout_applications.csv",
        mime="text/csv", width="stretch",
        help="Download all applications (incl. notes) as CSV.",
    )

if not apps:
    st.info("No applications recorded yet. Submit one from the 📨 Apply page.")
    st.stop()

# ── Status filter ─────────────────────────────────────────────────
# Per-status counts on the chips so you see at a glance how many are open.
counts: dict[str, int] = {s: 0 for s in STATUSES}
for a in apps:
    s = a["status"] if a["status"] in STATUSES else "submitted"
    counts[s] += 1
chip_labels = ["All"] + [f"{s} ({counts[s]})" for s in STATUSES]
choice = st.radio("Filter by status", chip_labels, horizontal=True,
                  label_visibility="collapsed")
chosen_status = None if choice == "All" else choice.split(" (")[0]
visible = apps if chosen_status is None else [
    a for a in apps if (a["status"] or "submitted") == chosen_status
]
if not visible:
    st.info(f"No applications with status '{chosen_status}' yet.")
    st.stop()

st.divider()
for a in visible:
    with st.container(border=True):
        when = (a["applied_at"] or "")[:16].replace("T", " ")
        cur = a["status"] if a["status"] in STATUSES else "submitted"
        # Follow-up nudge: 'submitted' apps with no status update after N days.
        days = _days_since(a["applied_at"])
        followup = (cur == "submitted" and days is not None
                    and days >= FOLLOWUP_DAYS)
        head = f"**{a['title'] or '(job removed)'}** — {a['company'] or '—'}"
        if followup:
            head += f"   ⏰ **follow up?** ({days}d since submitted)"
        st.markdown(head)
        st.caption(f"{when or '—'}  ·  resume: {a['resume_used'] or '—'}  ·  "
                   f"{a['source'] or '—'}")

        cols = st.columns([2, 1, 1, 1])
        cols[0].selectbox(
            "Status", STATUSES, index=STATUSES.index(cur),
            key=f"status_{a['id']}", on_change=_on_status_change,
            args=(a["id"],), label_visibility="collapsed",
        )
        if a["url"]:
            cols[1].link_button("Job ↗", a["url"], width="stretch")
        # Personal copies of what was sent. The recorded paths are preferred;
        # fall back to the per-job bundle in data/applications (covers records
        # written before a path was stored, or letters generated later).
        _b = bundle_paths(a["company"] or "", a["title"] or "")
        _cl = a["cover_letter_path"]
        file_download(cols[2], "Cover letter",
                      _cl if _cl and Path(_cl).exists()
                      else _b["cover_letter_pdf"] or _b["cover_letter_docx"],
                      key=f"cl_{a['id']}")
        _ru = a.get("resume_used")
        file_download(cols[3], "Résumé",
                      _b["resume"] or (_ru if _ru and Path(_ru).exists()
                                       else None),
                      key=f"res_{a['id']}")

        # Free-text follow-up notes — auto-saves on change.
        st.text_input(
            "Notes (auto-saves)", value=a.get("notes") or "",
            placeholder="e.g. 'called recruiter 5/24', 'follow up Monday'",
            key=f"notes_{a['id']}", on_change=_on_notes_change,
            args=(a["id"],), label_visibility="collapsed",
        )
