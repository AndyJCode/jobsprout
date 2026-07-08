"""Re-score every job with the evidence-overlap scorer (Phase 5 matcher refactor).

Offline — no Ollama/Qdrant. Writes evidence_score / fit_flag / evidence_json on
every jobs row, replacing the old embedding fit_score as the dashboard's primary
ranking signal. Safe to re-run; it only updates the three evidence columns.

Reads everything first, scores in memory (no DB lock held during the slow HTML
cleaning), then writes in small committed batches so a live dashboard reading
the same SQLite file isn't blocked for the whole run.

    .venv\\Scripts\\python.exe scripts\\rescore_evidence.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data.db as db  # noqa: E402
from agents.extractor.extract import clean_html  # noqa: E402
from agents.matcher import company_verify  # noqa: E402
from agents.matcher.evidence_score import score_job, to_display_dict  # noqa: E402

BATCH = 500


def main() -> None:
    db.init_db()  # ensure the evidence columns exist

    # 1) Read (brief shared lock, then release).
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, title, company, source, url, raw_jd_html, parsed_jd_json"
        " FROM jobs").fetchall()
    conn.close()
    total = len(rows)
    print(f"Scoring {total} jobs with the evidence scorer…", flush=True)

    # 2) Score in memory (no lock held while cleaning HTML).
    # Employer corroboration set (offline): vetted targets + companies seen
    # on a verified board. Postings from unverified sources whose employer
    # is in neither earn a caution flag.
    corroborated = company_verify.db_corroborated_companies()
    t0 = time.time()
    updates: list[tuple] = []
    flags: Counter = Counter()
    for i, r in enumerate(rows, 1):
        # LLM-extracted required skills (when the nightly pipeline parsed this
        # job) feed the coverage bonus/penalty.
        jd_skills = None
        if r["parsed_jd_json"]:
            try:
                jd_skills = json.loads(r["parsed_jd_json"]).get("required_skills")
            except (ValueError, AttributeError):
                jd_skills = None
        res = score_job(
            r["title"] or "", clean_html(r["raw_jd_html"] or ""),
            company=r["company"] or "", source=r["source"] or "",
            url=r["url"] or "", jd_skills=jd_skills,
            company_known=company_verify.is_known_company(
                r["company"] or "", extra=corroborated),
        )
        updates.append((res.score, res.flag,
                        json.dumps(to_display_dict(res)), r["id"]))
        flags["Dropped" if res.dropped else res.flag] += 1
        if i % 1000 == 0:
            print(f"  scored {i}/{total}  ({time.time() - t0:.0f}s)", flush=True)

    # 3) Write in small committed batches (brief write locks).
    conn = sqlite3.connect(db.DB_PATH)
    for i in range(0, len(updates), BATCH):
        conn.executemany(
            "UPDATE jobs SET evidence_score=?, fit_flag=?, evidence_json=? "
            "WHERE id=?", updates[i:i + BATCH])
        conn.commit()
    conn.close()

    print(f"Done in {time.time() - t0:.0f}s. Flag distribution: {dict(flags)}",
          flush=True)


if __name__ == "__main__":
    main()
