"""Voice A/B harness: generate one raw cover-letter draft (no polish) for a
FIXED set of jobs with the CURRENT code, score each with the voice judge, and
print voice/10 + the opener + the judge's issues. Run it before and after a
prompt change (same jobs) to measure the effect; pass --model to also swap the
writer model in-process (registry patch only; a real swap still goes through
validate_models.py).

  .venv\\Scripts\\python.exe scripts\\_compare_prompt.py --label baseline
  .venv\\Scripts\\python.exe scripts\\_compare_prompt.py --label tuned
  .venv\\Scripts\\python.exe scripts\\_compare_prompt.py --label mistral --model mistral-small:24b
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.extractor.extract import clean_html  # noqa: E402
from agents.router import model_registry  # noqa: E402
from agents.writer.cover_letter import generate_cover_letter  # noqa: E402
from agents.writer.voice_judge import judge_voice  # noqa: E402
from data.db import get_connection  # noqa: E402


def _jobs(n: int) -> list[dict]:
    with get_connection() as c:
        rows = c.execute(
            "SELECT id, company, title, raw_jd_html, recommended_resume, "
            "archetype FROM jobs WHERE fit_flag='Strong fit' "
            "AND status!='expired' ORDER BY evidence_score DESC, id ASC "
            "LIMIT ?", (n,)).fetchall()
    return [dict(r) for r in rows]


def _patch_writer(model: str | None) -> None:
    if not model:
        return
    real = model_registry.ModelRegistry.get

    def get(self, role):
        cfg = real(self, role)
        return dataclasses.replace(cfg, model=model) if role == "writer" else cfg
    model_registry.ModelRegistry.get = get


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--model", default=None)
    ap.add_argument("-n", type=int, default=2)
    a = ap.parse_args()
    _patch_writer(a.model)

    scores: list[int] = []
    for job in _jobs(a.n):
        jd = clean_html(job["raw_jd_html"] or "")
        t0 = time.time()
        draft = await generate_cover_letter(
            job["company"], job["title"], jd,
            job["recommended_resume"] or "Resume_generic.pdf",
            job["archetype"] or "TECH_DATA")
        j = await judge_voice(draft.text)
        sec = round(time.time() - t0)
        body = re.sub(r"^\s*dear hiring team,?\s*", "", (draft.text or "").strip(),
                      flags=re.I)
        opener = body[:140].replace("\n", " ")
        print(f"[{a.label}] {job['title'][:34]:34} ({job['archetype']}) "
              f"voice={j.score if j.ok else 'NA'}/10 words={draft.word_count} "
              f"{sec}s", flush=True)
        print(f"    opener: {opener}", flush=True)
        if j.ok and j.issues:
            print(f"    issues: {j.issues}", flush=True)
        if j.ok and j.score is not None:
            scores.append(j.score)
    if scores:
        print(f"\n[{a.label}] AVG voice = {sum(scores)/len(scores):.2f} "
              f"over {len(scores)} job(s)", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
