# KICKOFF.md — Paste This Into Claude Code on Day One

Open Claude Code in this directory. Then paste the message below:

---

```
Hi. I'm Andy, the project owner. I'm here to spectate this build, not write code myself. Please read the following files in order before doing anything else, then check in with me:

1. CLAUDE.md — project goal, tech stack, voice architecture, hard rules
2. VOICE_FINGERPRINT.md — Andy's authentic voice (Default mode) and Premium polish rules
3. RESUME_SELECTION_RULES.md — decision tree for the 5 resume variants
4. COVER_LETTER_ARCHETYPES.md — 6 archetype templates by industry
5. MODEL_ROUTING.md — three-tier hybrid router (local + Sonnet 4 + Opus 4.7)
6. MODEL_SWAPPING.md — how I swap models via the registry pattern
7. data/models.yaml — the model registry (single source of truth for model assignments)
8. SPECTATOR_MODE.md — how to communicate with me as I watch
9. PHASE_1_PLAN.md — what we're building first

Also read these voice anchors:
- data/voice_anchors/real_samples/01_queens_college_reflection.md
- data/voice_anchors/real_samples/02_ethics_essay.md
- data/voice_anchors/real_samples/03_amazon_analysis.md
- data/voice_anchors/system_constraints.md

IMPORTANT CONFIGURATION CHOICES (already decided — do not ask me about these):

(1) LOCAL-ONLY MODE: I'm NOT adding an Anthropic API key. Everything runs on my local hardware via Ollama. Set ANTHROPIC_API_KEY blank in .env. The Premium ⭐ button should be hidden in the UI. All cover letters, LinkedIn notes, and application answers must generate via the Local writer model (currently qwen3:14b per the registry) in Default mode using data/voice_anchors/real_samples/ as the few-shot voice source.

(2) MODEL REGISTRY PATTERN: Every agent that calls an LLM must read its model assignment from data/models.yaml via a model registry module (agents/router/model_registry.py). NEVER hardcode model names like "qwen3:14b" in agent code. This is non-negotiable — I want to be able to swap any model in the future by editing one YAML block and running a validator script, without touching code.

If I want to add the API key later, that's a future change — for now, assume zero cloud calls and build accordingly. The cloud models stay defined in the registry but stay dormant while ANTHROPIC_API_KEY is unset.

After reading all the project files, do NOT start coding yet. Instead:

1. Confirm in 5-6 sentences that you understand the project, INCLUDING:
   - The voice architecture (Default = Real Andy from real_samples; Premium disabled because no API key)
   - That this is fully local-only — no Anthropic API calls at any point
   - The model registry pattern — every LLM call goes through agents/router/model_registry.py reading data/models.yaml
2. Tell me which operating system you'll assume (ask if unsure — Windows or Ubuntu)
3. Run an environment check: do I have Python 3.12, Ollama, Docker, uv installed? Are the 3 models pulled (qwen3:14b, qwen2.5-coder:14b, bge-m3 — these are the current production models per the registry)? Is Qdrant reachable?
4. Confirm which files I need to drop in myself before you can proceed:
   - 5 resume PDFs in data/resumes/
   - 8 AI cover letters as .md files in data/voice_anchors/polished_examples/ (kept for future reference)
5. Wait for my "go ahead" before starting Phase 1.0 (the hybrid router + model registry — build both together, since the router depends on the registry)

I want to learn by watching. Please follow the two-beat rhythm from SPECTATOR_MODE.md: tell me what you're going to do, then do it, then briefly confirm what happened. Small steps. No 500-line file dumps. Plain-English comments in every non-trivial code block.

Critical rules:
- Voice rule: Default mode must use ONLY data/voice_anchors/real_samples/ as few-shot examples — never the polished_examples/. The router code must still support Premium mode (so I can enable it later) but the UI should hide the Premium button while the API key is unset.
- Model rule: Every LLM call goes through the model registry. If you find yourself typing a model name like "qwen3:14b" in agent code, stop — that's a violation. Use registry.get("role_name") instead.

Let's begin.
```

---

## Tips for You

- **Interrupt anytime** by typing — Claude Code stops and responds.
- **Common phrases:**
  - "next" / "keep going" → continue
  - "wait, why?" → ask for explanation
  - "show me the file" → see what was just written
  - "I installed it" → after you do something on your end
- **Take breaks.** Phases have natural stopping points.

## Pre-Day-One Setup Checklist

Before pasting the KICKOFF prompt:

1. ✅ Install Ollama (https://ollama.com/download)
2. ✅ Pull 3 models: `ollama pull qwen3:14b`, `ollama pull qwen2.5-coder:14b`, `ollama pull bge-m3`
3. ✅ Install Docker Desktop (https://www.docker.com/products/docker-desktop/)
4. ✅ Install Python 3.12 + uv (`pip install uv`)
5. ✅ Drop 5 resume PDFs into `data/resumes/`
6. ✅ Optional: drop 8 AI cover letters as `.md` files into `data/voice_anchors/polished_examples/`

If anything's missing when you paste the prompt, Claude Code detects it and walks you through.

## Swapping Models Later (After Build Is Done)

Once JobSprout is running, you can swap any model anytime without writing code:

```
uv run python scripts/list_models.py       # see what's available
# Edit one block in data/models.yaml
uv run python scripts/validate_models.py   # auto-pulls + tests + swaps
```

See `MODEL_SWAPPING.md` for the full guide.

## If You Decide to Add the API Key Later

Anywhere down the line — Phase 2, Phase 4, six months from now — you can enable Premium ⭐ in two steps:

1. Sign up at https://console.anthropic.com (you'll get $5 free credits)
2. Paste your API key into `.env` line `ANTHROPIC_API_KEY=sk-ant-...`

JobSprout auto-detects the key and the Premium ⭐ button appears in the UI. No code changes needed.

For now: **stay local, stay free, stay swappable.**
