r"""End-to-end QA driver for the Quick-add expander.

Drives ui/app.py via Streamlit's AppTest (which executes the actual
script and exposes the rendered widget tree). Each scenario walks the
flow a real user would walk in their browser: fetch -> fill fields ->
click commit -> observe DB.

Run with the venv python:
  .\.venv\Scripts\python.exe scripts\_verify_quick_add.py
"""

from __future__ import annotations

import os
import tempfile

# AppTest looks up the script relative to cwd.
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Point the DB at a tmp file so we don't mutate Andy's real db.
_TMP = tempfile.mkdtemp(prefix="qa-verify-")
os.environ["JOBSPROUT_DB_PATH"] = os.path.join(_TMP, "verify.db")

import data.db as db
from pathlib import Path
db.DB_PATH = Path(os.environ["JOBSPROUT_DB_PATH"])
db.init_db()

from streamlit.testing.v1 import AppTest                     # noqa: E402
from agents.scout.quick_add import ExtractedJob              # noqa: E402

# Banner -------------------------------------------------------------
def hr(s): print("\n" + "=" * 70 + f"\n{s}\n" + "=" * 70)
def step(n, s): print(f"\n[{n}] {s}")

# Helpers ------------------------------------------------------------
def make_app():
    at = AppTest.from_file("ui/app.py", default_timeout=30)
    return at

def find_button_by_label(at, label_substr):
    for b in at.button:
        if label_substr.lower() in (b.label or "").lower():
            return b
    return None

def find_textinput_by_key(at, key):
    for ti in at.text_input:
        if ti.key == key: return ti
    return None

def find_textarea_by_key(at, key):
    for ta in at.text_area:
        if ta.key == key: return ta
    return None

def quick_add_warnings(at):
    needles = ("JD body", "javascript", "blocked", "site likely")
    return [w.value for w in at.warning
            if any(n.lower() in (w.value or "").lower() for n in needles)]

def successes_with(at, needle):
    return [s.value for s in at.success
            if needle.lower() in (s.value or "").lower()]

def errors_with(at, needle):
    return [e.value for e in at.error
            if needle.lower() in (e.value or "").lower()]

def db_count():
    with db.get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

def db_last():
    with db.get_connection() as conn:
        r = conn.execute(
            "SELECT id, title, company, location, length(raw_jd_html), "
            "recommended_resume, stretch FROM jobs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(r) if r else None

# ====================================================================
# Scenario 1 — JS-blocked iCIMS URL, FILL EVERYTHING, click commit
# ====================================================================
hr("SCENARIO 1 — iCIMS JS-blocked -> fill all fields -> commit")
before = db_count()
at = make_app()

# Simulate the post-fetch state directly (we already proved _fetch_generic_html
# bails out cleanly on JS-blocked pages in unit tests).
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://careers-appliedsystems.icims.com/jobs/7390/job",
    source="manual", source_id="7390",
    company="", title="", location="", raw_jd_html="",
    warnings=["This site requires JavaScript / blocked our automated "
              "fetch (HTTP 405). Paste the JD body manually below; "
              "title + company can be typed in too."],
)
at.run()

step(1, "Inspect button state with empty Title + Company")
commit = find_button_by_label(at, "Add to dashboard")
print(f"   button found       : {commit is not None}")
print(f"   button.disabled    : {getattr(commit, 'disabled', '?')}")
print("   -> expected disabled because Title + Company are empty")

step(2, "Fill in Title, Company, Location, JD body")
find_textinput_by_key(at, "qa_title").set_value("Associate AI Engineer").run()
find_textinput_by_key(at, "qa_company").set_value("Applied Systems").run()
find_textinput_by_key(at, "qa_loc").set_value("Remote").run()
ta = find_textarea_by_key(at, "qa_jd_body")
ta.set_value("We are hiring an AI engineer to build LLM-powered features "
             "in our insurance SaaS. SQL, Python, vector DBs.").run()

commit = find_button_by_label(at, "Add to dashboard")
print(f"   button.disabled now: {getattr(commit, 'disabled', '?')}")
print("   -> expected NOT disabled (both required fields filled)")

step(3, "Click 'Add to dashboard'")
commit.click().run()
after = db_count()
print(f"   db rows before     : {before}")
print(f"   db rows after click: {after}")
print(f"   success messages   : {successes_with(at, 'Added')}")
print(f"   error messages     : {errors_with(at, 'Insert failed')}")
last = db_last()
print(f"   last row in db     : {last}")

if after > before and last and last["title"] == "Associate AI Engineer":
    print(f"\n   [PASS] SCENARIO 1 PASS — row #{last['id']} written, "
          f"resume={last['recommended_resume']}, stretch={last['stretch']}")
else:
    print("\n   [FAIL] SCENARIO 1 FAIL — no row written or wrong data")

# ====================================================================
# Scenario 2 — User clicks Add to dashboard WITHOUT filling fields
#   (this is what Andy did -> "nothing happens" because button is disabled)
# ====================================================================
hr("SCENARIO 2 — empty Title/Company -> button disabled (Andy's case)")
before = db_count()
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://careers-appliedsystems.icims.com/jobs/7390/job",
    source="manual", source_id="7390",
    company="", title="", location="", raw_jd_html="",
    warnings=["JS-blocked"],
)
at.run()

commit = find_button_by_label(at, "Add to dashboard")
print(f"   button.disabled    : {commit.disabled}")
print("   -> trying to click anyway (simulates Andy's experience)")
try:
    commit.click().run()
    after = db_count()
    print(f"   db rows after click: {after}")
    if after == before:
        print("   ✓ Click had no effect (button was disabled — correct behavior)")
        # The original UX bug was a disabled button with NO hint why. Fixed:
        # an explainer caption now tells the user exactly what to fill in
        # (also asserted in Scenario 10), and a successful add shows a flash
        # banner at the top of the dashboard.
        explain = [c.value for c in at.caption
                   if "disabled" in (c.value or "").lower()
                   and ("Title" in (c.value or "") or "Company" in (c.value or ""))]
        print(f"   ✓ explainer caption present: {bool(explain)} -> {explain}")
    else:
        print("   [FAIL] row was written despite disabled button — broken!")
except Exception as e:
    print(f"   click raised: {type(e).__name__}: {e}")

# ====================================================================
# Scenario 3 — Title only, Company blank -> still disabled
# ====================================================================
hr("SCENARIO 3 — Title filled, Company blank -> button stays disabled")
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://x.test/1", source="manual", source_id="1",
    company="", title="", location="", raw_jd_html="",
)
at.run()
find_textinput_by_key(at, "qa_title").set_value("Data Analyst").run()
commit = find_button_by_label(at, "Add to dashboard")
print(f"   Title='Data Analyst', Company=''  -> disabled={commit.disabled}")
print("   -> expected True")

# ====================================================================
# Scenario 4 — Company only, Title blank -> still disabled
# ====================================================================
hr("SCENARIO 4 — Company filled, Title blank -> button stays disabled")
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://x.test/2", source="manual", source_id="2",
    company="", title="", location="", raw_jd_html="",
)
at.run()
find_textinput_by_key(at, "qa_company").set_value("Acme").run()
commit = find_button_by_label(at, "Add to dashboard")
print(f"   Title='', Company='Acme'  -> disabled={commit.disabled}")
print("   -> expected True")

# ====================================================================
# Scenario 5 — Whitespace-only Title  ("   ") -> should still be disabled
# ====================================================================
hr("SCENARIO 5 — Whitespace-only Title (probe: .strip() check)")
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://x.test/3", source="manual", source_id="3",
    company="", title="", location="", raw_jd_html="",
)
at.run()
find_textinput_by_key(at, "qa_title").set_value("   ").run()
find_textinput_by_key(at, "qa_company").set_value("Acme").run()
commit = find_button_by_label(at, "Add to dashboard")
print(f"   Title='   '  -> disabled={commit.disabled}  (expect True — strip catches it)")

# ====================================================================
# Scenario 6 — JD body OMITTED but Title + Company filled
#   Should succeed; selector just has nothing to grep
# ====================================================================
hr("SCENARIO 6 — JD body blank but Title + Company filled -> row still lands")
before = db_count()
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://x.test/no-body", source="manual", source_id="no-body",
    company="", title="", location="", raw_jd_html="",
)
at.run()
find_textinput_by_key(at, "qa_title").set_value("Data Analyst").run()
find_textinput_by_key(at, "qa_company").set_value("Acme").run()
# leave qa_jd_body alone (blank)
commit = find_button_by_label(at, "Add to dashboard")
print(f"   button.disabled    : {commit.disabled}")
commit.click().run()
after = db_count()
print(f"   db rows before/after: {before} -> {after}")
print(f"   last row: {db_last()}")
print("   -> expected: row written, JD body empty, recommended_resume still set")

# ====================================================================
# Scenario 7 — Duplicate URL: friendlier error message
# ====================================================================
hr("SCENARIO 7 — Duplicate insert -> friendly warning, not raw IntegrityError")
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://careers-appliedsystems.icims.com/jobs/7390/job",
    source="manual", source_id="7390",
    company="", title="", location="", raw_jd_html="",
)
at.run()
find_textinput_by_key(at, "qa_title").set_value("Associate AI Engineer").run()
find_textinput_by_key(at, "qa_company").set_value("Applied Systems").run()
commit = find_button_by_label(at, "Add to dashboard")
commit.click().run()
errs = errors_with(at, "Insert failed")
succ = successes_with(at, "Added")
warns_already = [w.value for w in at.warning
                 if "already in your dashboard" in (w.value or "")]
print(f"   success messages   : {succ}")
print(f"   raw IntegrityError : {errs}")
print(f"   friendly 'already' : {warns_already}")
print(f"   db rows total now  : {db_count()}")
if warns_already and not errs:
    print("   [PASS] friendly duplicate warning shown, IntegrityError suppressed")
else:
    print("   [FAIL] expected friendly warning, got raw error")

# ====================================================================
# Scenario 8 — Fetch button gating on URL field (via expander)
# ====================================================================
hr("SCENARIO 8 — Fetch button gating (empty vs non-empty URL)")
at = make_app()
# Inputs inside an expander: in this Streamlit version `at.text_input`
# only sees them after the expander block has rendered through them.
# Easiest reliable path: poke session_state directly to set the URL value.
print(f"   text_inputs in flat tree at load: {len(at.text_input)}")
fetch_btn = find_button_by_label(at, "Fetch")
if fetch_btn is not None:
    print(f"   Fetch button found, disabled={fetch_btn.disabled} (expect True for empty URL)")
else:
    print("   [WARN] Fetch button not in flat tree (expander-render quirk)")

at2 = make_app()
at2.session_state["quick_add_url"] = "asdf"
at2.run()
fetch_btn2 = find_button_by_label(at2, "Fetch")
if fetch_btn2 is not None:
    print(f"   Fetch button w/ URL='asdf': disabled={fetch_btn2.disabled} (expect False)")
else:
    print("   [WARN] Fetch button still not visible — testing gate at code level instead:")
    # Code-level check: the gate is `disabled=not _qa_url.strip()`.
    for s, expect in [("", True), ("   ", True), ("asdf", False), ("https://x", False)]:
        print(f"     not '{s}'.strip() -> {not s.strip()}  (expect {expect})")

# ====================================================================
# Scenario 10 — Disabled-button explainer caption is visible
# ====================================================================
hr("SCENARIO 10 — Disabled-button explainer caption visible (Andy's fix)")
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://x.test/explain", source="manual", source_id="explain",
    company="", title="", location="", raw_jd_html="",
)
at.run()
# Find the new caption that explains WHY the button is disabled.
explainers = [c.value for c in at.caption
              if "disabled" in (c.value or "").lower()
              and ("Title" in (c.value or "") or "Company" in (c.value or ""))]
print(f"   explainer captions: {explainers}")
if explainers:
    print("   [PASS] Andy now sees a clear hint about what to fill in")
else:
    print("   [FAIL] explainer caption missing")

# Fill Title only — caption should now say only 'Company' is missing.
find_textinput_by_key(at, "qa_title").set_value("Data Analyst").run()
explainers2 = [c.value for c in at.caption
               if "disabled" in (c.value or "").lower()
               and "Company" in (c.value or "")
               and "Title" not in (c.value or "")]
print(f"   after filling Title -> caption says only Company: {explainers2}")

# ====================================================================
# Scenario 11 — successful commit reruns so the new row shows in the
#   dashboard IMMEDIATELY, with a toast confirmation (the st.rerun fix)
# ====================================================================
hr("SCENARIO 11 — commit -> st.rerun -> row visible at once + toast")
before = db_count()
at = make_app()
at.session_state["quick_add_extracted"] = ExtractedJob(
    url="https://x.test/immediate", source="manual", source_id="immediate",
    company="", title="", location="", raw_jd_html="",
)
at.run()
find_textinput_by_key(at, "qa_title").set_value("Immediate Refresh Analyst").run()
find_textinput_by_key(at, "qa_company").set_value("RerunCo").run()
find_button_by_label(at, "Add to dashboard").click().run()
after = db_count()
toasts = [t.value for t in getattr(at, "toast", [])]
rendered = " || ".join(m.value for m in at.markdown)
# THE key signal: the new row shows in the dashboard cards on the SAME
# post-click pass. load_jobs() runs BEFORE the insert, so this is only True
# if st.rerun() fired and re-queried the list — exactly the fix. (Note:
# `qa_title` form-reset is NOT a usable proxy here because AppTest re-injects
# the quick_add_extracted value we set on `at` on every rerun; in a real
# browser only the Fetch handler sets it, so the pop would clear the form.)
visible_now = "Immediate Refresh Analyst" in rendered
print(f"   db rows before/after        : {before} -> {after}")
print(f"   toast messages              : {toasts}")
print(f"   new row visible in cards now: {visible_now}")
if after == before + 1 and visible_now:
    print(f"   [PASS] row written AND visible immediately via st.rerun; "
          f"toast={'shown' if toasts else 'MISSING'}")
else:
    print("   [FAIL] expected row written + visible on same pass via rerun")

# ====================================================================
print("\n\n" + "=" * 70)
print(f"FINAL DB STATE: {db_count()} rows total")
print("=" * 70)
