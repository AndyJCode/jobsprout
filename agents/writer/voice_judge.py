"""
Voice judge — advisory LLM check that a finished draft sounds like Andy.

The rule-based quality gate (quality.py) catches measurable violations:
invented numbers, banned phrases, length, sentence rhythm. What it CANNOT
catch is tone drift — a letter that passes every rule but reads like generic
AI instead of Andy's reflective, earnest voice. This module asks a local
model to compare the draft against Andy's REAL writing samples and score the
match.

Strictly ADVISORY: the judgment is logged and shown in the UI next to the
quality report, but it never blocks or rewrites a draft (the human read-through
in the Apply checklist stays the real gate). Any failure here — Ollama down,
bad JSON, missing samples — degrades to "no judgment", never an exception.

Per CLAUDE.md voice rules, the comparison anchors are data/voice_anchors/
real_samples/ (Andy's actual writing). The 8 polished examples are NOT used.

Model comes from the `judge` role in data/models.yaml (rule 4a/4b).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import structlog

from agents.router.model_registry import registry
from agents.router.ollama_client import call_ollama

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REAL_SAMPLES_DIR = PROJECT_ROOT / "data" / "voice_anchors" / "real_samples"

# How much of Andy's real writing to show the judge (chars). Two samples is
# enough to establish the voice; the cap keeps the prompt inside the 8k
# context window alongside the draft.
MAX_SAMPLES = 2
MAX_SAMPLE_CHARS = 1800

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class VoiceJudgment:
    """Advisory verdict. ok=False means the judge couldn't run (not a fail)."""

    ok: bool = False
    score: int | None = None          # 1-10, 10 = unmistakably Andy
    issues: list[str] = field(default_factory=list)


def _load_sample_excerpts() -> str:
    """First MAX_SAMPLES real-sample files, truncated. Direct file reads —
    no Qdrant dependency, so the judge works even when the vector store is
    down. Frontmatter (--- blocks) is stripped."""
    if not REAL_SAMPLES_DIR.exists():
        return ""
    parts: list[str] = []
    for p in sorted(REAL_SAMPLES_DIR.glob("*.md"))[:MAX_SAMPLES]:
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        text = re.sub(r"\A---.*?---\s*", "", text, flags=re.DOTALL)
        parts.append(text.strip()[:MAX_SAMPLE_CHARS])
    return "\n\n--- next sample ---\n\n".join(parts)


_SYSTEM = """You compare a cover-letter draft against real samples of a \
person's authentic writing and judge whether the draft sounds like THEM — \
not whether it is good writing in general.

The author's traits (from the samples): reflective essay structure, warm and \
earnest, longer flowing sentences (22-28 words), first-person openers like \
"I believe" / "I am eager", concrete details over buzzwords, no metaphors, \
no em-dashes.

Respond with ONLY a JSON object, no other text:
{"score": <1-10 integer, 10 = unmistakably their voice>,
 "issues": [<up to 3 short strings naming any spots that sound like generic \
AI or break their voice; empty list if none>]}"""


def _parse_judgment(raw: str) -> VoiceJudgment:
    """Lenient parse of the model's JSON (fences/prose tolerated)."""
    m = _JSON_RE.search(raw or "")
    if not m:
        return VoiceJudgment(ok=False)
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return VoiceJudgment(ok=False)
    score = data.get("score")
    if not isinstance(score, int) or not (1 <= score <= 10):
        return VoiceJudgment(ok=False)
    issues = [str(i).strip() for i in (data.get("issues") or [])
              if str(i).strip()][:3]
    return VoiceJudgment(ok=True, score=score, issues=issues)


async def judge_voice(draft_text: str) -> VoiceJudgment:
    """Score how much `draft_text` sounds like Andy. Never raises."""
    text = (draft_text or "").strip()
    if not text:
        return VoiceJudgment(ok=False)
    samples = _load_sample_excerpts()
    if not samples:
        log.warning("voice_judge_no_samples", dir=str(REAL_SAMPLES_DIR))
        return VoiceJudgment(ok=False)

    user_prompt = (
        f"REAL WRITING SAMPLES:\n{samples}\n\n"
        f"DRAFT TO JUDGE:\n{text}\n\n"
        "JSON verdict:"
    )
    try:
        cfg = registry.get("judge")
        raw = await call_ollama(cfg, _SYSTEM, user_prompt,
                                max_tokens=250, temperature=0.1, think=False)
    except Exception as e:  # advisory — any failure degrades to no-judgment
        log.warning("voice_judge_failed", error=f"{type(e).__name__}: {e}")
        return VoiceJudgment(ok=False)

    judgment = _parse_judgment(raw)
    if judgment.ok:
        log.info("voice_judge_scored", score=judgment.score,
                 issues=judgment.issues)
    else:
        log.warning("voice_judge_unparseable", raw_head=(raw or "")[:120])
    return judgment
