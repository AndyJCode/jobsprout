"""Tests for the quick-add URL flow: ATS detection, ATS-API fetchers
(with httpx mocked), generic HTML fallback, and insert_extracted writing
a fully-populated row + setting the stretch flag via select_resume."""

from __future__ import annotations

import json

import httpx
import pytest

import agents.scout.quick_add as qa
import data.db as db


# ── ATS detection ──────────────────────────────────────────────────


def test_detect_ats_by_host():
    assert qa.detect_ats("https://job-boards.greenhouse.io/scaleai/jobs/123") == "greenhouse"
    assert qa.detect_ats("https://boards.greenhouse.io/x/jobs/1") == "greenhouse"
    assert qa.detect_ats("https://jobs.lever.co/spotify/abc") == "lever"
    assert qa.detect_ats("https://jobs.ashbyhq.com/notion/xyz/application") == "ashby"
    assert qa.detect_ats("https://builtin.com/job/data-analyst/9999") == "builtin"
    assert qa.detect_ats("https://www.brex.com/careers/123") == "manual"
    assert qa.detect_ats("") == "manual"


# ── ATS fetchers (httpx mocked) ────────────────────────────────────


def _mock_get(url_response_map: dict[str, tuple[int, dict | str]]):
    """Return a function that mimics httpx.get for the given URLs."""
    def _get(url, **kw):
        for prefix, (status, payload) in url_response_map.items():
            if url.startswith(prefix):
                resp = httpx.Response(
                    status, text=(payload if isinstance(payload, str)
                                  else json.dumps(payload)),
                    request=httpx.Request("GET", url))
                return resp
        raise AssertionError(f"unmocked URL: {url}")
    return _get


def test_fetch_greenhouse_parses_list_and_filters(monkeypatch):
    api = "https://boards-api.greenhouse.io/v1/boards/scaleai/jobs?content=true"
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        api: (200, {"jobs": [
            {"id": 999, "title": "Wrong Role", "content": "<p>nope</p>"},
            {"id": 4536659005,
             "title": "Applied AI Engineer, Enterprise",
             "content": "<p>Build agents</p>",
             "company": {"name": "Scale AI"},
             "location": {"name": "New York, NY"}},
        ]}),
    }))
    j = qa._fetch_greenhouse(
        "https://job-boards.greenhouse.io/scaleai/jobs/4536659005")
    assert j.source == "greenhouse"
    assert j.title == "Applied AI Engineer, Enterprise"
    assert j.company == "Scale AI"
    assert "Build agents" in j.raw_jd_html
    assert not j.warnings


def test_fetch_greenhouse_warns_when_id_not_in_board(monkeypatch):
    api = "https://boards-api.greenhouse.io/v1/boards/scaleai/jobs?content=true"
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        api: (200, {"jobs": [{"id": 1, "title": "Other"}]}),
    }))
    j = qa._fetch_greenhouse(
        "https://job-boards.greenhouse.io/scaleai/jobs/999")
    assert not j.title
    assert any("not found" in w.lower() for w in j.warnings)


def test_fetch_lever_parses_api(monkeypatch):
    api = "https://api.lever.co/v0/postings/spotify/abc?mode=json"
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        api: (200, {
            "text": "ML Engineer I",
            "categories": {"location": "New York"},
            "descriptionPlain": "Build ML models.",
        }),
    }))
    j = qa._fetch_lever("https://jobs.lever.co/spotify/abc")
    assert j.source == "lever"
    assert j.title == "ML Engineer I"
    assert j.company == "Spotify"   # title-cased from slug
    assert "Build ML models" in j.raw_jd_html


def test_fetch_ashby_filters_to_job_id(monkeypatch):
    api = ("https://api.ashbyhq.com/posting-api/job-board/notion"
           "?includeCompensation=true")
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        api: (200, {
            "jobs": [
                {"id": "other", "title": "Other Role"},
                {"id": "target", "title": "Outbound BDR",
                 "location": "NYC", "descriptionHtml": "<p>Sales</p>"},
            ],
        }),
    }))
    j = qa._fetch_ashby("https://jobs.ashbyhq.com/notion/target")
    assert j.title == "Outbound BDR"
    assert j.location == "NYC"
    assert "Sales" in j.raw_jd_html


def test_fetch_ashby_warns_when_job_id_missing(monkeypatch):
    api = ("https://api.ashbyhq.com/posting-api/job-board/notion"
           "?includeCompensation=true")
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        api: (200, {"jobs": [{"id": "other", "title": "X"}]}),
    }))
    j = qa._fetch_ashby("https://jobs.ashbyhq.com/notion/missing")
    assert not j.title
    assert any("not found" in w.lower() for w in j.warnings)


def test_fetch_generic_html_extracts_title_company_from_og(monkeypatch):
    html = """
    <html><head>
      <title>Senior Data Engineer at Brex — Careers</title>
      <meta property="og:title" content="Senior Data Engineer - Brex">
      <meta property="og:site_name" content="Brex Careers">
    </head><body><h1>Senior Data Engineer</h1>
      <p>Join us to build pipelines.</p>
    </body></html>
    """.strip()
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        "https://www.brex.com/": (200, html),
    }))
    j = qa._fetch_generic_html("https://www.brex.com/careers/123")
    # Title split on ' - ' or ' — '; the og:title wins because it appears first.
    assert "Senior Data Engineer" in j.title
    assert "Brex" in j.company
    assert "build pipelines" in j.raw_jd_html


def test_fetch_generic_html_prefers_jobposting_ldjson(monkeypatch):
    # Corporate careers pages (BoA, JPMC, Phenom-hosted, …) embed schema.org
    # JobPosting JSON-LD. It must win over the misleading <title>/meta tags —
    # the meta path parsed a BoA page into company='Multiple Locations' with a
    # 95 KB whole-page 'JD' that broke scoring + cover-letter generation.
    desc = "<p>" + "Analyze strategy and management data. " * 20 + "</p>"
    ldjson = json.dumps({
        "@context": "https://schema.org", "@type": "JobPosting",
        "title": "Strategy Summer Analyst - 2027",
        "hiringOrganization": {"@type": "Organization",
                               "name": "Bank of America"},
        "jobLocation": [
            {"@type": "Place", "address": {"addressLocality": "New York",
                                           "addressRegion": "New York"}},
            {"@type": "Place", "address": {"addressLocality": "Charlotte",
                                           "addressRegion": "North Carolina"}},
        ],
        "description": desc,
    })
    html = f"""
    <html><head>
      <title>Job ID:14443 - Strategy Summer Analyst - Multiple Locations</title>
      <script type="application/ld+json">{ldjson}</script>
    </head><body><nav>The campus experience Student programs</nav></body></html>
    """.strip()
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        "https://careers.bankofamerica.com/": (200, html),
    }))
    j = qa._fetch_generic_html(
        "https://careers.bankofamerica.com/en-us/students/job-detail/14443/x")
    assert j.title == "Strategy Summer Analyst - 2027"
    assert j.company == "Bank of America"          # NOT 'Multiple Locations'
    assert "New York, New York" in j.location
    assert "Analyze strategy" in j.raw_jd_html     # the real JD…
    assert "campus experience" not in j.raw_jd_html  # …not the page chrome


def test_ldjson_graph_and_type_list_handled():
    ldjson = json.dumps({"@graph": [
        {"@type": "WebSite", "name": "x"},
        {"@type": ["JobPosting"], "title": "Analyst",
         "hiringOrganization": {"name": "Acme"},
         "description": "d" * 300},
    ]})
    html = f'<script type="application/ld+json">{ldjson}</script>'
    jp = qa._jobposting_ldjson(html)
    assert jp and jp["title"] == "Analyst"


# ── insert_extracted: writes a row + runs select_resume ────────────


@pytest.fixture
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "qa.db")
    db.init_db()
    yield


def test_insert_extracted_writes_row_and_sets_flags(tmp_db):
    j = qa.ExtractedJob(
        url="https://job-boards.greenhouse.io/scaleai/jobs/9001",
        source="greenhouse", source_id="9001",
        company="Scale AI", title="Staff Software Engineer",
        location="Remote", raw_jd_html="<p>Build platform.</p>",
    )
    job_id = qa.insert_extracted(j)
    with db.get_connection() as conn:
        row = dict(conn.execute(
            "SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    assert row["company"] == "Scale AI"
    assert row["title"] == "Staff Software Engineer"
    assert row["source"] == "greenhouse"
    assert row["raw_jd_html"].startswith("<p>")
    assert row["status"] == "scored"
    # 'Staff' title -> stretch flag fires via _finalize_stretch.
    assert row["stretch"] == 1
    # recommended_resume is populated by select_resume.
    assert row["recommended_resume"]


def test_insert_extracted_honors_overrides(tmp_db):
    j = qa.ExtractedJob(
        url="https://example.com/careers/42",
        source="manual", source_id="42",
        title="Senior Data Engineer",  # senior in original
        company="ExampleCo",
        raw_jd_html="<p>JD</p>",
    )
    # User edits the title to a junior version before commit.
    job_id = qa.insert_extracted(
        j, title_override="Junior Data Engineer",
        company_override="Better Name")
    with db.get_connection() as conn:
        row = dict(conn.execute(
            "SELECT title, company, stretch FROM jobs WHERE id=?",
            (job_id,)).fetchone())
    assert row["title"] == "Junior Data Engineer"
    assert row["company"] == "Better Name"
    assert row["stretch"] == 0   # junior title -> not stretch


# ── JS-blocked detection (iCIMS / Workday / Cloudflare) ────────────


def test_looks_js_blocked_detects_disabled_banner():
    html = "<html><body>JavaScript is disabled on this browser.</body></html>"
    assert qa._looks_js_blocked(html, 405) is True


def test_looks_js_blocked_detects_cloudflare_challenge():
    html = "<html><body>cf-browser-verification challenge.</body></html>"
    assert qa._looks_js_blocked(html, 200) is True


def test_looks_js_blocked_detects_tiny_4xx_body():
    # Short body on a 4xx is the classic bot-block fingerprint.
    assert qa._looks_js_blocked("x" * 500, 403) is True
    # A real 4xx with a substantial body (proper error page) is NOT a block.
    assert qa._looks_js_blocked("x" * 5000, 403) is False


def test_looks_js_blocked_passes_through_real_pages():
    html = "<html><head><title>Real Job</title></head><body>" + ("y" * 5000) + "</body></html>"
    assert qa._looks_js_blocked(html, 200) is False


def test_fetch_generic_html_bails_out_on_js_blocked(monkeypatch):
    # Simulate an iCIMS-style 405 with the 'JavaScript is disabled' banner.
    blocked = "<html><body>JavaScript is disabled on this browser.</body></html>"
    monkeypatch.setattr(qa.httpx, "get", _mock_get({
        "https://careers-appliedsystems.icims.com/": (405, blocked),
    }))
    j = qa._fetch_generic_html(
        "https://careers-appliedsystems.icims.com/jobs/7390/associate-ai-engineer/job")
    # Bail-out leaves title/company/body empty so the UI shows nothing
    # garbage — the user is told to paste the JD manually instead.
    assert j.title == ""
    assert j.company == ""
    assert j.raw_jd_html == ""
    # Warning is clear and actionable.
    assert any("javascript" in w.lower() or "paste" in w.lower()
               for w in j.warnings)


# ── known JS-required hosts: fast-path, NO fetch attempted ─────────


def test_is_js_required_host():
    assert qa._is_js_required_host("https://x.icims.com/jobs/1") is True
    assert qa._is_js_required_host("https://acme.wd1.myworkdayjobs.com/x") is True
    assert qa._is_js_required_host("https://jobs.lever.co/spotify/abc") is False
    assert qa._is_js_required_host("https://www.brex.com/careers/1") is False
    assert qa._is_js_required_host("") is False


def test_fetch_generic_html_icims_workday_fast_path_skips_fetch(monkeypatch):
    # Known JS-required hosts must NOT attempt a fetch at all — that's what
    # caused the multi-second hang. If httpx.get is called, fail loudly.
    def _boom(*a, **k):
        raise AssertionError("should not fetch a known JS-required host")
    monkeypatch.setattr(qa.httpx, "get", _boom)

    j = qa._fetch_generic_html(
        "https://acme.wd1.myworkdayjobs.com/careers/job/123")
    assert j.title == "" and j.company == "" and j.raw_jd_html == ""
    assert any("paste" in w.lower() for w in j.warnings)

    j2 = qa._fetch_generic_html(
        "https://careers-appliedsystems.icims.com/jobs/7390/job")
    assert any("javascript" in w.lower() or "paste" in w.lower()
               for w in j2.warnings)


# ── jd_body_override (user pastes their own JD text) ───────────────


def test_insert_extracted_uses_jd_body_override_when_provided(tmp_db):
    # User pasted text typically arrives as plain text, not HTML — the
    # selector + downstream extractor handle both.
    pasted = ("We are hiring a Junior Data Analyst to build dashboards "
              "and run SQL queries against our warehouse.")
    j = qa.ExtractedJob(
        url="https://careers-appliedsystems.icims.com/jobs/7390/job",
        source="manual", source_id="7390",
        title="Junior Data Analyst", company="Applied Systems",
        raw_jd_html="",  # fetch was JS-blocked; nothing came back
    )
    job_id = qa.insert_extracted(j, jd_body_override=pasted)
    with db.get_connection() as conn:
        row = dict(conn.execute(
            "SELECT raw_jd_html, recommended_resume FROM jobs WHERE id=?",
            (job_id,)).fetchone())
    assert "dashboards" in row["raw_jd_html"]
    # The selector ran against the pasted body — so a résumé got picked.
    assert row["recommended_resume"]


def test_insert_extracted_override_replaces_fetched_body(tmp_db):
    # If the user pastes something, it REPLACES whatever was fetched.
    j = qa.ExtractedJob(
        url="https://example.com/job/1", source="manual", source_id="1",
        title="Data Analyst", company="Acme",
        raw_jd_html="<p>Old fetched body — to be replaced.</p>",
    )
    job_id = qa.insert_extracted(
        j, jd_body_override="Brand-new pasted description.")
    with db.get_connection() as conn:
        body = conn.execute(
            "SELECT raw_jd_html FROM jobs WHERE id=?", (job_id,)
        ).fetchone()[0]
    assert "Old fetched body" not in body
    assert "Brand-new pasted description" in body


def test_insert_extracted_keeps_fetched_body_when_override_blank(tmp_db):
    # Empty/whitespace override means: keep the fetched body untouched.
    j = qa.ExtractedJob(
        url="https://example.com/job/2", source="manual", source_id="2",
        title="Data Analyst", company="Acme",
        raw_jd_html="<p>Fetched body kept.</p>",
    )
    job_id = qa.insert_extracted(j, jd_body_override="   \n  ")
    with db.get_connection() as conn:
        body = conn.execute(
            "SELECT raw_jd_html FROM jobs WHERE id=?", (job_id,)
        ).fetchone()[0]
    assert "Fetched body kept" in body


def test_insert_extracted_sets_evidence_score(tmp_db):
    # A quick-added job must get a real evidence score/flag immediately so it
    # ranks in the dashboard instead of sorting off the bottom (NULL).
    j = qa.ExtractedJob(
        url="https://x.test/ev1", source="manual", source_id="ev1",
        title="Junior Data Analyst", company="Acme",
        raw_jd_html="<p>Bachelor's in Economics preferred. Requirements: "
                    "Excel, SQL, Python. Salary $80,000.</p>")
    job_id = qa.insert_extracted(j)
    with db.get_connection() as conn:
        row = dict(conn.execute(
            "SELECT evidence_score, fit_flag, evidence_json FROM jobs WHERE id=?",
            (job_id,)).fetchone())
    assert row["evidence_score"] is not None and row["evidence_score"] > 0
    assert row["fit_flag"] in ("Strong fit", "Stretch", "Skip")
    disp = json.loads(row["evidence_json"])
    assert "breakdown" in disp and "required_skills" in disp
