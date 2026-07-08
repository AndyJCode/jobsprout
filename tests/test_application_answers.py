"""Tests for application_answers: the word-cap inferrer + draft_answers
with the LLM call mocked (no Ollama needed in CI)."""

from __future__ import annotations


import agents.writer.application_answers as aa


def test_infer_word_cap_from_question_text():
    assert aa.infer_word_cap("Tell us about yourself (200 words max).") == 200
    assert aa.infer_word_cap("Why this company? Maximum 150 words.") == 150
    assert aa.infer_word_cap("Up to 100 characters please.") == 100
    assert aa.infer_word_cap("Why are you a fit?") is None
    assert aa.infer_word_cap("") is None


def test_infer_word_cap_handles_casual_in_n_words_phrasing():
    # Real ATS prompts commonly phrase the limit as "in N words" rather than
    # "max N words". These used to fall through to the 220 default.
    assert aa.infer_word_cap("Answer in 40 words.") == 40
    assert aa.infer_word_cap("Tell us about yourself in 200 words.") == 200
    assert aa.infer_word_cap("Please answer in 300 characters.") == 300
    # 'in' must NOT over-trigger inside words or on non-cap numbers.
    assert aa.infer_word_cap("Describe a time you had to begin 50 projects.") is None
    assert aa.infer_word_cap("I have experience in 50 areas of analytics.") is None
    assert aa.infer_word_cap("Tell us about your role in 2024 and beyond.") is None
    # 'within' still works (regression guard for the shared alternation).
    assert aa.infer_word_cap("Summarize your background within 200 words.") == 200


def test_draft_answer_calls_ollama_with_matcher_model_and_strips(monkeypatch):
    captured: dict = {}

    async def fake_call_ollama(model_config, *, system_prompt, user_prompt,
                               max_tokens, temperature):
        captured.update(model=model_config, system=system_prompt,
                        user=user_prompt, max_tokens=max_tokens)
        return "  I am eager to contribute.  \n"

    class _FakeModel:
        model = "qwen3:14b"

    class _FakeRegistry:
        def get(self, role):
            captured["role"] = role
            return _FakeModel()

    monkeypatch.setattr(aa, "call_ollama", fake_call_ollama)
    monkeypatch.setattr(aa, "registry", _FakeRegistry())
    monkeypatch.setattr(aa, "retrieve_voice_anchors", lambda q, top_k=2: [])
    monkeypatch.setattr(aa, "_load_resume_facts", lambda r: {"skills": ["python"]})
    monkeypatch.setattr(aa, "_load_repo_facts", lambda: {})

    import asyncio
    out = asyncio.run(aa.draft_answer(
        "Tell us about yourself in 150 words.",
        company="Acme", title="Analyst", jd_text="Build dashboards.",
    ))
    assert out == "I am eager to contribute."
    # Routed to the MATCHER role (qwen3:14b — fits in VRAM, faster) not
    # the writer (mistral-small:24b — overflows VRAM, ~5× slower).
    assert captured["role"] == "matcher"
    assert captured["model"].model == "qwen3:14b"
    # Cap was inferred from the question and passed through in the prompt.
    assert "150 words" in captured["user"]


def test_draft_answer_returns_empty_on_blank_question():
    import asyncio
    assert asyncio.run(aa.draft_answer("")) == ""
    assert asyncio.run(aa.draft_answer("   ")) == ""


def test_draft_answers_preserves_order_and_counts_words(monkeypatch):
    async def fake_call_ollama(model_config, *, system_prompt, user_prompt,
                               max_tokens, temperature):
        # Echo the line after "QUESTION TO ANSWER:" as a faux answer.
        q = user_prompt.split("QUESTION TO ANSWER:\n", 1)[-1].splitlines()[0]
        return f"Answer for: {q}"

    class _FakeModel:
        model = "qwen3:14b"

    class _FakeRegistry:
        def get(self, role): return _FakeModel()

    monkeypatch.setattr(aa, "call_ollama", fake_call_ollama)
    monkeypatch.setattr(aa, "registry", _FakeRegistry())
    monkeypatch.setattr(aa, "retrieve_voice_anchors", lambda q, top_k=2: [])
    monkeypatch.setattr(aa, "_load_resume_facts", lambda r: {})
    monkeypatch.setattr(aa, "_load_repo_facts", lambda: {})

    out = aa.draft_answers_sync(
        ["Why this role?", "Tell us about yourself."],
        company="Acme", title="X",
    )
    assert [t[0] for t in out] == ["Why this role?", "Tell us about yourself."]
    assert all(t[1].startswith("Answer for:") for t in out)
    assert all(t[2] > 0 for t in out)
    # 4th element is the hallucination-flag list (empty in this faux case).
    assert all(isinstance(t[3], list) for t in out)


def test_flag_invented_facts_catches_unlisted_companies():
    allowed = ["Uniqlo", "Runwei", "SYEP", "Queens College, CUNY"]
    target = "Brex"
    # 'New York Times' / 'American Cancer Society' are the exact false
    # positives the live model emitted; both must trip the flag.
    answer = ("I have worked at the New York Times as an intern, then at "
              "the American Cancer Society. I love Brex.")
    flags = aa._flag_invented_facts(answer, target, allowed)
    flagged = " | ".join(flags).lower()
    assert "new york times" in flagged
    assert "american cancer society" in flagged
    # Target company is allowed — must NOT be flagged.
    assert "brex" not in flagged


def test_flag_invented_facts_clean_when_only_allowed_orgs():
    allowed = ["Uniqlo", "Runwei", "SYEP", "Queens College, CUNY", "TripleTen"]
    target = "Stripe"
    answer = ("I worked at Uniqlo and Runwei, studied at Queens College, "
              "and completed TripleTen. I'm applying to Stripe.")
    assert aa._flag_invented_facts(answer, target, allowed) == []
