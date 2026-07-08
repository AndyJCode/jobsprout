"""
Matching agent — scores how well each job fits Andy.

Two stages, cheap-first (this is the performance design):

  Stage A (cheap, every new job):
    * pick the resume via the decision tree (selector.py),
    * embed the cleaned JD with BGE-M3,
    * cosine-similarity it against the SELECTED resume's facets.
    Embeddings are fast; this runs over the whole backlog for free.

  Stage B (expensive, only the top-K by cosine):
    * ask_ai('match_scoring', ...) — local Qwen, never cloud — produces
      a calibrated fit_score, a one-line explanation, top_matches, gaps.

Resume facets come straight from data/resume_facts/*.json, so this does
NOT depend on Qdrant/Docker. Only status='new' jobs are scored (results
are cached in the jobs table).

Usage:
    from agents.matcher.score import score_new_jobs
    summary = score_new_jobs(top_k=30)
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

import httpx
import structlog

from agents.extractor.extract import clean_html
from agents.matcher.selector import select_resume
from agents.router.model_registry import registry
from agents.router.router import ask_ai
from agents.router.task_types import TaskType
from data.db import get_connection

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESUME_FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"
OLLAMA_EMBED_URL = "http://localhost:11434/api/embed"

# JD text past this point adds little similarity signal but slows embedding.
MAX_JD_EMBED_CHARS = 4000

# Cache resume embeddings in-process (only 5 resumes, embedded once each).
_resume_vec_cache: dict[str, list[float]] = {}


# ──────────────────────────────────────────────────────────────
# Embeddings + cosine (Stage A)
# ──────────────────────────────────────────────────────────────

def _embed_text(text: str) -> list[float]:
    """Embed one string with the registry's embedder (BGE-M3) via Ollama."""
    cfg = registry.get("embedder")
    resp = httpx.post(
        OLLAMA_EMBED_URL,
        json={"model": cfg.model, "input": text},
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.json()["embeddings"][0]


# Pre-generated resume variants share the same underlying facts (same
# numbers/projects/roles, different emphasis). Variants without their own
# parsed facts fall back to this canonical set for fit scoring.
CANONICAL_FACTS = "Resume_Data_Analyst.json"


def _resume_text(resume_filename: str) -> str:
    """Build the embeddable text for a resume from its parsed facts JSON."""
    stem = Path(resume_filename).stem  # "Resume_Data_Analyst.pdf" -> stem
    facts_path = RESUME_FACTS_DIR / f"{stem}.json"
    if not facts_path.exists():
        # Variant without its own facts -> use the shared canonical facts.
        canonical = RESUME_FACTS_DIR / CANONICAL_FACTS
        if canonical.exists():
            facts_path = canonical
        else:
            log.warning("resume_facts_missing", resume=resume_filename)
            return ""
    facts = json.loads(facts_path.read_text(encoding="utf-8"))
    parts = [facts.get("summary", "")]
    if facts.get("skills"):
        parts.append("Skills: " + ", ".join(facts["skills"]))
    for proj in facts.get("projects", []):
        parts.append(f"{proj.get('name', '')}: {proj.get('description', '')}")
    for role in facts.get("recent_roles", []):
        parts.append(
            f"{role.get('title', '')} at {role.get('company', '')}: "
            + " ".join(role.get("highlights", []))
        )
    return "\n".join(p for p in parts if p).strip()


def _resume_vector(resume_filename: str) -> list[float] | None:
    """Embed (and cache) the selected resume's facts. None if unavailable."""
    if resume_filename in _resume_vec_cache:
        return _resume_vec_cache[resume_filename]
    text = _resume_text(resume_filename)
    if not text:
        return None
    vec = _embed_text(text)
    _resume_vec_cache[resume_filename] = vec
    return vec


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity, clamped to [0, 1] (negatives -> 0)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def embedding_fit(jd_text: str, resume_filename: str) -> float:
    """Cheap similarity of a JD against the selected resume (0..1)."""
    rvec = _resume_vector(resume_filename)
    if rvec is None or not jd_text.strip():
        return 0.0
    jvec = _embed_text(jd_text[:MAX_JD_EMBED_CHARS])
    return _cosine(jvec, rvec)


# ──────────────────────────────────────────────────────────────
# LLM scoring (Stage B)
# ──────────────────────────────────────────────────────────────

_SCORE_SYS = "You are a precise hiring-fit evaluator. Return only valid JSON."

_SCORE_PROMPT = """Evaluate how well this candidate's resume fits this job.

Return ONLY JSON, exactly:
{{
  "fit_score": 0.0,            // 0..1, be honest and calibrated
  "explanation": "one sentence on why it fits or not",
  "top_matches": ["..."],     // concrete overlaps
  "gaps": ["..."]             // concrete missing requirements
}}

JOB: {title} at {company}
JOB DESCRIPTION (truncated):
{jd}

CANDIDATE RESUME SUMMARY:
{resume}"""


def _parse_score(raw: str) -> dict:
    """Pull the score JSON out of the model response; safe defaults."""
    txt = raw.strip()
    if txt.startswith("```"):
        txt = "\n".join(
            ln for ln in txt.split("\n")[1:] if not ln.strip().startswith("```")
        )
    s, e = txt.find("{"), txt.rfind("}")
    if s != -1 and e != -1 and e > s:
        txt = txt[s : e + 1]
    try:
        data = json.loads(txt)
    except (json.JSONDecodeError, ValueError):
        return {"fit_score": 0.0, "explanation": "unscorable model output",
                "top_matches": [], "gaps": []}

    def as_list(v):
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    try:
        score = float(data.get("fit_score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    return {
        "fit_score": max(0.0, min(1.0, score)),
        "explanation": str(data.get("explanation", "")).strip(),
        "top_matches": as_list(data.get("top_matches")),
        "gaps": as_list(data.get("gaps")),
    }


async def llm_match(
    title: str, company: str, jd_text: str, resume_summary: str
) -> dict:
    """Stage B: calibrated LLM fit score. Always local (match_scoring)."""
    prompt = _SCORE_PROMPT.format(
        title=title, company=company,
        jd=jd_text[:3000], resume=resume_summary[:1500],
    )
    try:
        raw = await ask_ai(
            TaskType.MATCH_SCORING, prompt,
            system_prompt=_SCORE_SYS, max_tokens=600, temperature=0.2,
        )
    except Exception as e:
        log.error("llm_match_failed", error=f"{type(e).__name__}: {e}")
        return {"fit_score": 0.0, "explanation": "scoring unavailable",
                "top_matches": [], "gaps": []}
    return _parse_score(raw)


# ──────────────────────────────────────────────────────────────
# Orchestrator
# ──────────────────────────────────────────────────────────────

def _fetch_new_jobs(limit: int | None) -> list[dict]:
    q = "SELECT id, company, title, raw_jd_html FROM jobs WHERE status = 'new'"
    if limit:
        q += f" LIMIT {int(limit)}"
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(q).fetchall()]


def _persist(job_id: int, choice, score: dict, status: str = "scored") -> None:
    with get_connection() as conn:
        conn.execute(
            """UPDATE jobs SET
                 fit_score = ?, match_explanation = ?, recommended_resume = ?,
                 archetype = ?, review_required = ?, stretch = ?, status = ?
               WHERE id = ?""",
            (
                score["fit_score"], score.get("explanation", ""),
                choice.resume, choice.archetype,
                1 if choice.review_required else 0,
                1 if choice.stretch else 0, status, job_id,
            ),
        )


async def score_new_jobs_async(
    top_k: int = 30, limit: int | None = None, persist: bool = True
) -> dict:
    """
    Score every status='new' job. Cheap cosine for all; expensive LLM
    scoring only for the top_k by cosine. Returns a summary dict.
    """
    jobs = _fetch_new_jobs(limit)
    if not jobs:
        log.info("score_no_new_jobs")
        return {"total": 0, "llm_scored": 0, "shortlist": []}

    # --- Stage A: cheap cosine for all new jobs ---
    ranked: list[dict] = []
    for j in jobs:
        clean = clean_html(j["raw_jd_html"])
        choice = select_resume(j["title"], j["company"], jd_text=clean)
        cos = embedding_fit(clean, choice.resume)
        ranked.append({"job": j, "choice": choice, "cosine": cos, "clean": clean})

    ranked.sort(key=lambda r: r["cosine"], reverse=True)
    shortlist = ranked[:top_k]
    shortlist_ids = {id(r) for r in shortlist}

    # --- Stage B: expensive LLM scoring only for the shortlist ---
    llm_scored = 0
    summary_rows = []
    for r in ranked:
        j, choice = r["job"], r["choice"]
        if id(r) in shortlist_ids:
            resume_summary = _resume_text(choice.resume)[:1500]
            score = await llm_match(
                j["title"], j["company"], r["clean"], resume_summary
            )
            llm_scored += 1
        else:
            # Cheap tier: cosine becomes the score, clearly labelled.
            score = {
                "fit_score": round(r["cosine"], 4),
                "explanation": "embedding prefilter only (not LLM-scored)",
                "top_matches": [], "gaps": [],
            }
        if persist:
            _persist(j["id"], choice, score)
        summary_rows.append({
            "company": j["company"], "title": j["title"],
            "resume": choice.resume, "fit_score": score["fit_score"],
            "llm": id(r) in shortlist_ids,
        })

    summary_rows.sort(key=lambda x: x["fit_score"], reverse=True)
    out = {
        "total": len(jobs),
        "llm_scored": llm_scored,
        "shortlist": summary_rows[:top_k],
    }
    log.info("score_run_complete", total=out["total"], llm_scored=llm_scored)
    return out


def score_new_jobs(
    top_k: int = 30, limit: int | None = None, persist: bool = True
) -> dict:
    """Blocking wrapper for scripts / the pipeline / tests."""
    return asyncio.run(score_new_jobs_async(top_k=top_k, limit=limit, persist=persist))
