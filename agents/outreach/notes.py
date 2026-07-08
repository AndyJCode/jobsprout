"""
agents/outreach/notes.py — LinkedIn connection-note drafting (Phase 4).

For one person Andy wants to connect with, this drafts THREE short note
variants (each under MAX_NOTE_CHARS) in Real Andy's voice, so he can pick one
and edit it before sending. Nothing is ever sent automatically (CLAUDE.md
rule 11): the tool drafts and recommends; Andy clicks.

It reuses the exact voice + fact plumbing that already powers cover letters and
application answers, so the note voice matches everything else:
  * Real Andy voice anchors from data/voice_anchors/real_samples/ (rule 1)
  * resume_facts / repo_facts for grounding (rule 4 — no invented numbers/orgs)
  * the same org-name hallucination guard used for application answers
  * the canonical content_hash() used for cover-letter dedup (rule 8)

Routed to the `outreach` model role (qwen3:14b) — short outputs, fits 16 GB
VRAM, fast. Always local. Never raises: a failed variant comes back as a
dropped entry so the UI can offer a retry.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import structlog

from agents.applier.application import content_hash as _content_hash
from agents.router.model_registry import registry
from agents.router.ollama_client import call_ollama
from agents.writer.application_answers import (
    _allowed_companies,
    _flag_invented_facts,
)
from agents.writer.cover_letter import (
    _format_facts,
    _load_repo_facts,
    _load_resume_facts,
    retrieve_voice_anchors,
)

log = structlog.get_logger()

# CLAUDE.md Phase 4 spec: notes under 280 chars. (LinkedIn's own "add a note"
# limit is 300; we stay under 280 for a safe margin — and Andy edits anyway.)
MAX_NOTE_CHARS = 280
# A 280-char note is ~60-75 tokens. 160 gives the model room without letting
# it ramble; anything over the char cap is trimmed afterwards regardless.
HARD_MAX_TOKENS = 160

# Three angles, so Andy gets genuinely different drafts (not just temperature
# jitter). (label shown in the UI, instruction handed to the model.)
NOTE_ANGLES: list[tuple[str, str]] = [
    ("Shared mission",
     "Lead with what genuinely draws you to this company's work or mission, "
     "then one line on why you would value connecting."),
    ("Role relevance",
     "Lead with your single most relevant strength for the role you are "
     "targeting (named in the context), then ask to connect."),
    ("Warm curiosity",
     "Lead with sincere curiosity about this person's own work or path, then "
     "a brief line on why you are reaching out."),
]


@dataclass(frozen=True)
class NoteVariant:
    """One drafted connection note, ready for Andy to pick / edit / send."""

    angle: str            # which angle produced it (UI label)
    text: str             # the note text, guaranteed <= MAX_NOTE_CHARS
    char_count: int       # len(text)
    content_hash: str     # SHA-256 of normalized text (rule 8 dedup)
    warnings: list[str]   # org-name hallucination flags, empty if clean
    trimmed: bool         # True if we had to trim it to fit the char cap


def _enforce_char_cap(text: str, cap: int = MAX_NOTE_CHARS) -> tuple[str, bool]:
    """Collapse whitespace and guarantee the note fits in `cap` chars.

    Returns (note, was_trimmed). When over the cap we trim to the last
    sentence terminator that fits; failing that, the last word boundary. No
    ellipsis is added — a connection note should not visibly trail off. The
    >=40 guard avoids leaving a tiny fragment when a period appears very early.
    """
    text = " ".join((text or "").split())
    if len(text) <= cap:
        return text, False
    window = text[:cap]
    cut = max(window.rfind("."), window.rfind("!"), window.rfind("?"))
    if cut >= 40:
        return window[: cut + 1].strip(), True
    sp = window.rfind(" ")
    return (window[:sp] if sp >= 40 else window).strip(), True


def _system_prompt(person_name: str, person_headline: str, target_company: str,
                   allowed: list[str], angle_instruction: str) -> str:
    allowed_str = ", ".join(sorted({c for c in allowed if c})) or "(none)"
    who = person_name.strip() if (person_name or "").strip() else "this person"
    headline_line = (f" Their LinkedIn headline: {person_headline.strip()}."
                     if (person_headline or "").strip() else "")
    return (
        "You are drafting ONE short LinkedIn connection-request note in Andy "
        "Jiang's authentic voice: reflective, earnest, first-person, warm; "
        "uses 'I believe' / 'I am eager' phrasing; no em-dashes, no metaphors.\n\n"
        f"You are writing to {who}.{headline_line}\n"
        f"Andy wants to connect in the context of {target_company}.\n\n"
        "=== HARD RULES (never break) ===\n"
        f" * Keep the note UNDER {MAX_NOTE_CHARS} characters — 2 to 4 short "
        "sentences. It is an inline connection note, not a cover letter.\n"
        f" * Andy's ONLY past employers and schools are: {allowed_str}. Never "
        "invent another employer, school, degree, or numeric metric. If a fact "
        "was not given to you, do not claim it.\n"
        f" * You MAY name the target company '{target_company}' and the person "
        "you are writing to.\n"
        " * No salutation ('Dear'), no sign-off ('Sincerely'), no hashtags, "
        "no emojis, no links.\n"
        " * Never mention that you are an AI or that this is a draft.\n\n"
        f"=== ANGLE FOR THIS VARIANT ===\n{angle_instruction}\n"
        "Output ONLY the note text."
    )


def _user_prompt(target_company: str, title: str, jd_text: str,
                 person_name: str, person_headline: str,
                 resume_facts: dict, repo_facts: dict | list,
                 anchors: list[dict]) -> str:
    anchor_excerpts = "\n\n".join(
        f"--- voice sample: {a.get('filename', '?')} ---\n"
        f"{(a.get('text') or '')[:500]}"
        for a in (anchors or [])
    ) or "(none retrieved — fall back to the voice described above)"
    facts_block = _format_facts(resume_facts, repo_facts or [])
    person_block = person_name or "(name not provided)"
    if person_headline:
        person_block += f" — {person_headline}"
    return (
        f"TARGET COMPANY:    {target_company}\n"
        f"ROLE ANDY TARGETS: {title or '(general interest)'}\n"
        f"PERSON:            {person_block}\n\n"
        f"JD EXCERPT (first ~800 chars, for context):\n{(jd_text or '')[:800]}\n\n"
        f"{facts_block}\n\n"
        f"VOICE SAMPLES (mimic these for STYLE only — never borrow their facts):\n"
        f"{anchor_excerpts}\n\n"
        f"Write one connection note in Andy's voice, under {MAX_NOTE_CHARS} "
        f"characters, citing only facts from the VERIFIED FACTS block above."
    )


async def _draft_one(angle_label: str, angle_instruction: str, *,
                     company: str, title: str, jd_text: str,
                     person_name: str, person_headline: str,
                     resume_facts: dict, repo_facts: dict | list,
                     allowed: list[str], anchors: list[dict]
                     ) -> NoteVariant | None:
    """Generate a single note for one angle. Returns None on failure/empty."""
    sys_prompt = _system_prompt(person_name, person_headline, company, allowed,
                                angle_instruction)
    usr_prompt = _user_prompt(company, title, jd_text, person_name,
                              person_headline, resume_facts, repo_facts, anchors)
    try:
        model_cfg = registry.get("outreach")
        raw = await call_ollama(
            model_cfg,
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            max_tokens=HARD_MAX_TOKENS,
            temperature=0.6,
        )
    except Exception as e:
        log.error("note_generation_failed", angle=angle_label,
                  error=f"{type(e).__name__}: {e}")
        return None

    text, trimmed = _enforce_char_cap((raw or "").strip())
    if not text:
        return None
    # The org-name guard is tuned for fabricated EMPLOYERS, but a connection
    # note also legitimately Title-Cases the target role ("Data Analyst") and
    # the person's name ("Jordan Lee"). Add those to the allow-list so they
    # are not mistaken for invented facts. (Empty strings are filtered inside
    # _flag_invented_facts, so a missing name/title is harmless.)
    flag_allowed = [*allowed, person_name, title]
    warnings = _flag_invented_facts(text, company, flag_allowed)
    return NoteVariant(
        angle=angle_label, text=text, char_count=len(text),
        content_hash=_content_hash(text), warnings=warnings, trimmed=trimmed,
    )


async def draft_notes(
    *,
    company: str,
    title: str = "",
    jd_text: str = "",
    person_name: str = "",
    person_headline: str = "",
    resume_filename: str = "Resume_Data_Analyst.pdf",
) -> list[NoteVariant]:
    """Draft connection-note variants (one per NOTE_ANGLES entry) for one
    person at `company`.

    Returns the variants that generated successfully — possibly fewer than 3
    if some model calls fail or two angles happen to produce identical text
    (deduped by content_hash). Empty list if `company` is blank or every call
    fails. Always local; never raises."""
    if not (company or "").strip():
        return []
    company = company.strip()

    resume_facts = _load_resume_facts(resume_filename)
    repo_facts = _load_repo_facts()
    allowed = _allowed_companies(resume_facts)

    anchors: list[dict] = []
    try:
        anchors = retrieve_voice_anchors(
            f"connecting with {person_name or 'someone'} at {company} | {title}",
            top_k=2,
        )
    except Exception as e:
        log.warning("voice_anchor_retrieval_failed", where="outreach.notes",
                    error=str(e))

    variants: list[NoteVariant] = []
    seen_hashes: set[str] = set()
    for label, instruction in NOTE_ANGLES:
        v = await _draft_one(
            label, instruction, company=company, title=title, jd_text=jd_text,
            person_name=person_name, person_headline=person_headline,
            resume_facts=resume_facts, repo_facts=repo_facts,
            allowed=allowed, anchors=anchors,
        )
        if v is None or v.content_hash in seen_hashes:
            continue
        seen_hashes.add(v.content_hash)
        variants.append(v)
    return variants


def draft_notes_sync(**kwargs) -> list[NoteVariant]:
    """Thin sync wrapper for Streamlit callers."""
    return asyncio.run(draft_notes(**kwargs))
