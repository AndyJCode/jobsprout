"""
Local self-polish pass (in-spec, always local).

A second local-Qwen pass that applies the SAME editing rules Premium
uses (VOICE_FINGERPRINT.md "What Premium mode does") — tighten
redundancy, sharpen transitions, fix grammar, compress only-when-clearer
— but:

  * NEVER uses data/voice_anchors/polished_examples/ as references
    (hard rule #3 — that stays Premium-only),
  * NEVER alters Andy's authentic vocabulary or reflective structure,
  * NEVER introduces a number not already in the draft.

Routing uses TaskType.COVER_LETTER_DRAFT, which is the writer role and is
NOT cloud-preferred, so this stays local even if an API key is later
added (Premium remains the separate, explicit Opus path).

Safety contract: the polished draft is kept ONLY if it still passes the
Quality Floor and adds no numeric violations. Otherwise we fall back to
the pre-polish draft — polish can never make the result measurably worse.
"""

from __future__ import annotations

import re

import structlog

from agents.router.router import ask_ai
from agents.router.task_types import TaskType
from agents.writer.cover_letter import CoverLetterDraft, _strip_dashes

log = structlog.get_logger()

_POLISH_SYSTEM = (
    "You are line-editing Andy Jiang's cover letter. EDIT, do not rewrite "
    "and do not restructure. Apply only these edits:\n"
    "- tighten redundancy and filler\n"
    "- sharpen the transitions between paragraphs\n"
    "- fix any grammar or agreement errors\n"
    "- shorten an overlong sentence ONLY when meaning gets clearer\n\n"
    "HARD RULES:\n"
    "- Preserve Andy's authentic vocabulary verbatim: 'I believe', 'I am "
    "passionate', 'I am eager', 'I am confident', 'Overall', "
    "'meticulous', 'rigorous', 'meaningful contributions'.\n"
    "- Keep the reflective 4-paragraph structure intact.\n"
    "- Do NOT add em-dashes, metaphors, 'rhythm of the work' framing, "
    "exclamation marks, or lines like 'I'd welcome the chance to discuss'.\n"
    "- Do NOT introduce any number, metric, date, or fact not already in "
    "the draft.\n"
    "- Keep the exact final line 'Sincerely, Andy Jiang'.\n"
    "Return ONLY the edited letter, nothing else."
)


_VOICE_REPAIR_SYSTEM = (
    "You are rewriting Andy Jiang's cover letter so it sounds unmistakably "
    "like HIM — a thoughtful person reflecting on the page, not a pitch deck. "
    "Rewrite for VOICE ONLY; keep every fact, number, company, and project "
    "exactly as written in the draft.\n\n"
    "Make these changes:\n"
    "- Open the first body paragraph with a reflective first-person opener — "
    "\"I believe\", \"I am eager to\", \"I am passionate about\", or \"I am "
    "drawn to\". Never \"I am writing to apply for\".\n"
    "- Replace jargon, tech-stack lists, and buzzwords with plain, human "
    "language (no \"end-to-end ML pipeline\", \"two-stage LLM pattern\", "
    "\"max_depth\", \"MLflow/DVC/Docker\" strings, \"leverage\", \"robust "
    "models\", \"drive strategic decision-making\"). Explain the thinking and "
    "the impact, not the implementation.\n"
    "- Use warm, flowing sentences of about 22-28 words; never terse, listy, "
    "or bullet-style lines.\n\n"
    "HARD RULES:\n"
    "- Do NOT add, remove, or change any number, metric, date, or fact.\n"
    "- Preserve Andy's vocabulary ('I believe', 'I am passionate', 'Overall', "
    "'meticulous', 'rigorous', 'meaningful contributions').\n"
    "- No em-dashes, no metaphors, no exclamation marks.\n"
    "- Start with \"Dear Hiring Team,\" and end with exactly "
    "\"Sincerely, Andy Jiang\".\n"
    "Return ONLY the rewritten letter."
)


async def repair_voice(
    draft: CoverLetterDraft, issues: list[str] | None = None
) -> tuple[CoverLetterDraft, bool]:
    """A targeted, local rewrite that fixes the voice judge's complaints
    (generic opener, jargon, short sentences) while preserving every fact.
    Returns (result_draft, applied). The caller keeps it ONLY if the judge
    scores it higher and the Quality Floor + verified numbers survive, so it
    can never make a letter worse. Always local; never raises."""
    if not (draft.text or "").strip():
        return draft, False

    note = ""
    if issues:
        note = ("\n\nThe voice reviewer flagged these specific problems — "
                "fix each:\n- " + "\n- ".join(str(i) for i in issues))
    user_prompt = ("=== COVER LETTER TO REWRITE FOR VOICE ===\n"
                   + draft.text + note)
    try:
        out = await ask_ai(
            TaskType.COVER_LETTER_DRAFT,  # writer role -> always local
            user_prompt,
            system_prompt=_VOICE_REPAIR_SYSTEM,
            max_tokens=900,
            temperature=0.5,
        )
    except Exception as e:
        log.error("voice_repair_failed", error=f"{type(e).__name__}: {e}")
        return draft, False

    out = _strip_dashes((out or "").strip())   # dash rule: deterministic, no LLM
    normalized = re.sub(r"\s+", " ", out).strip()
    if not out or not normalized.endswith("Sincerely, Andy Jiang"):
        log.warning("voice_repair_rejected_unusable")
        return draft, False

    new_draft = draft.model_copy(update={
        "text": out, "word_count": len(out.split()),
    })
    log.info("voice_repair_applied",
             before_words=draft.word_count, after_words=new_draft.word_count)
    return new_draft, True


async def local_polish(draft: CoverLetterDraft) -> tuple[CoverLetterDraft, bool]:
    """
    Polish a draft locally. Returns (result_draft, polished_applied).

    polished_applied is True only when the polished text was accepted
    (non-empty, sign-off intact). The caller re-runs the Quality Floor;
    quality.py wires the keep-or-fallback decision around this.
    """
    if not (draft.text or "").strip():
        return draft, False

    user_prompt = "=== COVER LETTER TO LINE-EDIT ===\n" + draft.text
    try:
        polished = await ask_ai(
            TaskType.COVER_LETTER_DRAFT,  # writer role -> always local
            user_prompt,
            system_prompt=_POLISH_SYSTEM,
            max_tokens=900,
            temperature=0.4,  # lower than draft: editing, not creating
        )
    except Exception as e:
        log.error("local_polish_failed", error=f"{type(e).__name__}: {e}")
        return draft, False

    polished = _strip_dashes((polished or "").strip())
    # The sign-off is normally split across two lines ("Sincerely,\nAndy
    # Jiang"), so normalize whitespace before checking — same rule as the
    # quality gate. A naive substring check wrongly rejected valid polish.
    normalized = re.sub(r"\s+", " ", polished).strip()
    if not polished or not normalized.endswith("Sincerely, Andy Jiang"):
        log.warning("local_polish_rejected_unusable")
        return draft, False

    new_draft = draft.model_copy(update={
        "text": polished,
        "word_count": len(polished.split()),
    })
    log.info(
        "local_polish_applied",
        before_words=draft.word_count, after_words=new_draft.word_count,
    )
    return new_draft, True
