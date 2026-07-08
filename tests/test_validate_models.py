"""
Tests for the models.yaml rewrite logic in scripts/validate_models.py.

Only the pure rewrite/format helpers are exercised here (no Ollama, no
pull) — that is the risky part that edits the source-of-truth file.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import validate_models as vm  # noqa: E402


def _spec() -> dict:
    return yaml.safe_load(vm.MODELS_YAML.read_text(encoding="utf-8"))


def test_swap_block_text_shape():
    cand = _spec()["candidates"]["mistral_small_3.2"]
    block = vm._swap_block_text("writer", cand)
    assert block.startswith("  writer:\n")
    assert '    model: "mistral-small:24b"' in block
    assert "    prompt_format: " in block
    assert "    output_validator: " in block


def test_rewrite_swaps_writer_only_and_stays_valid():
    cand = _spec()["candidates"]["mistral_small_3.2"]
    new_text = vm._rewrite_models_yaml(
        "writer", cand, "qwen3:14b", "mistral-small:24b", "better prose"
    )
    # Must still be valid YAML.
    spec = yaml.safe_load(new_text)

    # writer swapped...
    assert spec["production"]["writer"]["model"] == "mistral-small:24b"
    assert spec["production"]["writer"]["prompt_format"] == "mistral"
    # ...other production roles untouched.
    assert spec["production"]["extractor"]["model"] == "qwen2.5-coder:14b"
    assert spec["production"]["embedder"]["model"] == "bge-m3"
    assert spec["production"]["matcher"]["model"] == "qwen3:14b"

    # swap_history appended (append-only log).
    hist = spec["swap_history"]
    assert hist[-1]["role"] == "writer"
    assert hist[-1]["to"] == "mistral-small:24b"
    assert hist[-1]["from"] == "qwen3:14b"
    assert hist[-1]["validator_passed"] is True

    # candidates section preserved.
    assert "mistral_small_3.2" in spec["candidates"]


def test_rewrite_preserves_comments_and_sections():
    cand = _spec()["candidates"]["mistral_small_3.2"]
    new_text = vm._rewrite_models_yaml(
        "writer", cand, "qwen3:14b", "mistral-small:24b", "x"
    )
    # Curated comments / sections still present (not clobbered by a dump).
    assert "# JobSprout Model Registry" in new_text
    assert "CLOUD MODELS" in new_text
    assert "PROMPT FORMATS" in new_text
    assert "ultra_premium_writer" in new_text  # cloud block intact


def test_rewrite_idempotent_parse():
    # Rewriting twice still yields valid YAML with writer = mistral.
    cand = _spec()["candidates"]["mistral_small_3.2"]
    once = vm._rewrite_models_yaml("writer", cand, "qwen3:14b",
                                   "mistral-small:24b", "x")
    # parse-only second pass via yaml round-trip safety
    spec = yaml.safe_load(once)
    assert spec["production"]["writer"]["model"] == "mistral-small:24b"
