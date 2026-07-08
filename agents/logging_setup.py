"""
Safe structlog configuration — logging must NEVER crash a user action.

The app previously relied on structlog's lazy default, which prints to
sys.stdout. In some run contexts (Streamlit's headless server with stdout
piped to a file, Windows service processes, closed pipes) a bare
`print(..., flush=True)` raises OSError [Errno 22] — and because that happens
inside `log.info(...)`, it took down whatever the user clicked (it surfaced
when résumé tailoring logged from the synchronous Streamlit thread; the same
latent fault sits behind every synchronous-in-UI log call, e.g. the dashboard
Refresh button).

Fix: configure structlog ONCE with the same human-readable console format the
app already emits, but writing through a stream wrapper that swallows write/
flush errors. Output is unchanged on a healthy stream; a broken sink just
drops the line instead of raising. Called from `agents/__init__` so every
entry point (UI pages, workers, scripts, tests) gets it before the first log.
"""

from __future__ import annotations

import sys

import structlog

_configured = False


class _SafeStream:
    """Wraps a text stream so write/flush never raise (a dropped log line is
    always preferable to crashing the caller)."""

    def __init__(self, stream):
        self._stream = stream

    def write(self, data: str) -> int:
        try:
            return self._stream.write(data)
        except (OSError, ValueError):
            return 0

    def flush(self) -> None:
        try:
            self._stream.flush()
        except (OSError, ValueError):
            pass


def configure_logging() -> None:
    """Idempotently configure structlog with an error-tolerant sink."""
    global _configured
    if _configured:
        return
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S"),
            structlog.dev.ConsoleRenderer(colors=False),
        ],
        logger_factory=structlog.PrintLoggerFactory(file=_SafeStream(sys.stdout)),
        cache_logger_on_first_use=False,
    )
    _configured = True
