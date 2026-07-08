"""
Tests for the JD extractor.

ask_ai is mocked with an async stub so no model/network is touched.
Tests drive the sync wrapper to avoid asyncio marker config.
"""

from __future__ import annotations

import json


from agents.extractor import extract
from agents.extractor.extract import ParsedJD, clean_html, extract_jd_sync

VALID = {
    "required_skills": ["SQL", "Python"],
    "nice_to_have": ["Tableau"],
    "years_experience": "0-2",
    "seniority": "entry",
    "tech_stack": ["pandas", "PostgreSQL"],
    "industry": "fintech",
    "summary": "Analyze data and build dashboards.",
}


def _mock_ask(monkeypatch, return_value=None, raises=None, spy=None):
    async def fake_ask_ai(task_type, user_prompt, system_prompt="", **kw):
        if spy is not None:
            spy.append(task_type)
        if raises is not None:
            raise raises
        return return_value
    monkeypatch.setattr(extract, "ask_ai", fake_ask_ai)


# ---- clean_html ---------------------------------------------------

def test_clean_html_strips_tags_and_scripts():
    html = "<div><script>evil()</script><p>Hello</p><style>x{}</style> world</div>"
    out = clean_html(html)
    assert "evil" not in out and "x{}" not in out
    assert "Hello" in out and "world" in out
    assert "<" not in out


def test_clean_html_empty():
    assert clean_html("") == ""
    assert clean_html("   \n  ") == ""


# ---- extraction ---------------------------------------------------

def test_extract_parses_valid_json(monkeypatch):
    _mock_ask(monkeypatch, return_value=json.dumps(VALID))
    p = extract_jd_sync("<p>Some JD text here</p>")
    assert isinstance(p, ParsedJD)
    assert p.required_skills == ["SQL", "Python"]
    assert p.seniority == "entry"
    assert p.industry == "fintech"


def test_extract_handles_code_fences(monkeypatch):
    fenced = "```json\n" + json.dumps(VALID) + "\n```"
    _mock_ask(monkeypatch, return_value=fenced)
    p = extract_jd_sync("<p>jd</p>")
    assert p.tech_stack == ["pandas", "PostgreSQL"]


def test_extract_handles_prose_wrapped_json(monkeypatch):
    noisy = f"Sure, here you go:\n{json.dumps(VALID)}\nHope that helps!"
    _mock_ask(monkeypatch, return_value=noisy)
    p = extract_jd_sync("<p>jd</p>")
    assert p.summary == "Analyze data and build dashboards."


def test_extract_coerces_loose_shapes(monkeypatch):
    loose = {
        "required_skills": "SQL, Python; Excel",  # string, not list
        "years_experience": 3,                     # int, not str
        "seniority": "Mid",                        # mixed case
    }
    _mock_ask(monkeypatch, return_value=json.dumps(loose))
    p = extract_jd_sync("<p>jd</p>")
    assert p.required_skills == ["SQL", "Python", "Excel"]
    assert p.years_experience == "3"
    assert p.seniority == "mid"


def test_extract_fallback_on_garbage(monkeypatch):
    _mock_ask(monkeypatch, return_value="totally not json")
    p = extract_jd_sync("<p>Data Analyst at Acme doing SQL work</p>")
    assert isinstance(p, ParsedJD)
    assert "Data Analyst at Acme" in p.summary  # fallback uses cleaned text


def test_extract_model_exception_fallback(monkeypatch):
    _mock_ask(monkeypatch, raises=RuntimeError("ollama down"))
    p = extract_jd_sync("<p>Some role text</p>")
    assert isinstance(p, ParsedJD)
    assert "Some role text" in p.summary


def test_extract_empty_html_skips_model(monkeypatch):
    spy: list = []
    _mock_ask(monkeypatch, return_value=json.dumps(VALID), spy=spy)
    p = extract_jd_sync("   ")
    assert p == ParsedJD()
    assert spy == []  # model never called for empty input


def test_extract_routes_jd_parsing(monkeypatch):
    spy: list = []
    _mock_ask(monkeypatch, return_value=json.dumps(VALID), spy=spy)
    extract_jd_sync("<p>jd</p>")
    from agents.router.task_types import TaskType
    assert spy == [TaskType.JD_PARSING]  # always the local jd_parsing route
