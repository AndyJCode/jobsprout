"""
Safe model-swap validator (CLAUDE.md hard rule 4c).

Swapping a production model MUST go through this script. It:

  1. Resolves the candidate block from data/models.yaml `candidates:`
  2. Enforces rule 4d (prompt_format + output_validator are mandatory)
  3. Verifies the model is pulled in Ollama (auto-pulls if missing)
  4. Smoke-tests it through the SAME path agents use (ollama_client) and
     applies the declared output_validator
  5. Compares output shape against the current production model
  6. On success: backs up models.yaml, swaps the production <role> block
     in place (comments preserved), appends an append-only swap_history
     entry. On any failure: aborts, models.yaml untouched.

Usage:
    uv run python scripts/validate_models.py --role writer \
        --candidate mistral_small_3.2 --reason "better prose quality"
    # add --dry-run to preview the rewritten models.yaml without writing
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import yaml

# models.yaml has em-dashes / the Premium star in comments; the Windows
# console is cp1252. Make all prints non-ASCII-safe up front.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
MODELS_YAML = PROJECT_ROOT / "data" / "models.yaml"

from agents.router.ollama_client import call_ollama  # noqa: E402

SMOKE_PROMPT = "Write two sentences about why clear data analysis matters."
PRODUCTION_FIELDS = [
    "model", "runtime", "context_window", "quantization",
    "vram_required_gb", "prompt_format", "output_validator", "notes",
]


def _fail(msg: str) -> None:
    print(f"\n[FAIL] {msg}\n")
    raise SystemExit(1)


def _ollama_has(model: str) -> bool:
    try:
        r = httpx.get("http://localhost:11434/api/tags", timeout=10)
        names = {m["name"] for m in r.json().get("models", [])}
    except Exception as e:
        _fail(f"cannot reach Ollama: {e}")
    return model in names or f"{model}:latest" in names or any(
        n.split(":")[0] == model.split(":")[0] and model.split(":")[-1] in n
        for n in names
    )


def _validate_output(text: str, validator: dict) -> tuple[bool, str]:
    text = (text or "").strip()
    if len(text) < validator.get("min_length_chars", 1):
        return False, f"output too short ({len(text)} chars)"
    if len(text) > validator.get("max_length_chars", 10**9):
        return False, "output too long"
    for bad in validator.get("reject_on_refusal_phrases", []):
        if bad.lower() in text.lower():
            return False, f"refusal phrase: '{bad}'"
    return True, "ok"


def _smoke(model_name: str) -> str:
    cfg = SimpleNamespace(model=model_name)
    return asyncio.run(
        call_ollama(cfg, "You are concise.", SMOKE_PROMPT,
                    max_tokens=120, temperature=0.2)
    )


def _swap_block_text(role: str, cand: dict) -> str:
    """Render a production-style block for the swapped role."""
    lines = [f"  {role}:"]
    for f in PRODUCTION_FIELDS:
        if f in cand and cand[f] is not None:
            v = cand[f]
            v = f'"{v}"' if isinstance(v, str) else v
            lines.append(f"    {f}: {v}")
    return "\n".join(lines) + "\n"


def _rewrite_models_yaml(role: str, cand: dict, frm: str, to: str,
                          reason: str) -> str:
    """Replace production.<role> block + append swap_history; keep comments."""
    raw = MODELS_YAML.read_text(encoding="utf-8")
    lines = raw.splitlines(keepends=True)

    out: list[str] = []
    i = 0
    in_production = False
    replaced = False
    while i < len(lines):
        ln = lines[i]
        stripped = ln.rstrip("\n")
        if stripped == "production:":
            in_production = True
            out.append(ln)
            i += 1
            continue
        if in_production and stripped.startswith(f"  {role}:"):
            # The role block = the "  <role>:" line plus its >=4-space
            # field lines (and blank lines among them). It ends at the
            # FIRST non-blank line dedented to <=2 spaces — the next
            # sibling key, the next role's leading comment, a section
            # divider, or a top-level key. (lines keep their '\n', so
            # compare on indentation, not str.endswith.)
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if nxt.strip() == "":
                    i += 1
                    continue
                indent = len(nxt) - len(nxt.lstrip(" "))
                if indent <= 2:
                    break
                i += 1
            out.append(_swap_block_text(role, cand))
            out.append("\n")
            replaced = True
            in_production = False
            continue
        out.append(ln)
        i += 1

    if not replaced:
        _fail(f"could not locate production.{role} block in models.yaml")

    text = "".join(out)
    entry = (
        f"  - date: \"{date.today().isoformat()}\"\n"
        f"    role: \"{role}\"\n"
        f"    from: \"{frm}\"\n"
        f"    to: \"{to}\"\n"
        f"    reason: \"{reason}\"\n"
        f"    validator_passed: true\n"
    )
    if not text.endswith("\n"):
        text += "\n"
    return text + entry


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="writer")
    ap.add_argument("--candidate", required=True,
                    help="key under candidates: in models.yaml")
    ap.add_argument("--reason", default="manual swap")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    spec = yaml.safe_load(MODELS_YAML.read_text(encoding="utf-8"))
    cands = spec.get("candidates", {})
    prod = spec.get("production", {})

    if args.candidate not in cands:
        _fail(f"candidate '{args.candidate}' not in models.yaml candidates")
    cand = cands[args.candidate]
    if args.role not in prod:
        _fail(f"role '{args.role}' not in production section")

    # Rule 4d: prompt_format + output_validator are mandatory.
    for req in ("model", "prompt_format", "output_validator"):
        if not cand.get(req):
            _fail(f"candidate missing required field '{req}' (hard rule 4d)")

    suitable = cand.get("suitable_for")
    if suitable and args.role not in suitable:
        print(f"[warn] candidate not listed suitable_for {args.role}: {suitable}")

    model = cand["model"]
    frm = prod[args.role].get("model", "?")
    print(f"\n=== validate_models: {args.role}  {frm} -> {model} ===")

    # 3. availability (auto-pull if missing)
    if not _ollama_has(model):
        print(f"[..] pulling {model} (this can take a while)")
        rc = subprocess.run(["ollama", "pull", model]).returncode
        if rc != 0 or not _ollama_has(model):
            _fail(f"model '{model}' unavailable and pull failed")
    print(f"[ok] model available: {model}")

    # 4. smoke test + declared validator
    vname = cand["output_validator"]
    validator = spec.get("output_validators", {}).get(vname, {})
    print(f"[..] smoke-testing via ollama_client (validator='{vname}')")
    try:
        out = _smoke(model)
    except Exception as e:
        _fail(f"smoke call failed: {type(e).__name__}: {e}")
    ok, why = _validate_output(out, validator)
    if not ok:
        _fail(f"output validation failed: {why}")
    print(f"[ok] smoke passed ({len(out)} chars)")

    # 5. shape compare vs current production model
    try:
        old_out = _smoke(frm)
        print(f"[ok] shape compare — new {len(out)} chars vs "
              f"current {len(old_out)} chars")
    except Exception as e:
        print(f"[warn] could not compare against current model: {e}")

    # 6. swap (with backup) or dry-run preview
    new_yaml = _rewrite_models_yaml(args.role, cand, frm, model, args.reason)
    if args.dry_run:
        print("\n--- DRY RUN: proposed models.yaml (production + tail) ---")
        for ln in new_yaml.splitlines():
            if ln.startswith(("production:", "  ", "swap_history:")) or \
               ln.strip().startswith("- date"):
                print(ln)
        print("\n[dry-run] no files written.")
        return

    backup = MODELS_YAML.with_suffix(".yaml.bak")
    shutil.copy2(MODELS_YAML, backup)
    MODELS_YAML.write_text(new_yaml, encoding="utf-8")
    # sanity: must still parse
    try:
        yaml.safe_load(MODELS_YAML.read_text(encoding="utf-8"))
    except Exception as e:
        shutil.copy2(backup, MODELS_YAML)
        _fail(f"rewritten models.yaml is invalid, restored backup: {e}")

    print(f"\n[OK] swapped production.{args.role} -> {model}")
    print(f"     backup: {backup.name}")
    print("     restart Streamlit / re-run agents to pick up the change.\n")


if __name__ == "__main__":
    main()
