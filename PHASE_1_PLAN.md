# Phase 1 — Scrape + Match MVP + Voice Foundation

**Goal:** By end of Phase 1, Andy runs one command and sees today's matched jobs sorted by fit to his resumes. The hybrid router works, voice anchors are loaded, GitHub READMEs are ingested, LinkedIn self-sync runs.

**Estimated time with Claude Code:** 12–18 hours over multiple sittings.

## Definition of Done

Andy runs:
```
uv run streamlit run ui/app.py
```
And sees:
- A list of ≥20 real jobs scraped from Greenhouse + Lever + Ashby
- Each job: title, company, location, match score, "Why this matches" 1-liner
- Sidebar: which of 5 resumes to use (auto-selected by decision tree, override allowed), Refresh button, cloud budget meter, Local-only toggle
- Voice anchors loaded from `data/voice_anchors/real_samples/` (3 files)
- GitHub repo facts loaded from `data/repo_facts/` (5 repos)
- LinkedIn snapshot at `data/voice_anchors/linkedin_current.json` (or manual fallback)
- Anti-hallucination validator running and tested
- Daily/weekly counters visible: applications today X/5, week X/30, LinkedIn notes today X/15

## Work Breakdown — 18 Sub-Steps

### 1.0 — Hybrid Model Router (~1.5 hrs) — FOUNDATION FIRST
- `agents/router/router.py` — `ask_ai(task_type, prompt, premium=False)` function
- `agents/router/budget.py` — SQLite monthly tracker
- `agents/router/anthropic_client.py` — Sonnet 4 + Opus 4.7 wrappers
- `agents/router/ollama_client.py` — Local Qwen 3 wrapper
- `agents/router/task_types.py` — Pydantic enum of task types with default tiers
- Fallback: Premium → Sonnet → Local on any failure or budget cap
- Tests with mocked Anthropic + Ollama

**Checkpoint:** `python -c "from agents.router import ask_ai; print(ask_ai('jd_summarization', 'Hello'))"` works in all 3 modes.

### 1.1 — Project bootstrap (~30 min)
- `pyproject.toml` with deps: httpx, pydantic, pydantic-ai, langgraph, qdrant-client, streamlit, structlog, python-docx, keyring, playwright, beautifulsoup4, anthropic, python-dotenv
- `scripts/setup_qdrant.py` — start Qdrant via Docker
- `scripts/healthcheck.py` — Ollama + 3 models + Qdrant + (optional) Anthropic API
- `scripts/show_budget.py` — print current month spend

### 1.2 — SQLite schema (~30 min)
- `data/db.py` — initializes:
  - `jobs` (id, source, source_id, company, title, location, posted_at, url, raw_jd_html, parsed_jd_json, status, fit_score, match_explanation, recommended_resume, archetype, review_required, created_at)
  - `applications` (id, job_id, applied_at, resume_used, cover_letter_path, cover_letter_hash, status, callback_at)
  - `cloud_usage` (id, date, task_type, model, input_tokens, output_tokens, est_cost_usd)
  - `linkedin_targets` (id, profile_url, name, headline, company, generated_note, note_hash, status, sent_at)
  - `daily_counters` (date, applications_count, linkedin_notes_count)

### 1.3 — Voice anchor loader (~45 min) — NEW
- `agents/writer/voice_loader.py` — reads `data/voice_anchors/real_samples/*.md`
- Parses YAML frontmatter + body
- Embeds bodies with BGE-M3
- Stores in Qdrant collection `voice_anchors_real`
- Separately loads `data/voice_anchors/polished_examples/*.md` into `voice_anchors_polished` (for Premium mode only)
- Loads `data/voice_anchors/system_constraints.md` as the writer's system context

**Checkpoint:** Querying `voice_anchors_real` with a sample JD returns the 3 real samples ranked by relevance.

### 1.4 — Resume parsing (~45 min)
- `agents/matcher/resume.py` — reads 5 DOCX/PDF resumes from `data/resumes/`
- Extracts text via `python-docx` (or `pdfplumber` for PDFs)
- Splits each into facets: `{summary, skills, recent_roles, projects, education}`
- Stores in `data/resume_facts/{resume_name}.json` with extracted metrics
- Embeds facets into Qdrant collection `resume_facets`

### 1.5 — GitHub README ingestion (~45 min) — NEW
- `agents/extractor/github.py` — fetches public repos from `github.com/AndyJCode`
- For each repo, fetch `README.md` raw content
- Run structured-extraction prompt (Local Qwen Coder) → `data/repo_facts/{repo_name}.json`
- Fields: `tech_stack[]`, `key_metrics{}`, `problem_solved`, `architecture_summary`, `last_updated`
- Embed into Qdrant collection `github_repos`
- Set cron: nightly 04:00 NYC time (use OS cron / Windows Task Scheduler — Claude Code provides the setup script)
- Skip repos without README; log warning

**Checkpoint:** `cat data/repo_facts/diabetes-prediction-model.json` shows `key_metrics: {"roc_auc": 0.8551, "best_model": "XGBoost"}`.

### 1.6 — LinkedIn self-sync (~1 hr) — NEW
- `agents/scout/linkedin_self.py` — uses Playwright (visible browser) with Andy's logged-in session cookie
- Cookie storage: encrypted via `keyring` in OS keychain — never in git
- Scrapes ONLY `linkedin.com/in/andy-jiang-35591a1b8/` — no search, no other profiles
- Extracts: headline, about, current_role, education, featured_projects, skills_top10
- Stores at `data/voice_anchors/linkedin_snapshot_{YYYY-MM-DD}.json` + symlink `linkedin_current.json`
- Embeds `about` into Qdrant `voice_anchors_real` collection
- Set cron: Sunday 23:00 NYC time
- Manual fallback: accept LinkedIn data export JSON drop at `linkedin_manual_{date}.json`

**Checkpoint:** Andy logs into LinkedIn once in the Playwright window; tool saves session; later runs scrape his own profile silently.

### 1.7 — Target companies + ATS slug verification (~30 min)
- `scripts/verify_slugs.py` — hits each `https://job-boards.greenhouse.io/{slug}` from target_companies.json
- Marks any 404'd slugs `ats_unverified=true` in a copy file
- Don't auto-edit target_companies.json — write to `data/target_companies_verified.json` and let Andy review

### 1.8 — Greenhouse scraper (~1 hr)
- `agents/scout/greenhouse.py` — `fetch_jobs(company_slug)` returns `list[RawJob]`
- 3-second delay between companies
- Tests with one recorded API response fixture

### 1.9 — Lever scraper (~45 min)
- Same pattern, `agents/scout/lever.py`

### 1.10 — Ashby scraper (~45 min)
- GraphQL POST, `agents/scout/ashby.py`

### 1.11 — LinkedIn guest jobs API scraper (~1 hr)
- `agents/scout/linkedin_guest.py` — uses public guest API (no login)
- Strict rate limit: max 20 searches/day
- Stores raw HTML JDs in cache

### 1.12 — Unified scraper runner (~30 min)
- `agents/scout/run.py` — fans out to each scraper based on `target_companies.json`
- Deduplicates by `(company_normalized, title_normalized, location)`
- No company-level cooldown (applying to multiple different roles per company is allowed)
- Writes to SQLite

### 1.13 — JD extractor agent (~45 min)
- `agents/extractor/extract.py` — Pydantic AI agent using Local Qwen Coder 14B
- Cleans HTML with BeautifulSoup
- Outputs `ParsedJD`: `{required_skills, nice_to_have, years_experience, seniority, tech_stack, industry, summary}`
- Routes via `ask_ai('jd_parsing', ...)` — always local

### 1.14 — Resume selector (~30 min) — NEW
- `agents/matcher/resume_selector.py` — implements the decision tree from `RESUME_SELECTION_RULES.md`
- Inputs: parsed JD
- Outputs: `{resume_file, archetype, review_required, stretch}`
- Pure logic, no LLM call needed

### 1.15 — Matching agent (~1.5 hrs)
- `agents/matcher/score.py`
- For each job:
  - Embed JD with BGE-M3
  - Compute max cosine similarity vs facets of the SELECTED resume (not all 5)
  - For top 30 by similarity, run final LLM scoring via `ask_ai('match_scoring', ...)` — local Qwen 3
- Output: `{fit_score, explanation, top_matches, gaps}`
- Cache results; only re-score `status='new'`

### 1.16 — Numeric anti-hallucination validator (~45 min) — NEW
- `agents/writer/numeric_validator.py`
- Regex extracts every number in a generated draft
- Cross-references against retrieved `repo_facts` + `resume_facts` payload
- Returns `(passed: bool, violations: list[InvalidNumber])`
- Tests with synthetic invented-number cases

**Checkpoint:** Validator rejects a draft claiming "ROC-AUC of 0.95" when source only has 0.8551. Accepts qualitative "strong performance" framing.

### 1.17 — LangGraph pipeline (~1 hr)
- `pipeline.py` at repo root
- Nodes: `scrape → extract → select_resume → score → persist`
- SQLite checkpointing
- Entry point: `run_daily_pipeline()`

### 1.18 — Streamlit dashboard (~2 hrs)
- `ui/app.py` — single-page dashboard
- Sidebar:
  - Auto-selected resume picker (override allowed)
  - Refresh Jobs button
  - Last-run timestamp
  - Cloud budget meter: `$X.XX / $10.00 this month`
  - Local-only toggle
  - Daily/weekly counters: `Applications: X/5 today, X/30 week | LinkedIn notes: X/15 today`
- Main:
  - Job table sorted by fit_score
  - Yellow border for `review_required=true` rows
  - Each row expandable: match explanation, JD summary, "Apply" link, recommended resume, archetype
  - Phase 1 has no Apply button yet — that's Phase 3

### 1.19 — Demo script + Phase 1 wrap (~30 min)
- `scripts/demo_phase1.py` — runs end-to-end and prints summary
- Update README with current state
- Show Andy the working demo
- Wait for explicit "go" before Phase 2

## What Phase 1 Deliberately Does NOT Include

- Cover letter generation (Phase 2)
- Resume DOCX tailoring (Phase 2)
- Application submission (Phase 3)
- LinkedIn outreach (Phase 4)
- Premium ⭐ button (Phase 2)

## Spectator Note for Claude Code

19 sub-steps. The router (1.0) MUST be built first. Voice anchors (1.3) MUST be loaded before any writer-agent work. GitHub READMEs (1.5) MUST be ingested before the numeric validator (1.16) is tested.

After each sub-step:
- Brief plain-English summary
- Run the relevant test
- Show the result
- Pause for "next"

Don't batch. Andy is here to watch.
