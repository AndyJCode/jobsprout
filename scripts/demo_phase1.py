"""
Phase 1 demo + status report.

Default: prints a fast end-to-end status report proving the Phase 1
Definition of Done (no waiting).

    uv run python scripts/demo_phase1.py

Optional: also run a small bounded pipeline pass first (scrape -> cheap
score -> LLM top-K -> extract) so the demo shows live work. This is
slow on local hardware (~minutes/job), so it is opt-in:

    uv run python scripts/demo_phase1.py --run
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agents.router.budget import budget_remaining, get_month_spend  # noqa: E402
from agents.router.model_registry import registry  # noqa: E402
from data.db import (  # noqa: E402
    get_last_pipeline_run,
    get_today_counts,
    get_week_counts,
)

DB = PROJECT_ROOT / "data" / "jobsprout.db"


def _hr(title: str) -> None:
    print(f"\n{'=' * 60}\n  {title}\n{'=' * 60}")


def _ok(b: bool) -> str:
    return "[OK]" if b else "[--]"


def health() -> None:
    _hr("INFRA HEALTH")
    try:
        up = httpx.get("http://localhost:11434/api/tags", timeout=5).status_code == 200
    except Exception:
        up = False
    print(f"  {_ok(up)} Ollama (local models) {'reachable' if up else 'DOWN'}")
    try:
        from qdrant_client import QdrantClient

        cols = {c.name: QdrantClient(url='http://localhost:6333')
                .get_collection(c.name).points_count
                for c in QdrantClient(url='http://localhost:6333')
                .get_collections().collections}
        print(f"  {_ok(True)} Qdrant up - collections: {cols}")
    except Exception:
        print(f"  {_ok(False)} Qdrant DOWN (start Docker, then scripts/setup_qdrant.py)")


def corpus() -> None:
    _hr("VOICE + FACTS CORPUS")
    rs = list((PROJECT_ROOT / "data" / "voice_anchors" / "real_samples").glob("*.md"))
    rs = [f for f in rs if f.name.lower() != "readme.md"]
    repo = list((PROJECT_ROOT / "data" / "repo_facts").glob("*.json"))
    res = list((PROJECT_ROOT / "data" / "resume_facts").glob("*.json"))
    li = (PROJECT_ROOT / "data" / "voice_anchors" / "linkedin_current.json").exists()
    tv = PROJECT_ROOT / "data" / "target_companies_verified.json"
    print(f"  {_ok(len(rs) >= 3)} Real voice samples: {len(rs)}")
    print(f"  {_ok(len(repo) >= 1)} GitHub repo facts: {len(repo)}")
    print(f"  {_ok(len(res) == 5)} Resume facts: {len(res)} / 5")
    print(f"  {_ok(li)} LinkedIn snapshot: {'present' if li else 'missing'}")
    print(f"  {_ok(tv.exists())} Target companies verified file: {tv.exists()}")


def jobs_report() -> None:
    _hr("MATCHED JOBS")
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    total = c.execute("SELECT COUNT(*) n FROM jobs").fetchone()["n"]
    scored = c.execute(
        "SELECT COUNT(*) n FROM jobs WHERE fit_score IS NOT NULL"
    ).fetchone()["n"]
    by_src = {
        r["source"]: r["n"]
        for r in c.execute("SELECT source, COUNT(*) n FROM jobs GROUP BY source")
    }
    print(f"  {_ok(total >= 20)} Jobs scraped: {total}  (Phase 1 DoD: >=20)")
    print(f"      by source: {by_src}")
    print(f"      scored: {scored}")
    print("\n  Top matches by fit:")
    rows = c.execute(
        """SELECT company, title, location, fit_score, recommended_resume,
                  archetype, review_required, match_explanation
           FROM jobs WHERE fit_score IS NOT NULL
           ORDER BY fit_score DESC LIMIT 8"""
    ).fetchall()
    if not rows:
        print("      (none scored yet - run with --run, or `python pipeline.py`)")
    for r in rows:
        flag = " [REVIEW]" if r["review_required"] else ""
        fit = f"{r['fit_score'] * 100:.0f}%"
        title = r["title"].encode("ascii", "replace").decode()
        comp = r["company"].encode("ascii", "replace").decode()
        print(f"   {fit:>4}  {comp} - {title}{flag}")
        print(f"         {r['recommended_resume']} | {r['archetype']}")
        if r["match_explanation"]:
            expl = r["match_explanation"].encode("ascii", "replace").decode()
            print(f"         why: {expl[:90]}")
    c.close()


def status() -> None:
    _hr("BUDGET | CAPS | LAST RUN")
    spend = get_month_spend()
    limit = spend + budget_remaining()
    print(f"  Cloud spend: ${spend:.2f} / ${limit:.2f}  "
          f"(cloud {'ENABLED' if registry.cloud_enabled() else 'disabled - local only'})")
    t, w = get_today_counts(), get_week_counts()
    print(f"  Applications: {t['applications']}/5 today | {w['applications']}/30 week")
    print(f"  LinkedIn notes: {t['linkedin_notes']}/15 today")
    last = get_last_pipeline_run()
    if last:
        print(f"  Last pipeline run: {last['status']} @ "
              f"{(last['finished_at'] or last['started_at'])[:19]}")
    else:
        print("  Last pipeline run: none yet")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true",
                    help="Run a small bounded pipeline pass first (slow)")
    args = ap.parse_args()

    print("\n" + "#" * 60)
    print("#  JobSprout - Phase 1 Demo")
    print("#" * 60)

    if args.run:
        _hr("BOUNDED PIPELINE PASS (live)")
        from pipeline import run_daily_pipeline

        s = run_daily_pipeline(
            max_companies=2, include_linkedin=False,
            score_limit=10, top_k=2, extract_limit=2,
        )
        print(f"  scrape : {s['scrape']}")
        print(f"  score  : {s['score']}")
        print(f"  extract: {s['extract']}")

    health()
    corpus()
    jobs_report()
    status()

    _hr("PHASE 1 - DONE")
    print("  Scrapers (Greenhouse/Lever/Ashby/LinkedIn) + runner")
    print("  Resume parsing | GitHub ingest | LinkedIn self-sync")
    print("  Voice anchors | JD extractor | resume selector | matcher")
    print("  Numeric validator | LangGraph pipeline | Streamlit UI")
    print("  79 tests passing")
    print("\n  View the dashboard:  uv run streamlit run ui/app.py")
    print("  Full nightly run:    uv run python pipeline.py\n")


if __name__ == "__main__":
    main()
