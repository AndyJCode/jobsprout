"""
Tests for Premium polish (Phase 2.3).

Default reality = cloud disabled => true no-op. The cloud path is tested
by mocking cloud_enabled + ask_ai + the polished-examples retrieval.
"""

from __future__ import annotations

import asyncio


from agents.writer import premium as pm
from agents.writer.cover_letter import CoverLetterDraft


def _draft(text="I believe ... Sincerely, Andy Jiang"):
    return CoverLetterDraft(
        text=text, company="Datadog", title="Data Analyst",
        archetype="TECH_DATA", resume="Resume_Data_Analyst.pdf",
        facts_payload={"resume_facts": {}, "repo_facts": []},
        word_count=len(text.split()),
    )


def test_dormant_when_cloud_disabled():
    # No ANTHROPIC_API_KEY in the test env -> truly dormant no-op.
    d = _draft()
    res = asyncio.run(pm.polish_premium(d))
    assert res.premium_applied is False
    assert res.draft.text == d.text          # unchanged
    assert "dormant" in res.reason.lower()


def _enable_cloud(monkeypatch):
    monkeypatch.setattr(pm.registry, "cloud_enabled", lambda: True)


def test_cloud_path_polishes(monkeypatch):
    _enable_cloud(monkeypatch)
    monkeypatch.setattr(
        pm, "retrieve_voice_anchors",
        lambda q, top_k=2, collection=None: [{"body": "polished ref"}],
    )
    seen = {}

    async def fake_ask_ai(task_type, user_prompt, system_prompt="", **kw):
        seen["task"] = task_type
        seen["premium"] = kw.get("premium")
        return "I believe (polished). Sincerely, Andy Jiang"

    monkeypatch.setattr(pm, "ask_ai", fake_ask_ai)

    d = _draft()
    res = asyncio.run(pm.polish_premium(d))

    from agents.router.task_types import TaskType
    assert res.premium_applied is True
    assert res.draft.text.startswith("I believe (polished)")
    assert res.draft.company == "Datadog"          # metadata preserved
    assert res.draft.archetype == "TECH_DATA"
    assert seen["task"] == TaskType.COVER_LETTER_POLISH
    assert seen["premium"] is True


def test_cloud_failure_keeps_default(monkeypatch):
    _enable_cloud(monkeypatch)
    monkeypatch.setattr(pm, "retrieve_voice_anchors",
                        lambda q, top_k=2, collection=None: [])

    async def boom(*a, **k):
        raise RuntimeError("opus down")

    monkeypatch.setattr(pm, "ask_ai", boom)

    d = _draft()
    res = asyncio.run(pm.polish_premium(d))
    assert res.premium_applied is False
    assert res.draft.text == d.text
    assert "failed" in res.reason.lower()


def test_cloud_empty_keeps_default(monkeypatch):
    _enable_cloud(monkeypatch)
    monkeypatch.setattr(pm, "retrieve_voice_anchors",
                        lambda q, top_k=2, collection=None: [])

    async def empty(*a, **k):
        return "   "

    monkeypatch.setattr(pm, "ask_ai", empty)

    res = asyncio.run(pm.polish_premium(_draft()))
    assert res.premium_applied is False
    assert "empty" in res.reason.lower()
