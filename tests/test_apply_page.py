"""AppTest of the Streamlit Apply page's record flow: once a pre-fill is
done, clicking 'I submitted — record' must record the application (bump the
counter, mark the job applied) without a real browser. The Playwright
handles are faked (None), so _close_browser is a guarded no-op."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import agents.applier.prepare as prep
import data.db as db

PAGE = str(Path(__file__).resolve().parent.parent / "ui" / "pages" / "3_Apply.py")


@pytest.fixture
def seeded_job(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    db.init_db()
    resumes = tmp_path / "resumes"
    resumes.mkdir()
    (resumes / "Resume_AI_Engineer.pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(prep, "RESUMES_DIR", resumes)
    monkeypatch.setattr(prep, "APPLICATIONS_DIR", tmp_path / "apps")
    with db.get_connection() as conn:
        # Page eligibility keys on evidence_score/fit_flag (the old embedding
        # fit_score is legacy — quick-added jobs never have it).
        cur = conn.execute(
            """INSERT INTO jobs (source, source_id, company, title, url,
                                 recommended_resume, status, fit_score,
                                 evidence_score, fit_flag)
               VALUES ('greenhouse','1','Scale AI','AI Engineer',
                       'https://job-boards.greenhouse.io/x/1',
                       'Resume_AI_Engineer.pdf','scored',0.9,
                       80,'Strong fit')""")
        return int(cur.lastrowid)


@pytest.mark.skipif(
    not (Path(__file__).parents[1] / "data" / "applicant_profile.json").exists(),
    reason="applicant_profile.json is personal (gitignored), not in the repo",
)
def test_apply_page_record_flow(seeded_job):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception

    # Simulate a completed pre-fill (no real browser handles in the report).
    at.session_state["apply"] = {
        "job_id": seeded_job,
        "report": {"filled": ["First name", "Email"], "skipped": [],
                   "missing_files": [], "warning": None},
    }
    at.run()
    rec = [b for b in at.button if "record" in b.label.lower()]
    assert rec, "record button should appear after a pre-fill"

    rec[0].click().run()
    assert not at.exception

    apps = db.list_applications()
    assert len(apps) == 1 and apps[0]["company"] == "Scale AI"
    with db.get_connection() as conn:
        status = conn.execute(
            "SELECT status FROM jobs WHERE id=?", (seeded_job,)).fetchone()["status"]
    assert status == "applied"
    assert db.get_today_counts()["applications"] == 1
