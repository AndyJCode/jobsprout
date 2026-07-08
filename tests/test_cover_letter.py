"""
Tests for the default-mode cover-letter generator (Phase 2.1).

ask_ai and voice-anchor retrieval are mocked (no Ollama / Qdrant).
Resume/repo facts are read from the real local JSON (deterministic).
"""

from __future__ import annotations


from agents.writer import cover_letter as cl
from agents.writer.cover_letter import (
    CoverLetterDraft,
    build_system_prompt,
    build_user_prompt,
    generate_cover_letter_sync,
)


# ---- prompt assembly (pure, no mocks) -----------------------------

def test_voice_rules_default_only():
    rules = cl._voice_rules()
    assert "Voice Mode: DEFAULT" in rules
    assert "Numeric Anti-Hallucination" in rules
    # Premium section must NOT leak into default-mode rules.
    assert "Voice Mode: PREMIUM" not in rules


def test_archetype_template_picks_one_block():
    t = cl._archetype_template("TECH_DATA")
    assert "Universal Structure" in t
    assert "Archetype 1: TECH_DATA" in t
    # other archetypes must not bleed in
    assert "Archetype 2: FINANCE_RESEARCH" not in t
    assert "Archetype 6: AI_ML_ENGINEER" not in t


def test_archetype_template_ai_ml_last_block():
    t = cl._archetype_template("AI_ML_ENGINEER")
    assert "Archetype 6: AI_ML_ENGINEER" in t
    assert "Few-Shot Retrieval" not in t  # stops before the next ## section


def test_archetype_unknown_degrades(caplog):
    t = cl._archetype_template("NOPE_ARCHETYPE")
    assert "Universal Structure" in t  # still returns the shared structure


def test_system_prompt_composed():
    sp = build_system_prompt("PUBLIC_SECTOR")
    assert "AS Andy Jiang" in sp
    assert "Voice Mode: DEFAULT" in sp
    assert "NUMERIC CONSTRAINTS" in sp
    assert "Archetype 3: PUBLIC_SECTOR" in sp


def test_user_prompt_has_facts_and_truncates():
    rf = {"summary": "Data analyst.", "skills": ["SQL", "Python"],
          "projects": [{"name": "Churn", "description": "bank churn",
                        "metrics": {"ROC-AUC": 0.79}}]}
    long_jd = "x" * 9000
    up = build_user_prompt("Datadog", "Data Analyst", long_jd, rf, [], [])
    assert "ROLE: Data Analyst" in up
    assert "COMPANY: Datadog" in up
    assert "VERIFIED FACTS" in up
    assert "ROC-AUC=0.79" in up
    assert "Sincerely, Andy Jiang" in up
    # JD truncated to exactly MAX_JD_CHARS consecutive x's (no more).
    assert "x" * cl.MAX_JD_CHARS in up
    assert "x" * (cl.MAX_JD_CHARS + 1) not in up


def test_anchors_framed_as_style_only():
    block = cl._format_anchors([{"filename": "essay.md", "body": "I believe..."}])
    assert "Do NOT copy this content" in block
    assert "essay.md" in block
    assert cl._format_anchors([]) == ""


# ---- generation orchestration (mocked) ----------------------------

def _mock(monkeypatch, *, ai_return="Dear team,\n...\nSincerely, Andy Jiang",
          ai_raises=None, anchors=None, spy=None):
    async def fake_ask_ai(task_type, user_prompt, system_prompt="", **kw):
        if spy is not None:
            spy["task"] = task_type
            spy["sys"] = system_prompt
            spy["user"] = user_prompt
        if ai_raises:
            raise ai_raises
        return ai_return
    monkeypatch.setattr(cl, "ask_ai", fake_ask_ai)
    monkeypatch.setattr(
        cl, "retrieve_voice_anchors",
        lambda q, top_k=2: (anchors if anchors is not None
                            else [{"filename": "01_queens.md", "body": "I believe."}]),
    )


def test_generate_returns_draft(monkeypatch):
    _mock(monkeypatch)
    d = generate_cover_letter_sync(
        "Datadog", "Data Analyst", "We want SQL + Python analytics.",
        "Resume_Data_Analyst.pdf", "TECH_DATA",
    )
    assert isinstance(d, CoverLetterDraft)
    assert d.text.endswith("Sincerely, Andy Jiang")
    assert d.company == "Datadog" and d.archetype == "TECH_DATA"
    assert d.anchors_used == ["01_queens.md"]
    assert d.word_count > 0
    # real resume facts were loaded into the payload for 2.2's validator
    assert d.facts_payload["resume_facts"].get("summary")


def test_generate_routes_local_cover_letter_draft(monkeypatch):
    from agents.router.task_types import TaskType

    spy: dict = {}
    _mock(monkeypatch, spy=spy)
    generate_cover_letter_sync(
        "Anthropic", "AI Engineer", "MLOps, Docker, MLflow.",
        "Resume_AI_Engineer.pdf", "AI_ML_ENGINEER",
    )
    assert spy["task"] == TaskType.COVER_LETTER_DRAFT  # never cloud-preferred
    assert "Archetype 6: AI_ML_ENGINEER" in spy["sys"]


def test_generate_resilient_to_model_failure(monkeypatch):
    _mock(monkeypatch, ai_raises=RuntimeError("ollama down"))
    d = generate_cover_letter_sync(
        "Co", "Analyst", "jd", "Resume_generic.pdf", "TECH_DATA"
    )
    assert d.text == ""           # no crash, empty draft
    assert d.company == "Co"


def test_generate_resilient_to_anchor_failure(monkeypatch):
    async def fake_ask_ai(task_type, user_prompt, system_prompt="", **kw):
        return "letter ... Sincerely, Andy Jiang"
    monkeypatch.setattr(cl, "ask_ai", fake_ask_ai)

    def boom(q, top_k=2):
        raise ConnectionError("qdrant down")
    monkeypatch.setattr(cl, "retrieve_voice_anchors", boom)

    d = generate_cover_letter_sync(
        "Co", "Analyst", "jd", "Resume_Data_Analyst.pdf", "TECH_DATA"
    )
    assert d.text.endswith("Sincerely, Andy Jiang")
    assert d.anchors_used == []   # degraded gracefully, still generated
