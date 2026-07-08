# MODEL_SWAPPING.md — How to Switch AI Models in JobSprout

This guide is for Andy. Use it whenever you want to:
- Try a newer model (e.g., Qwen 3.5 instead of Qwen 3)
- Test a smaller/faster model
- Swap to a different family entirely (Llama, Mistral, Gemma)
- Roll back if a new model doesn't work as well

**Time to swap a model: ~5 minutes if it's in the candidates list, ~15 minutes if it's brand new.**

---

## The Three Files That Matter

| File | What It Holds |
|---|---|
| `data/models.yaml` | All model assignments — the single source of truth |
| `scripts/validate_models.py` | The swap validator + smoke tester |
| `scripts/list_models.py` | Lists what's installed, what's current, what's available to swap to |

That's it. No code changes anywhere else when you swap.

---

## Workflow 1: Swap to a Model Already in the Candidates List

The fastest path. Use this when JobSprout's `data/models.yaml` already lists the candidate.

### Step 1: See what's available
```
uv run python scripts/list_models.py
```

Output:
```
CURRENT PRODUCTION MODELS:
  writer:     qwen3:14b           ✓ loaded, 45 tok/s avg
  extractor:  qwen2.5-coder:14b   ✓ loaded, 52 tok/s avg
  embedder:   bge-m3              ✓ loaded
  matcher:    qwen3:14b           ✓ loaded (shared with writer)

CANDIDATES READY TO SWAP IN:
  qwen3.5_14b      [writer, matcher]   not pulled
  qwen3_32b        [writer]            not pulled (needs CPU offload)
  gpt_oss_20b      [writer, matcher]   not pulled
  llama4_scout     [writer, matcher]   not pulled
  mistral_small    [writer]            not pulled
  phi4_14b         [extractor]         not pulled
  nomic_embed_v2   [embedder]          not pulled
```

### Step 2: Edit `data/models.yaml`

Find the production block for the role you want to swap (e.g., `writer:`).

Replace its contents with the candidate's block:

```yaml
# BEFORE
production:
  writer:
    model: "qwen3:14b"
    runtime: "ollama"
    ...

# AFTER
production:
  writer:
    model: "qwen3.5:14b"           # ← changed
    runtime: "ollama"
    context_window: 32768
    quantization: "Q4_K_M"
    vram_required_gb: 10
    prompt_format: "qwen"
    output_validator: "default"
    notes: "Swapped from qwen3:14b on 2026-06-01"
```

### Step 3: Run the validator
```
uv run python scripts/validate_models.py
```

The validator:
1. Detects you changed the `writer` role
2. Checks if `qwen3.5:14b` is pulled — if not, auto-pulls it (`ollama pull qwen3.5:14b`)
3. Runs a smoke test: a sample cover letter generation against your voice anchors
4. Compares output against the previous model on the same input
5. Logs the swap to `swap_history` in models.yaml
6. Prints PASS or FAIL

If FAIL: validator restores the previous model automatically and prints what went wrong.

### Step 4: Restart Streamlit
```
uv run streamlit run ui/app.py
```

Done. The new model is now serving cover letters.

---

## Workflow 2: Add a Brand-New Model Not in the Candidates List

When a brand-new model drops (e.g., "Qwen 5" hypothetically), you'll need to add it to the candidates section first.

### Step 1: Pull it
```
ollama pull qwen5:14b
```

### Step 2: Add it to `data/models.yaml` under `candidates:`
```yaml
candidates:
  qwen5_14b:
    model: "qwen5:14b"
    runtime: "ollama"
    context_window: 32768           # check the model's HuggingFace page
    quantization: "Q4_K_M"
    vram_required_gb: 11             # rough estimate
    prompt_format: "qwen"            # most Qwen-family models share this
    output_validator: "default"
    suitable_for: ["writer", "matcher"]
    notes: "Added 2026-08-01 for testing."
```

### Step 3: Test it before swapping into production
```
uv run python scripts/test_candidate.py qwen5_14b writer
```

This runs the model against your test voice samples and shows the output side-by-side with the current production model. You see:
- Output quality (your eyes)
- Speed (tokens/sec)
- Voice match score (cosine similarity vs real_samples)
- Numeric validator pass/fail rate over 10 sample JDs

### Step 4: If you like it, swap as in Workflow 1.

---

## Workflow 3: Roll Back After a Bad Swap

If a new model produces worse output and you want to revert:

```
uv run python scripts/rollback_model.py writer
```

The script:
1. Reads `swap_history` in models.yaml
2. Finds the previous writer model
3. Restores it as production
4. Confirms the rollback
5. Restart Streamlit

You can also manually edit models.yaml back to the old config.

---

## Workflow 4: A/B Test Two Models in Parallel (Shadow Mode)

When you're not sure if a new model is better, run both:

```yaml
production:
  writer:
    model: "qwen3:14b"
    shadow_model: "qwen3.5:14b"     # ← added
    shadow_log_path: "data/shadow_logs/writer_shadow.jsonl"
    ...
```

Now JobSprout:
- Generates each cover letter with BOTH models
- Shows you the production model's output (current behavior)
- Silently logs the shadow model's output to a JSONL file
- After 10–20 applications, run `scripts/compare_shadow.py` to see side-by-side stats

Cost: roughly 2x local GPU time. No money cost since both are local.

When you've decided, remove the `shadow_model:` line.

---

## What to Watch For When Swapping

### Voice quality regression
The single most important check. After any writer swap:
1. Generate 3 sample cover letters across different archetypes (TECH_DATA, FINANCE_RESEARCH, AI_ML_ENGINEER)
2. Read them
3. Ask: "Does this still sound like me?"
4. If no → roll back

The voice validator catches obvious failures (em-dashes, AI metaphors, blocked phrases) but it can't catch subtle drift. Your eyes are the final test.

### Speed regression
A model that's 2x slower might still be worth it if quality is meaningfully better. But know what you're trading:
- Qwen 3 14B Q4: ~45 tok/s on RX 9070 XT
- Qwen 3 32B Q4 (CPU offload): ~6–10 tok/s
- gpt-oss 20B: ~90–130 tok/s

At 30 cover letters/week, a 5x speed difference is 30 minutes vs 2.5 hours of weekly generation.

### VRAM overflow
If a new model's `vram_required_gb` exceeds 16:
- Ollama will offload to CPU automatically (slow but works)
- You can quantize lower (Q4 → Q3) at quality cost
- Or pick a different model

### Prompt format mismatch
If you swap to a model with a different `prompt_format`, the registry's prompt builder handles the conversion. But if a brand-new format appears (e.g., "Llama 5 uses XML tags now"), you'll need to add a new entry in the `prompt_formats:` section of models.yaml. The validator will tell you if it can't find the format.

---

## Common Swap Scenarios

| Situation | Swap |
|---|---|
| New Qwen version drops | `writer: qwen3.5:14b → qwenX:14b` |
| Cover letters feel robotic | Try `mistral-small:24b` for writer |
| Extractor JSON is inconsistent | Swap extractor to `phi4:14b` |
| You bought an NVIDIA GPU later | All models work the same, just faster |
| Bought a Mac mini for offloading | Can run a second Ollama instance and split roles |
| Local Qwen quality is just okay | This is when you add the Anthropic API key — see MODEL_ROUTING.md |

---

## Don't Touch These Without Asking Claude Code

| Field | Why |
|---|---|
| `prompt_format` | Mismatched format = garbage output |
| `output_validator` | Defines what counts as a valid response |
| `embedding_dim` | Changing this requires re-embedding ALL stored vectors |

If you need to change one of those, ask Claude Code to do it — it handles the migration safely.

---

## TL;DR

To swap a model:

1. `uv run python scripts/list_models.py` → see what's available
2. Edit one block in `data/models.yaml`
3. `uv run python scripts/validate_models.py` → auto-pulls + tests
4. Restart Streamlit

The system is designed so this works as cleanly in 2026 as it will in 2030. New models will keep coming; the registry pattern means you'll never have to refactor.
