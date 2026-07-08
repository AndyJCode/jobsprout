r"""End-to-end QA driver for the Outreach page (ui/pages/6_Outreach.py).

Drives the REAL page via Streamlit's AppTest (executes the actual script +
widget tree + reruns + button clicks). Only the Ollama boundary is stubbed:
draft_notes_sync returns canned variants so no local model is needed. Every
other layer (discovery links, targets DB, caps, rule-8 dedup) runs for real
against a throwaway SQLite file.

Run with the venv python:
  .\.venv\Scripts\python.exe scripts\_verify_outreach.py
"""

from __future__ import annotations

import os
import tempfile

# AppTest resolves the script path relative to cwd → project root.
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Point the DB at a tmp file so Andy's real db.py is never touched.
from pathlib import Path  # noqa: E402

import data.db as db  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="outreach-verify-")
db.DB_PATH = Path(_TMP) / "verify.db"
db.init_db()

from agents.applier.application import content_hash  # noqa: E402
from agents.outreach.discovery import (  # noqa: E402
    DEFAULT_ROLE_KEYWORDS,
    build_people_links,
)
import agents.outreach.notes as notes_mod  # noqa: E402
from agents.outreach.notes import NoteVariant, _enforce_char_cap  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

PAGE = "ui/pages/6_Outreach.py"

# ── banner / helpers ───────────────────────────────────────────────


def hr(s):
    print("\n" + "=" * 70 + f"\n{s}\n" + "=" * 70)


def mkvar(angle, text, warnings=()):
    t, trimmed = _enforce_char_cap(text)
    return NoteVariant(angle=angle, text=t, char_count=len(t),
                       content_hash=content_hash(t),
                       warnings=list(warnings), trimmed=trimmed)


# Canned 3-variant reply. Distinct text so they don't collapse via dedup.
_FAKE_VARIANTS = [
    mkvar("Shared mission",
          "I believe in your team's mission and I am eager to connect and learn."),
    mkvar("Role relevance",
          "I am a data analyst who would value connecting about your work."),
    mkvar("Warm curiosity",
          "I am curious about your path in analytics and would love to connect."),
]


def fake_draft(**kwargs):
    return list(_FAKE_VARIANTS)


# Patch at the SOURCE module: the page does `from agents.outreach.notes import
# draft_notes_sync`, and AppTest re-runs that import each script execution, so
# re-binding the attribute here makes the page pick up the fake.
notes_mod.draft_notes_sync = fake_draft


def make_app():
    return AppTest.from_file(PAGE, default_timeout=30)


def by_key(elements, key):
    for e in elements:
        if getattr(e, "key", None) == key:
            return e
    return None


def btn_by_label(at, sub):
    for b in at.button:
        if sub.lower() in (b.label or "").lower():
            return b
    return None


def all_text(at):
    parts = []
    for attr in ("title", "header", "subheader", "markdown", "caption",
                 "success", "warning", "error", "info"):
        for el in getattr(at, attr, []):
            parts.append(getattr(el, "value", "") or "")
    return " || ".join(parts)


def exc_text(at):
    return " | ".join(f"{getattr(e,'value','')}" for e in getattr(at, "exception", []))


def targets_rows():
    with db.get_connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT name, company, status, generated_note, note_hash, sent_at "
            "FROM linkedin_targets ORDER BY id").fetchall()]


_results = []


def check(name, cond, detail=""):
    tag = "PASS" if cond else "FAIL"
    _results.append((name, cond))
    print(f"  [{tag}] {name}" + (f"  — {detail}" if detail else ""))


# ====================================================================
hr("SCENARIO 0 — page loads with empty DB, no company picked")
at = make_app()
at.run()
txt = all_text(at)
check("no uncaught exception on load", not exc_text(at), exc_text(at))
check("prompts to pick/type a company",
      "type a company name to begin" in txt)
check("discovery section hidden until company chosen",
      "Find people at" not in txt)

# ====================================================================
hr("SCENARIO 1 — type a manual company → discovery + person form appear")
by_key(at.text_input, "outreach_manual_company").set_value("Stripe")
at.run()
txt = all_text(at)
check("no exception after typing company", not exc_text(at), exc_text(at))
check("discovery subheader names the company", "Find people at Stripe" in txt)
# AppTest doesn't surface st.link_button as a queryable element, so verify the
# feature two ways: the "no links" fallback caption is absent (so the page took
# the render-buttons branch), and the pure builder the UI feeds from returns the
# links it renders one-each.
check("no 'No links to build' fallback shown", "No links to build" not in txt)
n_built = len(build_people_links("Stripe", DEFAULT_ROLE_KEYWORDS))
check("discovery links built for company (>=2)", n_built >= 2, f"{n_built} built")
draft_btn = btn_by_label(at, "Draft 3 notes")
check("Draft button present", draft_btn is not None)
check("Draft disabled while person blank",
      getattr(draft_btn, "disabled", None) in (True, None),
      f"disabled={getattr(draft_btn,'disabled',None)}")
check("explainer says why Draft is disabled", "is disabled" in txt)

# ====================================================================
hr("SCENARIO 2 — fill person + check the 3 gate boxes → Draft enabled → click")
by_key(at.text_input, "outreach_person_name").set_value("Jordan Lee")
by_key(at.text_input, "outreach_person_url").set_value(
    "https://www.linkedin.com/in/jordan-lee")
for i in range(3):
    by_key(at.checkbox, f"outreach_chk_{i}").set_value(True)
at.run()
draft_btn = btn_by_label(at, "Draft 3 notes")
check("Draft enabled once name+url+checklist satisfied",
      getattr(draft_btn, "disabled", False) is False,
      f"disabled={getattr(draft_btn,'disabled',None)}")
draft_btn.click()
at.run()
txt = all_text(at)
check("no exception after drafting", not exc_text(at), exc_text(at))
n_areas = len([t for t in at.text_area if (t.key or "").startswith("outreach_note_")])
check("three editable note variants rendered", n_areas == 3, f"{n_areas} areas")
check("variant angle labels shown", "Shared mission" in txt and "Warm curiosity" in txt)
check("char counter shown", "/280 chars" in txt)

# ====================================================================
hr("SCENARIO 3 — Save variant 1 → row lands in linkedin_targets")
save_btn = btn_by_label(at, "Save this note for Jordan Lee")
check("Save button present", save_btn is not None)
save_btn.click()
at.run()
txt = all_text(at)
rows = targets_rows()
check("no exception after save", not exc_text(at), exc_text(at))
check("one target saved", len(rows) == 1, f"{len(rows)} rows")
check("saved with the right name+company",
      rows and rows[0]["name"] == "Jordan Lee" and rows[0]["company"] == "Stripe")
check("note text + hash stored",
      rows and rows[0]["generated_note"] and rows[0]["note_hash"]
      == content_hash(rows[0]["generated_note"]))
check("success + copy hint shown", "paste it into the connection request" in txt)

# ====================================================================
hr("SCENARIO 4 — Saved-people section → mark as sent (rule 11 record-only)")
before = db.get_today_counts()["linkedin_notes"]
sent_btn = btn_by_label(at, "mark as sent")
check("mark-as-sent button present", sent_btn is not None)
check("mark-as-sent enabled (under cap)",
      getattr(sent_btn, "disabled", False) is False)
sent_btn.click()
at.run()
rows = targets_rows()
after = db.get_today_counts()["linkedin_notes"]
check("no exception after mark-sent", not exc_text(at), exc_text(at))
check("status flipped to 'sent'", rows and rows[0]["status"] == "sent",
      rows and rows[0]["status"])
check("sent_at recorded", rows and rows[0]["sent_at"])
check("daily counter bumped by exactly 1", after == before + 1,
      f"{before} -> {after}")

# ====================================================================
hr("SCENARIO 5 — rule-8 dedup: same note text for a DIFFERENT person is refused")
# Re-draft for a second person, then try to save variant 1's identical text.
by_key(at.text_input, "outreach_person_name").set_value("Sam Rivera")
by_key(at.text_input, "outreach_person_url").set_value(
    "https://www.linkedin.com/in/sam-rivera")
for i in range(3):
    by_key(at.checkbox, f"outreach_chk_{i}").set_value(True)
at.run()
btn_by_label(at, "Draft 3 notes").click()
at.run()
# Variant 1's text is identical to the note already saved on Jordan, so saving
# it for Sam must be refused (rule 8).
dup_save = by_key(at.button, f"outreach_save_{_FAKE_VARIANTS[0].content_hash}")
check("Save button (variant 1) for 2nd person present", dup_save is not None)
dup_save.click()
at.run()
txt = all_text(at)
rows = targets_rows()
sam = [r for r in rows if r["name"] == "Sam Rivera"]
check("2nd person saved as a target row", len(sam) == 1, f"{len(sam)}")
check("rule-8 warning surfaced", "rule 8" in txt.lower(), txt[-160:])
check("duplicate note NOT attached to 2nd person",
      sam and not sam[0]["generated_note"])

# Variant 2 is unique text, so it saves fine — giving Sam a real note (so he
# gets a mark-sent button we can check the disabled-at-cap state on).
uniq_save = by_key(at.button, f"outreach_save_{_FAKE_VARIANTS[1].content_hash}")
uniq_save.click()
at.run()
sam = [r for r in targets_rows() if r["name"] == "Sam Rivera"]
check("unique note saves for 2nd person", sam and bool(sam[0]["generated_note"]),
      sam and sam[0]["status"])

# ====================================================================
hr("SCENARIO 6 — rule-6 cap: at 15/day, mark-as-sent is disabled + explained")
# We've already recorded 1 send; push the daily counter up to 15.
while db.get_today_counts()["linkedin_notes"] < 15:
    db.increment_linkedin_count()
at2 = make_app()
at2.run()                       # build the widget tree before querying it
by_key(at2.text_input, "outreach_manual_company").set_value("Stripe")
at2.run()
txt = all_text(at2)
# Sam (id 2) is 'drafted' with a note → he has a mark-sent button we can probe.
sam_btn = by_key(at2.button, "outreach_sent_2")
check("cap explainer shown at 15/day",
      "Mark-as-sent is disabled" in txt and "15/day" in txt, txt[:160])
check("Sam's mark-as-sent button present", sam_btn is not None)
check("Sam's mark-as-sent button disabled at cap",
      getattr(sam_btn, "disabled", False) is True,
      f"disabled={getattr(sam_btn,'disabled',None)}")

# ====================================================================
hr("SCENARIO 7 — grounded path: pick a scored job (exercises JD extraction)")
# Seed one scored job so the picker has a real option. This drives the branch
# the manual path skips: company/title/job_id come from the job, and drafting
# calls jd_excerpt_for_job(job_id) -> clean_html(raw_jd_html) for real.
with db.get_connection() as conn:
    conn.execute(
        "INSERT INTO jobs (source, source_id, company, title, url, "
        "raw_jd_html, fit_score, status) VALUES (?,?,?,?,?,?,?,?)",
        ("greenhouse", "g-acme-1", "Acme Analytics", "Data Analyst",
         "https://boards.greenhouse.io/acme/jobs/1",
         "<p>We need <b>SQL</b> and Python for dashboards.</p>", 0.77, "new"),
    )
at3 = make_app()
at3.run()                                   # build tree
by_key(at3.selectbox, "outreach_job_idx").set_value(1)   # 0=None, 1=the job
at3.run()
txt = all_text(at3)
check("picked job resolves the company", "Find people at Acme Analytics" in txt,
      txt[:120])
# Fill the person + checklist and draft → forces the JD-extraction path to run.
by_key(at3.text_input, "outreach_person_name").set_value("Dana Brooks")
by_key(at3.text_input, "outreach_person_url").set_value(
    "https://www.linkedin.com/in/dana-brooks")
for i in range(3):
    by_key(at3.checkbox, f"outreach_chk_{i}").set_value(True)
at3.run()
btn_by_label(at3, "Draft 3 notes").click()
at3.run()
check("no exception drafting on the grounded path (JD extracted ok)",
      not exc_text(at3), exc_text(at3))
n_areas = len([t for t in at3.text_area if (t.key or "").startswith("outreach_note_")])
check("variants render on the grounded path", n_areas == 3, f"{n_areas} areas")

# ── summary ─────────────────────────────────────────────────────────
hr("SUMMARY")
n_pass = sum(1 for _, ok in _results if ok)
n_fail = len(_results) - n_pass
for name, ok in _results:
    if not ok:
        print(f"  FAILED: {name}")
print(f"\n{n_pass}/{len(_results)} checks passed; {n_fail} failed.")
print("VERDICT:", "PASS" if n_fail == 0 else "FAIL")
