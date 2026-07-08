"""
Draft answers to application questionnaires (Phase 3.7).

Many ATSes ask custom free-text questions like "What interests you in
this role?" or "Tell us about yourself in 200 words." This module takes
a list of such questions for one job and drafts an answer to each using
the local writer model, grounded in:

  * the job's parsed JD (company, title, JD body)
  * the user's resume facts (skills, experience)
  * Andy's authentic voice anchors (same retrieval that powers cover
    letters)

Each answer respects an optional max-word cap inferred from the question
(e.g. "200 words max" → 200) or supplied explicitly.

Always local. Never raises — failed generations return empty strings so
the UI can show a clear retry prompt.
"""

from __future__ import annotations

import asyncio
import re

import structlog

from agents.router.model_registry import registry
from agents.router.ollama_client import call_ollama
from agents.writer.cover_letter import (
    _format_facts,
    _load_repo_facts,
    _load_resume_facts,
    retrieve_voice_anchors,
)

log = structlog.get_logger()

# A reasonable safety cap so we don't burn tokens on huge answers.
DEFAULT_MAX_WORDS = 220
HARD_MAX_TOKENS = 500


# Two-direction match: 'max/limit/up to/in N words' OR 'N words max/limit'.
# The leading \b stops 'in' from matching inside words (e.g. 'begin'); the
# trailing word/char anchor stops false hits like 'in 50 areas'. This catches
# the very common casual phrasing 'answer in 200 words'.
_WORD_CAP_BEFORE = re.compile(
    r"\b(?:max(?:imum)?|limit|no more than|up to|under|within|in)\s+(\d{2,4})\s*"
    r"(?:word|character|char)s?",
    re.IGNORECASE,
)
_WORD_CAP_AFTER = re.compile(
    r"(\d{2,4})\s*(?:word|character|char)s?\s*"
    r"(?:max(?:imum)?|limit|cap|or less|or fewer)",
    re.IGNORECASE,
)


def infer_word_cap(question: str) -> int | None:
    """Best-effort extraction of a word/char cap from the question text.
    Matches both 'max 200 words' and '200 words max' (and variants).
    Returns the integer or None if no cap is hinted."""
    q = question or ""
    for pat in (_WORD_CAP_BEFORE, _WORD_CAP_AFTER):
        m = pat.search(q)
        if m:
            return int(m.group(1))
    return None


def _system_prompt(target_company: str, allowed_companies: list[str]) -> str:
    allowed = ", ".join(sorted(set([c for c in allowed_companies if c]))) or "(none)"
    return (
        "You are drafting one answer to a job application question, in "
        "Andy Jiang's authentic voice (reflective, earnest, first-person, "
        "22-28 word sentences, no em-dashes, no metaphors, frequent 'I "
        "believe' / 'I am eager' phrasing).\n\n"
        "=== HARD ANTI-HALLUCINATION RULES (most important — never break) ===\n"
        " * EVERY company name, school name, degree, role title, and project "
        "name you mention MUST appear verbatim in the VERIFIED FACTS block "
        "in the user message. If a fact isn't there, you cannot mention it.\n"
        f" * Andy's ONLY past employers are: {allowed}. Do NOT invent any "
        "other employers (no 'New York Times', no 'American Cancer Society', "
        "no anything that isn't in that list).\n"
        " * Andy's ONLY schools and degrees are those listed under Education "
        "in the VERIFIED FACTS. Do NOT invent a different degree or school.\n"
        " * Numeric metrics (ROC-AUC, percentages, counts) must come from the "
        "facts. Do NOT invent numbers.\n"
        f" * You CAN name the TARGET company '{target_company}' (that's what "
        "Andy is applying to) — that's the only exception to the above.\n\n"
        "=== OUTPUT RULES ===\n"
        " * Answer only the question — no preamble like 'Great question'.\n"
        " * Stay strictly within the word cap.\n"
        " * Do not mention that you are an AI or that this is a draft.\n"
        " * If the question can't be answered honestly given the facts, "
        "write a short, honest answer that acknowledges this rather than "
        "fabricating experience."
    )


def _user_prompt(
    question: str, company: str, title: str, jd_text: str,
    resume_facts: dict, repo_facts: dict, anchors: list[dict],
    word_cap: int,
) -> str:
    anchor_excerpts = "\n\n".join(
        f"--- voice sample: {a.get('filename', '?')} ---\n"
        f"{(a.get('text') or '')[:600]}"
        for a in (anchors or [])
    )
    facts_block = _format_facts(resume_facts, repo_facts or [])
    return (
        f"TARGET COMPANY: {company}\n"
        f"ROLE:           {title}\n\n"
        f"JD EXCERPT (first ~1200 chars):\n{(jd_text or '')[:1200]}\n\n"
        f"{facts_block}\n\n"
        f"VOICE SAMPLES (mimic these for STYLE only — do not borrow facts):\n"
        f"{anchor_excerpts}\n\n"
        f"QUESTION TO ANSWER:\n{question}\n\n"
        f"Draft a single answer in Andy's voice, citing ONLY facts that "
        f"appear in the VERIFIED FACTS block above. Hard cap: {word_cap} words."
    )


def _allowed_companies(resume_facts: dict) -> list[str]:
    """Companies Andy can legitimately name from his work history."""
    out: list[str] = []
    for role in (resume_facts.get("recent_roles") or []):
        c = (role.get("company") or "").strip()
        if c:
            out.append(c)
    for ed in (resume_facts.get("education") or []):
        s = (ed.get("school") or "").strip()
        if s:
            out.append(s)
    return out


def _flag_invented_facts(answer: str, target_company: str,
                         allowed: list[str]) -> list[str]:
    """Return warnings if the answer name-drops orgs that aren't in the
    allow-list (Andy's real history + the target company). Heuristic:
    'Org Name' = consecutive capitalised words, length≥4 chars total,
    not at the start of a sentence, not in the allow-list. Catches
    'New York Times' / 'American Cancer Society' / 'McKinsey' etc."""
    import re as _re
    allowed_low = {a.lower() for a in [target_company, *allowed] if a}
    # 2-4 consecutive capitalised words (org-name pattern), preceded by a
    # lowercase word so we skip sentence-starts.
    pattern = _re.compile(
        r"(?<=[a-z]\s)((?:[A-Z][A-Za-z0-9&.\-]+\s){1,3}[A-Z][A-Za-z0-9&.\-]+)"
    )
    flags: list[str] = []
    seen: set[str] = set()
    for m in pattern.finditer(answer or ""):
        phrase = m.group(1).strip(".,;:")
        low = phrase.lower()
        if low in seen or low in allowed_low:
            continue
        # Skip phrases that are clearly substrings of allowed (e.g.
        # 'Queens College' is in 'Queens College, CUNY').
        if any(low in al or al in low for al in allowed_low):
            continue
        seen.add(low)
        flags.append(f"answer mentions '{phrase}' — not in verified facts")
    return flags


async def draft_answer(
    question: str,
    *,
    company: str = "",
    title: str = "",
    jd_text: str = "",
    resume_filename: str = "Resume_Data_Analyst.pdf",
    word_cap: int | None = None,
) -> str:
    """Draft a single answer to one application question. Returns the raw
    answer string (or empty on failure). Caller is responsible for any
    further validation / display."""
    if not (question or "").strip():
        return ""
    cap = word_cap or infer_word_cap(question) or DEFAULT_MAX_WORDS

    resume_facts = _load_resume_facts(resume_filename)
    repo_facts = _load_repo_facts()
    allowed = _allowed_companies(resume_facts)

    # Voice anchors keyed by the question + job context.
    anchors: list[dict] = []
    try:
        anchors = retrieve_voice_anchors(
            f"{question} | {title} at {company}",
            top_k=2,
        )
    except Exception as e:
        log.warning("voice_anchor_retrieval_failed",
                    where="application_answers", error=str(e))

    sys_prompt = _system_prompt(company, allowed)
    usr_prompt = _user_prompt(
        question, company, title, jd_text, resume_facts, repo_facts,
        anchors, cap,
    )

    # Answers route to the matcher's model (qwen3:14b) rather than the
    # writer (mistral-small:24b). 14B fits entirely in 16 GB VRAM with no
    # CPU spill, so answers come back in ~30-90 s instead of the 3-5 min
    # the 24B takes for a 200-word output. Quality is fine for short
    # application Qs — the user typically edits these anyway.
    try:
        model_cfg = registry.get("matcher")
        text = await call_ollama(
            model_cfg,
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            max_tokens=HARD_MAX_TOKENS,
            temperature=0.55,
        )
    except Exception as e:
        log.error("application_answer_generation_failed",
                  error=f"{type(e).__name__}: {e}")
        return ""

    return (text or "").strip()


async def draft_answers(
    questions: list[str],
    *,
    company: str = "",
    title: str = "",
    jd_text: str = "",
    resume_filename: str = "Resume_Data_Analyst.pdf",
) -> list[tuple[str, str, int, list[str]]]:
    """Draft answers for every question in `questions`. Returns a list of
    (question, answer, word_count, warnings) tuples in the same order.

    `warnings` flags answers that name organisations not in Andy's verified
    facts (e.g. 'New York Times' when he never worked there). Even with
    the hard rules in the system prompt, local 14B models occasionally
    confabulate; the warning gives the UI an opportunity to surface the
    risk so the user can spot-check before copy-pasting."""
    resume_facts = _load_resume_facts(resume_filename)
    allowed = _allowed_companies(resume_facts)
    out: list[tuple[str, str, int, list[str]]] = []
    for q in questions:
        a = await draft_answer(
            q, company=company, title=title, jd_text=jd_text,
            resume_filename=resume_filename,
        )
        warnings = _flag_invented_facts(a, company, allowed) if a else []
        out.append((q, a, len(a.split()), warnings))
    return out


def draft_answers_sync(
    questions: list[str], **kwargs,
) -> list[tuple[str, str, int]]:
    """Thin sync wrapper for Streamlit callers."""
    return asyncio.run(draft_answers(questions, **kwargs))
