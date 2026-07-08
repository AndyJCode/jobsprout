"""Tests for agents/applier/prepare.py — resolving the cover letter to
upload (prefer PDF, convert on the fly, fall back to .docx) and assembling
the Application for a job."""

from __future__ import annotations

from pathlib import Path

from docx import Document

import agents.applier.prepare as prep
import data.db as db


def _write_docx(path: Path, text: str) -> None:
    d = Document()
    d.add_paragraph(text)
    d.save(str(path))


# ---- resolve_cover_letter -----------------------------------------

def test_resolve_prefers_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "APPLICATIONS_DIR", tmp_path)
    base = (f"{prep._sanitize('Scale AI')}_"
            f"{prep._sanitize('Applied AI Engineer, Enterprise')}_cover_letter")
    _write_docx(tmp_path / f"{base}.docx", "Dear Hiring Team, I am eager.")

    def fake_render_pdf(src):
        out = Path(src).with_suffix(".pdf")
        out.write_bytes(b"%PDF-1.4 fake")
        return out

    monkeypatch.setattr(prep, "render_pdf", fake_render_pdf)
    path, text = prep.resolve_cover_letter("Scale AI", "Applied AI Engineer, Enterprise")
    assert path.suffix == ".pdf" and path.exists()
    assert "eager" in text  # dedup text still read from the .docx


def test_resolve_falls_back_to_docx(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "APPLICATIONS_DIR", tmp_path)
    base = f"{prep._sanitize('Acme')}_{prep._sanitize('Data Analyst')}_cover_letter"
    _write_docx(tmp_path / f"{base}.docx", "hello world")
    monkeypatch.setattr(prep, "render_pdf", lambda src: None)  # conversion unavailable
    path, text = prep.resolve_cover_letter("Acme", "Data Analyst")
    assert path.suffix == ".docx"
    assert text.strip() == "hello world"


def test_resolve_uses_existing_pdf_no_reconvert(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "APPLICATIONS_DIR", tmp_path)
    base = f"{prep._sanitize('Globex')}_{prep._sanitize('Analyst')}_cover_letter"
    _write_docx(tmp_path / f"{base}.docx", "body")
    (tmp_path / f"{base}.pdf").write_bytes(b"%PDF-1.4 existing")

    called = {"n": 0}
    monkeypatch.setattr(prep, "render_pdf",
                        lambda src: called.__setitem__("n", called["n"] + 1))
    path, _ = prep.resolve_cover_letter("Globex", "Analyst")
    assert path.suffix == ".pdf"
    assert called["n"] == 0  # already had a PDF; no conversion attempted


def test_resolve_none_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "APPLICATIONS_DIR", tmp_path)
    path, text = prep.resolve_cover_letter("Nobody", "Nothing")
    assert path is None and text == ""


def test_resolve_ignores_placeholder_docx(tmp_path, monkeypatch):
    # A failed generation renders a placeholder docx (letterhead + "(no draft
    # generated)"). resolve must treat it as NO letter and never convert it.
    from agents.writer.cover_letter import CoverLetterDraft
    from agents.writer.docx_render import render_cover_letter

    monkeypatch.setattr(prep, "APPLICATIONS_DIR", tmp_path)
    render_cover_letter(
        CoverLetterDraft(text="", company="Acme", title="Data Analyst",
                         archetype="TECH_DATA", resume="Resume_Data_Analyst.pdf",
                         word_count=0),
        out_dir=tmp_path,
    )
    called = {"n": 0}
    monkeypatch.setattr(prep, "render_pdf",
                        lambda s: called.__setitem__("n", called["n"] + 1))
    path, text = prep.resolve_cover_letter("Acme", "Data Analyst")
    assert path is None and text == ""
    assert called["n"] == 0  # never tried to convert the placeholder


# ---- build_application --------------------------------------------

def test_build_application(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    db.init_db()
    resumes = tmp_path / "resumes"
    resumes.mkdir()
    apps = tmp_path / "apps"
    apps.mkdir()
    monkeypatch.setattr(prep, "RESUMES_DIR", resumes)
    monkeypatch.setattr(prep, "APPLICATIONS_DIR", apps)
    (resumes / "Resume_AI_Engineer.pdf").write_bytes(b"%PDF-1.4")

    with db.get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO jobs (source, source_id, company, title, url,
                                 recommended_resume, status)
               VALUES ('greenhouse','1','Scale AI','AI Engineer',
                       'https://x/1','Resume_AI_Engineer.pdf','scored')""")
        job_id = int(cur.lastrowid)

    app = prep.build_application(job_id)
    assert app is not None
    assert app.company == "Scale AI" and app.title == "AI Engineer"
    assert app.resume_path.endswith("Resume_AI_Engineer.pdf")
    assert app.cover_letter_path == ""  # none generated for this job


def test_build_application_missing_job(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    db.init_db()
    assert prep.build_application(99999) is None
