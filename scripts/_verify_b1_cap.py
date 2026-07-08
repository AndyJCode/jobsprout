"""B1 follow-up: confirm word-cap inference behaviour, to interpret the
133-word answer correctly. Read-only, no model calls."""
from __future__ import annotations
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

from agents.writer.application_answers import infer_word_cap, DEFAULT_MAX_WORDS

# (expected cap, question)
cases = [
    (40,  "Why are you interested in this role? Answer in 40 words."),  # B1
    (200, "Tell us about yourself in 200 words."),
    (150, "Describe your experience (max 150 words)."),
    (100, "Why this company? 100 words or less."),
    (80,  "Explain your motivation, no more than 80 words."),
    (120, "What excites you? Keep it under 120 words."),
    (300, "Please answer in 300 characters."),
]
# False-positive probes: 'in' must NOT trigger inside words or on non-caps.
probes = [
    (None, "Describe a time you had to begin 50 projects."),  # 'begin' not 'in'
    (None, "I have experience in 50 areas of analytics."),    # 'in 50 areas'
    (None, "Tell us about your role in 2024 and beyond."),     # 'in 2024' (year)
    (200,  "Summarize your background within 200 words."),     # 'within' still works
]

print(f"DEFAULT_MAX_WORDS fallback = {DEFAULT_MAX_WORDS}\n")
fails = 0
print("-- real cap phrasings (should now ALL infer a cap) --")
for want, q in cases:
    got = infer_word_cap(q)
    ok = "PASS" if got == want else "FAIL"
    if got != want:
        fails += 1
    print(f"  [{ok}] want={want!s:>5} got={got!s:>5}  <- {q!r}")
print("\n-- false-positive probes (should NOT over-trigger) --")
for want, q in probes:
    got = infer_word_cap(q)
    ok = "PASS" if got == want else "FAIL"
    if got != want:
        fails += 1
    print(f"  [{ok}] want={want!s:>5} got={got!s:>5}  <- {q!r}")

print(f"\n{'[PASS] all cases correct' if fails == 0 else f'[FAIL] {fails} mismatch'}")
