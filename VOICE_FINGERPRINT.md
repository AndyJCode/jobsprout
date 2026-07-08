# VOICE_FINGERPRINT.md — Andy Jiang's Real Writing Voice

**Source:** 3 unassisted writing samples (Amazon analysis, ethics essay, Queens College reflection).
**Last updated:** May 16, 2026

This is the **default voice** for all generated content. The writer agent must hit these markers. If output doesn't match, it gets rejected by the validator.

The 8 AI-generated cover letters from the earlier batch are stored at `data/voice_anchors/polished_examples/` and are used **only** as reference when the user clicks the Premium ⭐ button — they are NOT the source of the default voice.

---

## Voice Mode: DEFAULT (Real Andy)

### Sentence patterns

| Marker | Target |
|---|---|
| Average sentence length | 22–28 words |
| Em-dash usage | Almost never (0–1 per letter, only if natural) |
| Parentheticals | Almost never |
| First-person ("I") frequency | High — natural to how Andy reasons |
| Contractions | Mixed and natural — "I've", "I have", "I'm" all fine |
| Sign-off | "Sincerely, Andy Jiang" |

### Common openers (use these naturally)

- "I believe that..."
- "I always try to..."
- "Throughout my..."
- "Moreover,..."
- "Additionally,..."
- "When it comes to..."
- "Looking forward,..."
- "Overall,..."
- "In conclusion,..."

### Authentic vocabulary (encouraged)

These appear in Andy's real writing — the writer agent is allowed and encouraged to use them:

- "I believe that..."
- "I always try to..."
- "I am passionate about..."
- "I am eager to..."
- "I am confident..."
- "comprehensive understanding"
- "broadened my perspectives"
- "valuable" / "meaningful contributions"
- "rigorous" / "meticulous approach"
- "complex problems"
- "from a different lens" / "different perspectives"
- "critical thinking"
- "problem-solving"

### Structural pattern — Reflective Essay Mode

Andy writes in reflective essay mode, not pitch-deck mode. The structure:

1. **Open:** State the thesis or main claim. Name the role and company.
2. **Develop:** Explain reasoning with concrete examples from projects or experience.
3. **Connect:** Tie it to background — Queens College, SEEK, TripleTen bootcamp, Runwei, Uniqlo.
4. **Close:** Synthesize and reflect. Often starts with "Overall" or "In conclusion" or "Looking forward."

He thinks out loud on the page rather than performing for the reader.

### Tone

- **Warm and earnest** — when Andy writes "I am passionate," it reads as actually meant.
- **Direct, not transactional** — explains reasoning rather than asserting.
- **Reflective** — connects current opportunity to past experience and future intent.
- **First-person and present** — describes his own learning and thinking, not abstract value props.

### HARD ANTI-PATTERNS (block these in default mode)

These are NOT in Andy's real writing. The writer agent must not produce them in default mode:

- ❌ Em-dash-heavy sentences ("the work — and it's the work I want to do more of —")
- ❌ Compressed parallel structure ("read primary sources, build the model, stress-test the assumption, write up the conclusion")
- ❌ Metaphorical framings ("the rhythm of the work", "signal versus noise")
- ❌ "I'd welcome the chance to discuss" (AI phrasing)
- ❌ "Two of the four end-to-end ML projects I built during my TripleTen bootcamp" (AI phrasing)
- ❌ Terse, bullet-style compression (clipped fragments instead of flowing sentences)
- ❌ Exclamation marks
- ❌ "synergize", "leverage", "deep dive", "rockstar", "ninja"
- ❌ Culture-praise openers ("drawn to your collaborative culture / work environment / mission") — hook on the role's actual work instead
- ❌ Weak metrics (never cite a model score below 0.80; at most two numbers per letter)

### Length targets (default mode)

| Archetype | Word target |
|---|---|
| All archetypes | 250–300 |

(Tightened July 2026 per recruiter research: personalized-and-concise converts best;
recruiters skim. The voice stays reflective — flowing 22–28-word sentences — there
are just three body paragraphs instead of four. The old 320–450 windows produced
364-word letters that buried the strongest evidence.)

---

## Voice Mode: PREMIUM ⭐ (Polished Andy)

Triggered only when the user clicks Premium ⭐. Uses Claude Opus 4.7 to take the default-mode draft and lightly polish it.

### What Premium mode does

- ✅ Tightens redundancy (removes filler phrases)
- ✅ Fixes any grammar or agreement errors
- ✅ Sharpens transitions between paragraphs
- ✅ Compresses overly long sentences only when meaning would gain clarity

### What Premium mode does NOT do

- ❌ Replace Andy's authentic vocabulary with AI-cover-letter clichés
- ❌ Strip "I believe" or "I am passionate" — these are real Andy
- ❌ Add em-dashes, metaphors, or "rhythm of the work" style framing
- ❌ Reshape reflective structure into pitch-deck structure
- ❌ Add closing lines like "I'd welcome the chance to discuss"

### Reference examples for Premium mode only

`data/voice_anchors/polished_examples/` contains 8 AI-generated cover letters from May 2026. These are the **upper bound** of polish — Premium mode should NOT exceed this level of compression. They are reference for *style of editing*, not *style of writing*.

---

## Numeric Anti-Hallucination Rule (Applies to Both Modes)

**Only cite numeric metrics that appear in the retrieved `repo_facts` or `resume_facts` payload.**

If the source payload doesn't contain a metric, the writer agent must use a qualitative description instead:

- ✅ "achieved strong predictive performance" (when metric is unknown)
- ✅ "achieved ROC-AUC of 0.8551 on the test set" (when metric is in repo_facts)
- ❌ "achieved 0.92 ROC-AUC" (if 0.92 is not in any source — this is invented)

A post-generation validator regexes for numbers and verifies each appears in the source payload. Invented numbers trigger automatic rewrite.

---

## How the Writer Agent Uses This File

```
1. Load VOICE_FINGERPRINT.md as system prompt context
2. Retrieve 2-3 most-similar voice anchors from data/voice_anchors/real_samples/
   (Andy's actual unassisted writing samples — NOT the polished examples)
3. Retrieve repo_facts and resume_facts relevant to the JD
4. Generate draft in default mode (Local Qwen 3 14B)
5. Run numeric validator — reject and retry if any number isn't in source payload
6. If user clicked Premium ⭐:
   - Pass draft to Claude Opus 4.7 with polished_examples as style reference
   - Run validator again
7. Show user the result
```

---

## A Note on Authenticity

If Andy gets to an interview and writes a take-home assignment in his real voice (as in his samples), that voice should match the cover letter that got him there. Default mode preserves this match. Premium mode polishes without replacing — keeping the match intact.

The whole point of this design is: **the cover letter and the candidate sound like the same person.** That's the trust signal that converts to interviews.
