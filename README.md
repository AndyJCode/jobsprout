# JobSprout — Your Local AI Job Search Agent

A personal job-hunting assistant that runs primarily on your machine, with **optional** cloud AI for the writing that matters most. Scrapes jobs, matches them to your resume, writes tailored cover letters, pre-fills application forms, and drafts LinkedIn outreach notes.

**Three-tier AI:**
- 🆓 **Local** (Qwen 3 14B + BGE-M3) — free, runs on your RX 9070 XT, handles bulk processing
- 💼 **Claude Sonnet 4** — default for important writing (~$0.05 per cover letter)
- ⭐ **Claude Opus 4.7** — one-click "Premium" upgrade for dream jobs (~$0.25 each)

**Estimated cost:** ~$8–10/month at 30 applications/week. Hard cap configurable.

> **Note on this public repo:** this is a sanitized showcase of a personal
> project by [Andy Jiang](https://www.linkedin.com/in/andy-jiang-35591a1b8)
> (andyjiang100@gmail.com). Personal data is excluded: the owner's resume
> PDFs, applicant profile, real writing samples (`data/voice_anchors/real_samples/`),
> polished example letters, LinkedIn snapshots, and the jobs database. The
> code is complete and the test suite runs green in a fresh clone
> (personal-data tests skip). To run it end-to-end, add your own resume
> facts, writing samples, and `data/applicant_profile.json` — see the
> READMEs inside each data directory.

---

## What This Tool Does

| Task | How |
|---|---|
| Finds jobs | Scrapes public ATS APIs (Greenhouse, Lever, Ashby) + LinkedIn guest API |
| Matches to your resume | Local embedding model scores fit; local LLM does final ranking |
| Tailors your resume per job | **Claude Sonnet 4** rewrites bullets to match the JD |
| Writes cover letters | **Claude Sonnet 4** drafts in your voice; Opus 4.7 on demand |
| Fills application forms | Opens visible browser, fills everything, **stops at Submit** so you click |
| Drafts LinkedIn notes | Finds relevant people, generates 3 personalized variants under 280 chars — **you copy/paste/connect manually** |

## What This Tool Will NEVER Do

- ❌ Auto-click "Send" on any application
- ❌ Auto-connect on LinkedIn
- ❌ Log into your accounts with your password (uses your existing browser session)
- ❌ Send your data to anyone (except explicit Claude API calls you control)
- ❌ Exceed your monthly budget cap

## Safety Caps (Hard-Coded)

- Max **5 applications/day**, **30/week**
- Max **15 LinkedIn connection notes/day**, **75/week**
- **No duplicate applications to the same job** (multiple different roles at one company allowed)
- **Quality checklist** required before each Submit
- All caps enforced in code, not user-tunable in the UI

---

## Current Status — Phases 1 & 2 Complete ✅

Running in **local-only mode** (no `ANTHROPIC_API_KEY` set): every model
call runs locally on Ollama. Cloud tiers (Sonnet/Opus) stay configured but
dormant until a key is added — no behaviour change required.

**Built and working:**

| Area | What |
|---|---|
| Hybrid router | `ask_ai()` — local/cloud picker, registry-driven, always-local fallback |
| Scrapers | Greenhouse, Lever, Ashby (public APIs) + LinkedIn guest, unified runner |
| Job DB | SQLite `jobs` table — **1,200+ real jobs** scraped, deduped |
| Resume parsing | 5 resumes → structured facets |
| GitHub + LinkedIn | repo READMEs ingested; profile self-sync (manual fallback) |
| Voice corpus | real samples + polished examples in Qdrant (kept separate) |
| Matching | cheap embedding shortlist → local LLM scoring on the top-K |
| Resume selector | decision tree picks 1 of 5 resumes + archetype per job |
| Anti-hallucination | numeric validator rejects invented metrics |
| Pipeline | LangGraph `scrape → score → extract → persist`, SQLite-checkpointed |
| Dashboard | Streamlit — sorted job feed, review flags, budget meter, caps |
| **Cover letters (P2)** | Voice-matched, archetype-driven, **always local**; real samples as few-shots |
| **Quality gate (P2)** | Blocks anti-patterns, enforces length/voice, regenerates ≤2× |
| **Numeric gate (P2)** | Every number must trace to repo/resume facts (live-verified) |
| **Resume tailoring (P2)** | Per-JD bullet rewrite, numeric-safe |
| **DOCX render (P2)** | Cover letter + tailored resume → `data/applications/` |
| **Generate page (P2)** | Streamlit page: job → letter + side-by-side resume diff + download |
| Premium ⭐ (P2) | Opus polish path code-complete but **dormant + hidden** (local-only) |
| Tests | **119 passing** (every non-UI module) |

**Not yet (later phases):** application form-fill (P3), LinkedIn
outreach (P4). Premium ⭐ activates automatically if an API key is added.

### Run it

```
uv run python scripts/demo_phase1.py       # fast status report
uv run python pipeline.py                  # full nightly scrape+score+extract
uv run streamlit run ui/app.py             # dashboard + Generate Documents page
uv run pytest                              # the 119-test suite
```

> Phase 2 generation is local-model-bound: a cover letter is ~6 min and a
> tailored resume ~3 min on this hardware. The Generate page does one
> attempt and shows the quality report; click again to regenerate.

> Note on speed: local JD extraction is ~minutes/job on this hardware, so
> the pipeline is a background batch and extraction only runs on the
> embedding-shortlisted jobs (never the whole backlog).

---

## Before You Start — One-Time Setup (~30 min)

### 1. Install Ollama
- Download from https://ollama.com/download/windows
- Run installer

### 2. Pull the AI models
After Ollama installs, paste in PowerShell (one at a time):
```
ollama pull qwen3:14b
ollama pull qwen2.5-coder:14b
ollama pull bge-m3
```
Downloads ~25GB total. Takes 10–30 min.

### 3. Install Docker Desktop
- https://www.docker.com/products/docker-desktop/
- Install, restart if asked, launch once so it's running

### 4. Install Python 3.12 + uv
- Python: https://www.python.org/downloads/ (check "Add to PATH")
- Then: `pip install uv`

### 5. Get an Anthropic API key (optional but recommended)
- Sign up at https://console.anthropic.com
- Create an API key (30 sec)
- You'll paste it into `.env` later
- **If you skip this:** tool works fully in local-only mode

---

## Running JobSprout

After setup is done, Claude Code will run these. You watch.

```
cd jobsprout
uv sync                                    # installs Python packages
uv run python scripts/setup_qdrant.py      # starts vector DB
uv run python scripts/healthcheck.py       # verifies everything
uv run streamlit run ui/app.py             # opens dashboard
```

---

## How You Use It Day-to-Day

1. Open the dashboard
2. Today's job feed loads, sorted by fit to your resume
3. Click a job → tool generates tailored resume + cover letter (~30 sec via Sonnet)
4. Click "Apply" → tool opens a browser tab with the form pre-filled
5. Review, complete quality checklist, click Submit
6. Click "Find people at this company" → 3–5 LinkedIn profiles with draft notes
7. Copy a note, open the profile yourself, click Connect, paste, send

That's it. The tool does the boring parts. You stay in control.

---

## Your Data Stays Yours

Everything in `data/`:
- `resumes/` — your master files
- `jobs/` — scraped job cache
- `applications/` — generated docs + audit logs
- `jobsprout.db` — SQLite database with all state

Cloud calls (when API key is configured) go directly to Anthropic. Anthropic doesn't train on API data. Nothing else leaves your machine.

---

## Budget Control

The UI sidebar shows real-time cloud spending:
```
This month: $3.42 / $10.00 budget
█████████░░░░░░░░░░░░░░  34%

  Sonnet 4:  $2.18  (45 calls)
  Opus 4.7:  $1.24  (5 calls)
```

- **Default cap:** $10/month
- **At 80%:** Warning banner
- **At 100%:** Auto-switches to local-only until the 1st
- **Adjust anytime:** Edit `MONTHLY_BUDGET_USD` in `.env`
- **Go fully free:** Flip the "Local only" toggle in the UI sidebar

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "Ollama not responding" | Open Ollama Desktop, check `ollama list` |
| "Qdrant connection refused" | Open Docker Desktop |
| "AMD GPU not used" | See `docs/amd_rocm_setup.md` for RX 9070 XT (gfx1201) |
| "Anthropic API error" | Check API key in `.env`, check budget hasn't hit cap |
| Anything else | Tell Claude Code; it'll diagnose and fix |
