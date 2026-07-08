"""
agents/outreach/discovery.py — LinkedIn People deep-link builder (Phase 4).

Phase 4 discovery is assisted-manual by design. CLAUDE.md rule 11 is explicit:
"No auto-clicks on LinkedIn. Tool drafts and recommends; user clicks." So this
module never touches the network or LinkedIn — it only assembles ready-to-click
LinkedIn *People* search URLs. Andy opens them in his own logged-in browser and
decides who to reach out to; the tool's real value is the note drafting that
follows (see agents/outreach/notes.py, built next).

Everything here is a pure function: same input -> same URLs, no I/O, no globals.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

# LinkedIn's public People-search results page. We pass a free-text `keywords`
# query rather than the structured `currentCompany=[id]` filter on purpose:
# the structured filter needs LinkedIn's internal numeric company id, which we
# can't get without scraping. A quoted keyword search is robust and needs no
# lookup. Andy is already logged in when he opens the link, so results render.
LINKEDIN_PEOPLE_SEARCH = "https://www.linkedin.com/search/results/people/"

# Role-agnostic "who's worth reaching at any company" buckets. LinkedIn keyword
# search understands the boolean OR, so one link can cover related titles.
_DEFAULT_PERSONAS: list[tuple[str, str]] = [
    ("Recruiters / talent", "recruiter OR talent acquisition"),
    ("Hiring managers", "hiring manager"),
]

# Andy's stated target roles (CLAUDE.md -> Owner Profile). The caller opts in by
# passing these to build_people_links(...); the function itself stays decoupled
# so the UI can substitute a different list later without touching this module.
DEFAULT_ROLE_KEYWORDS: list[str] = [
    "data analyst",
    "machine learning engineer",
    "business analyst",
]


@dataclass(frozen=True)
class PeopleLink:
    """One labelled, ready-to-click LinkedIn People-search URL."""

    label: str   # human-readable: who this search is meant to surface
    query: str   # the raw text put into ?keywords=
    url: str     # the full https URL Andy clicks


def _build_url(query: str) -> str:
    """Percent-encode a keyword query into a full People-search URL."""
    # urlencode escapes spaces, quotes and the OR operator safely.
    params = {"keywords": query, "origin": "GLOBAL_SEARCH_HEADER"}
    return f"{LINKEDIN_PEOPLE_SEARCH}?{urlencode(params)}"


def build_people_links(
    company: str,
    role_keywords: list[str] | None = None,
) -> list[PeopleLink]:
    """Build a small set of People-search deep-links scoped to one company.

    Args:
        company: the company to scope the search to (required). The name is
            phrase-quoted so multi-word companies ("American Express") match
            as a unit instead of as loose words.
        role_keywords: optional target roles (e.g. DEFAULT_ROLE_KEYWORDS) used
            to also surface potential teammates. None / [] -> persona links
            only. Blank entries are ignored.

    Returns:
        A list of PeopleLink (empty if `company` is blank). Duplicate queries
        are collapsed. This function never performs any network I/O.
    """
    company = (company or "").strip()
    if not company:
        return []

    quoted = f'"{company}"'
    links: list[PeopleLink] = []
    seen: set[str] = set()

    def _add(label: str, query: str) -> None:
        key = query.lower()
        if key in seen:
            return
        seen.add(key)
        links.append(PeopleLink(label=label, query=query, url=_build_url(query)))

    for label, persona in _DEFAULT_PERSONAS:
        _add(f"{label} — {company}", f"{quoted} {persona}")

    for kw in role_keywords or []:
        kw = (kw or "").strip()
        if not kw:
            continue
        _add(f"{kw.title()} — {company}", f"{quoted} {kw}")

    return links
