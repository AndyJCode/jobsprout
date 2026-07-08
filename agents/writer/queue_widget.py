"""
Sidebar widget that renders the GenerationQueue state on every Streamlit
page so the user can track in-flight work without being stuck on the page
that started it. Auto-refreshes every 5 s via st.fragment.

Each succeeded generation gets a "→ Apply" button that jumps to the Apply
page with that job pre-selected (via session_state['apply_jump_to_job']).
"""

from __future__ import annotations

import streamlit as st

from agents.writer.queue import EST_SECONDS, GenerationQueue


def _fmt_seconds(seconds: float) -> str:
    s = int(max(0.0, seconds))
    if s < 60:
        return f"{s}s"
    return f"{s // 60}m {s % 60:02d}s"


def _trim(text: str, n: int = 36) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 1] + "…"


def render_queue_sidebar() -> None:
    """Render the generation queue inside `st.sidebar`. Safe to call from
    every page; the queue itself is a process-wide singleton.

    Auto-refreshes every 5 s ONLY while there's a queued/running job —
    when nothing's happening the fragment doesn't poll, which keeps the
    page responsive (Streamlit reruns the script on every interaction;
    competing with a periodic background fragment can feel laggy)."""
    q = GenerationQueue.get()
    _has_active = any(j.state in ("running", "queued") for j in q.status())

    @st.fragment(run_every=5 if _has_active else None)
    def _panel() -> None:
        all_jobs = q.status()
        active = [j for j in all_jobs if j.state in ("running", "queued")]
        recent = [j for j in all_jobs if j.state in ("succeeded", "failed")][:3]

        st.markdown("### 🛠 Generation queue")
        if not active and not recent:
            st.caption("Nothing queued. Click **Generate** on the Apply or "
                       "Generate page to start one.")
            return

        for j in active:
            label = f"**{_trim(j.company, 18)}** — {_trim(j.title, 28)}"
            if j.state == "running":
                # Cap the bar at 99% so it can't read "done" before the file
                # actually lands (generation occasionally overshoots ~15 min).
                pct = min(0.99, j.elapsed_seconds / EST_SECONDS)
                st.markdown(f"⏳ {label}")
                st.progress(pct)
                st.caption(
                    f"{int(pct * 100)}% · "
                    f"{_fmt_seconds(j.elapsed_seconds)} elapsed · "
                    f"~{_fmt_seconds(j.eta_seconds or 0)} left  (≈15 min total)"
                )
            else:  # queued
                ahead = sum(1 for k in active if k is not j and k.state == "queued")
                st.markdown(f"🕒 {label}")
                st.progress(0.0)
                st.caption("queued · waiting for the GPU"
                           + (f" ({ahead} ahead)" if ahead else ""))

        if recent:
            if active:
                st.divider()
            st.caption("Recent")
        for j in recent:
            icon = "✅" if j.state == "succeeded" else "⚠️"
            label = f"{_trim(j.company, 18)} — {_trim(j.title, 28)}"
            st.markdown(f"{icon} {label}")
            if j.state == "succeeded":
                if st.button("→ Open on Apply page", key=f"q_goto_{j.job_id}",
                             width="stretch"):
                    st.session_state["apply_jump_to_job"] = j.job_id
                    st.switch_page("pages/3_Apply.py")
            else:
                st.caption(j.error or "failed")

    with st.sidebar:
        _panel()
