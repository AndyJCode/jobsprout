"""
End-to-end cover-letter generation for a job_id.

Shared by scripts/gen_cover_letter.py (CLI), the Streamlit Generate page,
and the Streamlit Apply page so they all run one path. Loads the job,
generates a voice-matched draft (quality-gated), and renders the bundle
ONLY if a usable draft was produced — a failed/empty generation leaves no
attachable placeholder behind.
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from agents.extractor.extract import clean_html
from agents.writer.cover_letter import CoverLetterDraft
from agents.writer.docx_render import render_application
from agents.writer.quality import QualityReport, generate_validated_cover_letter
from agents.writer.voice_judge import VoiceJudgment, judge_voice
from data.db import get_connection


def _write_qa_sidecar(report: QualityReport, docx_path: Path | str | None,
                      judgment: VoiceJudgment | None = None) -> None:
    """Persist the quality report next to the rendered docx as a small
    JSON. Lets the Generate page re-show pass/fail + violations after a
    Streamlit restart (in-memory queue state is lost on restart, but the
    file lives in data/applications/)."""
    if not docx_path:
        return
    sidecar = Path(docx_path).with_suffix(".qa.json")
    payload = {
        "passed": bool(report.passed),
        "word_count": int(report.word_count or 0),
        "sentence_avg": float(report.sentence_avg or 0),
        "violations": list(report.violations or []),
        "numeric_violations": list(report.numeric_violations or []),
        "generated_at": datetime.now(UTC)
                                .replace(microsecond=0).isoformat(),
    }
    if judgment is not None and judgment.ok:
        payload["voice_score"] = judgment.score
        payload["voice_issues"] = list(judgment.issues)
    try:
        sidecar.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        # Sidecar is a nicety; failing to write it must never break the run.
        pass


async def generate_for_job(
    job_id: int, *, max_attempts: int = 1, resume_override: str | None = None,
) -> tuple[CoverLetterDraft | None, QualityReport | None, bool, dict[str, Any]]:
    """Generate + render a cover letter for a job_id.

    Returns (draft, report, failed, paths).
      * `failed` is True when no usable draft was produced (empty/flagged);
        in that case `paths` is empty and nothing was written.
      * (None, None, True, {}) when the job_id isn't in the DB.

    `resume_override` lets the caller swap the recommended resume variant
    (the Generate page exposes this; the CLI/Apply page uses the default).
    """
    with get_connection() as conn:
        row = conn.execute(
            """SELECT company, title, raw_jd_html, recommended_resume, archetype
               FROM jobs WHERE id = ?""", (job_id,)).fetchone()
    if not row:
        return None, None, True, {}
    r = dict(row)
    resume = resume_override or r["recommended_resume"] or "Resume_generic.pdf"
    jd = clean_html(r["raw_jd_html"] or "")
    archetype = r["archetype"] or "TECH_DATA"

    draft, report, flagged = await generate_validated_cover_letter(
        r["company"], r["title"], jd, resume, archetype,
        max_attempts=max_attempts,
    )
    failed = flagged or not (draft.text or "").strip()
    paths = {} if failed else render_application(draft, resume)
    if not failed:
        # Advisory voice check (never blocks; degrades to no-judgment on any
        # failure). Persisted in the sidecar so the Generate page can show it.
        judgment = await judge_voice(draft.text)
        _write_qa_sidecar(report, paths.get("cover_letter"), judgment)
    return draft, report, failed, paths
