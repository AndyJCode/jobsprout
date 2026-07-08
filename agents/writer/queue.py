"""
In-process generation queue (Phase 3.5).

A single background worker thread serializes cover-letter generation so:
  * a click on "Generate" returns immediately (the UI never blocks),
  * the user can keep browsing while ~15 min of model work runs,
  * two generations never run at once on the same GPU (mistral-small:24b
    saturates the 16GB VRAM; concurrency just slows everything down).

The Streamlit pages observe this queue via a small sidebar widget and a
"→ Apply" jump button. Singleton lives in this module for the lifetime of
the Streamlit server process.
"""

from __future__ import annotations

import asyncio
import logging
import queue as _queue
import threading
import time
from dataclasses import dataclass

# Average wall time per cover letter on this hardware (24B writer, 16GB GPU
# → CPU offload). Used only for an ETA display; updates as we observe.
EST_SECONDS = 15 * 60

log = logging.getLogger(__name__)


@dataclass
class QueuedGeneration:
    job_id: int
    company: str
    title: str
    queued_at: float
    resume_override: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    success: bool | None = None
    error: str | None = None

    @property
    def state(self) -> str:
        if self.finished_at is not None:
            return "succeeded" if self.success else "failed"
        if self.started_at is not None:
            return "running"
        return "queued"

    @property
    def elapsed_seconds(self) -> float:
        """Seconds since the worker started this job (0 while still queued)."""
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.started_at)

    @property
    def eta_seconds(self) -> float | None:
        """Estimated seconds remaining (running) or expected duration (queued).
        None when finished."""
        if self.finished_at is not None:
            return None
        if self.started_at is not None:
            return max(0.0, EST_SECONDS - self.elapsed_seconds)
        return float(EST_SECONDS)  # queued: full estimate ahead


class GenerationQueue:
    """Process-wide FIFO queue with one worker thread.

    Use `GenerationQueue.get()` to grab the singleton. Pages call
    `enqueue(...)` and `status()` — they never block. The worker runs each
    job via `agents.writer.job_runner.generate_for_job`.
    """

    _instance: GenerationQueue | None = None
    _instance_lock = threading.Lock()

    @classmethod
    def get(cls) -> GenerationQueue:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._jobs: dict[int, QueuedGeneration] = {}
        self._order: list[int] = []
        self._pending: _queue.Queue[int] = _queue.Queue()
        self._state_lock = threading.Lock()
        self._worker = threading.Thread(
            target=self._worker_loop, daemon=True, name="jobsprout-gen-queue"
        )
        self._worker.start()

    def enqueue(self, job_id: int, company: str, title: str, *,
                resume_override: str | None = None) -> bool:
        """Add a job. Returns False if it's already queued/running.
        Re-enqueueing a finished job re-queues it (overwriting the prior entry)."""
        with self._state_lock:
            existing = self._jobs.get(job_id)
            if existing and existing.state in ("queued", "running"):
                return False
            self._jobs[job_id] = QueuedGeneration(
                job_id=job_id, company=company, title=title,
                queued_at=time.time(), resume_override=resume_override,
            )
            if job_id in self._order:
                self._order.remove(job_id)
            self._order.append(job_id)
        self._pending.put(job_id)
        return True

    def status(self) -> list[QueuedGeneration]:
        """Snapshot of every known job, most-recently-queued first."""
        with self._state_lock:
            return [self._jobs[jid] for jid in reversed(self._order)
                    if jid in self._jobs]

    def is_active(self, job_id: int) -> bool:
        """True if this job is queued or running."""
        with self._state_lock:
            entry = self._jobs.get(job_id)
            return bool(entry and entry.state in ("queued", "running"))

    def _worker_loop(self) -> None:
        # Look up the function via the module each iteration so tests can
        # monkeypatch `agents.writer.job_runner.generate_for_job`. Lazy
        # import keeps the model stack off the module-load path.
        from agents.writer import job_runner

        while True:
            job_id = self._pending.get()
            with self._state_lock:
                entry = self._jobs.get(job_id)
                if entry is None:
                    continue
                entry.started_at = time.time()

            try:
                _draft, _report, failed, _paths = asyncio.run(
                    job_runner.generate_for_job(
                        job_id, max_attempts=3,
                        resume_override=entry.resume_override,
                    )
                )
                with self._state_lock:
                    entry.finished_at = time.time()
                    entry.success = not failed
                    if failed:
                        # Say WHY. An empty draft almost always means the local
                        # model (Ollama) is unreachable or cold; a non-empty
                        # draft that still failed was rejected by the quality
                        # gate after all 3 attempts.
                        _txt = ((_draft.text if _draft else "") or "").strip()
                        if not _txt:
                            entry.error = ("couldn't reach the local model — is "
                                           "Ollama running and warm?")
                        elif _report and _report.violations:
                            entry.error = (
                                "draft failed the quality gate after 3 tries: "
                                + "; ".join(_report.violations[:3]))
                        else:
                            entry.error = "the model returned no usable draft"
            except Exception as e:  # never let the worker thread die
                log.exception("queue_generation_failed")
                with self._state_lock:
                    entry.finished_at = time.time()
                    entry.success = False
                    entry.error = f"{type(e).__name__}: {e}"
