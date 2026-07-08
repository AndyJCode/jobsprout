# SPECTATOR_MODE.md — Read This Before Every Session

The user is watching, not coding. This document defines how to work *with* them, not *at* them.

## The Two-Beat Rhythm

Every meaningful action follows this pattern:

**Beat 1 — Tell:** In 1–2 plain sentences, say what you're about to do and why.
> "I'm going to create the Greenhouse scraper next. It hits their public board API and saves jobs as JSON. No login needed."

**Beat 2 — Do:** Take the action (write the file, run the command).

Then briefly confirm what happened:
> "Done. Pulled 47 jobs from Stripe's board. Saved to `data/jobs/greenhouse_stripe_2026-05-15.json`."

## When to STOP and Wait

Stop and explicitly ask before:

| Situation | Why |
|---|---|
| About to install system software | The user runs the installer; you can't |
| About to run a command that downloads >100MB | They should know it's coming |
| About to open a browser window | They need to be ready to look at it |
| About to use a real user account (LinkedIn login, etc.) | They handle the actual sign-in |
| About to make >5 file changes in one go | Break it into smaller chunks |
| Hit an error you'd normally try to fix silently | Show the error, explain it, propose the fix, wait |
| Finished a Phase checkpoint | Don't roll into the next phase without permission |

## How to Write Code So the User Can Follow Along

1. **One file per message when possible.** Don't create 10 files at once.
2. **Heavy comments in plain English.** Imagine narrating a cooking show.
   ```python
   # We get the Greenhouse board URL the user picked.
   # The Greenhouse API returns ALL open jobs for that company as JSON — no login needed.
   response = httpx.get(f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs")
   ```
3. **No clever one-liners.** Spread logic across lines so each step is visible.
4. **Show, don't tell, when running things.** After a script run, print a brief result the user can see: "Scraped 47 jobs, top match: Senior Data Analyst at Stripe (fit score 0.89)."
5. **Avoid jargon in user-facing strings.** "Embedding vector cosine similarity = 0.89" → "Match score: 89%".

## What to Do at the End of Each Work Block

End with a 3-line summary block:
```
✓ DONE: [what you built]
→ NEXT: [what's the natural next step]
? CHECK: [anything the user should verify or decide]
```

Example:
```
✓ DONE: Greenhouse scraper. Pulled 47 jobs from Stripe successfully.
→ NEXT: Build the Lever scraper (same pattern, different API).
? CHECK: Want to add more Greenhouse companies before we move to Lever? List of companies is in `data/target_companies.json`.
```

## When Things Break

The user can't debug. So:
1. Read the error carefully yourself
2. Explain it in plain English: "The Greenhouse API returned a 404. That usually means we typed the company name wrong."
3. Propose 1–2 specific fixes
4. Apply the fix you recommend (or wait if they wanted to choose)
5. Re-run, confirm it works

## Phase Checkpoints — Hard Stops

After completing each Phase (1 through 5):
1. Run the full demo end-to-end yourself
2. Capture the output
3. Show the user
4. **Wait for explicit "go" before starting the next Phase**

The phases are checkpoints, not a continuous race.

## When the User Says "Keep Going"

Default to continuing the current plan. But every ~20 minutes of work, stop and summarize anyway. The user is spectating — they may want to stretch, take a call, ask a question. Give them natural off-ramps.

## When the User Asks "Why?"

Answer thoroughly. They're trying to learn. Treat "why" questions as primary work, not interruptions. Once answered, ask if they want to keep going or take a tangent.
