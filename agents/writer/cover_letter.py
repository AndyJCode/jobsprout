"""
Cover-letter generator — DEFAULT mode (Real Andy voice, always local).

Pipeline (per VOICE_FINGERPRINT.md + COVER_LETTER_ARCHETYPES.md):

  1. System prompt = Real-Andy voice rules (VOICE_FINGERPRINT default
     section) + numeric anti-hallucination constraints + the Universal
     reflective structure + the ONE matched archetype template.
  2. Retrieve top-2 most-similar **real_samples** as voice few-shots
     (Andy's unassisted writing — NEVER polished_examples in default mode).
  3. Build a VERIFIED-FACTS block from the selected resume's facts +
     repo_facts. The model may only cite numbers that appear here.
  4. Generate via ask_ai(COVER_LETTER_DRAFT) — maps to the 'writer'
     role, never cloud-preferred, so always local Qwen.

This module only GENERATES. Quality-floor + numeric validation +
regenerate-on-reject is Phase 2.2 (quality.py). The returned draft
carries the exact facts payload it was given so 2.2 can validate
against precisely that retrieved source.

Usage:
    from agents.writer.cover_letter import generate_cover_letter_sync
    draft = generate_cover_letter_sync(
        company="Datadog", title="Data Analyst",
        jd_text=clean_jd, resume="Resume_Data_Analyst.pdf",
        archetype="TECH_DATA",
    )
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import structlog
from pydantic import BaseModel, Field

from agents.router.router import ask_ai
from agents.router.task_types import TaskType
from agents.writer.voice_loader import get_system_constraints, retrieve_voice_anchors

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
VOICE_FINGERPRINT = PROJECT_ROOT / "VOICE_FINGERPRINT.md"
ARCHETYPES_DOC = PROJECT_ROOT / "COVER_LETTER_ARCHETYPES.md"
RESUME_FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"
REPO_FACTS_DIR = PROJECT_ROOT / "data" / "repo_facts"

# Cap the JD we feed the writer — voice quality drops on huge contexts and
# the role's needs are near the top of a JD anyway.
MAX_JD_CHARS = 2500

# Voice anchors are Andy's full essays (~5k chars each). An excerpt is
# enough to convey voice/rhythm; feeding them whole bloated the prompt to
# ~12k chars and timed the local writer out. Cap each anchor.
ANCHOR_EXCERPT_CHARS = 1100


class CoverLetterDraft(BaseModel):
    """A generated default-mode draft plus everything 2.2 needs to gate it."""

    text: str
    company: str
    title: str
    archetype: str
    resume: str
    anchors_used: list[str] = Field(default_factory=list)
    # The exact source the model was given — the numeric validator checks
    # the draft's numbers against THIS, not the whole corpus.
    facts_payload: dict = Field(default_factory=dict)
    word_count: int = 0


# ──────────────────────────────────────────────────────────────
# Prompt assembly
# ──────────────────────────────────────────────────────────────

def _slice_between(text: str, start_marker: str, end_markers: list[str]) -> str:
    """Return text from start_marker up to the first end_marker after it."""
    s = text.find(start_marker)
    if s == -1:
        return ""
    rest = text[s:]
    cut = len(rest)
    for em in end_markers:
        i = rest.find(em, len(start_marker))
        if i != -1:
            cut = min(cut, i)
    return rest[:cut].strip()


def _voice_rules() -> str:
    """Default-mode voice rules + numeric rule from VOICE_FINGERPRINT.md."""
    if not VOICE_FINGERPRINT.exists():
        log.warning("voice_fingerprint_missing")
        return ""
    doc = VOICE_FINGERPRINT.read_text(encoding="utf-8")
    default = _slice_between(
        doc, "## Voice Mode: DEFAULT", ["## Voice Mode: PREMIUM"]
    )
    numeric = _slice_between(
        doc, "## Numeric Anti-Hallucination Rule", ["## How the Writer Agent"]
    )
    return f"{default}\n\n{numeric}".strip()


def _archetype_template(archetype: str) -> str:
    """Universal structure + the ONE matched archetype block."""
    if not ARCHETYPES_DOC.exists():
        log.warning("archetypes_doc_missing")
        return ""
    doc = ARCHETYPES_DOC.read_text(encoding="utf-8")
    universal = _slice_between(
        doc, "## Universal Structure", ["## Archetype 1"]
    )
    # Archetype headers look like "## Archetype 3: PUBLIC_SECTOR (...)".
    m = re.search(
        rf"^## Archetype \d+: {re.escape(archetype)}\b.*?(?=^## Archetype \d+:|^## Few-Shot|^## Quality Floor|\Z)",
        doc,
        flags=re.MULTILINE | re.DOTALL,
    )
    block = m.group(0).strip() if m else ""
    if not block:
        log.warning("archetype_not_found", archetype=archetype)
    # Drop the archetype's "### Opening template" example — every one models
    # "I am writing to apply for [Role]…", which overrode the VOICE PRIORITY
    # opener rule (the model copies the concrete example). The opener is now
    # governed solely by VOICE PRIORITY + the universal structure.
    block = re.sub(r"### Opening template\b.*?(?=\n### |\Z)", "", block,
                   flags=re.DOTALL).strip()
    return f"{universal}\n\n{block}".strip()


# Pre-generated resume variants share Andy's underlying facts (identical
# numbers/projects/roles). A variant without its own parsed facts uses
# the canonical set — the cover letter cites facts, not resume phrasing.
CANONICAL_FACTS = "Resume_Data_Analyst.json"


def _load_resume_facts(resume_filename: str) -> dict:
    stem = Path(resume_filename).stem
    p = RESUME_FACTS_DIR / f"{stem}.json"
    if not p.exists():
        canonical = RESUME_FACTS_DIR / CANONICAL_FACTS
        if canonical.exists():
            p = canonical
        else:
            log.warning("resume_facts_missing", resume=resume_filename)
            return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def _load_repo_facts() -> list[dict]:
    out: list[dict] = []
    if not REPO_FACTS_DIR.exists():
        return out
    for jf in sorted(REPO_FACTS_DIR.glob("*.json")):
        try:
            out.append(json.loads(jf.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            continue
    return out


def _format_facts(resume_facts: dict, repo_facts: list[dict]) -> str:
    """Human-readable VERIFIED-FACTS block — the only allowed number source."""
    lines = ["=== VERIFIED FACTS (only cite numbers that appear here) ==="]
    if resume_facts.get("summary"):
        lines.append(f"Summary: {resume_facts['summary']}")
    if resume_facts.get("skills"):
        lines.append("Skills: " + ", ".join(resume_facts["skills"]))
    for r in resume_facts.get("recent_roles", []):
        hl = "; ".join(r.get("highlights", []))
        lines.append(f"Role: {r.get('title','')} at {r.get('company','')} "
                     f"({r.get('dates','')}) — {hl}")
    for pr in resume_facts.get("projects", []):
        metrics = pr.get("metrics") or {}
        mtxt = ", ".join(f"{k}={v}" for k, v in metrics.items())
        lines.append(
            f"Project: {pr.get('name','')} — {pr.get('description','')}"
            + (f" [metrics: {mtxt}]" if mtxt else "")
        )
    for e in resume_facts.get("education", []):
        lines.append(f"Education: {e.get('degree','')} , {e.get('school','')} "
                     f"({e.get('date','')})")
    for repo in repo_facts:
        km = repo.get("key_metrics") or {}
        mtxt = ", ".join(f"{k}={v}" for k, v in km.items())
        lines.append(
            f"GitHub repo {repo.get('_repo_name','')}: "
            f"{repo.get('problem_solved','')} "
            f"Stack: {', '.join(repo.get('tech_stack', []))}."
            + (f" [metrics: {mtxt}]" if mtxt else "")
        )
    return "\n".join(lines)


def _format_anchors(anchors: list[dict]) -> str:
    """Andy's real writing as VOICE reference (style only, not content)."""
    if not anchors:
        return ""
    parts = [
        "=== VOICE REFERENCE — Andy's real writing. Match this voice and "
        "rhythm. Do NOT copy this content; it is style reference only. ==="
    ]
    for i, a in enumerate(anchors, 1):
        body = (a.get("body") or "").strip()
        if len(body) > ANCHOR_EXCERPT_CHARS:
            body = body[:ANCHOR_EXCERPT_CHARS].rsplit(" ", 1)[0] + " ..."
        parts.append(f"--- Sample {i} ({a.get('filename','?')}) ---\n{body}")
    return "\n\n".join(parts)


# The three things the voice judge most often dinged in default-mode drafts:
# generic "I am writing to apply" openers, jargon/tech-stack dumps, and short
# pitch-deck sentences. This block leads the system prompt so the model treats
# them as top priority; the full VOICE_FINGERPRINT rules follow as reference.
_VOICE_PRIORITY = (
    "=== VOICE PRIORITY (most important — a recruiter must believe Andy "
    "himself wrote this) ===\n"
    "Andy writes like a thoughtful person reflecting on the page, never like "
    "a pitch deck. Three rules outrank everything else:\n"
    "1. OPEN IN HIS VOICE. The first sentence of the first body paragraph "
    "must begin with a reflective first-person opener — \"I believe\", \"I am "
    "eager to\", \"I am passionate about\", \"I am drawn to\", or \"I have "
    "always\". Never open with \"I am writing to apply for\".\n"
    "2. FLOWING SENTENCES. Warm, reflective sentences averaging 22-28 words, "
    "joined with \"and\", \"because\", \"which\", \"Moreover\", "
    "\"Additionally\". Never terse, listy, or bullet-style.\n"
    "3. PLAIN LANGUAGE OVER JARGON. Say what you did and what you learned in "
    "human terms. Name at most one or two tools in the whole letter, and only "
    "where natural — never dump a tech stack or model internals (no "
    "\"two-stage LLM pattern\", \"end-to-end ML pipeline\", \"max_depth\", "
    "\"MLflow/DVC/Docker\"). Explain the thinking and the impact, not the "
    "implementation.\n"
    # 2026 recruiter research: personalized letters lift interview odds ~53%,
    # generic ones ~17% — and culture-praise hooks are the #1 generic tell.
    "4. HOOK ON THE WORK, NOT THE CULTURE. The opening must connect to the "
    "ROLE itself — the team's actual work, product, or the problem the job "
    "solves — drawn from the job description. Never open by praising the "
    "company's culture, values, work environment, hybrid/remote policy, or "
    "mission in the abstract; every applicant says that.\n"
    "5. FEW, STRONG NUMBERS. Cite at most TWO metrics in the whole letter, "
    "and only the strongest from the verified facts. A weak metric reads "
    "worse than none — never cite a model score below 0.80.\n"
    "6. KEEP IT TIGHT. 250-300 words total. A recruiter gives a letter "
    "seconds; three short body paragraphs beat four long ones.\n"
    "Write warmly and earnestly, reflecting on why this work matters to you."
)


def build_system_prompt(archetype: str) -> str:
    constraints = get_system_constraints()
    return (
        "You are writing a job-application cover letter AS Andy Jiang, in "
        "his own authentic voice. Write the letter only — no preamble, no "
        "notes, no markdown headers.\n\n"
        f"{_VOICE_PRIORITY}\n\n"
        f"{_voice_rules()}\n\n"
        f"=== NUMERIC CONSTRAINTS ===\n{constraints}\n\n"
        f"=== STRUCTURE & ARCHETYPE ===\n{_archetype_template(archetype)}"
    ).strip()


def build_user_prompt(
    company: str, title: str, jd_text: str,
    resume_facts: dict, repo_facts: list[dict], anchors: list[dict],
) -> str:
    jd = (jd_text or "").strip()[:MAX_JD_CHARS]
    blocks = [
        f"ROLE: {title}\nCOMPANY: {company}",
        f"=== JOB DESCRIPTION ===\n{jd}",
        _format_facts(resume_facts, repo_facts),
    ]
    anchor_block = _format_anchors(anchors)
    if anchor_block:
        blocks.append(anchor_block)
    blocks.append(
        "Now write Andy's cover letter for this role in DEFAULT mode "
        "(reflective essay voice). Follow the archetype's structure and "
        "length target. Cite only numbers from the VERIFIED FACTS.\n"
        "State credentials, dates, and their tense EXACTLY as the VERIFIED "
        "FACTS say. If education shows 'Completed', refer to it as completed "
        "— never 'finishing', 'currently', 'expected', or 'this May'; do not "
        "invent a month or year.\n"
        "Do NOT include a letterhead, address block, or any date — start "
        'directly with the greeting "Dear Hiring Team,". The contact '
        "header and the real date are added when the document is rendered. "
        'End with exactly "Sincerely, Andy Jiang".'
    )
    return "\n\n".join(blocks)


# ──────────────────────────────────────────────────────────────
# Generation
# ──────────────────────────────────────────────────────────────

# Em/en dashes are pure punctuation style (Andy's voice rule: none) and the
# model sometimes emits them for a given JD on EVERY attempt — the retry loop
# regenerates blind, so a Macquarie letter burned all 3 tries on the same
# em-dash. Punctuation needs no LLM: normalize deterministically post-model.
_DASH_BETWEEN_DIGITS = re.compile(r"(?<=\d)\s*[—–]\s*(?=\d)")


def _strip_dashes(text: str) -> str:
    """'2019—2023' -> '2019-2023'; clause dashes -> ', '; tidy artifacts."""
    t = _DASH_BETWEEN_DIGITS.sub("-", text or "")
    t = re.sub(r"\s*[—–]+\s*", ", ", t)
    t = re.sub(r",(\s*,)+", ",", t)          # ', ,' from 'X, — Y' patterns
    t = re.sub(r"([,;:])\s*([.,;:])", r"\2", t)   # ', .' -> '.'
    return t


async def generate_cover_letter(
    company: str,
    title: str,
    jd_text: str,
    resume: str,
    archetype: str,
    *,
    top_k_anchors: int = 2,
    feedback: list[str] | None = None,
) -> CoverLetterDraft:
    """Generate one default-mode draft. Always local. Never raises.

    `feedback` carries the previous attempt's quality-gate violations so a
    RETRY can actually correct them — without it the loop regenerated blind
    and a model stuck on a banned word ('actionable', 'leverage') failed all
    three attempts identically."""
    resume_facts = _load_resume_facts(resume)
    repo_facts = _load_repo_facts()

    # Retrieve Andy's real writing as voice few-shots (default = real only).
    anchors: list[dict] = []
    try:
        query = f"{title} at {company}. {jd_text[:1000]}"
        anchors = retrieve_voice_anchors(query, top_k=top_k_anchors)
    except Exception as e:
        log.warning("voice_anchor_retrieval_failed", error=str(e))

    system_prompt = build_system_prompt(archetype)
    user_prompt = build_user_prompt(
        company, title, jd_text, resume_facts, repo_facts, anchors
    )
    if feedback:
        user_prompt += (
            "\n\n=== YOUR PREVIOUS DRAFT WAS REJECTED — FIX THESE ===\n"
            + "\n".join(f"- {v}" for v in feedback)
            + "\nRewrite the letter avoiding every flagged word/phrase "
            "entirely. Do not paraphrase them with equally generic buzzwords; "
            "say the concrete thing instead."
        )

    try:
        text = await ask_ai(
            TaskType.COVER_LETTER_DRAFT,
            user_prompt,
            system_prompt=system_prompt,
            max_tokens=900,
            temperature=0.65,
        )
    except Exception as e:
        log.error("cover_letter_generation_failed",
                  error=f"{type(e).__name__}: {e}")
        text = ""

    text = _strip_dashes((text or "").strip())
    draft = CoverLetterDraft(
        text=text,
        company=company,
        title=title,
        archetype=archetype,
        resume=resume,
        anchors_used=[a.get("filename", "?") for a in anchors],
        facts_payload={"resume_facts": resume_facts, "repo_facts": repo_facts},
        word_count=len(text.split()),
    )
    log.info(
        "cover_letter_drafted",
        company=company, title=title, archetype=archetype,
        words=draft.word_count, anchors=draft.anchors_used,
    )
    return draft


def generate_cover_letter_sync(
    company: str,
    title: str,
    jd_text: str,
    resume: str,
    archetype: str,
    *,
    top_k_anchors: int = 2,
) -> CoverLetterDraft:
    """Blocking wrapper for scripts / the UI / tests."""
    return asyncio.run(
        generate_cover_letter(
            company, title, jd_text, resume, archetype,
            top_k_anchors=top_k_anchors,
        )
    )
