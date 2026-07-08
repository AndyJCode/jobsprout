"""
File management for user-editable assets (Phase 3.8).

Resume variants (PDF in data/resumes/) and voice anchors (Markdown in
data/voice_anchors/real_samples/) used to require shell access to edit.
This module exposes safe list/save/delete helpers the Settings page uses
to manage them in-app.

Every path is validated to stay inside the managed directory (no path
traversal). Uploads ignore stray directory components in filenames.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESUMES_DIR = PROJECT_ROOT / "data" / "resumes"
REAL_SAMPLES_DIR = PROJECT_ROOT / "data" / "voice_anchors" / "real_samples"

# Hard-coded extension allow-lists.
RESUME_EXTS = {".pdf"}
VOICE_EXTS = {".md", ".markdown", ".txt"}


@dataclass
class ManagedFile:
    name: str          # basename only — never a path
    size: int          # bytes
    modified: str      # ISO-ish, naive UTC
    preview: str = ""  # first non-empty line, trimmed (voice samples only)


def _sanitise_basename(filename: str, allowed_exts: set[str]) -> str:
    """Strip directory components, reject paths, enforce extension. Raises
    ValueError on anything risky."""
    raw = (filename or "").strip()
    # Validate the raw input BEFORE Path().name — Path strips '/x/y/z' down
    # to 'z' which would otherwise silently pass.
    if not raw or raw in {".", ".."}:
        raise ValueError("Filename is empty or unsafe.")
    if "/" in raw or "\\" in raw:
        raise ValueError("Filename must not contain path separators.")
    base = Path(raw).name
    if not base or base in {".", ".."}:
        raise ValueError("Filename is empty or unsafe.")
    if not re.fullmatch(r"[A-Za-z0-9._ \-()&,+]+", base):
        raise ValueError("Filename has unsupported characters.")
    if Path(base).suffix.lower() not in allowed_exts:
        raise ValueError(
            f"Extension must be one of {sorted(allowed_exts)} (got {Path(base).suffix!r})."
        )
    return base


def _resolve_inside(directory: Path, filename: str,
                    allowed_exts: set[str]) -> Path:
    """Return `directory/filename` after path-traversal validation."""
    base = _sanitise_basename(filename, allowed_exts)
    candidate = (directory / base).resolve()
    # Resolve the directory the same way so we compare apples to apples.
    if directory.resolve() not in candidate.parents:
        raise ValueError("Resolved path escapes the managed directory.")
    return candidate


def _mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) \
                   .replace(microsecond=0).isoformat()


def _first_nonblank_line(text: str, max_chars: int = 140) -> str:
    """First useful line, skipping any YAML frontmatter and `#` markdown
    header markers — so a sample like
        ---
        title: Reflection
        ---
        # Reflection
        I believe in clarity over cleverness.
    previews as 'Reflection' (or the first body sentence if header is empty)."""
    lines = (text or "").splitlines()
    i = 0
    # Skip a YAML frontmatter block at the top.
    if i < len(lines) and lines[i].strip() == "---":
        i += 1
        while i < len(lines) and lines[i].strip() != "---":
            i += 1
        i += 1
    while i < len(lines):
        s = lines[i].strip().lstrip("#").strip()
        if s:
            return s[:max_chars] + ("…" if len(s) > max_chars else "")
        i += 1
    return ""


# ── Resumes ───────────────────────────────────────────────────────


def list_resumes() -> list[ManagedFile]:
    """Every PDF in data/resumes/, sorted by name."""
    if not RESUMES_DIR.exists():
        return []
    out: list[ManagedFile] = []
    for p in sorted(RESUMES_DIR.glob("*.pdf")):
        if not p.is_file():
            continue
        out.append(ManagedFile(name=p.name, size=p.stat().st_size,
                               modified=_mtime_iso(p)))
    return out


def save_resume(filename: str, data: bytes) -> Path:
    """Write `data` to data/resumes/<filename>. Overwrites if existing."""
    RESUMES_DIR.mkdir(parents=True, exist_ok=True)
    target = _resolve_inside(RESUMES_DIR, filename, RESUME_EXTS)
    target.write_bytes(data)
    return target


def delete_resume(filename: str) -> bool:
    """Best-effort delete; returns True if a file was removed."""
    try:
        target = _resolve_inside(RESUMES_DIR, filename, RESUME_EXTS)
    except ValueError:
        return False
    if target.exists():
        target.unlink()
        return True
    return False


# ── Voice anchors ─────────────────────────────────────────────────


def list_voice_samples() -> list[ManagedFile]:
    """Every markdown/txt in data/voice_anchors/real_samples/."""
    if not REAL_SAMPLES_DIR.exists():
        return []
    out: list[ManagedFile] = []
    for p in sorted(REAL_SAMPLES_DIR.iterdir()):
        if not p.is_file() or p.suffix.lower() not in VOICE_EXTS:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            text = ""
        out.append(ManagedFile(
            name=p.name, size=p.stat().st_size,
            modified=_mtime_iso(p),
            preview=_first_nonblank_line(text),
        ))
    return out


def save_voice_sample(filename: str, content: str | bytes) -> Path:
    """Write a voice sample. Text or bytes accepted. Re-embedding into
    Qdrant is the caller's responsibility (call reembed_voice_samples)."""
    REAL_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    target = _resolve_inside(REAL_SAMPLES_DIR, filename, VOICE_EXTS)
    if isinstance(content, str):
        target.write_text(content, encoding="utf-8")
    else:
        target.write_bytes(content)
    return target


def delete_voice_sample(filename: str) -> bool:
    try:
        target = _resolve_inside(REAL_SAMPLES_DIR, filename, VOICE_EXTS)
    except ValueError:
        return False
    if target.exists():
        target.unlink()
        return True
    return False


def reembed_voice_samples() -> tuple[bool, str]:
    """Re-load every real_samples/*.md into the Qdrant `voice_anchors_real`
    collection so retrieval picks up the new/edited samples. Returns
    (success, message). Failures (Qdrant down, etc.) are returned cleanly
    so the UI can show them — never raises.
    """
    try:
        from agents.writer.voice_loader import load_real_samples
        n = load_real_samples()
        return True, f"Re-embedded {n} voice anchor(s) into Qdrant."
    except Exception as e:
        return False, (f"Re-embed failed: {type(e).__name__}: {e}. "
                       "Check that Qdrant is running and try again.")
