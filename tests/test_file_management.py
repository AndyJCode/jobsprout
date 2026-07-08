"""Tests for resume + voice-sample management: listing, saving, deleting,
path-traversal safety, and a mocked re-embed call."""

from __future__ import annotations

import pytest

import data.file_management as fm


@pytest.fixture
def tmp_dirs(monkeypatch, tmp_path):
    rd = tmp_path / "resumes"
    vd = tmp_path / "voice"
    rd.mkdir(parents=True)
    vd.mkdir(parents=True)
    monkeypatch.setattr(fm, "RESUMES_DIR", rd)
    monkeypatch.setattr(fm, "REAL_SAMPLES_DIR", vd)
    return rd, vd


# ── Sanitiser ─────────────────────────────────────────────────────


def test_sanitise_basename_rejects_unsafe_paths(tmp_dirs):
    # Empty / dot / double-dot.
    for bad in ("", ".", "..", "  "):
        with pytest.raises(ValueError):
            fm._sanitise_basename(bad, fm.RESUME_EXTS)
    # Path separators.
    with pytest.raises(ValueError):
        fm._sanitise_basename("subdir/x.pdf", fm.RESUME_EXTS)
    with pytest.raises(ValueError):
        fm._sanitise_basename("..\\x.pdf", fm.RESUME_EXTS)
    # Wrong extension.
    with pytest.raises(ValueError):
        fm._sanitise_basename("note.txt", fm.RESUME_EXTS)
    # Good case.
    assert fm._sanitise_basename("Resume_AI.pdf", fm.RESUME_EXTS) == "Resume_AI.pdf"


# ── Resumes ───────────────────────────────────────────────────────


def test_save_list_delete_resume_round_trip(tmp_dirs):
    rd, _ = tmp_dirs
    assert fm.list_resumes() == []
    fm.save_resume("Resume_AI_Engineer.pdf", b"%PDF-1.4 stub")
    files = fm.list_resumes()
    assert len(files) == 1 and files[0].name == "Resume_AI_Engineer.pdf"
    assert files[0].size == len(b"%PDF-1.4 stub")
    assert fm.delete_resume("Resume_AI_Engineer.pdf") is True
    assert fm.list_resumes() == []


def test_delete_resume_safe_against_traversal(tmp_dirs):
    rd, _ = tmp_dirs
    # Plant a file OUTSIDE the resumes dir to confirm we never reach it.
    outside = rd.parent / "outside_secret.pdf"
    outside.write_bytes(b"do not delete")
    assert fm.delete_resume("../outside_secret.pdf") is False
    assert outside.exists(), "Traversal must NOT reach files outside the dir."


# ── Voice samples ─────────────────────────────────────────────────


def test_save_list_delete_voice_sample_round_trip(tmp_dirs):
    _, vd = tmp_dirs
    assert fm.list_voice_samples() == []
    fm.save_voice_sample(
        "01_reflection.md",
        "# Reflection on data work\n\nI believe in clarity over cleverness.",
    )
    files = fm.list_voice_samples()
    assert len(files) == 1 and files[0].name == "01_reflection.md"
    # Preview drops the markdown '#' header marker.
    assert files[0].preview.startswith("Reflection on data work")
    assert fm.delete_voice_sample("01_reflection.md") is True
    assert fm.list_voice_samples() == []


def test_voice_sample_rejects_non_text_extension(tmp_dirs):
    with pytest.raises(ValueError):
        fm.save_voice_sample("photo.png", b"\x89PNG")


# ── Re-embed ──────────────────────────────────────────────────────


def test_reembed_voice_samples_success(monkeypatch, tmp_dirs):
    # Stub the loader so we don't need Qdrant in tests.
    import sys
    import types
    fake_mod = types.ModuleType("agents.writer.voice_loader")
    fake_mod.load_real_samples = lambda: 4
    monkeypatch.setitem(sys.modules, "agents.writer.voice_loader", fake_mod)
    ok, msg = fm.reembed_voice_samples()
    assert ok is True and "4" in msg


def test_reembed_voice_samples_failure(monkeypatch, tmp_dirs):
    # Loader raises -> we surface a clean error string, never propagate.
    import sys
    import types
    def boom():
        raise RuntimeError("Qdrant down")
    fake_mod = types.ModuleType("agents.writer.voice_loader")
    fake_mod.load_real_samples = boom
    monkeypatch.setitem(sys.modules, "agents.writer.voice_loader", fake_mod)
    ok, msg = fm.reembed_voice_samples()
    assert ok is False and "Qdrant down" in msg
