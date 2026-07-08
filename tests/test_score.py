"""
Tests for the matching agent.

Embeddings and the LLM are mocked (no Ollama/network). The DB is a tmp
SQLite file. Focus: cosine math, score-JSON parsing, and the
cheap-cosine-then-LLM-top-K orchestration with caching.
"""

from __future__ import annotations

import pytest

import data.db as db
from agents.matcher import score


@pytest.fixture(autouse=True)
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "s.db")
    db.init_db()
    yield


def _seed(jobs):
    with db.get_connection() as conn:
        for s, sid, comp, title, status in jobs:
            conn.execute(
                """INSERT INTO jobs (source, source_id, company, title, url,
                       raw_jd_html, status)
                   VALUES (?,?,?,?,?,?,?)""",
                (s, sid, comp, title, f"https://x/{sid}",
                 "<p>JD text about SQL and Python analytics</p>", status),
            )


# ---- pure helpers -------------------------------------------------

def test_cosine_identical_and_orthogonal():
    assert score._cosine([1, 0, 0], [1, 0, 0]) == 1.0
    assert score._cosine([1, 0], [0, 1]) == 0.0


def test_cosine_negative_clamped_and_bad_input():
    assert score._cosine([1, 0], [-1, 0]) == 0.0   # negative -> clamped
    assert score._cosine([], [1]) == 0.0
    assert score._cosine([1, 2], [1]) == 0.0       # length mismatch


def test_parse_score_fenced_and_garbage():
    good = '```json\n{"fit_score": 0.7, "explanation": "ok", ' \
           '"top_matches": ["SQL"], "gaps": ["k8s"]}\n```'
    p = score._parse_score(good)
    assert p["fit_score"] == 0.7
    assert p["top_matches"] == ["SQL"]

    bad = score._parse_score("the model rambled with no json")
    assert bad["fit_score"] == 0.0
    assert bad["top_matches"] == []


def test_parse_score_clamps_out_of_range():
    assert score._parse_score('{"fit_score": 5}')["fit_score"] == 1.0
    assert score._parse_score('{"fit_score": -2}')["fit_score"] == 0.0


def test_embedding_fit_uses_cosine(monkeypatch):
    monkeypatch.setattr(score, "_resume_text", lambda r: "resume facts text")

    vecs = {"resume facts text": [1.0, 0.0]}

    def fake_embed(text):
        return vecs.get(text, [0.8, 0.6])  # JD vector

    monkeypatch.setattr(score, "_embed_text", fake_embed)
    score._resume_vec_cache.clear()

    fit = score.embedding_fit("a job description", "Resume_Data_Analyst.pdf")
    assert 0.0 < fit < 1.0


# ---- orchestration ------------------------------------------------

def test_score_new_jobs_cheap_then_topk(monkeypatch):
    _seed([
        ("greenhouse", "1", "Acme", "Data Analyst", "new"),
        ("greenhouse", "2", "Beta", "BI Analyst", "new"),
        ("greenhouse", "3", "Cee",  "Data Engineer", "new"),
        ("lever", "4", "OldCo", "Analyst", "scored"),   # must be ignored
    ])

    calls = {"llm": 0}

    async def fake_llm(title, company, jd, resume_summary):
        calls["llm"] += 1
        return {"fit_score": 0.81, "explanation": "llm said so",
                "top_matches": ["SQL"], "gaps": []}

    # Constant cheap cosine; orchestration (top_k, caching) is what we test.
    monkeypatch.setattr(score, "embedding_fit", lambda clean, resume: 0.6)
    monkeypatch.setattr(score, "llm_match", fake_llm)

    out = score.score_new_jobs(top_k=2)

    assert out["total"] == 3            # the 'scored' row excluded
    assert out["llm_scored"] == 2       # only top_k got the LLM
    assert calls["llm"] == 2

    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT status, fit_score, match_explanation FROM jobs "
            "WHERE source_id IN ('1','2','3')"
        ).fetchall()
    assert all(r["status"] == "scored" for r in rows)
    # exactly two LLM explanations, one cheap-tier explanation
    llm_expl = [r for r in rows if r["match_explanation"] == "llm said so"]
    cheap = [r for r in rows if "embedding prefilter" in (r["match_explanation"] or "")]
    assert len(llm_expl) == 2 and len(cheap) == 1

    # the ignored 'scored' job stays untouched
    with db.get_connection() as conn:
        old = conn.execute(
            "SELECT fit_score FROM jobs WHERE source_id='4'"
        ).fetchone()
    assert old["fit_score"] is None


def test_score_new_jobs_empty(monkeypatch):
    out = score.score_new_jobs(top_k=5)
    assert out == {"total": 0, "llm_scored": 0, "shortlist": []}
