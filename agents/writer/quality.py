"""
Quality gate for generated cover letters (Phase 2.2).

Enforces the "Quality Floor" from COVER_LETTER_ARCHETYPES.md +
VOICE_FINGERPRINT.md. A draft is rejected if ANY of:

  - a blocked anti-pattern appears (em-dash chains, AI metaphors,
    "I'd welcome the chance to discuss", buzzwords, exclamation marks)
  - a number doesn't trace to the retrieved repo_facts/resume_facts
  - word count is outside the archetype window (+/-10%)
  - average sentence length is outside 18-30 words
  - a required element is missing (role, company, NYC, work auth)
  - it doesn't end with "Sincerely, Andy Jiang"

generate_validated_cover_letter() generates, checks, and regenerates up
to 2 times; after that it flags the best attempt for Andy's manual write.

Pure logic except the orchestrator (which calls the 2.1 generator).
"""

from __future__ import annotations

import re

import structlog
from pydantic import BaseModel, Field

from agents.writer.cover_letter import CoverLetterDraft, generate_cover_letter
from agents.writer.local_polish import local_polish, repair_voice
from agents.writer.numeric_validator import (
    _NUMBER_RE,
    _to_float,
    collect_allowed,
    validate_numbers,
)
from agents.writer.voice_judge import judge_voice

# Below this voice-judge score (1-10), a passing draft gets one judge-guided
# local voice-repair pass so cover letters reliably sound like Real Andy. The
# repair is kept only if the judge scores it higher AND it stays safe.
VOICE_REPAIR_BELOW = 7

log = structlog.get_logger()

# Word-count windows from VOICE_FINGERPRINT.md (a +/-10% tolerance is
# applied on top, per the Quality Floor). Tightened July 2026: recruiter
# research shows concise-and-personalized converts best; the old 320-450
# windows produced 364-word letters that buried the strongest evidence.
ARCHETYPE_WORDS = {
    "TECH_DATA": (250, 300),
    "FINANCE_RESEARCH": (250, 300),
    "PUBLIC_SECTOR": (250, 300),
    "HEALTHCARE_ANALYTICS": (250, 300),
    "SURVEILLANCE_COMPLIANCE": (250, 300),
    "AI_ML_ENGINEER": (250, 300),
    "BUSINESS_OPERATIONS": (250, 300),
    "CUSTOMER_SUCCESS": (250, 300),
}
LENGTH_TOLERANCE = 0.10
SENTENCE_AVG_MIN = 18
SENTENCE_AVG_MAX = 30
SIGN_OFF = "Sincerely, Andy Jiang"

# Phrases that must never appear (VOICE_FINGERPRINT hard anti-patterns).
BLOCKED_PHRASES = [
    "rhythm of the work",
    "i'd welcome the chance to discuss",
    "i would welcome the chance to discuss",
    "deep dive",
    "synergize",
    "synergy",
    "rockstar",
    "ninja",
    # Stem, not "leverage": catches leverage/leverages/leveraging/
    # leveraged (no non-buzzword English word has the "leverag" stem).
    "leverag",
    # The canonical AI-slop word (2026 recruiter research names "actionable
    # insights"; blocking the bare stem also catches dodges like "actionable
    # business insights" and "actionable recommendations").
    "actionable",
]
# Metaphor phrases allowed ONLY for the surveillance archetype (the
# archetype doc explicitly permits these there as real domain terms).
SURVEILLANCE_OK = {"signal versus noise", "signal vs noise", "signal vs. noise"}
METAPHOR_PHRASES = ["signal versus noise", "signal vs noise", "signal vs. noise"]

# Generic culture-praise phrases that must not carry the OPENING paragraph —
# every applicant says them, and 2026 recruiter surveys peg them as the top
# tell of a generic letter (personalized letters lift interview odds ~53%
# vs ~17% for generic). The hook must be the role's actual work.
CULTURE_HOOK_PHRASES = [
    "office culture",
    "collaborative culture",
    "company culture",
    "your culture",
    "work environment",
    "hybrid work",
    "work-life balance",
    "your values",
    "core values",
]


class QualityReport(BaseModel):
    passed: bool
    violations: list[str] = Field(default_factory=list)
    word_count: int = 0
    sentence_avg: float = 0.0
    numeric_violations: list[str] = Field(default_factory=list)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p.strip()]


def _avg_sentence_words(text: str) -> float:
    sents = _sentences(text)
    if not sents:
        return 0.0
    return sum(len(s.split()) for s in sents) / len(sents)


def check_quality(draft: CoverLetterDraft) -> QualityReport:
    """Run every Quality-Floor check against one draft."""
    text = (draft.text or "").strip()
    low = text.lower()
    violations: list[str] = []

    if not text:
        return QualityReport(passed=False, violations=["empty draft"])

    # --- anti-patterns ---
    # VOICE_FINGERPRINT: Andy's real writing uses NO em-dashes. Even one is a
    # voice break (a single "—" slipped through when only chains were flagged;
    # the voice judge caught it). The retry loop fixes flagged drafts.
    if "—" in text:
        violations.append("em-dash (voice rule: Andy uses none)")
    if "!" in text:
        violations.append("exclamation mark")
    for ph in BLOCKED_PHRASES:
        if ph in low:
            violations.append(f"blocked phrase: '{ph}'")
    if draft.archetype != "SURVEILLANCE_COMPLIANCE":
        for ph in METAPHOR_PHRASES:
            if ph in low:
                violations.append(f"metaphor not allowed for archetype: '{ph}'")

    # --- generic culture-praise hook (2026 recruiter research: the #1 tell
    # of a generic letter; the opening must hook on the role's actual work) ---
    first_para = next((p for p in re.split(r"\n\s*\n|\n", text)
                       if len(p.split()) > 8 and "dear" not in p.lower()[:12]),
                      "")
    for ph in CULTURE_HOOK_PHRASES:
        if ph in first_para.lower():
            violations.append(f"culture-praise hook in opening: '{ph}'")
            break

    # --- weak model metric (a score below 0.80 reads worse than none) ---
    for m in re.finditer(
            r"(?:f1|roc[- ]?auc|auc|accuracy|precision|recall)\D{0,15}"
            r"(0\.[0-7]\d*)\b|(0\.[0-7]\d*)\D{0,12}"
            r"(?:f1|roc[- ]?auc|auc|accuracy|precision|recall)", low):
        score = m.group(1) or m.group(2)
        violations.append(f"weak model metric cited ({score} < 0.80)")
        break

    # --- required elements ---
    # Role-title presence: require a MAJORITY of the title's significant
    # words to appear, not the verbatim title. Long titles like "Applied
    # AI, Forward Deployed Machine Learning Engineer - (Internship)" get
    # naturally abbreviated ("Applied AI Engineering Internship"), so an
    # exact/substring match caused false "missing role title" failures.
    if draft.title:
        _stop = {"the", "a", "an", "of", "for", "and", "to", "at", "in"}
        _toks = {t for t in re.findall(r"[a-z0-9]+", draft.title.lower())
                 if len(t) > 1 and t not in _stop}
        if _toks and sum(1 for t in _toks if t in low) / len(_toks) < 0.5:
            violations.append("missing role title")
    # Company-name presence: token-majority, same reasoning as the title
    # check. "Veeva Systems (Crossix)" is naturally written "Veeva Crossix"
    # in prose — an exact-substring match flagged that as missing and burned
    # all three generation attempts.
    if draft.company:
        _stop = {"the", "a", "an", "of", "for", "and", "to", "at", "in",
                 "inc", "llc", "ltd", "corp", "co"}
        _ctoks = {t for t in re.findall(r"[a-z0-9]+", draft.company.lower())
                  if len(t) > 1 and t not in _stop}
        if _ctoks and sum(1 for t in _ctoks if t in low) / len(_ctoks) < 0.5:
            violations.append("missing company name")
    if not re.search(r"new york|nyc|n\.y\.", low):
        violations.append("missing NYC mention")
    if not re.search(r"authoriz(ed|ation) to work|work authoriz", low):
        violations.append("missing work-authorization mention")
    if not re.sub(r"\s+", " ", text).rstrip().endswith(SIGN_OFF):
        violations.append('must end with "Sincerely, Andy Jiang"')

    # --- length window (archetype +/-10%) ---
    wc = len(text.split())
    lo, hi = ARCHETYPE_WORDS.get(draft.archetype, (250, 300))
    lo_t, hi_t = int(lo * (1 - LENGTH_TOLERANCE)), int(hi * (1 + LENGTH_TOLERANCE))
    if not (lo_t <= wc <= hi_t):
        violations.append(f"word count {wc} outside {lo_t}-{hi_t} ({draft.archetype})")

    # --- sentence-length average ---
    avg = _avg_sentence_words(text)
    if not (SENTENCE_AVG_MIN <= avg <= SENTENCE_AVG_MAX):
        violations.append(
            f"avg sentence length {avg:.1f} outside "
            f"{SENTENCE_AVG_MIN}-{SENTENCE_AVG_MAX}"
        )

    # --- numeric anti-hallucination (against the RETRIEVED payload) ---
    payload = draft.facts_payload or {}
    allowed = collect_allowed(payload)
    num_ok, num_viol = validate_numbers(text, allowed)
    numeric_violations = [
        f"{v.value} ({v.context})" for v in num_viol
    ]
    if not num_ok:
        violations.append(f"{len(num_viol)} untraceable number(s)")

    passed = not violations
    return QualityReport(
        passed=passed,
        violations=violations,
        word_count=wc,
        sentence_avg=round(avg, 1),
        numeric_violations=numeric_violations,
    )


def _verified_numbers(text: str, allowed: set[float]) -> set[float]:
    out: set[float] = set()
    for m in _NUMBER_RE.finditer(text or ""):
        v = _to_float(m.group())
        if v is not None and v in allowed:
            out.add(v)
    return out


def _keep_if_safe(base: CoverLetterDraft, candidate: CoverLetterDraft,
                  base_report: QualityReport) -> QualityReport | None:
    """Return the candidate's QualityReport if it is safe to keep instead of
    `base`: it still passes the Quality Floor, adds no numeric violations, and
    drops no verified number (losing a real metric like an ROC-AUC line makes
    a letter measurably worse). Otherwise None — fall back to base. Used for
    both the polish and the voice-repair passes so neither can ever regress."""
    cand_report = check_quality(candidate)
    allowed = collect_allowed(base.facts_payload or {})
    dropped = _verified_numbers(base.text, allowed) - \
        _verified_numbers(candidate.text, allowed)
    if (cand_report.passed
            and len(cand_report.numeric_violations)
                <= len(base_report.numeric_violations)
            and not dropped):
        return cand_report
    return None


async def _repair_voice_if_weak(
    draft: CoverLetterDraft, report: QualityReport,
) -> tuple[CoverLetterDraft, QualityReport]:
    """If the voice judge scores the (passing) draft below VOICE_REPAIR_BELOW,
    run ONE targeted local voice-repair pass and keep it only if the judge
    scores the result HIGHER and it stays safe. All failures degrade to the
    original draft — never raises, never regresses."""
    base_j = await judge_voice(draft.text)
    if not base_j.ok or base_j.score is None or base_j.score >= VOICE_REPAIR_BELOW:
        return draft, report
    repaired, applied = await repair_voice(draft, base_j.issues)
    if not applied:
        return draft, report
    kept = _keep_if_safe(draft, repaired, report)
    if kept is None:
        log.info("voice_repair_discarded_unsafe")
        return draft, report
    rep_j = await judge_voice(repaired.text)
    if rep_j.ok and rep_j.score is not None and rep_j.score > base_j.score:
        log.info("voice_repair_kept", before=base_j.score, after=rep_j.score)
        return repaired, kept
    log.info("voice_repair_discarded_no_gain", before=base_j.score,
             after=(rep_j.score if rep_j.ok else None))
    return draft, report


async def generate_validated_cover_letter(
    company: str,
    title: str,
    jd_text: str,
    resume: str,
    archetype: str,
    *,
    max_attempts: int = 3,
    polish: bool = True,
) -> tuple[CoverLetterDraft, QualityReport, bool]:
    """
    Generate -> check -> regenerate (<= max_attempts total) until the
    Quality Floor passes. When polish=True, a passing draft then gets a
    local self-polish pass; the polished version is kept ONLY if it still
    passes and is no worse on numeric violations, else we keep the
    original passing draft (polish never makes it measurably worse).

    Returns (best_draft, its_report, flagged_for_manual). flagged is True
    when every attempt failed — Andy should hand-write that one.
    """
    best: tuple[CoverLetterDraft, QualityReport] | None = None
    feedback: list[str] = []
    for attempt in range(1, max_attempts + 1):
        draft = await generate_cover_letter(
            company, title, jd_text, resume, archetype,
            feedback=feedback or None,
        )
        report = check_quality(draft)
        log.info(
            "cover_letter_quality_check",
            attempt=attempt, passed=report.passed,
            violations=report.violations, words=report.word_count,
        )
        if report.passed:
            if polish:
                polished, applied = await local_polish(draft)
                if applied:
                    kept = _keep_if_safe(draft, polished, report)
                    if kept is not None:
                        log.info("local_polish_kept",
                                 before=report.word_count,
                                 after=kept.word_count)
                        draft, report = polished, kept
                    else:
                        log.info("local_polish_discarded_kept_original")
            # Judge-guided voice repair so the letter reliably sounds like
            # Real Andy (kept only if the judge improves AND it stays safe).
            draft, report = await _repair_voice_if_weak(draft, report)
            return draft, report, False
        # Feed this attempt's violations into the next generation so the
        # retry corrects them instead of regenerating blind.
        feedback = report.violations
        # Track the attempt with the fewest violations as the fallback.
        if best is None or len(report.violations) < len(best[1].violations):
            best = (draft, report)

    log.warning("cover_letter_flagged_for_manual",
                company=company, title=title,
                violations=best[1].violations if best else ["no draft"])
    return best[0], best[1], True
