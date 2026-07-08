"""Tests for agents.outreach.discovery — the LinkedIn People deep-link
builder. Pure functions, no network: we decode each URL's query string and
assert its shape."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import agents.outreach.discovery as disc


def _keywords(url: str) -> str:
    """Pull the decoded ?keywords= value back out of a built URL."""
    return parse_qs(urlparse(url).query)["keywords"][0]


def test_blank_company_returns_no_links():
    assert disc.build_people_links("") == []
    assert disc.build_people_links("   ") == []
    assert disc.build_people_links(None) == []  # the UI may hand us None


def test_default_personas_only_when_no_role_keywords():
    links = disc.build_people_links("Stripe")
    assert len(links) == len(disc._DEFAULT_PERSONAS)
    for link in links:
        assert link.url.startswith(disc.LINKEDIN_PEOPLE_SEARCH)
        assert "Stripe" in link.label
        assert '"Stripe"' in _keywords(link.url)  # company is phrase-quoted


def test_role_keywords_add_links_and_blanks_are_dropped():
    links = disc.build_people_links("Acme", ["data analyst", "", "   "])
    queries = [_keywords(link.url) for link in links]
    assert any("data analyst" in q for q in queries)
    # 2 personas + 1 real keyword (the two blank entries are ignored)
    assert len(links) == len(disc._DEFAULT_PERSONAS) + 1


def test_duplicate_queries_are_collapsed():
    links = disc.build_people_links("Acme", ["recruiter", "recruiter"])
    queries = [link.query.lower() for link in links]
    assert len(queries) == len(set(queries))


def test_company_with_spaces_is_quoted_and_fully_encoded():
    url = disc.build_people_links("American Express")[0].url
    # a real, clickable URL: no raw spaces or quotes survived encoding
    assert " " not in url
    assert '"' not in url
    assert _keywords(url).startswith('"American Express"')


def test_default_role_keywords_reflect_andys_targets():
    # guard against accidental edits to Andy's stated targets
    assert "data analyst" in disc.DEFAULT_ROLE_KEYWORDS
    links = disc.build_people_links("Acme", disc.DEFAULT_ROLE_KEYWORDS)
    assert len(links) == len(disc._DEFAULT_PERSONAS) + len(disc.DEFAULT_ROLE_KEYWORDS)
