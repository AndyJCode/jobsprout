# JobSprout — Local AI Job Search Agent

## Project Goal
Build a personal, hybrid-AI job search agent that:
1. Scrapes jobs from public ATS APIs (Greenhouse, Lever, Ashby) + LinkedIn guest API
2. Matches jobs to the user's resume using local embeddings
3. Generates tailored resumes + cover letters **in the user's authentic voice** (with optional Premium polish)
4. Pre-fills application forms via Playwright with a VISIBLE browser — user clicks Submit
5. Recommends LinkedIn people + drafts personalized notes for the user to copy/paste manually

Personal use only. Not multi-tenant, not deployed remotely.

## Owner Profile
- Andy Jiang — NYC, BA Economics from Queens College CUNY (SEEK alum), TripleTen AI/ML bootcamp completed Apr 2026 (May 2025 – Apr 2026)
- LinkedIn: linkedin.com/in/andy-jiang-35591a1b8
- GitHub: github.com/AndyJCode
- Two primary resume targets: Data Analyst, AI/ML Engineer (+ Business Analyst as primary backup; Finance and Hybrid as situational backups)
- Spectator mode — watches the build, does not write code

## Hardware
- AMD Ryzen 9 7950X3D, 128GB RAM
- AMD Radeon RX 9070 XT 16GB VRAM (gfx1201, RDNA 4)
- ~13TB free storage
- Confirm OS with user before assuming (Windows vs. Ubuntu)

## Tech Stack (PINNED)
- **Python**: 3.12
- **Local LLM runtime**: Ollama at `http://localhost:11434/v1`
- **Cloud LLM**: Anthropic Claude SDK
- **Model assignments**: ALL models referenced via `data/models.yaml` registry — NEVER hardcoded
  - Initial production: `qwen3:14b` (writer + matcher), `qwen2.5-coder:14b` (extractor), `bge-m3` (embedder)
  - Cloud models stay configured but disabled while `ANTHROPIC_API_KEY` is unset
- **Agent framework**: LangGraph + Pydantic AI
- **Vector store**: Qdrant (Docker)
- **Relational store**: SQLite at `data/jobsprout.db`
- **Browser automation**: Playwright, **visible browser only**
- **UI**: Streamlit (Phases 1–4)
- **Credentials**: OS keychain via `keyring`; API keys in `.env` (gitignored)

## Model Registry Pattern (CRITICAL)

Every agent that uses an LLM reads its model assignment from `data/models.yaml` via the model registry module (`agents/router/model_registry.py`). NEVER hardcode model names like `"qwen3:14b"` in agent code.

This means:
- Andy can swap any model by editing one block in `data/models.yaml`
- A validation script (`scripts/validate_models.py`) handles the swap safely
- Per-model prompt formats, context windows, and output validators are declared in the registry
- See `MODEL_SWAPPING.md` for the full workflow

When writing any agent code:
- ✅ `model_config = registry.get("writer")` then `model_config.model`
- ❌ `client.chat(model="qwen3:14b", ...)`

When adding a new task type (e.g., a new agent that needs an LLM):
1. Add the role to `data/models.yaml` under `production:`
2. Reference it via `registry.get("new_role_name")` in the agent
3. Add the role to the candidates allowed-list so it can be swapped later

## Voice Architecture — Critical to Get Right

**Andy's voice has two distinct modes. Do NOT collapse them.**

### Default Voice (Real Andy)
- Source: `data/voice_anchors/real_samples/` (Andy's actual unassisted writing)
- Style: reflective essay mode, 22–28 word sentences, "I believe" openers, warm and earnest, no em-dashes, no metaphors
- Generator: **Local Qwen 3 14B** (free, runs on user's GPU)
- This is the default for every cover letter, every LinkedIn note, every application answer

### Premium ⭐ (Polished Andy)
- Source: `data/voice_anchors/polished_examples/` (8 AI-generated cover letters, used as style ceiling)
- Style: tightened version of Real Andy — preserves vocabulary and structure, polishes redundancy and transitions
- Generator: **Claude Opus 4.7** (paid, user-triggered per application)
- Used only when user clicks Premium ⭐ on a dream-job application

**Hard rule:** Premium mode polishes Default mode's draft. It does not generate from scratch. Polish must preserve Andy's authentic vocabulary ("I believe", "I am passionate", "I am eager"). See VOICE_FINGERPRINT.md.

## Reading Order for Claude Code (Read These First)

1. **CLAUDE.md** (this file) — project goal and rules
2. **VOICE_FINGERPRINT.md** — Andy's authentic voice (default mode) + Premium polish rules
3. **RESUME_SELECTION_RULES.md** — which of 5 resumes to attach per job
4. **COVER_LETTER_ARCHETYPES.md** — 6 archetype templates by industry
5. **MODEL_ROUTING.md** — hybrid router architecture
6. **MODEL_SWAPPING.md** — how to swap models via registry (Andy can do this himself anytime)
7. **data/models.yaml** — the model registry (single source of truth for all model assignments)
8. **SPECTATOR_MODE.md** — how to communicate with Andy as he watches
9. **PHASE_1_PLAN.md** — first phase, 19+ sub-steps

## Hard Rules — Do NOT Violate

### Voice Integrity
1. **Default mode generates in Real Andy's voice**, sourced from `data/voice_anchors/real_samples/`.
2. **Premium mode polishes** but never replaces authentic vocabulary or rebuilds structure.
3. **The 8 AI cover letters are NOT the source of Andy's voice.** They are polish references only. Never use them as few-shot examples for default-mode generation.
4. **Numeric metrics must come from `repo_facts/` or `resume_facts/`.** Inventing a number triggers automatic rewrite.

### Model Registry Integrity
4a. **ALL model assignments come from `data/models.yaml`** via the model registry module. NEVER hardcode model names in agent code.
4b. **Adding a new agent that needs an LLM** requires adding its role to the production section of models.yaml first.
4c. **Swapping a model** requires running `scripts/validate_models.py` — never edit models.yaml and skip validation.
4d. **The `prompt_format` and `output_validator` fields** in models.yaml are NOT optional — every model must declare both.

### Spam & Account Safety Caps (HARD-CODED)
5. Max **5 applications/day**, **30/week**
6. Max **15 LinkedIn connection notes/day**, **75/week**
7. **No duplicate applications to the same job.** Multiple different roles at the same company are allowed.
8. **Identical content blocked** — hash every cover letter, note, and free-text answer before saving
9. **3-second minimum** between same-source ATS requests
10. **50 LinkedIn profile views/day max** via guest API

### Quality Gates (User Must Confirm)
Before Submit on any application, UI shows checklist:
- [ ] I read the cover letter end-to-end
- [ ] I personalized at least one sentence beyond what the AI wrote
- [ ] I'm not re-applying to a job posting I've already applied to
- [ ] Correct resume variant selected
- [ ] Generated letter sounds like me (default mode) OR I clicked Premium ⭐ intentionally

Before drafting any LinkedIn note:
- [ ] I'd actually want to know this person professionally
- [ ] Their role is relevant
- [ ] My LinkedIn profile is presentable

### Automation Boundaries
11. **No auto-clicks on LinkedIn.** Tool drafts and recommends; user clicks.
12. **AI fills, user clicks Submit.** Every ATS form ends at a review screen.
13. **No headless mode** for any flow using the user's logged-in accounts. `headless=False` always.
14. **No real credentials in code or git.** `keyring` for everything.
15. **No data leaves the machine** except explicit Claude API calls.

## Spectator Mode — How to Communicate

See `SPECTATOR_MODE.md`. Highlights:
- Two-beat rhythm: announce then act
- Small files, one logical change per message
- Plain-English comments in all non-trivial blocks
- Pause before: installing software, network actions, opening browsers, using real accounts
- End each work block with `✓ DONE / → NEXT / ? CHECK`
- Phase checkpoints are hard stops — wait for explicit "go"

## Project Structure

```
jobsprout/
├── CLAUDE.md
├── VOICE_FINGERPRINT.md          # Real Andy voice + Premium polish rules
├── RESUME_SELECTION_RULES.md     # decision tree for the 5 resumes
├── COVER_LETTER_ARCHETYPES.md    # 6 archetype templates
├── MODEL_ROUTING.md              # hybrid router
├── SPECTATOR_MODE.md             # narration protocol
├── KICKOFF.md                    # day-one prompt
├── PHASE_1_PLAN.md
├── README.md                     # user-facing setup
├── STARTER_PACKAGE_TOUR.md
├── pyproject.toml                # Claude Code creates in step 1.1
├── .env.example
├── .gitignore
├── agents/
│   ├── router/                   # hybrid cloud-vs-local picker
│   ├── scout/                    # job scrapers
│   ├── extractor/                # JD → JSON (always local)
│   ├── matcher/                  # resume facets + scoring (always local)
│   ├── writer/                   # voice-aware cover letter + resume rewriter
│   ├── applier/                  # Playwright form-fill
│   └── outreach/                 # LinkedIn people + notes
├── data/
│   ├── resumes/                  # 5 resume DOCX/PDFs
│   ├── jobs/                     # scraped JD cache
│   ├── applications/             # generated docs + audit
│   ├── voice_anchors/
│   │   ├── real_samples/         # Andy's unassisted writing (DEFAULT voice source)
│   │   ├── polished_examples/    # 8 AI cover letters (PREMIUM polish reference only)
│   │   ├── linkedin_current.json # weekly self-sync snapshot
│   │   └── system_constraints.md # numeric anti-hallucination rules
│   ├── repo_facts/               # GitHub README extracts (nightly cron)
│   ├── target_companies.json
│   └── jobsprout.db
├── recipes/                      # per-ATS Playwright patterns
├── ui/                           # Streamlit
├── tests/
└── scripts/
```

## Build Phases

**Phase 1 — Scrape + Match MVP + Voice Foundation** (~12–18 hrs)
- Hybrid router built first
- 3 ATS scrapers + LinkedIn guest API
- Resume parsing + GitHub README ingestion + LinkedIn self-sync
- Voice anchor system (real_samples + polished_examples separation)
- Match scoring + Streamlit dashboard
- Cloud budget meter + Local-only toggle

**Phase 2 — Tailored Document Generation** (~8–10 hrs)
- Default-mode cover letter generator (Local Qwen 3) using Real Andy voice
- Numeric validator (rejects invented metrics)
- Premium ⭐ button (Claude Opus 4.7) using polished_examples as style ceiling
- Resume bullet tailoring per JD
- DOCX renderer for tailored resume + cover letter
- Side-by-side diff UI

**Phase 3 — Semi-Auto Apply** (~12–15 hrs)
- Playwright visible-browser form-fill (Greenhouse, Lever, Ashby)
- Quality checklist gates Submit button
- Workday: pre-fill to review, hand off

**Phase 4 — LinkedIn Outreach (Manual-Click)** (~6–8 hrs)
- People discovery at matched companies (own logged-in session, weekly cap)
- 3 personalized note variants under 280 chars per target
- Manual copy-paste-connect workflow

**Phase 5 — Polish (optional)**
- Better UI, response-rate analytics
- Optional Next.js front-end

## Style and Quality
- Type hints + Pydantic models at module boundaries
- Pytest tests for every non-UI module
- No global state — pass dependencies explicitly
- `structlog` for logging (INFO for network/LLM, DEBUG for the rest)
- Never silently swallow exceptions
- Every cloud call logged to `cloud_usage` table

## When in Doubt
Ask Andy. A 30-second clarification beats 30 minutes of wrong work.
