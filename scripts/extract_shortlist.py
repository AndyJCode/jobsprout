"""Extract + re-score the top of the apply-worthy shortlist.

The qualification-coverage signal (does Andy have the JD's OWN required skills)
only fires for jobs that have a parsed_jd_json — and the nightly pipeline only
parses status='scored' jobs, so almost none of the evidence-ranked Strong/
Stretch shortlist has one. This batch parses the JD (qwen2.5-coder) for the top
N Strong/Stretch jobs by evidence_score that lack one, then RE-SCORES each so
the coverage bonus/penalty + the dashboard skill checklist become active.

Offline-ish: local extractor model only. Safe to re-run (skips jobs that
already have parsed_jd_json). Bounded by N.

    .venv\\Scripts\\python.exe scripts\\extract_shortlist.py 120
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data.db as db  # noqa: E402
from agents.extractor.extract import clean_html, extract_jd_sync  # noqa: E402
from agents.matcher import company_verify  # noqa: E402
from agents.matcher.evidence_score import score_job, to_display_dict  # noqa: E402


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    with db.get_connection() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, title, company, source, url, raw_jd_html FROM jobs "
            "WHERE fit_flag IN ('Strong fit','Stretch') AND status!='expired' "
            "AND (parsed_jd_json IS NULL OR parsed_jd_json='') "
            "ORDER BY evidence_score DESC LIMIT ?", (n,)).fetchall()]

    print(f"Extracting + re-scoring {len(rows)} shortlist jobs…", flush=True)
    corro = company_verify.db_corroborated_companies()
    t0 = time.time()
    done = 0
    for r in rows:
        clean = clean_html(r["raw_jd_html"] or "")
        parsed = extract_jd_sync(r["raw_jd_html"] or "")
        pj = parsed.model_dump()
        res = score_job(
            r["title"] or "", clean,
            company=r["company"] or "", source=r["source"] or "",
            url=r["url"] or "", jd_skills=pj.get("required_skills"),
            company_known=company_verify.is_known_company(
                r["company"] or "", extra=corro),
        )
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE jobs SET parsed_jd_json=?, evidence_score=?, "
                "fit_flag=?, evidence_json=? WHERE id=?",
                (parsed.model_dump_json(), res.score, res.flag,
                 json.dumps(to_display_dict(res)), r["id"]))
        done += 1
        if done % 10 == 0:
            print(f"  {done}/{len(rows)}  ({time.time()-t0:.0f}s)", flush=True)

    print(f"DONE: extracted + rescored {done} in {time.time()-t0:.0f}s",
          flush=True)


if __name__ == "__main__":
    main()
