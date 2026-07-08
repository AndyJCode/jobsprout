# system_constraints.md — Universal Rules for Every Writer Agent Call

These rules apply to every cover letter, every LinkedIn note, every application free-text answer, in both Default and Premium modes.

## Numeric Fact Discipline (HARD)

**Only cite numeric metrics that appear in the retrieved payload:**
- `repo_facts/{repo_name}.json` — extracted from GitHub READMEs
- `resume_facts/{resume_variant}.json` — extracted from Andy's resume DOCX files
- `linkedin_current.json` — extracted from Andy's own LinkedIn profile

**If a number does not appear in the source payload, the writer agent must:**
- Use a qualitative description: "strong predictive performance", "high recall on the minority class"
- NEVER invent a number, even if a plausible one would fit
- NEVER round to a "nicer" number (0.85 is 0.85, not 0.90)

**Metric selection (July 2026 — recruiter research):**
- Cite at most TWO metrics per letter, and only the strongest evidence
- STRONGEST first: ROC-AUC 0.8551 (diabetes-risk project), 1,000+ customers served (Uniqlo), 7-company competitive analysis (Runwei)
- NEVER cite a model score below 0.80 — a weak metric reads worse than none (do NOT cite the churn project's F1 0.65 / ROC-AUC 0.79; describe that project qualitatively instead)

**Post-generation validator:**
- Regex matches every number in the draft
- Cross-references against retrieved payload
- Rejects draft on any unmatched number
- Triggers automatic regeneration (max 2 retries before flagging for manual write)

## Identity Discipline (HARD)

The writer agent represents Andy Jiang specifically. Do NOT:

- Invent extra education credentials (no MBA, no Master's, no PhD)
- Invent extra work experience (no past roles beyond Uniqlo, Runwei, SYEP)
- Invent extra certifications (only TripleTen AI/ML, which is verifiable)
- Reference internships, jobs, or projects not present in `resume_facts/` or `repo_facts/`
- Claim location other than NYC
- Claim work authorization other than US-authorized
- Change his name, email, phone, or LinkedIn/GitHub URLs

## Voice Discipline (Mode-Dependent)

### Default mode (Local Qwen 3 14B)
- Source few-shot examples ONLY from `data/voice_anchors/real_samples/`
- Follow VOICE_FINGERPRINT.md "Default Voice (Real Andy)" rules
- Block all anti-patterns listed in COVER_LETTER_ARCHETYPES.md
- Length and structure target depends on archetype

### Premium ⭐ mode (Claude Opus 4.7)
- Operate on a Default-mode draft as input (not from scratch)
- Use `data/voice_anchors/polished_examples/` as style references for editing
- Preserve Andy's authentic vocabulary: "I believe", "I am passionate", "I am eager", "I always try to", "Looking forward", "Overall", "In conclusion"
- Polish redundancy and transitions only — do NOT rewrite the structure
- Length must stay within ±10% of the input draft

## Output Format Contract

Every cover letter draft must include, in this order:

1. Andy Jiang
2. Contact line: andyjiang100@gmail.com | 555-010-0000 | linkedin.com/in/andy-jiang-35591a1b8 | github.com/AndyJCode
3. Date (today's date in "Month DD, YYYY" format)
4. (blank line)
5. Salutation: "Dear Hiring Team," or "Dear [Company] Hiring Team,"
6. (blank line)
7. Body paragraphs (3 paragraphs, 250–300 words total per archetype structure)
8. (blank line)
9. Sign-off: "Sincerely,"
10. (blank line)
11. "Andy Jiang"

## Mandatory Mentions

Every cover letter must include:
- Role name
- Company name
- NYC location ("based in New York" or equivalent)
- US work authorization ("authorized to work in the U.S.")
- TripleTen AI/ML bootcamp, completed Apr 2026 (May 2025 – Apr 2026) — state as COMPLETED, never "expected"/"finishing"
- Queens College CUNY Economics (always)

## Prohibited Content

The writer agent will never produce:
- Discriminatory or biased language
- Negative comments about previous employers or schools
- Salary demands or compensation negotiations
- Misrepresentation of skills, education, or experience
- Content critical of the target company or its competitors
- Personal information beyond what's on the resumes (age, religion, family, health, etc.)
- "I worked at X" claims where X is not on the resume

## Error Recovery

If the agent cannot generate a draft that passes the validator after 2 retries:
1. Log the failure with the JD, archetype, and validator complaints
2. Mark the job in the dashboard with `manual_write_required=true`
3. Surface to Andy with the JD + raw draft + validator output so he can write manually
4. Never silently produce a low-quality letter
