"""
Tests for the cover-letter quality gate (Phase 2.2).

check_quality is pure. generate_validated_cover_letter has its 2.1
generator mocked (no Ollama).
"""

from __future__ import annotations

import pytest

from agents.writer import quality as q
from agents.writer.cover_letter import CoverLetterDraft
from agents.writer.voice_judge import VoiceJudgment


@pytest.fixture(autouse=True)
def _judge_high_by_default(monkeypatch):
    """Default the voice judge to a high score so the repair pass is skipped
    and never hits Ollama. Voice-repair tests override this."""
    async def fake_judge(text):
        return VoiceJudgment(ok=True, score=9, issues=[])
    monkeypatch.setattr(q, "judge_voice", fake_judge)

# A 24-word sentence; repeated it gives a controllable word count and a
# sentence average solidly inside the 18-30 window.
_S = ("I believe my analytical background and steady curiosity have "
      "prepared me well to learn quickly and contribute meaningfully to "
      "this particular team here.")  # 24 words


def _draft(body_sentences=10, *, company="Datadog", title="Data Analyst",
           archetype="TECH_DATA", extra="", facts=None, sign=True):
    # 10 x 24-word sentences + boilerplate ~= 270 words, inside the tightened
    # 250-300 window (225-330 with tolerance) from the July 2026 research.
    body = " ".join([_S] * body_sentences)
    text = (
        f"Dear team, I am applying for the {title} position at {company}. "
        f"{body} I am based in New York and authorized to work in the U.S. "
        f"Thank you. {extra}"
    )
    if sign:
        text += "\nSincerely, Andy Jiang"
    return CoverLetterDraft(
        text=text, company=company, title=title, archetype=archetype,
        resume="Resume_Data_Analyst.pdf",
        facts_payload=facts or {"resume_facts": {}, "repo_facts": []},
    )


def test_clean_draft_passes():
    r = q.check_quality(_draft())
    assert r.passed, r.violations
    assert 225 <= r.word_count <= 330
    assert 18 <= r.sentence_avg <= 30


def test_empty_draft_fails():
    d = _draft()
    d.text = ""
    r = q.check_quality(d)
    assert not r.passed and "empty draft" in r.violations


def test_strip_dashes_deterministic():
    # Em-dashes are punctuation; the fix is mechanical, not another LLM retry
    # (a Macquarie letter burned all 3 attempts on the same em-dash habit).
    from agents.writer.cover_letter import _strip_dashes
    assert _strip_dashes("I studied churn — and what drives it.") == \
        "I studied churn, and what drives it."
    assert _strip_dashes("from 2019—2023 at Uniqlo") == "from 2019-2023 at Uniqlo"
    assert _strip_dashes("an en–dash too") == "an en, dash too"
    assert "—" not in _strip_dashes("a — b — c")
    assert _strip_dashes("no dashes here.") == "no dashes here."


def test_em_dash_chain_blocked():
    r = q.check_quality(_draft(extra="This is the work — the work — I want."))
    assert any("em-dash" in v for v in r.violations)


def test_single_em_dash_blocked():
    # VOICE_FINGERPRINT says NO em-dashes — even one is a voice break.
    r = q.check_quality(_draft(extra="I studied churn — and what drives it."))
    assert any("em-dash" in v for v in r.violations)


def test_regular_hyphen_allowed():
    r = q.check_quality(_draft(extra="I built a production-ready pipeline."))
    assert not any("em-dash" in v for v in r.violations)


def test_exclamation_blocked():
    r = q.check_quality(_draft(extra="I am thrilled!"))
    assert any("exclamation" in v for v in r.violations)


def test_buzzword_blocked():
    r = q.check_quality(_draft(extra="I will leverage my skills."))
    assert any("leverag" in v for v in r.violations)


def test_buzzword_gerund_blocked():
    # "leveraging"/"leveraged" must also be caught (stem block).
    r = q.check_quality(_draft(extra="I enjoy leveraging data daily."))
    assert any("leverag" in v for v in r.violations)


def test_metaphor_blocked_for_non_surveillance():
    r = q.check_quality(_draft(extra="It is about signal versus noise."))
    assert any("metaphor" in v for v in r.violations)


def test_metaphor_allowed_for_surveillance():
    r = q.check_quality(_draft(
        archetype="SURVEILLANCE_COMPLIANCE",
        extra="The work is signal versus noise.",
    ))
    assert not any("metaphor" in v for v in r.violations)


def test_culture_hook_in_opening_blocked():
    # 2026 recruiter research: culture-praise openers are the #1 generic tell.
    d = _draft(body_sentences=9)
    body = d.text.split("Dear team, ", 1)[1]
    d.text = ("Dear Hiring Team,\n"
              "What drew me to Datadog is your collaborative culture and the "
              "flexibility of your hybrid work environment, which I admire. "
              + body)
    r = q.check_quality(d)
    assert any("culture-praise hook" in v for v in r.violations)


def test_culture_mention_later_is_allowed():
    # Only the OPENING paragraph is gated; later context mentions are fine.
    d = _draft(body_sentences=8)
    body = d.text.split("Dear team, ", 1)[1]
    d.text = ("Dear Hiring Team,\n"
              "I believe the chance to work on the Data Analyst position at "
              "Datadog connects directly with the analytical work I have "
              "practiced across my projects and my degree.\n"
              "Your collaborative culture also stood out to me while "
              "researching the team, and I appreciated reading about it. "
              + body)
    r = q.check_quality(d)
    assert not any("culture-praise hook" in v for v in r.violations)


def test_weak_model_metric_blocked():
    # A model score below 0.80 reads worse than none (traceable or not).
    r = q.check_quality(_draft(
        extra="Through that project I achieved an F1 of 0.65, which taught "
              "me how careful validation builds real trust in a model.",
        facts={"resume_facts": {"projects": [{"metrics": {"f1": 0.65}}]},
               "repo_facts": []},
    ))
    assert any("weak model metric" in v for v in r.violations)


def test_strong_metric_not_flagged_as_weak():
    r = q.check_quality(_draft(
        extra="Through that project I achieved a ROC-AUC of 0.8551, which "
              "taught me how careful validation builds trust in a model.",
        facts={"resume_facts": {"projects": [{"metrics": {"roc_auc": 0.8551}}]},
               "repo_facts": []},
    ))
    assert not any("weak model metric" in v for v in r.violations)


def test_missing_required_elements():
    d = _draft()
    d.text = "Dear team, generic text without the needed markers. Regards"
    r = q.check_quality(d)
    assert any("missing role title" in v for v in r.violations)
    assert any("missing company name" in v for v in r.violations)
    assert any("missing NYC" in v for v in r.violations)
    assert any("work-authorization" in v for v in r.violations)
    assert any("Sincerely, Andy Jiang" in v for v in r.violations)


def test_company_match_tolerates_compound_names():
    # DB company 'Veeva Systems (Crossix)' written as 'Veeva Crossix' in prose
    # must count as present (token majority) — the exact-substring check
    # burned all three generation attempts on a real letter.
    d = _draft(company="Veeva Systems (Crossix)")
    d.text = d.text.replace("at Veeva Systems (Crossix)", "at Veeva Crossix")
    r = q.check_quality(d)
    assert not any("missing company name" in v for v in r.violations)


def test_company_still_required():
    d = _draft(company="Veeva Systems (Crossix)")
    d.text = d.text.replace("at Veeva Systems (Crossix)", "at your company")
    r = q.check_quality(d)
    assert any("missing company name" in v for v in r.violations)


def test_title_match_is_punctuation_tolerant():
    # Title carries "(Internship)"; the letter writes "- Internship".
    d = _draft(title="ML Engineer - (Internship)")
    d.text = d.text.replace("ML Engineer - (Internship)", "ML Engineer - Internship")
    r = q.check_quality(d)
    assert not any("missing role title" in v for v in r.violations)


def test_sign_off_required():
    r = q.check_quality(_draft(sign=False))
    assert any("Sincerely, Andy Jiang" in v for v in r.violations)


def test_too_short_fails_length():
    r = q.check_quality(_draft(body_sentences=2))  # ~70 words
    assert any("word count" in v for v in r.violations)


def test_untraceable_number_flagged():
    r = q.check_quality(_draft(
        extra="I achieved a ROC-AUC of 0.97 on the test set.",
        facts={"resume_facts": {"projects": [{"metrics": {"roc_auc": 0.8551}}]},
               "repo_facts": []},
    ))
    assert any("untraceable number" in v for v in r.violations)
    assert any("0.97" in nv for nv in r.numeric_violations)


def test_traceable_number_passes_numeric():
    r = q.check_quality(_draft(
        extra="I achieved a ROC-AUC of 0.8551.",
        facts={"resume_facts": {"projects": [{"metrics": {"roc_auc": "0.8551"}}]},
               "repo_facts": []},
    ))
    assert r.numeric_violations == []


# ---- orchestrator (mocked generator) ------------------------------

def _patch_gen(monkeypatch, drafts):
    seq = iter(drafts)

    async def fake_gen(company, title, jd_text, resume, archetype, **kw):
        return next(seq)

    monkeypatch.setattr(q, "generate_cover_letter", fake_gen)


def test_retry_receives_previous_violations_as_feedback(monkeypatch):
    # The loop used to regenerate BLIND — a model stuck on a banned word
    # ('actionable') failed all three attempts identically. Retries must
    # carry the prior attempt's violations.
    import asyncio
    seen_feedback = []
    bad = _draft(extra="I deliver actionable results in every project I "
                       "take on, and I hope this shows my working style.")
    good = _draft()

    seq = iter([bad, good])

    async def fake_gen(company, title, jd_text, resume, archetype,
                       feedback=None, **kw):
        seen_feedback.append(feedback)
        return next(seq)

    monkeypatch.setattr(q, "generate_cover_letter", fake_gen)
    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=False,
        )
    )
    assert report.passed and not flagged
    assert seen_feedback[0] is None                      # first try: no feedback
    assert any("actionable" in v for v in seen_feedback[1])   # retry corrected


def test_regenerates_until_pass(monkeypatch):
    import asyncio
    bad = _draft(body_sentences=2)            # fails length
    good = _draft()                            # passes
    _patch_gen(monkeypatch, [bad, good])

    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=False,
        )
    )
    assert report.passed and flagged is False
    assert draft.text == good.text


def test_flags_after_max_attempts(monkeypatch):
    import asyncio
    bad1 = _draft(body_sentences=2)                       # 1 violation
    bad2 = _draft(body_sentences=2, extra="Wow!")         # 2 violations
    bad3 = _draft(body_sentences=2)                       # 1 violation
    _patch_gen(monkeypatch, [bad1, bad2, bad3])

    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", max_attempts=3, polish=False,
        )
    )
    assert flagged is True
    assert not report.passed
    # bad1/bad3 each trip 2 violations (length + sentence-avg), bad2 trips
    # 3 (adds exclamation). Orchestrator returns the fewest-violations one.
    assert len(report.violations) == 2


def _patch_polish(monkeypatch, polished_draft, applied=True):
    async def fake_polish(draft):
        return polished_draft, applied
    monkeypatch.setattr(q, "local_polish", fake_polish)


def test_polish_kept_when_still_passes(monkeypatch):
    import asyncio
    original = _draft()
    polished = _draft(extra="I believe a tighter and sharper edit like this one still reflects the same care that I bring to my everyday work.")  # still passes
    _patch_gen(monkeypatch, [original])
    _patch_polish(monkeypatch, polished, applied=True)

    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert flagged is False and report.passed
    assert draft.text == polished.text  # polished version kept


def test_polish_discarded_on_regression(monkeypatch):
    import asyncio
    original = _draft()                       # passes
    bad_polish = _draft(body_sentences=2)     # polish broke length -> fails
    _patch_gen(monkeypatch, [original])
    _patch_polish(monkeypatch, bad_polish, applied=True)

    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert flagged is False and report.passed
    assert draft.text == original.text  # fell back to the pre-polish draft


def test_polish_discarded_when_it_drops_verified_metric(monkeypatch):
    """
    Regression guard from a real mistral A/B: polish stripped a verified
    ROC-AUC of 0.85 from a passing base draft. Both still passed the
    mechanical gate, but a job-application losing a real metric is worse,
    not better — must fall back to the base draft.
    """
    import asyncio
    facts = {"resume_facts": {"projects": [{"metrics": {"roc_auc": 0.85}}]},
             "repo_facts": []}
    base = _draft(extra="Through that project I achieved a ROC-AUC of 0.85, which taught me how careful validation builds real trust in a model.", facts=facts)
    polished = _draft(extra="Through that project I achieved strong predictive performance, which taught me how careful validation builds real trust in a model.",
                       facts=facts)
    _patch_gen(monkeypatch, [base])
    _patch_polish(monkeypatch, polished, applied=True)

    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert flagged is False and report.passed
    assert "0.85" in draft.text                # base preserved verbatim
    assert draft.text == base.text             # polish discarded


# ---- judge-guided voice repair ------------------------------------

def _patch_judge(monkeypatch, scores):
    """voice_judge returns successive scores (base, then repaired, …)."""
    seq = iter(scores)

    async def fake_judge(text):
        return VoiceJudgment(ok=True, score=next(seq), issues=["jargon"])
    monkeypatch.setattr(q, "judge_voice", fake_judge)


def _patch_repair(monkeypatch, repaired_draft, applied=True):
    async def fake_repair(draft, issues=None):
        return repaired_draft, applied
    monkeypatch.setattr(q, "repair_voice", fake_repair)


def test_voice_repair_kept_when_judge_improves(monkeypatch):
    import asyncio
    original = _draft()
    repaired = _draft(extra="I believe this work matters to me because it connects careful analysis with decisions that genuinely help people every single day.")  # passes
    _patch_gen(monkeypatch, [original])
    _patch_polish(monkeypatch, original, applied=False)
    _patch_judge(monkeypatch, [4, 8])              # base 4 -> repaired 8
    _patch_repair(monkeypatch, repaired, applied=True)

    draft, report, flagged = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert flagged is False and report.passed
    assert draft.text == repaired.text             # voice-repaired kept


def test_voice_repair_discarded_when_no_gain(monkeypatch):
    import asyncio
    original = _draft()
    repaired = _draft(extra="Different wording, not better.")
    _patch_gen(monkeypatch, [original])
    _patch_polish(monkeypatch, original, applied=False)
    _patch_judge(monkeypatch, [4, 4])              # no improvement
    _patch_repair(monkeypatch, repaired, applied=True)

    draft, _r, _f = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert draft.text == original.text              # fell back


def test_voice_repair_skipped_when_already_good(monkeypatch):
    import asyncio
    original = _draft()
    _patch_gen(monkeypatch, [original])
    _patch_polish(monkeypatch, original, applied=False)
    _patch_judge(monkeypatch, [9])                 # >= threshold

    async def boom(draft, issues=None):
        raise AssertionError("repair_voice must not run when voice is good")
    monkeypatch.setattr(q, "repair_voice", boom)

    draft, _r, _f = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert draft.text == original.text


def test_voice_repair_discarded_when_it_drops_a_metric(monkeypatch):
    import asyncio
    facts = {"resume_facts": {"projects": [{"metrics": {"roc_auc": 0.85}}]},
             "repo_facts": []}
    base = _draft(extra="Through that project I achieved a ROC-AUC of 0.85, which taught me how careful validation builds real trust in a model.", facts=facts)
    repaired = _draft(extra="Through that project I achieved strong predictive performance, which taught me how careful validation builds real trust in a model.",
                      facts=facts)                  # drops the 0.85
    _patch_gen(monkeypatch, [base])
    _patch_polish(monkeypatch, base, applied=False)
    _patch_judge(monkeypatch, [4, 9])              # judge would love it…
    _patch_repair(monkeypatch, repaired, applied=True)

    draft, _r, _f = asyncio.run(
        q.generate_validated_cover_letter(
            "Datadog", "Data Analyst", "jd", "Resume_Data_Analyst.pdf",
            "TECH_DATA", polish=True,
        )
    )
    assert "0.85" in draft.text and draft.text == base.text  # …but unsafe
