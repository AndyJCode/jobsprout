# MODEL_ROUTING.md — Three-Tier Hybrid Architecture

JobSprout uses a **three-tier model router** that automatically picks the right AI for each task. You stay in control of cost; the system stays high quality where it matters.

## The Three Tiers

```
┌─────────────────────────────────────────────────────────┐
│  Task comes in (e.g., "polish this cover letter")       │
└──────────────────────────┬──────────────────────────────┘
                           ↓
              ┌────────────────────────┐
              │     Model Router       │
              └─┬────────┬───────────┬─┘
                ↓        ↓           ↓
        ┌──────────┐ ┌─────────┐ ┌──────────┐
        │  LOCAL   │ │ SONNET 4│ │ OPUS 4.7 │
        │ (Qwen 3) │ │ (cloud) │ │  (cloud) │
        │   free   │ │ default │ │ on-demand│
        │   fast   │ │ ~$0.05  │ │  ~$0.25  │
        │   good   │ │  great  │ │ premium  │
        └──────────┘ └─────────┘ └──────────┘
```

### Tier 1: Local (Qwen 3 14B + Qwen Coder 14B + BGE-M3)
- **Cost:** $0 — runs on your RX 9070 XT
- **Speed:** ~45–55 tokens/sec
- **Used for:** Bulk processing — JD parsing, match scoring, embeddings, first-draft generation
- **Quality:** Good. Not Claude-good, but plenty for high-volume tasks where you'd never read every output anyway

### Tier 2: Claude Sonnet 4 (default cloud)
- **Cost:** ~$0.03–0.07 per cover letter, ~$0.01 per LinkedIn note
- **Speed:** ~2–4 second responses
- **Used for:** The writing the recruiter actually reads — cover letter polish, resume bullet rewrites, LinkedIn notes, application free-text answers
- **Quality:** Excellent. Matches or beats most human writing on these tasks
- **Default tier for all cloud calls**

### Tier 3: Claude Opus 4.7 (manual on-demand)
- **Cost:** ~$0.20–0.30 per cover letter
- **Speed:** ~6–10 second responses
- **Used for:** Dream-job applications where you want the absolute best
- **Quality:** Marginally better than Sonnet on most tasks; meaningfully better on complex nuanced writing
- **Never auto-triggered** — you click a "Premium polish ⭐" button in the UI when you want it

## How the Router Decides

For every cloud-eligible task, the router checks in order:

1. **Did the user explicitly request Opus on this job?** → Use Opus 4.7
2. **Is there an Anthropic API key configured AND budget remaining?** → Use Sonnet 4
3. **Otherwise** → Use local Qwen 3

This means:
- **Without an API key:** Tool works fully, just uses local for everything
- **With API key, under budget:** Tool uses Sonnet 4 for writing, local for bulk
- **With API key, over budget:** Tool degrades to local until next month
- **On any cloud failure** (network, rate limit, API error): Tool retries once, then falls back to local

You never get stuck. You never get a surprise bill.

## Per-Task Routing Defaults

| Task | Default Tier | Why |
|---|---|---|
| Cover letter polish | **Sonnet 4** | Most-read text in the application |
| Resume bullet rewrite | **Sonnet 4** | Recruiters scan in 6 seconds |
| LinkedIn connection note | **Sonnet 4** | 280 chars where every word matters |
| Application free-text answer | **Sonnet 4** | Recruiter actually reads these |
| Cover letter first draft | **Local** | Sonnet polishes after |
| JD parsing to JSON | **Local** | Structured task, high volume |
| Match scoring | **Local** | Hundreds of jobs/day |
| JD summarization | **Local** | Bulk |
| Embeddings | **Local** | Always BGE-M3 |

## The "Premium ⭐" Button

In the Streamlit UI, every cloud-eligible action has two buttons:

```
[Generate]       ← uses Sonnet 4 (default, ~$0.05)
[Premium ⭐]      ← uses Opus 4.7 (~$0.25)
```

Use Premium when:
- Applying to a dream company (Anthropic, OpenAI, a specific firm you've researched)
- The role is unusually senior or competitive
- You feel the Sonnet output is good but not great and you want a re-shot

Don't use Premium for:
- Every application — you'd burn through budget fast
- Companies you're "fine but not excited" about
- Quick LinkedIn notes — Sonnet is plenty

## Budget Tracking

A SQLite table `cloud_usage` logs every API call:
```
date | task_type | model | input_tokens | output_tokens | est_cost_usd
```

Real-time spending visible in the UI sidebar:
```
This month: $3.42 / $10.00 budget
█████████░░░░░░░░░░░░░░  34%

  Sonnet 4:  $2.18  (45 calls)
  Opus 4.7:  $1.24  (5 calls)
```

### Budget Caps
- **Default monthly budget: $10/month** (covers ~30 apps/week with Sonnet + ~5 Opus uses)
- Adjustable in `.env`: `MONTHLY_BUDGET_USD=10`
- **At 80%:** Yellow warning banner in UI
- **At 100%:** Auto-switches to local-only; Premium button disabled until 1st of next month
- **You can manually override** by raising the cap, but the tool will warn you

## Estimated Costs at Your Target Pace

30 applications/week, ~15 LinkedIn notes/week:

| Activity | Volume/mo | Model | Est. Cost |
|---|---|---|---|
| Cover letter polish | 120 | Sonnet 4 | $3.50 |
| Resume bullet rewrites | 120 | Sonnet 4 | $2.40 |
| LinkedIn notes | 60 | Sonnet 4 | $0.50 |
| Free-text answers | ~40 | Sonnet 4 | $0.80 |
| Premium upgrades | 5 | Opus 4.7 | $1.50 |
| **Subtotal cloud** | | | **~$8.70** |
| Everything else | thousands | Local | **$0** |
| **Total** | | | **~$8.70/month** |

Below the $10 default cap. Comfortable headroom.

## Setting Up Your API Key

You'll do this once during Phase 1 setup:

1. Go to https://console.anthropic.com
2. Create an API key (takes 30 seconds)
3. Add it to your local `.env` file:
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```
4. The `.env` file is gitignored — it never leaves your machine

That's it. The router auto-detects the key and starts using Sonnet 4.

**If you skip this step:** the tool runs in local-only mode. Everything still works; the quality of cover letters and LinkedIn notes will be lower but acceptable. You can add the API key anytime later.

## Switching to Local-Only Mode

A toggle in the UI sidebar: **"Local only (no cloud)"**. When enabled:
- All cloud calls disabled
- Premium button greyed out
- Useful for: airplane mode, "I want to save budget this week", testing your local models
- Re-enable anytime — no state lost

## What the Router Code Looks Like (for transparency)

Living in `agents/router/router.py`:

```python
# Picks Sonnet by default; falls back to local on any failure or over budget.
# Pass premium=True only when the user explicitly clicks the Premium button.

async def ask_ai(
    task_type: TaskType,
    prompt: str,
    premium: bool = False,
    max_tokens: int = 2000,
) -> str:
    # Premium override → Opus 4.7 if budget allows
    if premium and budget_ok() and api_key_present():
        return await call_anthropic("claude-opus-4-7", prompt, max_tokens)

    # Default cloud-eligible writing → Sonnet 4
    if task_type in CLOUD_PREFERRED_TASKS and budget_ok() and api_key_present():
        try:
            return await call_anthropic("claude-sonnet-4", prompt, max_tokens)
        except Exception as e:
            log.warning("cloud_failed_fallback_local", task=task_type, err=str(e))
            # falls through to local

    # Everything else → local Qwen 3
    return await call_ollama("qwen3:14b", prompt, max_tokens)
```

That's the whole architecture. Simple, transparent, you control it.
