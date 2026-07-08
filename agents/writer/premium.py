"""
Premium polish (Phase 2.3) — DORMANT in local-only mode.

Per VOICE_FINGERPRINT.md, Premium mode takes the *default-mode draft*
and lightly polishes it with Claude Opus 4.7, using
data/voice_anchors/polished_examples/ as the upper bound of polish. It
must NOT rewrite, strip authentic vocabulary ("I believe", "I am
passionate"), add em-dashes/metaphors, or reshape the reflective
structure.

Local-only reality (no ANTHROPIC_API_KEY): this is a true no-op. We do
NOT spend local compute pretending to be Premium and we do NOT call any
model — we return the original draft with premium_applied=False. The UI
keeps the Premium ⭐ button hidden. The cloud path below is code-complete
so it activates the moment a key is added (zero code change elsewhere).

Routing: ask_ai(COVER_LETTER_POLISH, premium=True) -> router Path 1 ->
Opus 4.7 when cloud is enabled + under budget; otherwise it would fall
back to local, which is exactly why we gate on cloud_enabled() FIRST.
"""

from __future__ import annotations

import structlog
from pydantic import BaseModel

from agents.router.model_registry import registry
from agents.router.router import ask_ai
from agents.router.task_types import TaskType
from agents.writer.cover_letter import CoverLetterDraft
from agents.writer.voice_loader import COLLECTION_POLISHED, retrieve_voice_anchors

log = structlog.get_logger()

_PREMIUM_SYSTEM = (
    "You are polishing Andy Jiang's cover letter. POLISH ONLY — do not "
    "rewrite or restructure. Hard rules:\n"
    "- Keep Andy's authentic vocabulary verbatim: 'I believe', 'I am "
    "passionate', 'I am eager', 'Overall', 'meticulous'.\n"
    "- Do NOT add em-dashes, metaphors, or 'rhythm of the work' framing.\n"
    "- Do NOT add closing lines like 'I'd welcome the chance to discuss'.\n"
    "- Keep the reflective 4-paragraph structure and the exact sign-off "
    "'Sincerely, Andy Jiang'.\n"
    "- Only: tighten redundancy, fix grammar, sharpen transitions, "
    "shorten an overlong sentence when clarity improves.\n"
    "- Never introduce a number that is not already in the draft.\n"
    "The polished examples provided are the CEILING of acceptable "
    "polish — do not exceed their compression. Return only the letter."
)


class PolishResult(BaseModel):
    draft: CoverLetterDraft
    premium_applied: bool
    reason: str


async def polish_premium(draft: CoverLetterDraft) -> PolishResult:
    """
    Premium-polish a default-mode draft. No-op (returns the input
    unchanged) whenever cloud is disabled — which is always in local-only.
    Never raises; on any cloud failure it returns the original draft.
    """
    if not registry.cloud_enabled():
        log.info("premium_dormant_local_only")
        return PolishResult(
            draft=draft,
            premium_applied=False,
            reason="cloud disabled (no ANTHROPIC_API_KEY) — Premium dormant",
        )

    # --- cloud path (code-complete; activates when a key is added) ---
    try:
        refs = retrieve_voice_anchors(
            f"{draft.title} at {draft.company}",
            top_k=2,
            collection=COLLECTION_POLISHED,  # polish CEILING, not voice source
        )
    except Exception as e:
        log.warning("premium_polish_ref_retrieval_failed", error=str(e))
        refs = []

    ref_block = "\n\n".join(
        f"--- Polish ceiling example {i} ---\n{r.get('body','')}"
        for i, r in enumerate(refs, 1)
    )
    user_prompt = (
        f"{ref_block}\n\n=== DRAFT TO POLISH (preserve voice) ===\n"
        f"{draft.text}"
    )

    try:
        polished = await ask_ai(
            TaskType.COVER_LETTER_POLISH,
            user_prompt,
            system_prompt=_PREMIUM_SYSTEM,
            premium=True,
            max_tokens=1000,
            temperature=0.4,
        )
    except Exception as e:
        log.error("premium_polish_failed", error=f"{type(e).__name__}: {e}")
        return PolishResult(
            draft=draft, premium_applied=False,
            reason=f"premium polish failed: {type(e).__name__}",
        )

    polished = (polished or "").strip()
    if not polished:
        return PolishResult(
            draft=draft, premium_applied=False,
            reason="premium returned empty — kept default draft",
        )

    polished_draft = draft.model_copy(update={
        "text": polished,
        "word_count": len(polished.split()),
    })
    log.info("premium_polish_applied", company=draft.company, title=draft.title)
    return PolishResult(
        draft=polished_draft, premium_applied=True,
        reason="polished by premium model (Opus)",
    )
