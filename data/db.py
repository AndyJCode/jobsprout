"""
Database module — initializes and provides access to JobSprout's SQLite database.

All tables are created here. Other modules import get_connection() to interact
with the database. The DB file lives at data/jobsprout.db.

Tables:
    jobs              — scraped job postings with match scores
    applications      — submitted applications and their status
    cloud_usage       — every Anthropic API call logged for budget tracking
    linkedin_targets  — people we've identified for networking
    daily_counters    — spam cap enforcement (5/day, 30/week applications)
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, UTC
from pathlib import Path
from collections.abc import Generator

DB_PATH = Path(__file__).resolve().parent / "jobsprout.db"

# All table creation statements in one place.
_SCHEMA = """
-- Scraped jobs from Greenhouse, Lever, Ashby, LinkedIn.
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,              -- "greenhouse", "lever", "ashby", "linkedin"
    source_id TEXT NOT NULL,           -- the ATS's own job ID
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    posted_at TEXT,                    -- ISO date or null if unknown
    url TEXT NOT NULL,
    raw_jd_html TEXT,                  -- original HTML for reference
    parsed_jd_json TEXT,              -- structured extraction output (JSON string)
    status TEXT NOT NULL DEFAULT 'new', -- new, scored, applied, rejected, expired
    fit_score REAL,                    -- 0.0 to 1.0 match score
    match_explanation TEXT,            -- one-liner "why this matches"
    recommended_resume TEXT,           -- filename from data/resumes/
    archetype TEXT,                    -- TECH_DATA, FINANCE_RESEARCH, etc.
    review_required INTEGER DEFAULT 0, -- 1 if Andy needs to manually approve
    stretch INTEGER DEFAULT 0,         -- 1 if role is above Andy's experience level
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source, source_id)          -- prevent duplicate scrapes
);

-- Applications we've submitted or are preparing.
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    applied_at TEXT,                   -- ISO datetime when actually submitted
    resume_used TEXT NOT NULL,         -- filename from data/resumes/
    cover_letter_path TEXT,            -- path to generated cover letter file
    cover_letter_hash TEXT,            -- SHA-256 hash to block identical content
    premium_used INTEGER DEFAULT 0,    -- 1 if Premium mode was used
    status TEXT NOT NULL DEFAULT 'draft', -- draft, ready, submitted, interview, rejected
    callback_at TEXT,                  -- when to follow up
    notes TEXT NOT NULL DEFAULT ''     -- free-text follow-up memo, edited from the Applications page
);

-- Every cloud API call, for budget tracking.
CREATE TABLE IF NOT EXISTS cloud_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    task_type TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    est_cost_usd REAL NOT NULL
);

-- People identified for LinkedIn outreach.
CREATE TABLE IF NOT EXISTS linkedin_targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_url TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    headline TEXT,
    company TEXT,
    generated_note TEXT,              -- the drafted connection note
    note_hash TEXT,                    -- SHA-256 to block identical notes
    status TEXT NOT NULL DEFAULT 'drafted', -- drafted, sent, accepted, ignored
    sent_at TEXT
);

-- Daily/weekly counters for spam cap enforcement.
-- One row per date. Incremented as actions happen.
CREATE TABLE IF NOT EXISTS daily_counters (
    date TEXT PRIMARY KEY,
    applications_count INTEGER NOT NULL DEFAULT 0,
    linkedin_notes_count INTEGER NOT NULL DEFAULT 0
);

-- One row per pipeline run, for history + the dashboard's last-run stamp.
CREATE TABLE IF NOT EXISTS pipeline_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',  -- running, complete, failed
    summary_json TEXT                        -- per-node summary as JSON
);

-- One row per freshness check (ATS-board verification of which jobs are
-- still live). The dashboard reads the latest row to show "last checked"
-- and to auto-trigger a fresh check once 24h have elapsed.
CREATE TABLE IF NOT EXISTS freshness_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at TEXT NOT NULL DEFAULT (datetime('now')),
    expired_count INTEGER NOT NULL DEFAULT 0
);
"""


def init_db() -> None:
    """Create all tables if they don't exist. Safe to call multiple times.
    Also runs idempotent ALTER-TABLE migrations for columns/indexes that
    were added after the table was first created."""
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(_SCHEMA)
    # Migration: applications.notes (added Phase 3.5). ALTER errors when the
    # column already exists; swallow that specific case so init_db stays
    # idempotent on existing DBs.
    try:
        conn.execute("ALTER TABLE applications ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    # Migration: jobs.starred (Phase 3.6 — star/pin for shortlisting).
    try:
        conn.execute("ALTER TABLE jobs ADD COLUMN starred INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Migration: evidence-overlap scoring (Phase 5 matcher refactor). A
    # rule-based score (0..150), a Strong/Stretch/Skip flag, and a JSON blob of
    # the parsed signals + breakdown so the dashboard can show WHY.
    for _col, _decl in (("evidence_score", "INTEGER"),
                        ("fit_flag", "TEXT"),
                        ("evidence_json", "TEXT")):
        try:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {_col} {_decl}")
        except sqlite3.OperationalError:
            pass
    # Indexes for the common UI queries on a 5k+ row jobs table. CREATE
    # INDEX IF NOT EXISTS is idempotent.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status_fit "
                 "ON jobs(status, fit_score DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_fit ON jobs(fit_score DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_evidence "
                 "ON jobs(evidence_score DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_applications_job_id "
                 "ON applications(job_id)")
    conn.commit()
    conn.close()


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    """Context manager that provides a database connection with auto-commit."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --- Helper functions for the spam caps (HARD-CODED limits from CLAUDE.md) ---

MAX_APPLICATIONS_PER_DAY = 5
MAX_APPLICATIONS_PER_WEEK = 30
MAX_LINKEDIN_NOTES_PER_DAY = 15
MAX_LINKEDIN_NOTES_PER_WEEK = 75


# Senior-/junior-keyword detection + location buckets are now USER-EDITABLE
# via data/user_preferences.json (the Settings page rewrites it). The
# helpers below read prefs at call time so changes take effect immediately
# in the running app (after Streamlit's next rerun).


def senior_title_keywords() -> list[str]:
    """Senior-title keywords from user prefs (lowercased)."""
    from data.user_preferences import senior_keywords
    return senior_keywords()


def junior_title_keywords() -> list[str]:
    """Junior-title keywords from user prefs (lowercased)."""
    from data.user_preferences import junior_keywords
    return junior_keywords()


def location_buckets_list() -> list[str]:
    """Bucket names (in insertion order) from user prefs."""
    from data.user_preferences import location_buckets
    return list(location_buckets().keys())


def _escape_sql_like(kw: str) -> str:
    """SQLite LIKE doesn't need quoting beyond escaping single quotes."""
    return kw.replace("'", "''")


def senior_title_clause(*, exclude: bool) -> str:
    """SQL fragment for senior-title detection on `jobs.title`.

    exclude=True  -> 'title does NOT match any senior keyword'  (hides senior+).
    exclude=False -> 'title matches at least one senior keyword' (shows senior+).
    Keywords are pulled live from user preferences.
    """
    kws = senior_title_keywords()
    if not kws:
        # No keywords configured -> the filter is a no-op. Return a tautology
        # so callers can AND it in safely.
        return "1=1" if exclude else "0=1"
    op = "NOT LIKE" if exclude else "LIKE"
    glue = " AND " if exclude else " OR "
    parts = [f"LOWER(title) {op} '%{_escape_sql_like(kw)}%'" for kw in kws]
    return "(" + glue.join(parts) + ")"


def _intern_word_match(title_lower: str) -> bool:
    """True iff 'intern' appears as a standalone word in `title_lower`.
    Excludes 'international', 'internal', etc."""
    if " intern" in title_lower:
        idx = title_lower.index(" intern") + len(" intern")
        if idx >= len(title_lower) or title_lower[idx] in (" ", ",", "-", "/"):
            return True
    if title_lower.startswith("intern "):
        return True
    return title_lower == "intern"


def is_entry_level_title(title: str) -> bool:
    """Python equivalent of junior_title_clause — used by the dashboard
    cards to render the 🌱 ENTRY badge."""
    low = (title or "").lower()
    if any(k in low for k in junior_title_keywords()):
        return True
    if _intern_word_match(low):
        return True
    return low.endswith(" i")


def junior_title_clause(*, include_only: bool) -> str:
    """SQL fragment for entry/junior-title detection on `jobs.title`.

    include_only=True  -> show ONLY junior titles.
    include_only=False -> NOT junior (the negation).

    Pulled live from user prefs. 'intern' is matched with word-boundary
    patterns so 'International' / 'Internal' don't false-positive. The
    Roman-numeral 'I' suffix is matched via '% i'.
    """
    kws = junior_title_keywords()
    subs = [f"LOWER(title) LIKE '%{_escape_sql_like(kw)}%'" for kw in kws]
    # 'intern' as a standalone word.
    subs.append("LOWER(title) LIKE '%intern'")
    subs.append("LOWER(title) LIKE '%intern %'")
    subs.append("LOWER(title) LIKE '%intern,%'")
    subs.append("LOWER(title) LIKE '%intern-%'")
    subs.append("LOWER(title) LIKE 'intern %'")
    subs.append("LOWER(title) LIKE '% i'")
    expr = "(" + " OR ".join(subs) + ")"
    return expr if include_only else f"NOT {expr}"


def location_where_clause(locations: list[str] | None) -> str:
    """Parenthesised SQL fragment matching ANY of the chosen location
    buckets, or '' if no filter. Pulled live from user prefs."""
    if not locations:
        return ""
    from data.user_preferences import location_buckets
    buckets = location_buckets()
    or_groups: list[str] = []
    for name in locations:
        kws = buckets.get(name) or []
        if not kws:
            continue
        kw_likes = [f"LOWER(location) LIKE '%{_escape_sql_like(k)}%'" for k in kws]
        or_groups.append("(" + " OR ".join(kw_likes) + ")")
    return "(" + " OR ".join(or_groups) + ")" if or_groups else ""


def max_years_clause(max_years: int | None) -> str:
    """Filter jobs whose JD requires >max_years YOE.

    Only effective on jobs that have a parsed_jd_json (the extractor only
    runs on the top-K shortlist), so this strictly reduces the visible
    set when the prefs filter is set. Jobs without parsed JD (and thus
    no years_experience field) are kept — better to show than hide.
    Returns '' when no filter is active.
    """
    if max_years is None:
        return ""
    return (
        "(json_extract(parsed_jd_json, '$.years_experience') IS NULL OR "
        "CAST(REPLACE(REPLACE("
        "  json_extract(parsed_jd_json, '$.years_experience'), '+',''),"
        "  '-',' ') AS INTEGER) <= " + str(int(max_years)) + ")"
    )


def employment_type_clause(types: list[str] | None) -> str:
    """Best-effort filter against parsed_jd_json.employment_type. Most
    parsed JDs don't currently carry this field, so the clause keeps
    jobs whose value is NULL. Empty `types` = no filter."""
    if not types:
        return ""
    sane = [_escape_sql_like(str(t).lower()) for t in types if str(t).strip()]
    if not sane:
        return ""
    in_list = ",".join(f"'{t}'" for t in sane)
    return (
        "(json_extract(parsed_jd_json, '$.employment_type') IS NULL OR "
        f"LOWER(json_extract(parsed_jd_json, '$.employment_type')) IN ({in_list}))"
    )


def get_today_counts() -> dict[str, int]:
    """Get today's application and LinkedIn note counts."""
    today = date.today().isoformat()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT applications_count, linkedin_notes_count FROM daily_counters WHERE date = ?",
            (today,),
        ).fetchone()
    if row:
        return {"applications": row["applications_count"], "linkedin_notes": row["linkedin_notes_count"]}
    return {"applications": 0, "linkedin_notes": 0}


def get_week_counts() -> dict[str, int]:
    """Get this week's (last 7 days) totals."""
    week_ago = (date.today() - timedelta(days=6)).isoformat()
    with get_connection() as conn:
        row = conn.execute(
            """SELECT COALESCE(SUM(applications_count), 0) as apps,
                      COALESCE(SUM(linkedin_notes_count), 0) as notes
               FROM daily_counters WHERE date >= ?""",
            (week_ago,),
        ).fetchone()
    return {"applications": row["apps"], "linkedin_notes": row["notes"]}


def can_apply() -> tuple[bool, str]:
    """Check if we're within daily and weekly application caps."""
    today = get_today_counts()
    week = get_week_counts()
    if today["applications"] >= MAX_APPLICATIONS_PER_DAY:
        return False, f"Daily cap reached ({MAX_APPLICATIONS_PER_DAY}/day)"
    if week["applications"] >= MAX_APPLICATIONS_PER_WEEK:
        return False, f"Weekly cap reached ({MAX_APPLICATIONS_PER_WEEK}/week)"
    return True, "OK"


def can_send_linkedin_note() -> tuple[bool, str]:
    """Check if we're within daily and weekly LinkedIn note caps."""
    today = get_today_counts()
    week = get_week_counts()
    if today["linkedin_notes"] >= MAX_LINKEDIN_NOTES_PER_DAY:
        return False, f"Daily cap reached ({MAX_LINKEDIN_NOTES_PER_DAY}/day)"
    if week["linkedin_notes"] >= MAX_LINKEDIN_NOTES_PER_WEEK:
        return False, f"Weekly cap reached ({MAX_LINKEDIN_NOTES_PER_WEEK}/week)"
    return True, "OK"


def is_job_already_applied(job_id: int | None) -> bool:
    """True if we've already recorded an application for this exact job.

    Policy: multiple DIFFERENT roles at the same company are allowed; only a
    repeat application to the same posting is blocked.
    """
    if job_id is None:
        return False
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM applications WHERE job_id = ? LIMIT 1", (job_id,)
        ).fetchone()
    return row is not None


def count_company_applications(company: str) -> int:
    """How many applications we've already submitted to this company across
    any role. Informational only — not a blocker."""
    normalized = (company or "").strip().lower()
    with get_connection() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS n
               FROM applications a JOIN jobs j ON j.id = a.job_id
               WHERE LOWER(TRIM(j.company)) = ?""",
            (normalized,),
        ).fetchone()
    return int(row["n"]) if row else 0


def list_applications() -> list[dict]:
    """Every recorded application, newest first, joined to its job (company,
    title, url, source). Includes the user's notes column. Used by the
    Applications history page."""
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT a.id, a.job_id, a.applied_at, a.resume_used,
                      a.cover_letter_path, a.status, a.notes,
                      j.company, j.title, j.url, j.source
               FROM applications a
               LEFT JOIN jobs j ON j.id = a.job_id
               ORDER BY a.applied_at DESC, a.id DESC"""
        ).fetchall()
    return [dict(r) for r in rows]


def update_application_status(application_id: int, status: str) -> None:
    """Set the status of a recorded application (outcome tracking:
    submitted -> interview -> offer / rejected / withdrawn)."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE applications SET status = ? WHERE id = ?",
            (status, application_id),
        )


def application_status_counts() -> dict[str, int]:
    """Counts of applications grouped by status. Used by the dashboard's
    quick stats row (Submitted / Interview / Offer / Rejected / Withdrawn)."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM applications GROUP BY status"
        ).fetchall()
    return {r["status"]: int(r["c"]) for r in rows}


def application_status_counts_by_resume() -> dict[str, dict[str, int]]:
    """Like application_status_counts() but split per résumé variant:
    {resume_filename: {status: count}}. Lets the dashboard show which résumé
    draws the best response rate (Andy keeps several variants)."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT resume_used, status, COUNT(*) AS c FROM applications "
            "GROUP BY resume_used, status"
        ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        out.setdefault(r["resume_used"] or "—", {})[r["status"]] = int(r["c"])
    return out


def outreach_status_counts() -> dict[str, int]:
    """Counts of LinkedIn outreach targets grouped by status
    (drafted / sent / accepted / ignored). Powers the Outreach page's
    response-rate summary."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM linkedin_targets GROUP BY status"
        ).fetchall()
    return {r["status"]: int(r["c"]) for r in rows}


def set_job_starred(job_id: int, starred: bool) -> None:
    """Star/unstar a job (used by the dashboard's ⭐ button to build a
    shortlist). starred=0 / 1 lives directly on the jobs row."""
    with get_connection() as conn:
        conn.execute("UPDATE jobs SET starred = ? WHERE id = ?",
                     (1 if starred else 0, int(job_id)))


def update_application_notes(application_id: int, notes: str) -> None:
    """Save a free-text follow-up memo for one application (e.g. 'called
    recruiter 5/24', 'follow up Monday'). Empty string is fine."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE applications SET notes = ? WHERE id = ?",
            (notes or "", application_id),
        )


def increment_application_count() -> None:
    """Increment today's application counter."""
    today = date.today().isoformat()
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO daily_counters (date, applications_count, linkedin_notes_count)
               VALUES (?, 1, 0)
               ON CONFLICT(date) DO UPDATE SET applications_count = applications_count + 1""",
            (today,),
        )


def increment_linkedin_count() -> None:
    """Increment today's LinkedIn note counter."""
    today = date.today().isoformat()
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO daily_counters (date, applications_count, linkedin_notes_count)
               VALUES (?, 0, 1)
               ON CONFLICT(date) DO UPDATE SET linkedin_notes_count = linkedin_notes_count + 1""",
            (today,),
        )


def upsert_jobs(jobs: list[dict]) -> dict[str, int]:
    """
    Insert scraped jobs, skipping any that already exist.

    Uses INSERT OR IGNORE on the UNIQUE(source, source_id) constraint so a
    re-scrape never overwrites downstream enrichment (fit_score, status,
    parsed_jd_json, etc.) on jobs we've already processed.

    Each dict needs: source, source_id, company, title, location,
    posted_at, url, raw_jd_html.

    Returns {"inserted": N, "skipped": M}.
    """
    if not jobs:
        return {"inserted": 0, "skipped": 0}

    inserted = 0
    with get_connection() as conn:
        for j in jobs:
            cur = conn.execute(
                """INSERT OR IGNORE INTO jobs
                   (source, source_id, company, title, location,
                    posted_at, url, raw_jd_html)
                   VALUES (:source, :source_id, :company, :title, :location,
                           :posted_at, :url, :raw_jd_html)""",
                {
                    "source": j["source"],
                    "source_id": j["source_id"],
                    "company": j["company"],
                    "title": j["title"],
                    "location": j.get("location", ""),
                    "posted_at": j.get("posted_at"),
                    "url": j["url"],
                    "raw_jd_html": j.get("raw_jd_html", ""),
                },
            )
            if cur.rowcount > 0:
                inserted += 1
    return {"inserted": inserted, "skipped": len(jobs) - inserted}


def start_pipeline_run() -> int:
    """Open a pipeline run row; returns its id."""
    now = datetime.now(UTC).isoformat()
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO pipeline_runs (started_at, status) VALUES (?, 'running')",
            (now,),
        )
        return int(cur.lastrowid)


def finish_pipeline_run(run_id: int, status: str, summary: dict) -> None:
    """Close a pipeline run row with its outcome + per-node summary."""
    now = datetime.now(UTC).isoformat()
    with get_connection() as conn:
        conn.execute(
            """UPDATE pipeline_runs
               SET finished_at = ?, status = ?, summary_json = ?
               WHERE id = ?""",
            (now, status, json.dumps(summary), run_id),
        )


def record_freshness_check(expired_count: int) -> None:
    """Insert a row noting that a freshness check just finished and how many
    jobs were marked expired this run."""
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO freshness_checks (checked_at, expired_count)
               VALUES (datetime('now'), ?)""",
            (int(expired_count),),
        )


def get_last_freshness_check() -> dict | None:
    """Most recent freshness check, or None if one has never run."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM freshness_checks ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def get_last_pipeline_run() -> dict | None:
    """Most recent pipeline run (for the dashboard's last-run stamp)."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    if d.get("summary_json"):
        try:
            d["summary"] = json.loads(d["summary_json"])
        except (ValueError, TypeError):
            d["summary"] = None
    return d


# Initialize the database on import so tables always exist.
init_db()
