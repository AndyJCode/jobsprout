"""Lever application form recipe (jobs.lever.co/.../apply). Lever uses
name=... attributes incl. urls[LinkedIn]/urls[GitHub]. Refine live."""

from __future__ import annotations

from recipes.base import FieldFill, FormPlan


def build_plan(app, profile) -> FormPlan:
    fields: list[FieldFill] = [
        FieldFill(name="Full name",
                  selectors=["input[name='name']", "#name"],
                  value=profile.full_name, required=True),
        FieldFill(name="Email",
                  selectors=["input[name='email']", "input[type='email']"],
                  value=profile.email, required=True),
        FieldFill(name="Phone",
                  selectors=["input[name='phone']", "input[type='tel']"],
                  value=profile.phone),
        FieldFill(name="LinkedIn",
                  selectors=["input[name='urls[LinkedIn]']",
                             "input[name*='LinkedIn']"],
                  value=profile.linkedin),
        FieldFill(name="GitHub",
                  selectors=["input[name='urls[GitHub]']",
                             "input[name*='GitHub']"],
                  value=profile.github),
    ]
    if app.resume_path:
        fields.append(FieldFill(
            name="Resume",
            selectors=["input[name='resume']", "input[type='file']"],
            value=app.resume_path, kind="file", required=True))
    if app.cover_letter_text:
        fields.append(FieldFill(
            name="Additional information",
            selectors=["textarea[name='comments']", "textarea"],
            value=app.cover_letter_text))
    # The scraped URL is the job posting; Lever's actual form is at .../apply.
    apply_url = app.url.rstrip("/")
    if not apply_url.endswith("/apply"):
        apply_url += "/apply"
    return FormPlan(
        ats="lever", apply_url=apply_url, fields=fields,
        notes=["Lever often pastes the cover letter into 'Additional "
               "information'. Review custom questions before Submit."],
    )
