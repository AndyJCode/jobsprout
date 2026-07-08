"""
Tests for the LangGraph daily pipeline.

The heavy functions (run_all, score_new_jobs, extract_jd_sync) are
mocked. The DB is a tmp SQLite file. We verify node order, the
extract-only-shortlist logic, run recording, and the failure path.
"""

from __future__ import annotations

import pytest

import data.db as db
import pipeline
from agents.extractor.extract import ParsedJD


@pytest.fixture(autouse=True)
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "p.db")
    db.init_db()
    yield


def _seed_scored(rows):
    """rows: list of (source_id, fit_score, parsed_or_None)."""
    with db.get_connection() as conn:
        for sid, fit, parsed in rows:
            conn.execute(
                """INSERT INTO jobs (source, source_id, company, title, url,
                       raw_jd_html, status, fit_score, parsed_jd_json)
                   VALUES ('greenhouse',?,?,?,?,?, 'scored', ?, ?)""",
                (sid, "Co", f"Job {sid}", f"https://x/{sid}",
                 "<p>jd</p>", fit, parsed),
            )


def test_pipeline_runs_in_order_and_records(monkeypatch):
    order = []
    monkeypatch.setattr(pipeline, "run_all",
                        lambda **kw: order.append("scrape") or {"inserted": 7})
    monkeypatch.setattr(pipeline, "score_new_jobs",
                        lambda **kw: order.append("score") or
                        {"total": 7, "llm_scored": 3, "shortlist": []})
    monkeypatch.setattr(pipeline, "extract_jd_sync",
                        lambda html: ParsedJD(summary="parsed"))

    summary = pipeline.run_daily_pipeline(
        max_companies=2, include_linkedin=False, top_k=3
    )

    assert order == ["scrape", "score"]  # extract had no shortlist rows
    assert summary["scrape"] == {"inserted": 7}
    assert summary["score"] == {"total": 7, "llm_scored": 3}

    last = db.get_last_pipeline_run()
    assert last["status"] == "complete"
    assert last["finished_at"] is not None
    assert last["summary"]["scrape"] == {"inserted": 7}


def test_extract_only_top_shortlist(monkeypatch):
    # 4 scored jobs: two need extraction, one already has it, ordering by fit.
    _seed_scored([
        ("1", 0.9, None),     # highest fit, needs extract
        ("2", 0.8, None),     # next, needs extract
        ("3", 0.7, None),     # below extract_limit=2 -> skipped
        ("4", 0.95, "{}"),    # already parsed -> skipped despite top fit
    ])
    monkeypatch.setattr(pipeline, "run_all", lambda **kw: {"inserted": 0})
    monkeypatch.setattr(pipeline, "score_new_jobs",
                        lambda **kw: {"total": 0, "llm_scored": 0, "shortlist": []})

    seen = []
    def fake_extract(html):
        seen.append(html)
        return ParsedJD(summary="P")
    monkeypatch.setattr(pipeline, "extract_jd_sync", fake_extract)

    summary = pipeline.run_daily_pipeline(
        include_linkedin=False, top_k=30, extract_limit=2
    )

    assert summary["extract"] == {"extracted": 2, "shortlist": 2}
    assert len(seen) == 2  # only the 2 highest-fit unparsed jobs

    with db.get_connection() as conn:
        parsed = {
            r["source_id"]: r["parsed_jd_json"]
            for r in conn.execute(
                "SELECT source_id, parsed_jd_json FROM jobs"
            ).fetchall()
        }
    assert parsed["1"] and parsed["2"]          # got extracted
    assert parsed["3"] is None                  # below limit
    assert parsed["4"] == "{}"                  # untouched (already had one)


def test_failure_marks_run_failed(monkeypatch):
    monkeypatch.setattr(pipeline, "run_all",
                        lambda **kw: (_ for _ in ()).throw(RuntimeError("scrape boom")))

    with pytest.raises(RuntimeError, match="scrape boom"):
        pipeline.run_daily_pipeline(include_linkedin=False)

    last = db.get_last_pipeline_run()
    assert last["status"] == "failed"
    assert "scrape boom" in last["summary"]["error"]


def test_graph_has_expected_nodes():
    g = pipeline.build_graph()
    # compiled graph exposes its nodes; START/END plus our four.
    names = set(g.get_graph().nodes)
    for n in ("scrape", "score", "extract", "persist"):
        assert n in names
