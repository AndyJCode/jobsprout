"""B3 follow-up: confirm the duplicate-job preflight gate actually blocks,
and diagnose why the AppTest selectbox harness didn't land on #4684.

The Phase B driver picked a job by jobs.status='applied', but the gate
(is_job_already_applied) checks the APPLICATIONS table. This drives
preflight() directly on jobs that have a real applications-table row.
Read-only — never mutates the DB.
"""
from __future__ import annotations
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

import data.db as db
from agents.applier.application import preflight

with db.get_connection() as c:
    app_rows = c.execute(
        "SELECT a.job_id, j.company, j.title FROM applications a "
        "JOIN jobs j ON j.id=a.job_id LIMIT 5").fetchall()
    n_apps = c.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    n_status = c.execute(
        "SELECT COUNT(*) FROM jobs WHERE status='applied'").fetchone()[0]

print(f"rows in applications table: {n_apps}")
print(f"jobs with status='applied':  {n_status}")
print("-- driving preflight() on jobs that have a REAL applications row --")
blocked_count = 0
applied_ids = []
for row in app_rows:
    r = dict(row)
    applied_ids.append(r["job_id"])
    pf = preflight(r["company"], "", r["job_id"])
    is_dup = any("Already applied to this exact job" in b for b in pf.blockers)
    if is_dup:
        blocked_count += 1
    verdict = "BLOCKED-as-duplicate" if is_dup else "NOT blocked"
    print(f"  job #{r['job_id']} {r['company']} - {r['title'][:38]}: "
          f"ok={pf.ok} -> {verdict}")
    if pf.blockers:
        print(f"      blockers: {pf.blockers}")

print(f"\nresult: {blocked_count}/{len(app_rows)} real-application jobs "
      f"blocked as duplicates")
if app_rows and blocked_count == len(app_rows):
    print("[PASS] duplicate-job preflight blocks every real prior application")
elif not app_rows:
    print("[WARN] no applications rows to test")
else:
    print("[FAIL] some real prior applications were NOT blocked")

# Diagnose the harness miss: replicate the Apply page's applyable query
# (ORDER BY (status='applied'), fit_score DESC LIMIT 80). Applied jobs are
# sorted to the bottom and the window is capped at 80, so with thousands of
# scored jobs the applied ones fall outside the window the selectbox shows.
print("\n-- diagnosing the selectbox harness miss --")
with db.get_connection() as c:
    rows = c.execute(
        "SELECT id FROM jobs WHERE fit_score IS NOT NULL AND status != 'expired' "
        "ORDER BY (status = 'applied'), fit_score DESC LIMIT 80").fetchall()
    ids = [r["id"] for r in rows]
    # Full ranking position (no LIMIT) of each applied job.
    all_rows = c.execute(
        "SELECT id FROM jobs WHERE fit_score IS NOT NULL AND status != 'expired' "
        "ORDER BY (status = 'applied'), fit_score DESC").fetchall()
    all_ids = [r["id"] for r in all_rows]
print(f"  applyable window = top {len(ids)} rows (page uses LIMIT 80)")
for jid in applied_ids:
    in_window = jid in ids
    rank = all_ids.index(jid) + 1 if jid in all_ids else None
    print(f"  applied job #{jid}: in 80-row window? {in_window}; "
          f"full-list rank = {rank} of {len(all_ids)}")
print("  => applied jobs are sorted to the bottom + capped at 80, so the "
      "jump-to-job selectbox cannot reach them. Harness limitation, not a bug.")
