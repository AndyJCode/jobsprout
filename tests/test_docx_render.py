"""
Tests for the document renderer (Phase 2.5, revised).

Renders into tmp_path and reads .docx back. Resume attachment copies a
real variant from data/resumes/. PDFs are rendered for real via reportlab
(pure Python — no Word needed, so the tests run anywhere).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from docx import Document

from agents.writer import docx_render as dr
from agents.writer.cover_letter import CoverLetterDraft

# The static resume PDFs are personal documents (gitignored) — present on
# the owner's machine, absent in a fresh clone of the public repo.
requires_resume_pdfs = pytest.mark.skipif(
    not (Path(__file__).parents[1] / "data" / "resumes"
         / "Resume_Data_Analyst.pdf").exists(),
    reason="static resume PDFs are personal files, not in the repo",
)


def _read(path) -> str:
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


def _draft(text="Dear team,\n\nI am applying.\n\nSincerely, Andy Jiang"):
    return CoverLetterDraft(
        text=text, company="Datadog", title="Data Analyst III",
        archetype="TECH_DATA", resume="Resume_Data_Analyst.pdf",
        word_count=len(text.split()),
    )


# ---- cover letter -------------------------------------------------

def test_render_cover_letter(tmp_path):
    p = dr.render_cover_letter(_draft(), out_dir=tmp_path)
    assert p.exists() and p.suffix == ".docx"
    assert "Datadog" in p.name and "Data_Analyst_III" in p.name
    body = _read(p)
    assert "I am applying." in body
    assert body.strip().endswith("Sincerely, Andy Jiang")
    assert "Andy Jiang" in body                       # letterhead
    assert str(date.today().year) in body             # real date stamped


def test_render_cover_letter_empty(tmp_path):
    p = dr.render_cover_letter(_draft(text=""), out_dir=tmp_path)
    assert "(no draft generated)" in _read(p)


def test_body_paragraphs_split_and_indented(tmp_path):
    # Single-newline-separated paragraphs (how the model writes them) must
    # become SEPARATE paragraphs, with the body first-line indented and the
    # greeting / sign-off flush left.
    text = ("Dear Hiring Team,\n"
            "I believe this work matters and I am eager to contribute here.\n"
            "My projects taught me to reason carefully about data and people.\n"
            "Sincerely,\nAndy Jiang")
    p = dr.render_cover_letter(_draft().model_copy(update={"text": text}),
                              out_dir=tmp_path)
    paras = [pp for pp in Document(str(p)).paragraphs if pp.text.strip()]
    texts = [pp.text.strip() for pp in paras]
    # both body paragraphs survive as separate blocks (not one cramped wall)
    assert "I believe this work matters and I am eager to contribute here." in texts
    assert "My projects taught me to reason carefully about data and people." in texts

    greeting = next(pp for pp in paras if pp.text.strip() == "Dear Hiring Team,")
    body = next(pp for pp in paras
                if pp.text.strip().startswith("I believe this work"))
    assert greeting.paragraph_format.first_line_indent is None      # flush left
    assert body.paragraph_format.first_line_indent is not None      # indented
    assert round(body.paragraph_format.first_line_indent.inches, 2) == 0.3


def test_strip_leading_letterhead():
    body = ("Andy Jiang\nandyjiang100@gmail.com | NYC\nMay 22, 2026\n\n"
            "Dear Hiring Team,\n\nI believe...")
    out = dr._strip_leading_letterhead(body)
    assert out.startswith("Dear Hiring Team,")
    assert "May 22, 2026" not in out


def test_strip_letterhead_noop_when_starts_with_greeting():
    body = "Dear Hiring Team,\n\nI believe..."
    assert dr._strip_leading_letterhead(body) == body


def test_render_cover_letter_idempotent(tmp_path):
    # The reported bug: render -> read back (letterhead included) -> re-render
    # (what save/regenerate does) must NOT stack a second letterhead.
    p1 = dr.render_cover_letter(_draft(), out_dir=tmp_path)
    roundtrip = _read(p1)                       # now contains the letterhead
    p2 = dr.render_cover_letter(_draft(text=roundtrip), out_dir=tmp_path)
    text2 = _read(p2)
    assert text2.count("Dear team,") == 1
    assert text2.count("andyjiang100@gmail.com") == 1   # one letterhead only
    # third pass stays stable
    text3 = _read(dr.render_cover_letter(_draft(text=text2), out_dir=tmp_path))
    assert text3.count("andyjiang100@gmail.com") == 1


# ---- resume variant attachment ------------------------------------

@requires_resume_pdfs
def test_attach_resume_variant_copies(tmp_path):
    dest = dr.attach_resume_variant(
        "Resume_Data_Analyst.pdf", "Datadog", "Data Analyst", out_dir=tmp_path
    )
    assert dest is not None and dest.exists()
    assert dest.suffix == ".pdf"
    assert "Datadog" in dest.name and dest.name.endswith("_resume.pdf")


def test_attach_resume_variant_missing(tmp_path):
    assert dr.attach_resume_variant(
        "Resume_DoesNotExist.pdf", "X", "Y", out_dir=tmp_path
    ) is None


# ---- application bundle -------------------------------------------

@requires_resume_pdfs
def test_render_application_bundle(tmp_path):
    out = dr.render_application(_draft(), "Resume_Data_Analyst.pdf",
                                out_dir=tmp_path, pdf=False)
    assert out["cover_letter"].exists()
    assert out["resume"].exists() and out["resume"].suffix == ".pdf"
    assert set(out) == {"cover_letter", "resume"}


@requires_resume_pdfs
def test_render_application_with_pdf(tmp_path):
    # reportlab renders a real PDF in-process — no Word, no mock needed.
    out = dr.render_application(_draft(), "Resume_Data_Analyst.pdf",
                                out_dir=tmp_path, pdf=True)
    assert out["cover_letter_pdf"] and out["cover_letter_pdf"].exists()
    assert out["cover_letter_pdf"].read_bytes().startswith(b"%PDF")
    assert out["resume"].exists()


@requires_resume_pdfs
def test_render_application_pdf_graceful(monkeypatch, tmp_path):
    # If PDF rendering fails for any reason, the bundle still returns the
    # docx + resume and cover_letter_pdf is None (never raises).
    monkeypatch.setattr(dr, "render_pdf", lambda _p: None)
    out = dr.render_application(_draft(), "Resume_Data_Analyst.pdf",
                                out_dir=tmp_path, pdf=True)
    assert out["cover_letter"].exists()      # docx still produced
    assert out["cover_letter_pdf"] is None   # graceful
    assert out["resume"].exists()            # variant still attached


# ---- pdf helper ---------------------------------------------------

def test_render_pdf_success(tmp_path):
    # Build a real .docx, then render it to a real PDF via reportlab.
    src = dr.render_cover_letter(_draft(), out_dir=tmp_path)
    pdf = dr.render_pdf(src)
    assert pdf is not None and pdf.exists() and pdf.suffix == ".pdf"
    assert pdf.read_bytes().startswith(b"%PDF")


def test_render_pdf_failure_returns_none(tmp_path):
    # A file that isn't a real .docx makes python-docx raise; render_pdf
    # must swallow it and return None (never raises).
    src = tmp_path / "a.docx"
    src.write_bytes(b"not a real docx")
    assert dr.render_pdf(src) is None
    assert src.exists()


def test_render_pdf_missing_input(tmp_path):
    assert dr.render_pdf(tmp_path / "nope.docx") is None


# ---- save_edited_cover_letter -------------------------------------

def test_save_edited_cover_letter_persists_text_and_pdf(tmp_path):
    p = dr.save_edited_cover_letter(
        "Datadog", "Data Analyst", "Resume_Data_Analyst.pdf",
        "Hello team,\n\nI care deeply about data.\n\nSincerely,\nAndy",
        out_dir=tmp_path,
    )
    assert p.exists() and p.suffix == ".docx"
    pdf = p.with_suffix(".pdf")
    assert pdf.exists() and pdf.read_bytes().startswith(b"%PDF")
    # The edited body lands in the docx (alongside the letterhead).
    text = _read(p)
    assert "I care deeply about data." in text
    assert "Datadog" in p.name and "Data_Analyst" in p.name


def test_save_edited_cover_letter_drops_stale_qa_sidecar(tmp_path):
    """The QA sidecar reflected the ORIGINAL generation; on edit we drop it
    so the UI can't display lies about an edited letter's quality."""
    # Pre-place a sidecar next to where the renderer will write the docx.
    docx = dr.render_cover_letter(_draft(), out_dir=tmp_path)
    qa = docx.with_suffix(".qa.json")
    qa.write_text('{"passed": true, "word_count": 9999}', encoding="utf-8")
    assert qa.exists()
    dr.save_edited_cover_letter(
        "Datadog", "Data Analyst III", "Resume_Data_Analyst.pdf",
        "An edited body — totally different from the original.",
        out_dir=tmp_path,
    )
    assert not qa.exists(), "stale QA sidecar should be removed on save"


def test_sanitize():
    assert dr._sanitize("A/B  Co!! (NYC)") == "A_B_Co_NYC"
    assert dr._sanitize("") == "untitled"
