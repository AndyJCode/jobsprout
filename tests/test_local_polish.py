"""
Tests for the local self-polish pass (in-spec, always local).
ask_ai is mocked — no Ollama.
"""

from __future__ import annotations

import asyncio

from agents.writer import local_polish as lp
from agents.writer.cover_letter import CoverLetterDraft


def _draft(text="I believe this fits.\n\nSincerely, Andy Jiang"):
    return CoverLetterDraft(
        text=text, company="Datadog", title="Data Analyst",
        archetype="TECH_DATA", resume="Resume_Data_Analyst.pdf",
        facts_payload={"resume_facts": {}, "repo_facts": []},
        word_count=len(text.split()),
    )


def _mock(monkeypatch, ret=None, raises=None, spy=None):
    async def fake(task_type, user_prompt, system_prompt="", **kw):
        if spy is not None:
            spy["task"] = task_type
        if raises:
            raise raises
        return ret
    monkeypatch.setattr(lp, "ask_ai", fake)


def test_polish_applied(monkeypatch):
    spy = {}
    _mock(monkeypatch,
          ret="I believe this fits the role well.\n\nSincerely, Andy Jiang",
          spy=spy)
    d = _draft()
    out, applied = asyncio.run(lp.local_polish(d))
    assert applied is True
    assert out.text.startswith("I believe this fits the role well")
    assert out.company == "Datadog" and out.archetype == "TECH_DATA"
    from agents.router.task_types import TaskType
    assert spy["task"] == TaskType.COVER_LETTER_DRAFT  # always-local route


def test_polish_rejected_without_signoff(monkeypatch):
    _mock(monkeypatch, ret="Some polished text with no signoff")
    out, applied = asyncio.run(lp.local_polish(_draft()))
    assert applied is False
    assert out.text == _draft().text  # unchanged


def test_polish_accepts_two_line_signoff(monkeypatch):
    # Regression: the normal letter sign-off spans two lines. A naive
    # substring check wrongly rejected this; normalized check accepts it.
    _mock(monkeypatch, ret="I believe this is a tighter edit.\n\n"
                           "Sincerely,\nAndy Jiang")
    out, applied = asyncio.run(lp.local_polish(_draft()))
    assert applied is True
    assert "tighter edit" in out.text


def test_polish_empty_input(monkeypatch):
    _mock(monkeypatch, ret="anything")
    out, applied = asyncio.run(lp.local_polish(_draft(text="")))
    assert applied is False


def test_polish_model_failure(monkeypatch):
    _mock(monkeypatch, raises=RuntimeError("ollama down"))
    d = _draft()
    out, applied = asyncio.run(lp.local_polish(d))
    assert applied is False
    assert out.text == d.text
