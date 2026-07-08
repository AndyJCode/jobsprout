"""Tests for agents.logging_setup — logging must never crash the caller."""

from __future__ import annotations

import structlog

from agents.logging_setup import _SafeStream, configure_logging


class _RaisingStream:
    def write(self, data):
        raise OSError(22, "Invalid argument")

    def flush(self):
        raise OSError(22, "Invalid argument")


def test_safe_stream_swallows_write_and_flush_errors():
    s = _SafeStream(_RaisingStream())
    assert s.write("anything") == 0   # no raise
    s.flush()                          # no raise


def test_safe_stream_passes_through_to_healthy_stream():
    import io
    buf = io.StringIO()
    s = _SafeStream(buf)
    s.write("hello")
    s.flush()
    assert buf.getvalue() == "hello"


def test_logger_through_safe_stream_does_not_raise(monkeypatch):
    # A structlog logger writing to a broken sink must not raise — the exact
    # failure that took down the résumé-tailor click.
    structlog.configure(
        processors=[structlog.processors.add_log_level,
                    structlog.dev.ConsoleRenderer(colors=False)],
        logger_factory=structlog.PrintLoggerFactory(
            file=_SafeStream(_RaisingStream())),
        cache_logger_on_first_use=False,
    )
    try:
        structlog.get_logger().info("tailored_resume_docx_written", path="x")
    finally:
        # restore the app's normal safe config for other tests
        import agents.logging_setup as ls
        ls._configured = False
        configure_logging()


def test_configure_is_idempotent():
    import agents.logging_setup as ls
    ls._configured = False
    configure_logging()
    configure_logging()   # second call is a no-op, no raise
    assert ls._configured is True
