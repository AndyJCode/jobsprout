"""
JD extractor — turns raw scraped job-description HTML into structured data.

Pipeline:
  1. BeautifulSoup strips the HTML down to clean text.
  2. The text goes to the LOCAL model via ask_ai('jd_parsing', ...).
     jd_parsing is never cloud-preferred, so this is always local
     (registry 'extractor' role = qwen2.5-coder by default).
  3. The model's JSON is validated into a ParsedJD.

Never raises on a bad model response: it falls back to a minimal
ParsedJD (summary = first lines of the JD) so one weird posting never
breaks a bulk parse run.

Usage:
    from agents.extractor.extract import extract_jd, extract_jd_sync
    parsed = await extract_jd(raw_jd_html)
    parsed = extract_jd_sync(raw_jd_html)   # non-async callers / tests
"""

from __future__ import annotations

import asyncio
import json
import re

import structlog
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, ValidationError

from agents.router.router import ask_ai
from agents.router.task_types import TaskType

log = structlog.get_logger()

# Keep the prompt bounded: skills/seniority live near the top of a JD and
# the local model is faster (and more reliable) on a tighter context.
MAX_JD_CHARS = 6000

SYSTEM_PROMPT = "You are a precise JSON extractor. Return only valid JSON, no prose."

PROMPT_TEMPLATE = """Extract structured data from this job description.

Return ONLY valid JSON with EXACTLY this shape (no markdown, no commentary):
{{
  "required_skills": ["..."],
  "nice_to_have": ["..."],
  "years_experience": "e.g. '0-2', '3+', or null if unstated",
  "seniority": "one of: intern, entry, mid, senior, lead, unknown",
  "tech_stack": ["concrete tools/languages/frameworks named"],
  "industry": "short industry label, e.g. 'fintech', 'healthcare'",
  "summary": "2-3 sentence plain-English summary of the role"
}}

Only include facts actually present in the text. Use [] / null when unsure.

Job description:
{jd}"""


class ParsedJD(BaseModel):
    """Structured view of a job description (model boundary type)."""

    required_skills: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    years_experience: str | None = None
    seniority: str = "unknown"
    tech_stack: list[str] = Field(default_factory=list)
    industry: str = ""
    summary: str = ""


def clean_html(raw_html: str) -> str:
    """Strip HTML to readable plain text, dropping scripts/styles."""
    if not raw_html or not raw_html.strip():
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    # Collapse runaway whitespace the markup leaves behind.
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _extract_json_blob(text: str) -> str:
    """Pull the JSON object out of a model response (fences, prose, etc.)."""
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        lines = [ln for ln in lines[1:] if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    # Fall back to the outermost { ... } if there's still stray prose.
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _coerce(data: dict) -> dict:
    """Make a loosely-shaped model dict safe for ParsedJD validation."""
    def as_list(v):
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        if isinstance(v, str) and v.strip():
            return [p.strip() for p in re.split(r"[,;]", v) if p.strip()]
        return []

    years = data.get("years_experience")
    if years is not None:
        years = str(years).strip() or None

    return {
        "required_skills": as_list(data.get("required_skills")),
        "nice_to_have": as_list(data.get("nice_to_have")),
        "years_experience": years,
        "seniority": str(data.get("seniority") or "unknown").strip().lower(),
        "tech_stack": as_list(data.get("tech_stack")),
        "industry": str(data.get("industry") or "").strip(),
        "summary": str(data.get("summary") or "").strip(),
    }


def _fallback(clean_text: str) -> ParsedJD:
    """Minimal result when the model output can't be parsed."""
    return ParsedJD(summary=clean_text[:300].strip())


async def extract_jd(raw_jd_html: str) -> ParsedJD:
    """Clean + structure one job description. Always local. Never raises."""
    clean_text = clean_html(raw_jd_html)
    if not clean_text:
        log.warning("jd_extract_empty")
        return ParsedJD()

    jd = clean_text[:MAX_JD_CHARS]
    prompt = PROMPT_TEMPLATE.format(jd=jd)

    try:
        raw = await ask_ai(
            TaskType.JD_PARSING,
            prompt,
            system_prompt=SYSTEM_PROMPT,
            max_tokens=1200,
            temperature=0.1,
        )
    except Exception as e:  # network/model failure — degrade gracefully
        log.error("jd_extract_model_failed", error=f"{type(e).__name__}: {e}")
        return _fallback(clean_text)

    try:
        data = json.loads(_extract_json_blob(raw))
        if not isinstance(data, dict):
            raise ValueError("model did not return a JSON object")
        parsed = ParsedJD(**_coerce(data))
        log.info(
            "jd_extracted",
            skills=len(parsed.required_skills),
            seniority=parsed.seniority,
        )
        return parsed
    except (json.JSONDecodeError, ValueError, ValidationError) as e:
        log.error("jd_extract_parse_failed", error=str(e))
        return _fallback(clean_text)


def extract_jd_sync(raw_jd_html: str) -> ParsedJD:
    """Blocking wrapper for non-async callers, scripts, and tests."""
    return asyncio.run(extract_jd(raw_jd_html))
