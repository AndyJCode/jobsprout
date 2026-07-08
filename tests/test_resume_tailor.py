"""Tests for conservative résumé tailoring + render + attach resolution.

The LLM + facts are mocked; the anti-hallucination guards are the focus.
"""

from __future__ import annotations

import asyncio


from agents.writer import docx_render, resume_tailor as rt

FACTS = {
    "summary": "Data analyst with a BA in Economics and hands-on ML projects.",
    "skills": ["Python", "SQL", "Excel", "Financial Modeling", "Forecasting",
               "pandas"],
    "recent_roles": [{"title": "Analyst", "company": "Uniqlo",
                      "dates": "2022–now", "highlights": ["Did things."]}],
    "projects": [{"name": "Churn model", "description": "Predicted churn."}],
    "education": [{"degree": "BA Economics", "school": "Queens College",
                   "date": "2023"}],
    "_source_file": "Resume_Finance.pdf",
    "_raw_text": "Andy Jiang\nandyjiang100@gmail.com | New York, NY\nSUMMARY\n...",
}


def _run(coro):
    return asyncio.run(coro)


# ── deterministic skill logic ──────────────────────────────────────


def test_reorder_puts_matched_first_and_keeps_only_real_skills():
    jd = "we need sql and financial modeling experts".lower()
    ordered, matched = rt._reorder_skills(FACTS["skills"], jd)
    assert matched == ["SQL", "Financial Modeling"]
    assert ordered[:2] == ["SQL", "Financial Modeling"]
    # every skill in the output is one Andy actually has — nothing invented
    assert set(ordered) == set(FACTS["skills"])


def test_mentioned_short_tokens_need_word_boundary():
    assert rt._mentioned("SQL", "experience with sql required")
    assert not rt._mentioned("SQL", "postgresql only")   # not a whole word
    assert rt._mentioned("Financial Modeling", "do financial modeling daily")


def test_reorder_explodes_grouped_skill_lines():
    # Résumé facts often store grouped category lines; the matcher must look at
    # the atomic skills inside them (the bug that surfaced 0 matches).
    skills = ["Languages & Tools: Python, SQL, Bash",
              "Deep Learning & AI: TensorFlow, PyTorch, LLMs"]
    ordered, matched = rt._reorder_skills(skills, "we use python and sql daily")
    assert "Python" in matched and "SQL" in matched
    # the grouped line is kept intact for rendering, and leads because it matched
    assert ordered[0] == "Languages & Tools: Python, SQL, Bash"


def test_gap_skills_are_requirements_with_no_named_skill(monkeypatch):
    # _gap_skills now uses requirement_matches (Andy-skill-inside-requirement).
    monkeypatch.setattr(rt.skills_match, "requirement_matches",
                        lambda reqs: [("SQL experience", ["sql"]),
                                      ("Tableau dashboards", [])])
    gaps = rt._gap_skills(["SQL experience", "Tableau dashboards"], FACTS)
    assert gaps == ["Tableau dashboards"]


# ── summary validation (the core guard) ────────────────────────────


def test_validate_summary_rejects_gap_skill():
    v = rt._validate_summary("Expert in Tableau dashboards.", ["Tableau"], set())
    assert any("Tableau" in x for x in v)


def test_validate_summary_rejects_invented_number():
    # 0.99 isn't in the allowed set -> flagged.
    v = rt._validate_summary("Achieved 0.99 accuracy.", [], {0.85})
    assert any("invented number" in x for x in v)


def test_validate_summary_clean_passes():
    assert rt._validate_summary("Strong SQL and forecasting skills.",
                                ["Tableau"], set()) == []


# ── tailor_resume end-to-end (mocked model) ────────────────────────


def _mock(monkeypatch, summary_out):
    monkeypatch.setattr(rt, "_load_facts", lambda v: FACTS)
    monkeypatch.setattr(rt.skills_match, "requirement_matches",
                        lambda reqs: [(r, [] if r == "Tableau" else [r.lower()])
                                      for r in reqs])
    monkeypatch.setattr(rt.registry, "get",
                        lambda role: type("C", (), {"model": "t"})())

    async def fake(cfg, sysp, user, **kw):
        return summary_out
    monkeypatch.setattr(rt, "call_ollama", fake)


def test_tailor_uses_valid_summary(monkeypatch):
    _mock(monkeypatch, "Economics grad strong in SQL and financial modeling.")
    t = _run(rt.tailor_resume("Resume_Finance.pdf", "Acme", "Financial Analyst",
                              "We want SQL and financial modeling. Tableau a plus.",
                              ["SQL", "Financial Modeling", "Tableau"]))
    assert t.summary_tailored is True
    assert "SQL" in t.summary
    assert t.matched_skills[:2] == ["SQL", "Financial Modeling"]
    assert t.gap_skills == ["Tableau"]
    assert t.skills[:2] == ["SQL", "Financial Modeling"]


def test_tailor_falls_back_when_model_hallucinates_gap_skill(monkeypatch):
    # Model wrongly claims Tableau (a gap) -> rejected -> original summary kept.
    _mock(monkeypatch, "Expert in SQL and Tableau analytics.")
    t = _run(rt.tailor_resume("Resume_Finance.pdf", "Acme", "Financial Analyst",
                              "We want SQL and financial modeling. Tableau a plus.",
                              ["SQL", "Financial Modeling", "Tableau"]))
    assert t.summary_tailored is False
    assert t.summary == FACTS["summary"]      # never ships the hallucination


def test_to_text_has_contact_and_sections(monkeypatch):
    _mock(monkeypatch, "Economics grad strong in SQL.")
    t = _run(rt.tailor_resume("Resume_Finance.pdf", "Acme", "Analyst",
                              "sql", ["SQL"]))
    text = rt.to_text(t)
    assert text.startswith("Andy Jiang")
    for header in ("SUMMARY", "SKILLS", "EXPERIENCE", "PROJECTS", "EDUCATION"):
        assert header in text


# ── render + attach resolution ─────────────────────────────────────


def test_render_resume_writes_docx_with_headers(tmp_path):
    text = ("Andy Jiang\nemail | NYC\n\nSUMMARY\nGreat analyst.\n\n"
            "SKILLS\nSQL · Python\n")
    path = docx_render.render_resume(text, "Acme", "Analyst", out_dir=tmp_path)
    assert path.exists() and path.suffix == ".docx"
    from docx import Document
    paras = [p.text for p in Document(str(path)).paragraphs]
    assert "Andy Jiang" in paras and "SUMMARY" in paras


def test_save_and_read_roundtrip(tmp_path):
    text = "Andy Jiang\nemail\n\nSUMMARY\nHi.\n"
    out = docx_render.save_tailored_resume("Acme", "Data Analyst", text,
                                           out_dir=tmp_path)
    assert out["resume"].exists()
    back = docx_render.read_tailored_resume_text("Acme", "Data Analyst",
                                                 out_dir=tmp_path)
    assert back == text


def test_attach_variant_does_not_clobber_tailored(tmp_path, monkeypatch):
    # After tailoring (a .txt sidecar + tailored PDF exist), generating a cover
    # letter must NOT overwrite the tailored résumé with the static variant.
    monkeypatch.setattr(docx_render, "RESUMES_DIR", tmp_path / "resumes")
    (tmp_path / "resumes").mkdir()
    (tmp_path / "resumes" / "Resume_Finance.pdf").write_bytes(b"%PDF static")
    # Tailored artifacts already present in the bundle.
    docx_render.save_tailored_resume("Acme", "Analyst",
                                     "Andy Jiang\n\nSUMMARY\nTailored.\n",
                                     out_dir=tmp_path)
    before = (tmp_path / "Acme_Analyst_resume.pdf").read_bytes()
    got = docx_render.attach_resume_variant("Resume_Finance.pdf", "Acme",
                                            "Analyst", out_dir=tmp_path)
    assert got is not None and got.name == "Acme_Analyst_resume.pdf"
    # The tailored PDF is untouched — NOT replaced by "%PDF static".
    assert (tmp_path / "Acme_Analyst_resume.pdf").read_bytes() == before


def test_resolve_resume_prefers_tailored(tmp_path, monkeypatch):
    from agents.applier import prepare
    apps = tmp_path / "apps"
    resumes = tmp_path / "resumes"
    apps.mkdir()
    resumes.mkdir()
    monkeypatch.setattr(prepare, "APPLICATIONS_DIR", apps)
    monkeypatch.setattr(prepare, "RESUMES_DIR", resumes)
    (resumes / "Resume_Finance.pdf").write_bytes(b"%PDF static")
    # No tailored yet -> static variant.
    assert prepare.resolve_resume("Acme", "Analyst", "Resume_Finance.pdf").name \
        == "Resume_Finance.pdf"
    # Tailored PDF present -> preferred.
    (apps / "Acme_Analyst_resume.pdf").write_bytes(b"%PDF tailored")
    got = prepare.resolve_resume("Acme", "Analyst", "Resume_Finance.pdf")
    assert got.name == "Acme_Analyst_resume.pdf"
