"""Inline, formatted document preview — show the cover letter and résumé
exactly as they will be submitted (the rendered PDF), not raw editable text.

Implementation note: an earlier version embedded the PDF via a base64
data-URI <iframe>, but Chrome blocks navigating an iframe to a data: URL
("This page has been blocked by Chrome"). So instead we rasterize the PDF
pages to PNG images with pypdfium2 (already installed via pdfplumber) and show
them with st.image — images are never blocked and render identically in every
browser. Rasterization is cached on (path, mtime) so reruns are cheap; the
download buttons remain the backstop.
"""

from __future__ import annotations

import io
from pathlib import Path

import streamlit as st


@st.cache_data(show_spinner=False)
def _render_png_pages(path_str: str, mtime: float, scale: float = 2.0,
                      max_pages: int = 6) -> list[bytes]:
    """Rasterize up to max_pages of a PDF to PNG bytes. Cached on (path,
    mtime) so a re-saved PDF re-renders but reruns reuse the cache. `mtime`
    is part of the cache key only (not used in the body)."""
    import pypdfium2 as pdfium

    out: list[bytes] = []
    pdf = pdfium.PdfDocument(path_str)
    try:
        for i in range(min(len(pdf), max_pages)):
            bitmap = pdf[i].render(scale=scale)
            buf = io.BytesIO()
            bitmap.to_pil().save(buf, format="PNG")
            out.append(buf.getvalue())
    finally:
        pdf.close()
    return out


# Full content width dominated the screen; 560 was too small, 800 still tight.
# 1000px reads comfortably while leaving margin in the content area. Source
# image stays high-res (scale=2), so it's crisp, and the fullscreen button
# covers zooming further.
DEFAULT_PREVIEW_WIDTH = 1000


def pdf_preview(path: Path | str | None, caption: str | None = None,
                width: int = DEFAULT_PREVIEW_WIDTH) -> bool:
    """Render one PDF as page images at a fixed on-screen width. Returns True
    if anything rendered."""
    p = Path(path) if path else None
    if not p or not p.exists() or p.suffix.lower() != ".pdf":
        st.caption("(no PDF yet — generate/save first, then preview)")
        return False
    try:
        pages = _render_png_pages(str(p), p.stat().st_mtime)
    except Exception as e:  # rendering must never crash the page
        st.caption(f"(couldn't render preview: {type(e).__name__}) — "
                   "use the download button instead")
        return False
    if not pages:
        st.caption("(empty PDF)")
        return False
    if caption:
        st.caption(caption)
    for png in pages:
        st.image(png, width=width)
    return True


def application_preview(cover_letter_pdf: Path | str | None = None,
                        resume_pdf: Path | str | None = None,
                        width: int = DEFAULT_PREVIEW_WIDTH) -> None:
    """Two tabs — cover letter + résumé — each showing the submit-ready PDF
    rendered as page images at a screen-friendly width."""
    sub = "Formatted exactly as it will be submitted (PDF)."
    tabs = st.tabs(["📄 Cover letter", "📄 Résumé"])
    with tabs[0]:
        pdf_preview(cover_letter_pdf, sub, width)
    with tabs[1]:
        pdf_preview(resume_pdf, sub, width)
