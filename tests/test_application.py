"""
Tests for application assembly + gating (Phase 3.1).
Pure logic + tmp SQLite DB. No browser.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import data.db as db
from agents.applier import application as ap


@pytest.fixture(autouse=True)
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    db.init_db()
    yield


def _seed_job(company="Acme", title="Data Analyst", sid="1") -> int:
    with db.get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO jobs (source, source_id, company, title, url, status)
               VALUES ('greenhouse',?,?,?,?, 'scored')""",
            (sid, company, title, f"https://x/{sid}"),
        )
        return int(cur.lastrowid)


# ---- profile + hashing --------------------------------------------

@pytest.mark.skipif(
    not (Path(__file__).parents[1] / "data" / "applicant_profile.json").exists(),
    reason="applicant_profile.json is personal (gitignored), not in the repo",
)
def test_load_real_profile():
    p = ap.load_profile()
    assert p.full_name == "Andy Jiang"
    assert p.email == "andyjiang100@gmail.com"
    assert p.work_authorized_us is True
    assert p.requires_sponsorship is False


def test_content_hash_normalizes():
    a = ap.content_hash("Dear Team,\n\nHello   World.")
    b = ap.content_hash("dear team, hello world.")
    assert a == b                      # whitespace + case normalized
    assert a != ap.content_hash("different text")


# ---- preflight gates ----------------------------------------------

def test_preflight_ok_when_clear():
    r = ap.preflight("Acme", "A unique cover letter body.")
    assert r.ok and r.blockers == []


def test_preflight_blocks_on_daily_cap():
    for _ in range(5):  # MAX_APPLICATIONS_PER_DAY
        db.increment_application_count()
    r = ap.preflight("Acme", "letter")
    assert not r.ok
    assert any("Daily cap" in b for b in r.blockers)


def test_preflight_blocks_duplicate_same_job():
    job_id = _seed_job()
    ap.record_submitted_application(ap.Application(
        job_id=job_id, company="Acme", title="Data Analyst",
        url="https://x/1", cover_letter_text="Letter for the role."))
    # Re-applying to the SAME job is blocked (even with a new letter).
    r = ap.preflight("Acme", "A different letter.", job_id)
    assert not r.ok
    assert any("exact job" in b for b in r.blockers)


def test_preflight_allows_different_role_same_company():
    job1 = _seed_job(company="Acme", title="Data Analyst", sid="1")
    ap.record_submitted_application(ap.Application(
        job_id=job1, company="Acme", title="Data Analyst",
        url="https://x/1", cover_letter_text="Letter one."))
    # A DIFFERENT role at the same company is allowed.
    job2 = _seed_job(company="Acme", title="BI Analyst", sid="2")
    r = ap.preflight("Acme", "A second, distinct letter.", job2)
    assert r.ok and r.blockers == []
    assert any("applied to Acme before" in w for w in r.warnings)


def test_preflight_blocks_duplicate_cover_letter():
    job_id = _seed_job()
    app = ap.Application(job_id=job_id, company="Acme", title="Data Analyst",
                         url="https://x/1", cover_letter_text="My letter body.")
    ap.record_submitted_application(app)
    # Same letter text to a DIFFERENT company should still be refused.
    r = ap.preflight("OtherCo", "My letter body.")
    assert not r.ok
    assert any("Identical cover letter" in b for b in r.blockers)


# ---- recording ----------------------------------------------------

def test_record_submitted_application_effects():
    job_id = _seed_job(company="Beta")
    app = ap.Application(job_id=job_id, company="Beta", title="BI Analyst",
                         url="https://x/1", resume_path="Resume_Data_Analyst.pdf",
                         cover_letter_path="x.docx", cover_letter_text="Beta letter.")
    ap.record_submitted_application(app)

    with db.get_connection() as conn:
        a = conn.execute("SELECT * FROM applications").fetchone()
        j = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    assert a["status"] == "submitted"
    assert a["cover_letter_hash"] == ap.content_hash("Beta letter.")
    assert j["status"] == "applied"                # job marked applied
    assert db.get_today_counts()["applications"] == 1
    # the same job can't be applied to again
    assert db.is_job_already_applied(job_id) is True


def test_list_applications_and_status_update():
    job_id = _seed_job(company="Gamma", title="Analyst")
    ap.record_submitted_application(ap.Application(
        job_id=job_id, company="Gamma", title="Analyst", url="https://x/1",
        resume_path="Resume_Data_Analyst.pdf", cover_letter_path="g.pdf",
        cover_letter_text="Gamma letter."))
    rows = db.list_applications()
    assert len(rows) == 1
    r = rows[0]
    assert r["company"] == "Gamma" and r["title"] == "Analyst"
    assert r["status"] == "submitted"          # default at record time
    assert r["url"] == "https://x/1"           # joined from jobs
    assert r["notes"] == ""                    # default empty notes
    db.update_application_status(r["id"], "interview")
    assert db.list_applications()[0]["status"] == "interview"


def test_is_entry_level_title_and_junior_clause():
    # Title-level detection (Python helper).
    assert db.is_entry_level_title("Junior Data Analyst")
    assert db.is_entry_level_title("Data Analyst I")
    assert db.is_entry_level_title("New Grad Software Engineer")
    assert db.is_entry_level_title("Software Engineer Intern")
    assert not db.is_entry_level_title("Data Analyst II")
    assert not db.is_entry_level_title("Senior Data Analyst")
    assert not db.is_entry_level_title("Data Analyst")
    # 'associate' was deliberately excluded — too ambiguous.
    assert not db.is_entry_level_title("Associate Director")
    # 'intern' must NOT match 'International' / 'Internal' — common false
    # positives when using a naive substring search.
    assert not db.is_entry_level_title(
        "Strategic Finance Manager, International Public Sector")
    assert not db.is_entry_level_title("Internal Auditor")
    # But standalone 'intern' as a word IS detected.
    assert db.is_entry_level_title("Intern Software Engineer")
    assert db.is_entry_level_title("Software Engineer Intern")
    assert db.is_entry_level_title("Summer Intern, Data Science")

    # SQL clause: include_only=True shows only juniors.
    with db.get_connection() as conn:
        for sid, title in [("1", "Junior Data Analyst"),
                           ("2", "Data Analyst I"),
                           ("3", "Data Analyst"),
                           ("4", "Senior Data Analyst"),
                           ("5", "Data Analyst II"),
                           ("6", "Software Engineer Intern"),
                           ("7", "New Grad Software Engineer")]:
            conn.execute(
                """INSERT INTO jobs (source, source_id, company, title,
                                     url, status, fit_score)
                   VALUES ('greenhouse', ?, 'X', ?,
                           'https://x/'||?, 'scored', 0.8)""",
                (sid, title, sid))
        kept = conn.execute(
            f"SELECT source_id FROM jobs WHERE "
            f"{db.junior_title_clause(include_only=True)} ORDER BY source_id"
        ).fetchall()
    assert [r["source_id"] for r in kept] == ["1", "2", "6", "7"]


def test_senior_title_clause_hides_and_shows():
    # exclude=True -> AND of NOT-LIKE: title contains NO senior keyword.
    excl = db.senior_title_clause(exclude=True)
    assert " AND " in excl and "NOT LIKE" in excl
    # exclude=False -> OR of LIKE: title contains AT LEAST one senior keyword.
    incl = db.senior_title_clause(exclude=False)
    assert " OR " in incl and "LIKE" in incl and "NOT LIKE" not in incl
    # Sanity-check it actually filters real titles.
    with db.get_connection() as conn:
        for sid, title in [("1", "Data Analyst"),
                           ("2", "Senior Data Analyst"),
                           ("3", "Marketing Analytics Lead"),
                           ("4", "Engineering Manager"),
                           ("5", "Data Analyst III"),
                           ("6", "Junior Data Analyst")]:
            conn.execute(
                """INSERT INTO jobs (source, source_id, company, title,
                                     url, status, fit_score)
                   VALUES ('greenhouse', ?, 'X', ?, 'https://x/'||?, 'scored', 0.8)""",
                (sid, title, sid))
        kept = conn.execute(
            f"SELECT source_id FROM jobs WHERE {excl} ORDER BY source_id"
        ).fetchall()
    # Senior / Lead / Manager / III titles are filtered out; only the
    # entry-level / junior ones remain.
    assert [r["source_id"] for r in kept] == ["1", "6"]


def test_select_resume_flags_senior_titles_as_stretch():
    from agents.matcher.selector import select_resume
    # Senior title -> stretch + review_required, regardless of company / archetype.
    c = select_resume("Data Analyst III", "Brex")
    assert c.stretch is True and c.review_required is True
    c = select_resume("Marketing Analytics Lead", "OpenAI")
    assert c.stretch is True
    c = select_resume("Staff Software Engineer", "Stripe")
    assert c.stretch is True
    # JD says seniority='senior' even if title doesn't have a keyword.
    c = select_resume("Data Analyst", "Acme", seniority="senior")
    assert c.stretch is True
    # JD requires 5+ YOE.
    c = select_resume("Data Analyst", "Acme", years_required="5+")
    assert c.stretch is True
    # Plain non-senior title with no JD signals -> NOT stretch.
    c = select_resume("Data Analyst", "Acme")
    assert c.stretch is False


def test_location_where_clause_buckets():
    assert db.location_where_clause(None) == ""
    assert db.location_where_clause([]) == ""
    nyc = db.location_where_clause(["NYC"])
    assert "new york" in nyc.lower() and "nyc" in nyc.lower()
    rem = db.location_where_clause(["Remote"])
    assert "remote" in rem.lower()
    hyb = db.location_where_clause(["Hybrid"])
    assert "hybrid" in hyb.lower()
    # Multiple buckets are OR'd.
    both = db.location_where_clause(["NYC", "Remote"])
    assert " OR " in both and "new york" in both.lower() and "remote" in both.lower()
    # Unknown buckets are silently dropped.
    assert db.location_where_clause(["Mars"]) == ""


def test_location_where_clause_filters_real_jobs():
    # Seed three jobs with different location strings, run a tiny query
    # against the actual SQL fragment to confirm it filters as expected.
    with db.get_connection() as conn:
        for sid, loc in [("1", "New York, NY"),
                         ("2", "Remote - US"),
                         ("3", "San Francisco, CA")]:
            conn.execute(
                """INSERT INTO jobs (source, source_id, company, title,
                                     url, location, status)
                   VALUES ('greenhouse', ?, 'X', 'role',
                           'https://x/' || ?, ?, 'scored')""",
                (sid, sid, loc))
        frag = db.location_where_clause(["NYC", "Remote"])
        rows = conn.execute(
            f"SELECT source_id FROM jobs WHERE {frag} ORDER BY source_id"
        ).fetchall()
    assert [r["source_id"] for r in rows] == ["1", "2"]


def test_set_job_starred_toggles_value():
    job_id = _seed_job(company="Sigma", title="Analyst")
    with db.get_connection() as conn:
        # Default starred=0.
        assert conn.execute(
            "SELECT starred FROM jobs WHERE id=?", (job_id,)
        ).fetchone()["starred"] == 0
    db.set_job_starred(job_id, True)
    with db.get_connection() as conn:
        assert conn.execute(
            "SELECT starred FROM jobs WHERE id=?", (job_id,)
        ).fetchone()["starred"] == 1
    db.set_job_starred(job_id, False)
    with db.get_connection() as conn:
        assert conn.execute(
            "SELECT starred FROM jobs WHERE id=?", (job_id,)
        ).fetchone()["starred"] == 0


def test_application_status_counts():
    # No applications -> empty dict.
    assert db.application_status_counts() == {}
    # Record 3 apps then flip statuses; counts should reflect the latest state.
    for company, sid in [("A", "1"), ("B", "2"), ("C", "3")]:
        jid = _seed_job(company=company, title="role", sid=sid)
        ap.record_submitted_application(ap.Application(
            job_id=jid, company=company, title="role",
            url=f"https://x/{sid}", resume_path="r.pdf",
            cover_letter_path="cl.pdf", cover_letter_text=f"unique-{sid}"))
    apps = db.list_applications()
    db.update_application_status(apps[0]["id"], "interview")
    db.update_application_status(apps[1]["id"], "offer")
    counts = db.application_status_counts()
    assert counts.get("submitted") == 1
    assert counts.get("interview") == 1
    assert counts.get("offer") == 1


def test_application_notes_persist():
    job_id = _seed_job(company="Delta", title="BI")
    ap.record_submitted_application(ap.Application(
        job_id=job_id, company="Delta", title="BI", url="https://x/1",
        resume_path="Resume_Data_Analyst.pdf", cover_letter_path="d.pdf",
        cover_letter_text="Delta letter."))
    app_id = db.list_applications()[0]["id"]
    assert db.list_applications()[0]["notes"] == ""
    db.update_application_notes(app_id, "called recruiter 5/24")
    assert db.list_applications()[0]["notes"] == "called recruiter 5/24"
    # Empty string clears the note.
    db.update_application_notes(app_id, "")
    assert db.list_applications()[0]["notes"] == ""
