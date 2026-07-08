"""Tests for agents.outreach.notes — the 3-variant LinkedIn note drafter,
with the LLM call mocked (no Ollama needed in CI). Mirrors the mocking style
of test_application_answers.py."""

from __future__ import annotations

import agents.outreach.notes as notes


def _wire(monkeypatch, fake_ollama, *,
          allowed=("Uniqlo", "Queens College, CUNY"), role_box=None):
    """Patch every external dependency of notes.draft_notes so it runs fully
    offline: the model call, the registry, voice retrieval and fact loading.
    `_flag_invented_facts` and `content_hash` are left REAL so we exercise the
    actual hallucination guard + hashing."""
    class _FakeModel:
        model = "qwen3:14b"

    class _FakeRegistry:
        def get(self, role):
            if role_box is not None:
                role_box["role"] = role
            return _FakeModel()

    monkeypatch.setattr(notes, "call_ollama", fake_ollama)
    monkeypatch.setattr(notes, "registry", _FakeRegistry())
    monkeypatch.setattr(notes, "retrieve_voice_anchors", lambda q, top_k=2: [])
    monkeypatch.setattr(notes, "_load_resume_facts", lambda r: {"skills": ["python"]})
    monkeypatch.setattr(notes, "_load_repo_facts", lambda: {})
    monkeypatch.setattr(notes, "_allowed_companies", lambda facts: list(allowed))


def test_blank_company_returns_no_variants(monkeypatch):
    async def fake(*a, **k):
        return "unused"
    _wire(monkeypatch, fake)
    assert notes.draft_notes_sync(company="") == []
    assert notes.draft_notes_sync(company="   ") == []


def test_one_variant_per_angle_in_order(monkeypatch):
    calls = {"n": 0}

    async def fake(model_config, *, system_prompt, user_prompt, max_tokens,
                   temperature):
        calls["n"] += 1
        # Unique per call so the variants don't collapse via dedup.
        return f"I believe in this work. This is note {calls['n']}; I am eager to connect."

    _wire(monkeypatch, fake)
    out = notes.draft_notes_sync(company="Stripe", title="Data Analyst")

    assert calls["n"] == len(notes.NOTE_ANGLES)
    assert len(out) == len(notes.NOTE_ANGLES)
    assert [v.angle for v in out] == [a[0] for a in notes.NOTE_ANGLES]
    for v in out:
        assert 0 < v.char_count <= notes.MAX_NOTE_CHARS
        assert v.char_count == len(v.text)
        assert len(v.content_hash) == 64                 # sha256 hexdigest
        assert v.content_hash == notes._content_hash(v.text)  # canonical hash


def test_routes_to_outreach_role(monkeypatch):
    box: dict = {}

    async def fake(model_config, *, system_prompt, user_prompt, max_tokens,
                   temperature):
        return "I am eager to connect and learn about your team."

    _wire(monkeypatch, fake, role_box=box)
    notes.draft_notes_sync(company="Stripe")
    # Must read its model from the dedicated `outreach` role (rule 4a/4b),
    # NOT a hardcoded model name.
    assert box["role"] == "outreach"


def test_long_note_is_trimmed_to_cap(monkeypatch):
    async def fake(model_config, *, system_prompt, user_prompt, max_tokens,
                   temperature):
        return "I believe in your mission and I am eager to connect. " * 12

    _wire(monkeypatch, fake)
    out = notes.draft_notes_sync(company="Stripe")
    assert out
    for v in out:
        assert v.char_count <= notes.MAX_NOTE_CHARS
        assert v.trimmed is True


def test_short_note_not_trimmed(monkeypatch):
    async def fake(model_config, *, system_prompt, user_prompt, max_tokens,
                   temperature):
        return "I am eager to connect and learn about your team."

    _wire(monkeypatch, fake)
    out = notes.draft_notes_sync(company="Stripe")
    assert out and all(v.trimmed is False for v in out)


def test_invented_company_is_flagged(monkeypatch):
    async def fake(model_config, *, system_prompt, user_prompt, max_tokens,
                   temperature):
        return "I really admire Goldman Sachs and I am eager to join Stripe."

    _wire(monkeypatch, fake, allowed=["Uniqlo"])
    out = notes.draft_notes_sync(company="Stripe")
    flagged = " | ".join(w for v in out for w in v.warnings).lower()
    assert "goldman sachs" in flagged
    assert "stripe" not in flagged   # the target company is allowed


def test_identical_variants_are_deduped(monkeypatch):
    async def fake(model_config, *, system_prompt, user_prompt, max_tokens,
                   temperature):
        return "I am eager to connect and would value learning from your team."

    _wire(monkeypatch, fake)
    out = notes.draft_notes_sync(company="Stripe")
    # All three angles produced identical text -> only one survives (rule 8).
    assert len(out) == 1


def test_enforce_char_cap_prefers_sentence_boundary():
    text = "I believe this matters. " * 20      # ~480 chars, period every 24
    trimmed_text, was_trimmed = notes._enforce_char_cap(text)
    assert was_trimmed is True
    assert len(trimmed_text) <= notes.MAX_NOTE_CHARS
    assert trimmed_text.endswith(".")            # cut at a sentence boundary


def test_enforce_char_cap_leaves_short_text_untouched():
    short = "I am eager to connect."
    out, was_trimmed = notes._enforce_char_cap(short)
    assert out == short
    assert was_trimmed is False
