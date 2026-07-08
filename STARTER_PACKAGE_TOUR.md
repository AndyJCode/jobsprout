# What's in This Starter Package (v3 — Final)

A complete project skeleton for Claude Code to read on day one. This v3 incorporates:
- Your real writing voice (3 unassisted samples)
- 5 resume variants with deterministic selection rules
- 6 cover-letter archetypes (TECH_DATA, FINANCE_RESEARCH, PUBLIC_SECTOR, HEALTHCARE_ANALYTICS, SURVEILLANCE_COMPLIANCE, AI_ML_ENGINEER)
- 56 target companies across 6 industry buckets
- GitHub README ingestion (from AndyJCode)
- LinkedIn self-sync (your own profile, weekly)
- Three-tier model router (Local Qwen 3 → Sonnet 4 → Opus 4.7)
- $10/month budget cap with auto-fallback to local
- Hard caps: 5 apps/day, 30/week, 15 LinkedIn notes/day, no duplicate same-job applications

## Files Claude Code Reads First (in order)

| # | File | Purpose |
|---|---|---|
| 1 | **KICKOFF.md** | The prompt you paste into Claude Code on day one |
| 2 | **CLAUDE.md** | Master project rules + voice architecture |
| 3 | **VOICE_FINGERPRINT.md** | Default voice (Real Andy) + Premium polish rules |
| 4 | **RESUME_SELECTION_RULES.md** | Decision tree for the 5 resumes |
| 5 | **COVER_LETTER_ARCHETYPES.md** | 6 archetype templates |
| 6 | **MODEL_ROUTING.md** | Hybrid router (local + Sonnet 4 + Opus 4.7) |
| 7 | **SPECTATOR_MODE.md** | How Claude Code communicates with you |
| 8 | **PHASE_1_PLAN.md** | 19 sub-steps for first phase |

## Files You Configure

| File | What You Do |
|---|---|
| **data/target_companies.json** | Edit anytime to add/remove companies (already seeded with 56) |
| **.env.example → .env** | Copy when Claude Code prompts; paste your Anthropic API key |

## Voice Anchors (Already Loaded)

| Folder | Contents | Used When |
|---|---|---|
| `data/voice_anchors/real_samples/` | 3 unassisted writing samples | **DEFAULT** mode — every generation |
| `data/voice_anchors/polished_examples/` | (drop your 8 AI cover letters here) | **PREMIUM ⭐** mode — manual upgrade only |
| `data/voice_anchors/system_constraints.md` | Anti-hallucination + voice rules | Every writer call |

## What You Need to Add Yourself

Before Claude Code starts Phase 1, drop these into `data/`:

| Where | What |
|---|---|
| `data/resumes/` | All 5 resume PDFs (Data Analyst, AI Engineer, Business Analyst, Finance, Hybrid) |
| `data/voice_anchors/polished_examples/` | The 8 AI cover letters as `.md` files (for Premium polish reference) |

Folders Claude Code will fill:

| Folder | Filled by |
|---|---|
| `agents/router/`, `agents/scout/`, `agents/extractor/`, `agents/matcher/`, `agents/writer/`, `agents/applier/`, `agents/outreach/` | Phase 1–4 code |
| `data/repo_facts/` | Nightly GitHub README ingestion |
| `data/jobs/` | Daily scraped JD cache |
| `data/applications/` | Per-job generated docs + audit log |
| `recipes/` | Per-ATS Playwright field maps |
| `ui/` | Streamlit dashboard |
| `tests/` | Pytest |
| `scripts/` | Setup, healthcheck, demo CLIs |

## Your Day-One Workflow

1. **Drop your 5 resume PDFs** into `data/resumes/`
2. **Get your Anthropic API key** at https://console.anthropic.com
3. **Open a terminal** in this `jobsprout` folder and type `claude`
4. **Paste the prompt from KICKOFF.md** as your first message
5. **Watch.** Claude Code reads everything, checks your environment, asks for your API key, and waits.

## Quick Reference — What Each Phase Produces

| Phase | Time | Outcome |
|---|---|---|
| 1 | 12–18 hrs | Dashboard showing matched jobs from 3 ATSs, scored against your resume, with auto-selected resume variant per job |
| 2 | 8–10 hrs | Tailored cover letter + resume DOCX per job, in your real voice, with Premium ⭐ option |
| 3 | 12–15 hrs | Playwright pre-fills application forms, you click Submit (with quality checklist) |
| 4 | 6–8 hrs | LinkedIn people surfaced at target companies + 3 personalized note drafts each, you copy/paste/connect |
| 5 | optional | Polished UI, analytics, optional Next.js front-end |

## Cost Projection

At your target pace (30 apps/week, ~15 LinkedIn notes/week):

| Activity | Volume/mo | Model | Cost |
|---|---|---|---|
| Cover letter generation (default) | 120 | Local Qwen 3 | $0 |
| Cover letter Premium polish | 15 | Opus 4.7 | ~$0.68 |
| Resume bullet rewrites | 120 | Local Qwen 3 | $0 |
| LinkedIn notes | 60 | Local Qwen 3 | $0 |
| JD parsing, matching, embeddings | thousands | Local | $0 |
| GitHub ingestion + LinkedIn sync | nightly + weekly | Local | $0 |
| **Total estimated** | | | **~$1–3/month** |

You have $7–9/month of headroom under the $10 cap. Even occasional Opus use stays comfortable.

## Welcome to the Spectator Seat

When you're ready, open Claude Code in this directory and paste the KICKOFF.md prompt. Then watch.
