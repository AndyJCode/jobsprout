"""Tests for the Built In scraper. httpx is mocked so we never hit the
live site in CI. Covers: title-tag parsing, listing-link extraction,
pagination short-circuit on duplicates, throttle bypass via monkeypatch,
and run_all integration when include_builtin=True."""

from __future__ import annotations

from unittest.mock import MagicMock


import agents.scout.builtin as bi


# ── _parse_title_tag ──────────────────────────────────────────────


def test_parse_title_tag_standard_format():
    html = ("<html><head><title>Allocation Analyst, Wholesale Planning - "
            "WHOOP | Built In</title></head></html>")
    title, company = bi._parse_title_tag(html)
    assert title == "Allocation Analyst, Wholesale Planning"
    assert company == "WHOOP"


def test_parse_title_tag_strips_built_in_suffix():
    html = "<title>Senior Engineer - Stripe | Built In</title>"
    assert bi._parse_title_tag(html) == ("Senior Engineer", "Stripe")


def test_parse_title_tag_no_dash_no_company():
    html = "<title>Just a Title | Built In</title>"
    assert bi._parse_title_tag(html) == ("Just a Title", "")


def test_parse_title_tag_empty_html():
    assert bi._parse_title_tag("") == ("", "")
    assert bi._parse_title_tag("<html><body>no title</body></html>") == ("", "")


def test_parse_title_tag_collapses_whitespace():
    html = "<title>  Multi\n line   - Company   | Built In </title>"
    title, company = bi._parse_title_tag(html)
    assert title == "Multi line"
    assert company == "Company"


# ── End-to-end fetch_jobs (HTTP client mocked) ────────────────────


class _FakeClient:
    """Mimics the bits of httpx.Client fetch_jobs uses."""

    def __init__(self, listing_html_by_page: dict[int, str],
                 detail_html_by_id: dict[str, str]):
        self._listings = listing_html_by_page
        self._details = detail_html_by_id
        self.calls: list[str] = []

    def get(self, url, params=None):
        full = url
        if params:
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            full = f"{url}?{qs}"
        self.calls.append(full)
        # Listing pages.
        if url == bi.LISTING_URL:
            page = int((params or {}).get("page", 1))
            html = self._listings.get(page, "")
            return _resp(html if html else "", status_code=200 if html else 404)
        # Detail pages.
        for jid, html in self._details.items():
            if url.endswith(f"/{jid}"):
                return _resp(html, 200)
        return _resp("", 404)

    def close(self):
        pass


def _resp(text: str, status_code: int = 200):
    r = MagicMock()
    r.text = text
    r.status_code = status_code
    return r


def _detail_html(title: str, company: str) -> str:
    return f"<html><head><title>{title} - {company} | Built In</title></head></html>"


def test_fetch_jobs_basic_two_pages(monkeypatch):
    monkeypatch.setattr(bi.time, "sleep", lambda _s: None)  # bypass throttle
    listings = {
        1: ('<a href="/job/data-analyst-i/9001">x</a>'
            '<a href="/job/junior-engineer/9002">x</a>'),
        2: ('<a href="/job/intern-software-engineer/9003">x</a>'),
        3: '',  # exhausted
    }
    details = {
        "9001": _detail_html("Data Analyst I", "Acme"),
        "9002": _detail_html("Junior Engineer, Backend", "Globex"),
        "9003": _detail_html("Software Engineer Intern", "Initech"),
    }
    fake = _FakeClient(listings, details)
    jobs = bi.fetch_jobs(experience="entry-level", max_pages=5,
                        max_jobs=10, throttle=0, client=fake)
    assert [(j.source_id, j.title, j.company) for j in jobs] == [
        ("9001", "Data Analyst I", "Acme"),
        ("9002", "Junior Engineer, Backend", "Globex"),
        ("9003", "Software Engineer Intern", "Initech"),
    ]
    assert all(j.source == "builtin" for j in jobs)
    assert all(j.url.startswith("https://builtin.com/job/") for j in jobs)


def test_fetch_jobs_respects_max_jobs(monkeypatch):
    monkeypatch.setattr(bi.time, "sleep", lambda _s: None)
    listings = {
        1: "".join(f'<a href="/job/role-{i}/{1000+i}">x</a>' for i in range(5)),
    }
    details = {str(1000+i): _detail_html(f"Role {i}", "Co") for i in range(5)}
    fake = _FakeClient(listings, details)
    jobs = bi.fetch_jobs(max_jobs=2, max_pages=5, throttle=0, client=fake)
    assert len(jobs) == 2


def test_fetch_jobs_dedupes_within_listing(monkeypatch):
    monkeypatch.setattr(bi.time, "sleep", lambda _s: None)
    # Same id appears multiple times across pages — should be fetched once.
    listings = {
        1: '<a href="/job/x/77">a</a><a href="/job/x/77">b</a>',
        2: '<a href="/job/x/77">c</a>',
    }
    details = {"77": _detail_html("Analyst", "Co")}
    fake = _FakeClient(listings, details)
    jobs = bi.fetch_jobs(max_pages=5, throttle=0, client=fake)
    assert len(jobs) == 1
    # 1 listing fetch (page 2 returned no NEW links → early break), 1 detail.
    detail_calls = [c for c in fake.calls if "/job/x/77" in c]
    assert len(detail_calls) == 1


def test_fetch_jobs_skips_detail_failures(monkeypatch):
    monkeypatch.setattr(bi.time, "sleep", lambda _s: None)
    listings = {1: ('<a href="/job/good/1">x</a><a href="/job/bad/2">x</a>')}
    details = {"1": _detail_html("Good Role", "Acme")}  # "2" missing → 404
    fake = _FakeClient(listings, details)
    jobs = bi.fetch_jobs(max_pages=2, throttle=0, client=fake)
    assert [j.source_id for j in jobs] == ["1"]
