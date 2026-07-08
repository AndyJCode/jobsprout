"""
Daily pipeline — wires the agents together with LangGraph.

Node order (cheap-first, the agreed performance design):

    scrape -> score -> extract -> persist

  scrape :  pull jobs from every eligible ATS + LinkedIn into SQLite
  score  :  CHEAP cosine for every new job + LLM scoring for the top-K;
            also picks the resume/archetype and review flags
  extract:  EXPENSIVE structured JD parsing — ONLY for the shortlist
            (top fit_score jobs still missing parsed_jd_json)
  persist:  record the run in pipeline_runs

This differs from PHASE_1_PLAN's literal "scrape -> extract -> select ->
score" order on purpose: extraction is ~2-3 min/job, so it must run
after the cheap embedding shortlist, never on the full backlog.

Durable checkpointing is the SQLite DB itself: every node writes through
immediately and is idempotent on re-run (scrape = INSERT OR IGNORE,
score = only status='new', extract = only NULL parsed_jd_json). So
re-running run_daily_pipeline() after a crash simply resumes.

Usage:
    from pipeline import run_daily_pipeline
    summary = run_daily_pipeline()                      # full daily run
    summary = run_daily_pipeline(max_companies=3,       # quick demo
                                 include_linkedin=False,
                                 top_k=10, extract_limit=10)
"""

from __future__ import annotations

from typing import TypedDict

import structlog
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from agents.extractor.extract import extract_jd_sync
from agents.matcher.score import score_new_jobs
from agents.scout.run import run_all
from data.db import finish_pipeline_run, get_connection, start_pipeline_run

log = structlog.get_logger()


class PipelineState(TypedDict, total=False):
    # config
    max_companies: int | None
    include_linkedin: bool
    top_k: int
    score_limit: int | None
    extract_limit: int
    # per-node results
    scrape: dict
    score: dict
    extract: dict


# ──────────────────────────────────────────────────────────────
# Nodes
# ──────────────────────────────────────────────────────────────

def node_scrape(state: PipelineState) -> PipelineState:
    summary = run_all(
        include_linkedin=state.get("include_linkedin", True),
        max_companies=state.get("max_companies"),
    )
    log.info("pipeline_scrape_done", **summary)
    return {"scrape": summary}


def node_score(state: PipelineState) -> PipelineState:
    summary = score_new_jobs(
        top_k=state.get("top_k", 30), limit=state.get("score_limit")
    )
    log.info("pipeline_score_done", total=summary["total"],
             llm_scored=summary["llm_scored"])
    return {"score": summary}


def node_extract(state: PipelineState) -> PipelineState:
    """Expensive JD parsing — ONLY the top fit_score jobs still missing it."""
    limit = state.get("extract_limit", state.get("top_k", 30))
    with get_connection() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """SELECT id, raw_jd_html FROM jobs
                   WHERE status = 'scored'
                     AND (parsed_jd_json IS NULL OR parsed_jd_json = '')
                   ORDER BY fit_score DESC
                   LIMIT ?""",
                (int(limit),),
            ).fetchall()
        ]

    done = 0
    for r in rows:
        parsed = extract_jd_sync(r["raw_jd_html"] or "")
        with get_connection() as conn:
            conn.execute(
                "UPDATE jobs SET parsed_jd_json = ? WHERE id = ?",
                (parsed.model_dump_json(), r["id"]),
            )
        done += 1

    log.info("pipeline_extract_done", extracted=done, shortlist=len(rows))
    return {"extract": {"extracted": done, "shortlist": len(rows)}}


def node_persist(state: PipelineState) -> PipelineState:
    # Scores and parsed JDs are already written by their nodes; this node
    # exists so the graph has a clear terminal step. Run recording is
    # handled by run_daily_pipeline() around the whole graph.
    log.info("pipeline_persist_done")
    return {}


# ──────────────────────────────────────────────────────────────
# Graph
# ──────────────────────────────────────────────────────────────

def build_graph():
    g = StateGraph(PipelineState)
    g.add_node("scrape", node_scrape)
    g.add_node("score", node_score)
    g.add_node("extract", node_extract)
    g.add_node("persist", node_persist)
    g.add_edge(START, "scrape")
    g.add_edge("scrape", "score")
    g.add_edge("score", "extract")
    g.add_edge("extract", "persist")
    g.add_edge("persist", END)
    return g.compile(checkpointer=MemorySaver())


def run_daily_pipeline(
    *,
    max_companies: int | None = None,
    include_linkedin: bool = True,
    top_k: int = 30,
    score_limit: int | None = None,
    extract_limit: int | None = None,
) -> dict:
    """
    Run scrape -> score -> extract -> persist and record the run.

    Returns the merged summary dict. Safe to re-run: completed work is
    already in SQLite and skipped.
    """
    run_id = start_pipeline_run()
    initial: PipelineState = {
        "max_companies": max_companies,
        "include_linkedin": include_linkedin,
        "top_k": top_k,
        "score_limit": score_limit,
        "extract_limit": extract_limit if extract_limit is not None else top_k,
    }
    app = build_graph()
    try:
        final = app.invoke(
            initial, config={"configurable": {"thread_id": f"run-{run_id}"}}
        )
        summary = {
            "scrape": final.get("scrape", {}),
            "score": {
                "total": final.get("score", {}).get("total", 0),
                "llm_scored": final.get("score", {}).get("llm_scored", 0),
            },
            "extract": final.get("extract", {}),
        }
        finish_pipeline_run(run_id, "complete", summary)
        log.info("pipeline_complete", run_id=run_id, **summary)
        return summary
    except Exception as e:
        finish_pipeline_run(run_id, "failed", {"error": f"{type(e).__name__}: {e}"})
        log.error("pipeline_failed", run_id=run_id, error=str(e))
        raise


def main() -> None:
    summary = run_daily_pipeline()
    print("\n==================== DAILY PIPELINE ====================")
    print(f"  Scrape : {summary['scrape']}")
    print(f"  Score  : {summary['score']}")
    print(f"  Extract: {summary['extract']}")
    print("=======================================================\n")


if __name__ == "__main__":
    main()
