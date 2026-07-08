"""Ashby application form recipe (jobs.ashbyhq.com/.../application).

Ashby renders a React form keyed by field labels, so selectors here are
best-effort by name/placeholder/aria-label and WILL need refinement
against a live form on Andy's machine — flagged in notes."""

from __future__ import annotations

from recipes.base import FieldFill, FormPlan


def build_plan(app, profile) -> FormPlan:
    fields: list[FieldFill] = [
        FieldFill(name="Name",
                  selectors=["input[name='_systemfield_name']",
                             "input[aria-label='Name']", "input[placeholder*='name' i]"],
                  value=profile.full_name, required=True),
        FieldFill(name="Email",
                  selectors=["input[name='_systemfield_email']",
                             "input[type='email']", "input[aria-label='Email']"],
                  value=profile.email, required=True),
        FieldFill(name="Phone",
                  selectors=["input[type='tel']", "input[aria-label*='phone' i]"],
                  value=profile.phone),
    ]
    if app.resume_path:
        fields.append(FieldFill(
            name="Resume",
            selectors=["#_systemfield_resume",
                       "input[type='file'][id*='resume' i]",
                       "input[type='file']"],
            value=app.resume_path, kind="file", required=True))
    # The scraped URL is the job posting; Ashby's form is at .../application.
    apply_url = app.url.rstrip("/")
    if not apply_url.endswith("/application"):
        apply_url += "/application"
    return FormPlan(
        ats="ashby", apply_url=apply_url, fields=fields,
        notes=["Ashby is a React form — verify each field filled correctly; "
               "selectors may need adjustment. Cover letter + custom "
               "questions likely need manual entry."],
    )
