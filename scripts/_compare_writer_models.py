"""A/B a candidate writer model against current production on ONE real job.

Runs the FULL generation path (draft -> polish -> rule quality gate) for each
model by patching the in-process registry lookup — production models.yaml is
NOT touched (an actual swap still goes through scripts/validate_models.py,
hard rule 4c). Each result is then scored by the voice judge (always the
production judge model, so the same referee grades both).

Usage:
  .venv\\Scripts\\python.exe scripts\\_compare_writer_models.py gpt-oss:20b
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.extractor.extract import clean_html  # noqa: E402
from agents.router import model_registry  # noqa: E402
from agents.writer.quality import generate_validated_cover_letter  # noqa: E402
from agents.writer.voice_judge import judge_voice  # noqa: E402
from data.db import get_connection  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "model_compare"


def _patched_get(writer_model: str | None):
    """registry.get wrapper: override ONLY the writer role's model name.
    ModelConfig is a frozen dataclass, so build the override with
    dataclasses.replace (attribute assignment raises FrozenInstanceError)."""
    import dataclasses

    real_get = model_registry.ModelRegistry.get

    def get(self, role: str):
        cfg = real_get(self, role)
        if writer_model and role == "writer":
            cfg = dataclasses.replace(cfg, model=writer_model)
        return cfg
    return get


def _top_job() -> dict:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT id, company, title, raw_jd_html, recommended_resume,
                      archetype FROM jobs
               WHERE fit_flag = 'Strong fit' AND status != 'expired'
               ORDER BY evidence_score DESC LIMIT 1""").fetchone()
    return dict(row)


async def _one(model_label: str, writer_model: str | None, job: dict) -> dict:
    model_registry.ModelRegistry.get = _patched_get(writer_model)
    jd = clean_html(job["raw_jd_html"] or "")
    t0 = time.time()
    draft, report, flagged = await generate_validated_cover_letter(
        job["company"], job["title"], jd,
        job["recommended_resume"] or "Resume_generic.pdf",
        # First-draft head-to-head: 1 attempt each (retry count is luck, not
        # model quality) + the same polish pass both get in production.
        job["archetype"] or "TECH_DATA", max_attempts=1,
    )
    gen_s = time.time() - t0
    judgment = await judge_voice(draft.text)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{model_label.replace(':', '_')}.txt"
    out.write_text(draft.text or "", encoding="utf-8")
    return {
        "model": model_label, "seconds": round(gen_s),
        "passed": report.passed and not flagged,
        "words": report.word_count, "violations": report.violations,
        "voice": judgment.score if judgment.ok else None,
        "voice_issues": judgment.issues, "file": str(out),
    }


async def main() -> None:
    candidate = sys.argv[1] if len(sys.argv) > 1 else "gpt-oss:20b"
    job = _top_job()
    print(f"job: #{job['id']} {job['title']} @ {job['company']} "
          f"({job['archetype']})", flush=True)
    results = []
    for label, override in (("production", None), (candidate, candidate)):
        print(f"\n=== generating with {label} ===", flush=True)
        results.append(await _one(label, override, job))
        print(results[-1], flush=True)

    print("\n================= SIDE BY SIDE =================", flush=True)
    for r in results:
        print(f"{r['model']:>12}: {r['seconds']:>4}s | gate "
              f"{'PASS' if r['passed'] else 'FAIL'} | {r['words']} words | "
              f"voice {r['voice']}/10 | {r['file']}", flush=True)
        if r["violations"]:
            print(f"{'':>14}violations: {r['violations']}", flush=True)
        if r["voice_issues"]:
            print(f"{'':>14}voice issues: {r['voice_issues']}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
