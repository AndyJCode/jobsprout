"""Tests for the GenerationQueue background worker: enqueue de-dup, the
worker processes a job via the (mocked) job_runner, and exceptions are
captured so the worker thread keeps running."""

from __future__ import annotations

import time

import agents.writer.job_runner as job_runner
from agents.writer.queue import GenerationQueue


def _wait_until(predicate, timeout: float = 2.0, step: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


def test_enqueue_returns_true_then_false_for_duplicate():
    q = GenerationQueue()  # fresh instance, NOT the singleton
    assert q.enqueue(1, "Acme", "Analyst") is True
    # second enqueue while still queued/running is a no-op
    assert q.enqueue(1, "Acme", "Analyst") is False
    s = q.status()
    assert len(s) == 1 and s[0].job_id == 1


def test_worker_processes_a_job(monkeypatch):
    async def fake_gen(job_id, *, max_attempts=1, resume_override=None):
        return None, None, False, {"cover_letter": "fake.docx"}

    monkeypatch.setattr(job_runner, "generate_for_job", fake_gen)
    q = GenerationQueue()
    q.enqueue(42, "Notion", "PM")
    assert _wait_until(lambda: q.status()[0].state == "succeeded")
    entry = q.status()[0]
    assert entry.success is True and entry.error is None


def test_worker_records_failure(monkeypatch):
    async def fake_failed(job_id, *, max_attempts=1, resume_override=None):
        return None, None, True, {}  # generation produced no usable draft

    monkeypatch.setattr(job_runner, "generate_for_job", fake_failed)
    q = GenerationQueue()
    q.enqueue(7, "Acme", "Analyst")
    assert _wait_until(lambda: q.status()[0].state == "failed")
    assert q.status()[0].success is False


def test_worker_survives_exception(monkeypatch):
    async def boom(job_id, *, max_attempts=1, resume_override=None):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(job_runner, "generate_for_job", boom)
    q = GenerationQueue()
    q.enqueue(9, "Acme", "BI")
    assert _wait_until(lambda: q.status()[0].state == "failed")
    assert "ollama down" in (q.status()[0].error or "")


def test_worker_requests_retries(monkeypatch):
    # The UI path must use the built-in retry-on-reject (was disabled at 1).
    seen = {}

    async def fake(job_id, *, max_attempts=1, resume_override=None):
        seen["max_attempts"] = max_attempts
        return None, None, False, {"cover_letter": "f.docx"}

    monkeypatch.setattr(job_runner, "generate_for_job", fake)
    q = GenerationQueue()
    q.enqueue(1, "Acme", "Analyst")
    assert _wait_until(lambda: q.status()[0].state == "succeeded")
    assert seen["max_attempts"] == 3


def test_failure_message_points_to_ollama_when_empty(monkeypatch):
    from agents.writer.cover_letter import CoverLetterDraft

    async def empty(job_id, *, max_attempts=1, resume_override=None):
        d = CoverLetterDraft(text="", company="Acme", title="Analyst",
                             archetype="TECH_DATA", resume="Resume_generic.pdf")
        return d, None, True, {}

    monkeypatch.setattr(job_runner, "generate_for_job", empty)
    q = GenerationQueue()
    q.enqueue(2, "Acme", "Analyst")
    assert _wait_until(lambda: q.status()[0].state == "failed")
    assert "Ollama" in (q.status()[0].error or "")


def test_failure_message_reports_quality_gate(monkeypatch):
    from agents.writer.cover_letter import CoverLetterDraft
    from agents.writer.quality import QualityReport

    async def flagged(job_id, *, max_attempts=1, resume_override=None):
        d = CoverLetterDraft(text="A non-empty but rejected draft.",
                             company="Acme", title="Analyst",
                             archetype="TECH_DATA", resume="Resume_generic.pdf")
        rep = QualityReport(passed=False,
                            violations=["missing NYC mention", "exclamation mark"])
        return d, rep, True, {}

    monkeypatch.setattr(job_runner, "generate_for_job", flagged)
    q = GenerationQueue()
    q.enqueue(3, "Acme", "Analyst")
    assert _wait_until(lambda: q.status()[0].state == "failed")
    err = q.status()[0].error or ""
    assert "quality gate" in err and "missing NYC mention" in err
