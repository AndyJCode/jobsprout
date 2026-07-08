"""
Document renderer (Phase 2.5, revised).

Renders the generated cover letter to .docx (with a real letterhead +
today's date stamped at render) and assembles an application bundle in
data/applications/. The RESUME is no longer tailored at runtime — Andy's
pre-generated archetype variant (data/resumes/<variant>.pdf) is attached
as-is, since all variants share the same underlying facts. PDF rendering
is pure-Python via reportlab (no Word/LibreOffice needed; graceful).

Pure formatting — no model, no network.

Usage:
    from agents.writer.docx_render import render_cover_letter, render_application
    cl = render_cover_letter(draft)
    bundle = render_application(draft, "Resume_Healthcare.pdf")
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import date
from pathlib import Path

import structlog
from docx import Document
from docx.shared import Inches, Pt

BODY_INDENT = Inches(0.3)   # first-line indent for cover-letter body paragraphs

from agents.writer.cover_letter import CoverLetterDraft

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
APPLICATIONS_DIR = PROJECT_ROOT / "data" / "applications"
RESUME_FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"
RESUMES_DIR = PROJECT_ROOT / "data" / "resumes"
CANONICAL_FACTS = "Resume_Data_Analyst.json"

# Body written when the model returned no text (generation failed). Consumers
# (e.g. prepare.resolve_cover_letter) treat a docx containing this as "no
# letter" so an empty placeholder is never attached to an application.
NO_DRAFT_PLACEHOLDER = "(no draft generated)"


def _sanitize(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (s or "").strip())
    return s.strip("_")[:80] or "untitled"


def _out_dir(out_dir: Path | None) -> Path:
    d = out_dir or APPLICATIONS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_facts(resume_filename: str) -> dict:
    """Facts for the resume; variants fall back to the canonical set."""
    stem = Path(resume_filename).stem
    p = RESUME_FACTS_DIR / f"{stem}.json"
    if not p.exists():
        p = RESUME_FACTS_DIR / CANONICAL_FACTS
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def _contact_lines(resume_facts: dict) -> list[str]:
    """First two lines of the resume's raw text = name + contact row."""
    raw = (resume_facts.get("_raw_text") or "").strip()
    if raw:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if lines:
            return lines[:2]
    return ["Andy Jiang",
            "andyjiang100@gmail.com | New York, NY | github.com/AndyJCode"]


# The letter proper starts at the greeting; anything before it in the body is a
# letterhead (name/contact/date) that must not survive into a re-render.
_GREETING_RE = re.compile(r"(?im)^[ \t]*dear\b.*$")


def _is_body_paragraph(block: str) -> bool:
    """True for cover-letter body paragraphs (which get a first-line indent) —
    i.e. NOT the greeting line or the closing/sign-off lines."""
    low = block.strip().lower()
    if low.startswith("dear "):
        return False
    if low.startswith(("sincerely", "best regards", "best,", "regards",
                       "warm regards", "respectfully", "thank you,")):
        return False
    return low not in ("andy jiang", "sincerely,")


def _strip_leading_letterhead(text: str) -> str:
    """Drop any name/contact/date letterhead the body carries before the
    greeting. Makes render_cover_letter IDEMPOTENT: the docx is read back
    WITH the letterhead (resolve_cover_letter), edited, and re-rendered — and
    without this, each round-trip stacked another letterhead (the reported
    duplicate name/contact/date)."""
    m = _GREETING_RE.search(text)
    if m and m.start() > 0:
        return text[m.start():].lstrip()
    return text


def render_cover_letter(
    draft: CoverLetterDraft, out_dir: Path | None = None
) -> Path:
    """Write the cover letter to a .docx with a real letterhead. Returns path."""
    d = _out_dir(out_dir)
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    # Real letterhead (the model is told NOT to invent one): name +
    # contact from the resume facts + today's actual date.
    facts = _load_facts(draft.resume)
    lines = _contact_lines(facts)
    nm = doc.add_paragraph()
    r0 = nm.add_run(lines[0])
    r0.bold = True
    r0.font.size = Pt(14)
    if len(lines) > 1:
        doc.add_paragraph(lines[1])
    _t = date.today()
    doc.add_paragraph(f"{_t:%B} {_t.day}, {_t.year}")  # portable, no %-d
    doc.add_paragraph("")

    text = (draft.text or "").strip() or NO_DRAFT_PLACEHOLDER
    text = _strip_leading_letterhead(text)   # never duplicate the letterhead
    # The model separates paragraphs with single OR double newlines; split on
    # any run of newlines so each paragraph is its own block (the old blank-
    # line-only split collapsed single-newline letters into one cramped wall
    # of text). Body paragraphs get a first-line indent.
    for block in re.split(r"\n+", text):
        block = block.strip()
        if not block:
            continue
        p = doc.add_paragraph()
        p.add_run(block)
        if _is_body_paragraph(block):
            p.paragraph_format.first_line_indent = BODY_INDENT

    fname = f"{_sanitize(draft.company)}_{_sanitize(draft.title)}_cover_letter.docx"
    path = d / fname
    doc.save(str(path))
    log.info("cover_letter_docx_written", path=str(path), words=draft.word_count)
    return path


def render_pdf(docx_path: Path) -> Path | None:
    """
    Convert one .docx to .pdf next to it using reportlab — PURE PYTHON, no
    Microsoft Word or LibreOffice required (docx2pdf needs Word's COM, which
    isn't reliably available). Reads the .docx paragraphs/runs and lays them
    out on Letter pages, preserving the letterhead's bold/size and intra-
    paragraph line breaks. Returns the PDF path, or None on failure
    (graceful — never raises).
    """
    docx_path = Path(docx_path)
    if not docx_path.exists():
        log.warning("pdf_convert_no_input", path=str(docx_path))
        return None
    pdf_path = docx_path.with_suffix(".pdf")
    try:
        from xml.sax.saxutils import escape

        from reportlab.lib.pagesizes import LETTER
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

        source = Document(str(docx_path))
        story: list = []
        for i, para in enumerate(source.paragraphs):
            text = para.text.strip()
            if not text:
                story.append(Spacer(1, 8))
                continue
            run = para.runs[0] if para.runs else None
            bold = bool(run and run.bold)
            size = run.font.size.pt if (run and run.font and run.font.size) else 11
            # Mirror the docx first-line indent (e.g. cover-letter body
            # paragraphs) so the PDF matches what Word would show.
            indent = para.paragraph_format.first_line_indent
            first_indent = indent.pt if indent else 0
            style = ParagraphStyle(
                f"p{i}",
                fontName="Helvetica-Bold" if bold else "Helvetica",
                fontSize=size, leading=size + 3, spaceAfter=8,
                firstLineIndent=first_indent,
            )
            # escape XML, keep intra-paragraph newlines as line breaks
            safe = escape(text).replace("\n", "<br/>")
            story.append(Paragraph(safe, style))
        # 0.85" margins keep a typical one-page cover letter on one page.
        SimpleDocTemplate(
            str(pdf_path), pagesize=LETTER,
            leftMargin=0.85 * inch, rightMargin=0.85 * inch,
            topMargin=0.85 * inch, bottomMargin=0.7 * inch,
        ).build(story)
    except Exception as e:
        log.warning("pdf_convert_failed",
                    path=str(docx_path), error=f"{type(e).__name__}: {e}")
        return None
    if pdf_path.exists():
        log.info("pdf_written", path=str(pdf_path))
        return pdf_path
    log.warning("pdf_convert_no_output", path=str(pdf_path))
    return None


def attach_resume_variant(
    resume_filename: str, company: str, title: str, out_dir: Path | None = None
) -> Path | None:
    """
    Copy the chosen pre-generated resume variant into the application
    bundle, named for the job. Returns the copied path, or None if the
    variant file isn't found in data/resumes/.
    """
    src = RESUMES_DIR / resume_filename
    if not src.exists():
        log.warning("resume_variant_missing", resume=resume_filename)
        return None
    d = _out_dir(out_dir)
    base = f"{_sanitize(company)}_{_sanitize(title)}_resume"
    # If a TAILORED résumé exists for this job (its .txt source sidecar is
    # present), never clobber it with the static variant — that would silently
    # restore the stale date and lose the tailoring when a cover letter is
    # (re)generated after tailoring.
    if (d / f"{base}.txt").exists():
        existing = d / f"{base}.pdf"
        if not existing.exists():
            existing = d / f"{base}.docx"
        log.info("resume_variant_skipped_tailored_present", job=base)
        return existing if existing.exists() else None
    dest = d / f"{base}{src.suffix}"
    shutil.copy2(src, dest)
    log.info("resume_variant_attached", src=resume_filename, dest=dest.name)
    return dest


def save_edited_cover_letter(
    company: str, title: str, resume_filename: str, text: str,
    out_dir: Path | None = None,
) -> Path:
    """Persist a user-edited cover letter: re-render the .docx with the same
    letterhead + the new body, then rebuild the .pdf (so the upload stays
    PDF). Returns the .docx path. The pre-existing filename is reused so
    apply.py's resolver picks it up unchanged.

    Drops any QA sidecar — it reflected the original generation, not these
    edits, so it would lie about the current letter's quality. Re-run a
    full generation if you want fresh QA after editing.
    """
    draft = CoverLetterDraft(
        text=text, company=company, title=title,
        archetype="", resume=resume_filename,
        word_count=len((text or "").split()),
    )
    docx = render_cover_letter(draft, out_dir)
    render_pdf(docx)  # regenerate PDF so the upload reflects the edit
    try:
        qa = docx.with_suffix(".qa.json")
        if qa.exists():
            qa.unlink()
    except OSError:
        pass
    return docx


def _is_section_header(line: str) -> bool:
    """A short, all-caps, alpha-only line is a résumé section header
    (SUMMARY / SKILLS / EXPERIENCE / PROJECTS / EDUCATION)."""
    s = line.strip()
    return bool(s) and len(s) <= 22 and s.isupper() and s.replace(" ", "").isalpha()


# Trailing '  (dates)' on a role/project heading — rendered right-aligned,
# matching the static résumé template's date column.
_HEADING_DATE = re.compile(r"^(.*\S)\s{2,}\((.+)\)\s*$")


def _split_heading_date(s: str) -> tuple[str, str | None]:
    m = _HEADING_DATE.match(s)
    return (m.group(1), m.group(2)) if m else (s, None)


def _add_header_rule(paragraph) -> None:
    """Full-width bottom border under a section header (the template's rule)."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "8")
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), "000000")
    borders.append(bottom)
    p_pr.append(borders)


def render_resume(
    text: str, company: str, title: str, out_dir: Path | None = None,
) -> Path:
    """Render the editable plain-text résumé to a .docx that mirrors Andy's
    static résumé template: 0.55" side margins, Calibri 10pt with tight
    single spacing, centered bold name + centered contact line, bold section
    headers with the full-width underline rule, right-aligned dates on
    headings, and proper hanging-indent bullets. The generic version rendered
    left-aligned 11pt paragraphs with default margins — losing the template
    and spilling to two pages."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT

    d = _out_dir(out_dir)
    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Inches(0.55)
    sec.top_margin = sec.bottom_margin = Inches(0.5)
    content_width = Inches(8.5 - 2 * 0.55)

    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)
    style.paragraph_format.space_before = Pt(0)
    style.paragraph_format.space_after = Pt(0)
    style.paragraph_format.line_spacing = 1.0

    def para(align=None, before=0.0, after=0.0):
        p = doc.add_paragraph()
        if align is not None:
            p.alignment = align
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(after)
        return p

    lines = (text or "").splitlines()
    i, header = 0, []
    while i < len(lines) and not _is_section_header(lines[i]):
        if lines[i].strip():
            header.append(lines[i].strip())
        i += 1
    if header:
        nm = para(align=WD_ALIGN_PARAGRAPH.CENTER, after=1)
        r0 = nm.add_run(header[0])
        r0.bold = True
        r0.font.size = Pt(16)
        for h in header[1:]:
            cp = para(align=WD_ALIGN_PARAGRAPH.CENTER, after=2)
            cp.add_run(h).font.size = Pt(9.5)

    current_section = ""
    for line in lines[i:]:
        s = line.rstrip()
        if not s:
            continue                      # spacing comes from the styles
        if _is_section_header(s):
            current_section = s
            p = para(before=6, after=1)
            run = p.add_run(s)
            run.bold = True
            run.font.size = Pt(10.5)
            _add_header_rule(p)
            continue
        stripped = s.strip()
        if stripped.startswith(("- ", "• ")):
            p = para(after=1)
            p.paragraph_format.left_indent = Inches(0.18)
            p.paragraph_format.first_line_indent = Inches(-0.13)
            p.add_run("• " + stripped[2:].strip())
            continue
        head_txt, date_txt = _split_heading_date(s)
        # Heading iff it carries a date or reads like a title (no trailing
        # period) — project/role DESCRIPTION lines end with '.' and must be
        # wrapped body text, not bold clipped headings.
        is_heading = (current_section in ("EXPERIENCE", "PROJECTS",
                                          "EDUCATION")
                      and (date_txt is not None
                           or (not head_txt.rstrip().endswith(".")
                               and len(head_txt) <= 90)))
        if is_heading:
            p = para(before=2, after=1)
            run = p.add_run(head_txt)
            run.bold = True
            if date_txt:
                p.paragraph_format.tab_stops.add_tab_stop(
                    content_width, WD_TAB_ALIGNMENT.RIGHT)
                dr = p.add_run("\t" + date_txt)
                dr.italic = True
        else:                              # SUMMARY / description body
            p = para(after=1)
            p.add_run(s)

    fname = f"{_sanitize(company)}_{_sanitize(title)}_resume.docx"
    path = d / fname
    doc.save(str(path))
    log.info("tailored_resume_docx_written", path=str(path))
    return path


# ── direct text -> PDF résumé renderer (template metrics, 1-page guard) ─────

_RESUME_PAGE = (612.0, 792.0)             # Letter, points
_RESUME_MARGIN_X = 40.0                   # ~0.55" — matches the static PDFs
_RESUME_TOP = 42.0
_RESUME_BOTTOM = 36.0


def _resume_fonts():
    """(regular, bold, italic) font names for reportlab, registering Calibri
    (metric twin of the static résumés' Carlito) when available."""
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        fonts = {"Cal": "calibri.ttf", "Cal-Bold": "calibrib.ttf",
                 "Cal-Italic": "calibrii.ttf"}
        for name, fname in fonts.items():
            p = Path("C:/Windows/Fonts") / fname
            if name not in pdfmetrics.getRegisteredFontNames():
                if not p.exists():
                    raise FileNotFoundError(fname)
                pdfmetrics.registerFont(TTFont(name, str(p)))
        return "Cal", "Cal-Bold", "Cal-Italic"
    except Exception:                      # non-Windows / font missing
        return "Helvetica", "Helvetica-Bold", "Helvetica-Oblique"


def _wrap_width(text: str, font: str, size: float, width: float) -> list[str]:
    from reportlab.pdfbase.pdfmetrics import stringWidth
    words, out, cur = text.split(), [], ""
    for w in words:
        cand = (cur + " " + w).strip()
        if stringWidth(cand, font, size) <= width:
            cur = cand
        else:
            if cur:
                out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    return out or [""]


def render_resume_pdf(text: str, pdf_path: Path) -> int:
    """Render the tailored-résumé TEXT straight to a one-page-targeted PDF
    with the static template's metrics (10pt, ~12pt leading, header rules,
    right-aligned dates, hanging bullets). If the content overflows one page
    it retries at 9.5pt; a still-overflowing résumé paginates honestly and
    the returned page count (>1) lets the UI warn instead of silently
    shipping two pages. Returns the number of pages written."""
    from reportlab.pdfgen import canvas as _canvas

    reg, bold, italic = _resume_fonts()
    W, H = _RESUME_PAGE
    left, right = _RESUME_MARGIN_X, W - _RESUME_MARGIN_X - 7
    width = right - left

    lines = (text or "").splitlines()
    i, header = 0, []
    while i < len(lines) and not _is_section_header(lines[i]):
        if lines[i].strip():
            header.append(lines[i].strip())
        i += 1
    body_lines = [ln.rstrip() for ln in lines[i:]]

    def build_ops(size: float, leading: float):
        """[(x, dy, font, size, text, right_x_or_None)], total height."""
        ops, y = [], 0.0
        if header:
            ops.append(("center", y, bold, 16.0, header[0], None))
            y += 19
            for h in header[1:]:
                ops.append(("center", y, reg, 9.5, h, None))
                y += 12
            y += 2
        section = ""
        for raw in body_lines:
            s = raw.rstrip()
            if not s:
                continue
            if _is_section_header(s):
                section = s
                y += 7
                ops.append((left, y, bold, size + 0.5, s, None))
                y += leading
                ops.append(("rule", y - 3, None, None, None, None))
                y += 2
                continue
            stripped = s.strip()
            if stripped.startswith(("- ", "• ")):
                body = stripped[2:].strip()
                for k, ln in enumerate(_wrap_width(body, reg, size,
                                                   width - 12)):
                    if k == 0:
                        ops.append((left + 3, y, reg, size, "•", None))
                    ops.append((left + 12, y, reg, size, ln, None))
                    y += leading
                continue
            head_txt, date_txt = _split_heading_date(s)
            is_heading = (section in ("EXPERIENCE", "PROJECTS", "EDUCATION")
                          and (date_txt is not None
                               or (not head_txt.rstrip().endswith(".")
                                   and len(head_txt) <= 90)))
            if is_heading:
                y += 2
                wrapped = _wrap_width(head_txt, bold, size, width - 80)
                ops.append((left, y, bold, size, wrapped[0],
                            (right, italic, date_txt) if date_txt else None))
                y += leading
                for ln in wrapped[1:]:     # long headings wrap, never clip
                    ops.append((left, y, bold, size, ln, None))
                    y += leading
            else:
                for ln in _wrap_width(s, reg, size, width):
                    ops.append((left, y, reg, size, ln, None))
                    y += leading
        return ops, y

    usable = H - _RESUME_TOP - _RESUME_BOTTOM
    ops, total = build_ops(10.0, 12.0)
    if total > usable:                     # one-page guard: tighten once
        ops, total = build_ops(9.5, 11.2)

    c = _canvas.Canvas(str(pdf_path), pagesize=_RESUME_PAGE)
    pages, page_top = 1, H - _RESUME_TOP
    offset = 0.0
    for op in ops:
        kind, dy = op[0], op[1]
        if dy - offset > usable:           # honest pagination on overflow
            c.showPage()
            pages += 1
            offset += usable
        y = page_top - (dy - offset)
        if kind == "rule":
            c.setLineWidth(0.8)
            c.line(left, y, right, y)
            continue
        _x, _dy, font, size, txt, extra = op
        c.setFont(font, size)
        if _x == "center":
            c.drawCentredString(W / 2.0, y - size * 0.8, txt)
        else:
            c.drawString(_x, y - size * 0.8, txt)
            if extra:
                rx, ifont, dtxt = extra
                c.setFont(ifont, size)
                c.drawRightString(rx, y - size * 0.8, dtxt)
    c.save()
    if pages > 1:
        log.warning("tailored_resume_overflows_one_page", pages=pages,
                    path=str(pdf_path))
    else:
        log.info("pdf_written", path=str(pdf_path))
    return pages


def save_tailored_resume(
    company: str, title: str, text: str, out_dir: Path | None = None,
) -> dict[str, Path | None]:
    """Render (or re-render, after the user edits) the tailored résumé to
    .docx + .pdf in the application bundle, and persist the editable text as
    the source-of-truth '.txt' sidecar. Returns {resume, resume_pdf, text}.
    The .pdf is what gets uploaded (user submits PDF)."""
    d = _out_dir(out_dir)
    base = f"{_sanitize(company)}_{_sanitize(title)}_resume"
    txt = d / f"{base}.txt"
    try:
        txt.write_text(text or "", encoding="utf-8")
    except OSError:
        txt = None  # sidecar is a nicety; rendering still proceeds
    docx = render_resume(text, company, title, out_dir)
    # PDF straight from the text with the template's metrics (the generic
    # docx->pdf converter is for cover letters; it lost the résumé layout and
    # spilled to two pages). pages > 1 lets the UI warn to trim content.
    pdf = d / f"{base}.pdf"
    pages = render_resume_pdf(text or "", pdf)
    return {"resume": docx, "resume_pdf": pdf, "text": txt, "pages": pages}


def read_tailored_resume_text(
    company: str, title: str, out_dir: Path | None = None
) -> str | None:
    """The editable text of a previously-saved tailored résumé, or None."""
    d = out_dir or APPLICATIONS_DIR
    p = d / f"{_sanitize(company)}_{_sanitize(title)}_resume.txt"
    if p.exists():
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            return None
    return None


def render_application(
    draft: CoverLetterDraft, resume_filename: str,
    out_dir: Path | None = None, *, pdf: bool = True,
) -> dict[str, Path | None]:
    """
    Assemble one application bundle: render the cover letter (.docx, plus
    .pdf best-effort) and attach the chosen resume variant PDF as-is.

    Returns paths keyed: cover_letter, cover_letter_pdf, resume. PDF
    entries are None when conversion is unavailable; resume is None if
    the variant file is missing.
    """
    cl_docx = render_cover_letter(draft, out_dir)
    resume_pdf = attach_resume_variant(
        resume_filename, draft.company, draft.title, out_dir
    )
    out: dict[str, Path | None] = {
        "cover_letter": cl_docx,
        "resume": resume_pdf,
    }
    if pdf:
        out["cover_letter_pdf"] = render_pdf(cl_docx)
    return out
