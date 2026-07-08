"""
Conservative résumé tailoring — surface the JD's keywords using ONLY skills
Andy genuinely has. Never invents a skill or a number.

What it does (and deliberately does NOT do):
  * Skills: reorders Andy's real skill list so the ones the JD names lead,
    the rest follow. Pure set logic on his existing skills — a skill that
    isn't already on his résumé can never appear. (No generation here.)
  * Summary: rewrites ONLY the 2–3 sentence summary line via the local model
    to emphasise the matched skills + role family, then HARD-VALIDATES it:
      - it may not contain any "gap" skill (a skill the JD wants that Andy
        lacks) — that's the exact hallucination this guards against;
      - every number must trace to resume_facts (numeric_validator).
    On any validation failure it falls back to the résumé's original summary,
    so a tailored résumé is never worse than the untailored one.
  * Experience / projects / education: passed through unchanged.
  * Skill gap: the JD-required skills Andy lacks are returned (not hidden) so
    he sees honestly what's missing rather than the tool pretending.

The result is rendered to an editable text résumé (docx_render.render_resume),
which Andy edits and saves to PDF — same flow as the cover letter. Model comes
from the `resume` role (rule 4a/4b).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import structlog

from agents.matcher import skills_match
from agents.router.model_registry import registry
from agents.router.ollama_client import call_ollama
from agents.writer.numeric_validator import collect_allowed, validate_numbers

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESUME_FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"
CANONICAL_FACTS = "Resume_Data_Analyst.json"
MAX_SUMMARY_ATTEMPTS = 2


@dataclass
class TailoredResume:
    """A conservatively-tailored résumé, ready to render + edit."""
    resume_variant: str
    company: str
    title: str
    contact: list[str]                       # [name, contact row]
    summary: str
    summary_tailored: bool                   # False = fell back to original
    skills: list[str]                        # reordered: matched first
    matched_skills: list[str]                # his skills the JD names
    gap_skills: list[str]                    # JD skills he lacks (informational)
    roles: list[dict] = field(default_factory=list)
    projects: list[dict] = field(default_factory=list)
    education: list[dict] = field(default_factory=list)


def _load_facts(resume_variant: str) -> dict:
    stem = Path(resume_variant).stem
    p = RESUME_FACTS_DIR / f"{stem}.json"
    if not p.exists():
        p = RESUME_FACTS_DIR / CANONICAL_FACTS
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def _contact(facts: dict) -> list[str]:
    raw = (facts.get("_raw_text") or "").strip()
    if raw:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if lines:
            return lines[:2]
    return ["Andy Jiang",
            "andyjiang100@gmail.com | New York, NY | github.com/AndyJCode"]


def _mentioned(skill: str, jd_low: str) -> bool:
    """Is `skill` named in the JD text? Word-boundary match so 'R' / 'go'
    style short skills don't false-hit; multi-word skills match as substrings."""
    s = skill.lower().strip()
    if not s:
        return False
    if len(s) <= 3:   # short tokens only count as whole words (SQL, AWS, BI)
        return re.search(rf"\b{re.escape(s)}\b", jd_low) is not None
    return s in jd_low


def _explode_skill(entry: str) -> list[str]:
    """Atomic skills inside one résumé skill entry. Résumé facts store skills as
    grouped category lines ('Languages & Tools: Python, SQL, Bash, …'); strip the
    'Category:' prefix and split the comma list so each tool can be matched
    against the JD on its own. Entries without delimiters return as-is."""
    s = entry.split(":", 1)[1] if ":" in entry else entry
    return [p.strip() for p in s.split(",") if p.strip()]


def _reorder_skills(facts_skills: list[str], jd_low: str
                    ) -> tuple[list[str], list[str]]:
    """Return (reordered_entries, matched_atoms).

    Keeps Andy's skill ENTRIES intact for rendering (often nice grouped lines
    like 'Languages & Tools: Python, SQL, …'), but reorders so any entry whose
    atomic skills the JD names leads. `matched_atoms` is the flat list of those
    named skills (Python, SQL, …) for the UI + summary emphasis. Only Andy's
    real skills ever appear."""
    seen: set[str] = set()
    clean: list[str] = []
    for s in facts_skills:
        s = str(s).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            clean.append(s)
    matched_entries: list[str] = []
    rest: list[str] = []
    matched_atoms: list[str] = []
    for entry in clean:
        hits = [a for a in _explode_skill(entry) if _mentioned(a, jd_low)]
        if hits:
            matched_entries.append(entry)
            for h in hits:
                if h not in matched_atoms:
                    matched_atoms.append(h)
        else:
            rest.append(entry)
    return matched_entries + rest, matched_atoms


def _gap_skills(jd_skills: list[str] | None, facts: dict) -> list[str]:
    """JD requirement phrases that name NONE of Andy's skills.

    The extractor emits required_skills as whole requirement sentences, so we
    check whether any of Andy's skills appears INSIDE each requirement
    (requirement_matches) — the same direction the evidence scorer uses. A
    requirement with at least one named skill is not a gap."""
    if not jd_skills:
        return []
    matches = skills_match.requirement_matches([str(x) for x in jd_skills])
    gaps: list[str] = []
    for req, hits in matches:
        if not hits and req not in gaps:
            gaps.append(req)
    return gaps


_SUMMARY_SYSTEM = (
    "You write a concise professional résumé summary (2-3 sentences, third "
    "person implied, no first-person 'I'). You may ONLY mention skills and "
    "facts from the candidate's real résumé provided below. NEVER add a skill, "
    "tool, or number that is not in that résumé — especially do not add any "
    "skill from the job's wish-list that the résumé lacks. Plain text only, "
    "no preamble."
)


def _validate_summary(summary: str, gap_skills: list[str],
                      allowed_numbers: set[float]) -> list[str]:
    """Reasons the tailored summary is unsafe (empty => safe)."""
    violations: list[str] = []
    low = summary.lower()
    for g in gap_skills:
        if _mentioned(g, low):
            violations.append(f"claims a skill you lack: '{g}'")
    ok, bad = validate_numbers(summary, allowed=allowed_numbers)
    if not ok:
        violations.append("invented number(s): "
                          + ", ".join(b.value for b in bad))
    return violations


async def _tailor_summary(facts: dict, title: str, matched: list[str],
                          gap_skills: list[str]) -> tuple[str, bool]:
    """Rewrite the summary, validated. Returns (summary, tailored?). Falls
    back to the original summary on any failure so we never ship worse."""
    original = (facts.get("summary") or "").strip()
    if not matched:                       # nothing JD-relevant to surface
        return original, False
    allowed = collect_allowed(facts)
    user = (
        f"CANDIDATE RÉSUMÉ (skills + summary you may draw from):\n"
        f"Skills: {', '.join(str(s) for s in facts.get('skills') or [])}\n"
        f"Current summary: {original}\n\n"
        f"TARGET ROLE: {title}\n"
        f"Emphasise these of the candidate's skills (the role names them): "
        f"{', '.join(matched)}\n\n"
        "Rewrite the summary to lead with that emphasis. 2-3 sentences."
    )
    try:
        cfg = registry.get("resume")
    except Exception as e:
        log.warning("resume_role_missing", error=str(e))
        return original, False

    for attempt in range(1, MAX_SUMMARY_ATTEMPTS + 1):
        try:
            out = await call_ollama(cfg, _SUMMARY_SYSTEM, user,
                                    max_tokens=220, temperature=0.2, think=False)
        except Exception as e:
            log.warning("resume_summary_call_failed",
                        error=f"{type(e).__name__}: {e}")
            return original, False
        cand = (out or "").strip()
        violations = _validate_summary(cand, gap_skills, allowed)
        if cand and not violations:
            log.info("resume_summary_tailored", attempt=attempt)
            return cand, True
        log.info("resume_summary_rejected", attempt=attempt,
                 violations=violations)
    return original, False                # safe fallback


async def tailor_resume(resume_variant: str, company: str, title: str,
                        jd_text: str, jd_skills: list[str] | None = None
                        ) -> TailoredResume:
    """Produce a conservatively-tailored résumé for one job."""
    facts = _load_facts(resume_variant)
    jd_low = (jd_text or "").lower()
    skills, matched = _reorder_skills(facts.get("skills") or [], jd_low)
    gaps = _gap_skills(jd_skills, facts)
    summary, tailored = await _tailor_summary(facts, title, matched, gaps)
    return TailoredResume(
        resume_variant=resume_variant, company=company, title=title,
        contact=_contact(facts), summary=summary, summary_tailored=tailored,
        skills=skills, matched_skills=matched, gap_skills=gaps,
        roles=facts.get("recent_roles") or [],
        projects=facts.get("projects") or [],
        education=facts.get("education") or [],
    )


def to_text(t: TailoredResume) -> str:
    """Editable plain-text résumé (the artifact Andy edits, then saves to PDF).
    Leads with the letterhead (name + contact), then UPPERCASE section
    headers the renderer bolds. The whole thing is editable as one blob."""
    out: list[str] = []
    if t.contact:
        out.append(t.contact[0])
        out += [c for c in t.contact[1:2]]
        out.append("")
    if t.summary:
        out += ["SUMMARY", t.summary, ""]
    if t.skills:
        # Compact rows of ~6 skills each (JD-matched skills stay first).
        # One atomic skill per line ate half the page as a 20-row column;
        # a single ' · '-joined blob wrapped into an unreadable wall.
        out.append("SKILLS")
        for i in range(0, len(t.skills), 6):
            out.append("- " + " · ".join(t.skills[i:i + 6]))
        out.append("")
    if t.roles:
        out.append("EXPERIENCE")
        for r in t.roles:
            head = " — ".join(str(x) for x in
                              (r.get("title"), r.get("company")) if x)
            dates = r.get("dates")
            out.append(f"{head}  ({dates})" if dates else head)
            for h in (r.get("highlights") or []):
                out.append(f"- {h}")
            out.append("")
    if t.projects:
        out.append("PROJECTS")
        for p in t.projects:
            if p.get("name"):
                out.append(p["name"])
            if p.get("description"):
                out.append(p["description"])
            out.append("")
    if t.education:
        out.append("EDUCATION")
        for e in t.education:
            bits = [str(x) for x in (e.get("degree"), e.get("school"),
                                     e.get("date")) if x]
            out.append(" — ".join(bits))
            if e.get("details"):
                out.append(str(e["details"]))
        out.append("")
    return "\n".join(out).strip() + "\n"
