"""Tests for agents.writer.voice_judge — advisory voice scoring.

call_ollama is mocked; no Ollama/network. The judge must NEVER raise —
every failure mode degrades to VoiceJudgment(ok=False).
"""

from __future__ import annotations

import asyncio

import pytest

from agents.writer import voice_judge as vj


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def samples_present(monkeypatch):
    monkeypatch.setattr(vj, "_load_sample_excerpts",
                        lambda: "I believe data tells a story worth hearing.")


def _mock_model(monkeypatch, response):
    async def fake(cfg, system, user, **kw):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(vj, "call_ollama", fake)
    monkeypatch.setattr(vj.registry, "get",
                        lambda role: type("C", (), {"model": "test"})())


def test_clean_json_verdict(monkeypatch, samples_present):
    _mock_model(monkeypatch, '{"score": 8, "issues": ["closing feels generic"]}')
    j = _run(vj.judge_voice("Dear team, I am writing to apply..."))
    assert j.ok and j.score == 8
    assert j.issues == ["closing feels generic"]


def test_fenced_json_with_prose(monkeypatch, samples_present):
    _mock_model(monkeypatch,
                'Here is my verdict:\n```json\n{"score": 6, "issues": []}\n```')
    j = _run(vj.judge_voice("Some draft text."))
    assert j.ok and j.score == 6 and j.issues == []


def test_garbage_response_degrades(monkeypatch, samples_present):
    _mock_model(monkeypatch, "The draft is pretty good overall I think.")
    j = _run(vj.judge_voice("Some draft text."))
    assert not j.ok and j.score is None


def test_out_of_range_score_rejected(monkeypatch, samples_present):
    _mock_model(monkeypatch, '{"score": 15, "issues": []}')
    assert not _run(vj.judge_voice("Draft.")).ok


def test_model_exception_degrades(monkeypatch, samples_present):
    _mock_model(monkeypatch, RuntimeError("ollama down"))
    j = _run(vj.judge_voice("Some draft text."))
    assert not j.ok and j.score is None


def test_empty_draft_short_circuits(monkeypatch, samples_present):
    # Must not even attempt a model call on an empty draft.
    def boom(*a, **k):  # pragma: no cover
        raise AssertionError("model called for empty draft")
    monkeypatch.setattr(vj, "call_ollama", boom)
    assert not _run(vj.judge_voice("   ")).ok


def test_no_samples_short_circuits(monkeypatch):
    monkeypatch.setattr(vj, "_load_sample_excerpts", lambda: "")
    assert not _run(vj.judge_voice("Draft text.")).ok


def test_issues_capped_at_three(monkeypatch, samples_present):
    _mock_model(monkeypatch,
                '{"score": 5, "issues": ["a", "b", "c", "d", "e"]}')
    j = _run(vj.judge_voice("Draft."))
    assert j.ok and len(j.issues) == 3
