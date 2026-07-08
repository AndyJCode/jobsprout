"""
Shared "download the actual file" helpers for the Apply / Applications pages
(the Generate page has its own inline equivalents).

Everything JobSprout submits lives on disk — cover letters and résumés under
data/applications/, static variants under data/resumes/. These helpers put a
download button wherever the user is looking at a document, so they can keep a
personal copy of exactly what was (or will be) sent.
"""

from __future__ import annotations

from pathlib import Path

from agents.writer.docx_render import APPLICATIONS_DIR, _sanitize

MIME = {
    ".pdf": "application/pdf",
    ".docx": ("application/vnd.openxmlformats-officedocument"
              ".wordprocessingml.document"),
    ".txt": "text/plain",
}


def file_download(container, label: str, path: str | Path | None,
                  key: str) -> bool:
    """Render one download button for an existing file. Returns False (and
    renders nothing) when the path is empty/missing, so callers can offer a
    best-effort row of whatever documents actually exist."""
    if not path:
        return False
    p = Path(path)
    if not p.exists():
        return False
    container.download_button(
        f"⬇️ {label}", data=p.read_bytes(), file_name=p.name,
        mime=MIME.get(p.suffix.lower(), "application/octet-stream"),
        key=key, width="stretch",
    )
    return True


def bundle_paths(company: str, title: str) -> dict[str, Path | None]:
    """The per-job document bundle in data/applications/ (None when absent):
    cover_letter_pdf / cover_letter_docx / resume (pdf preferred, never the
    .txt editing sidecar). Same naming scheme the writer uses."""
    base = f"{_sanitize(company)}_{_sanitize(title)}"
    out: dict[str, Path | None] = {
        "cover_letter_pdf": None, "cover_letter_docx": None, "resume": None,
    }
    pdf = APPLICATIONS_DIR / f"{base}_cover_letter.pdf"
    docx = APPLICATIONS_DIR / f"{base}_cover_letter.docx"
    if pdf.exists():
        out["cover_letter_pdf"] = pdf
    if docx.exists():
        out["cover_letter_docx"] = docx
    for ext in (".pdf", ".docx"):
        cand = APPLICATIONS_DIR / f"{base}_resume{ext}"
        if cand.exists():
            out["resume"] = cand
            break
    return out
