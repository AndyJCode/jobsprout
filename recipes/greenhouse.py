"""Greenhouse application form recipe. Selectors are multi-candidate for
resilience across Greenhouse's hosted form variants; refine against a
live form on Andy's machine."""

from __future__ import annotations

from recipes.base import FieldFill, FormPlan


def build_plan(app, profile) -> FormPlan:
    fields: list[FieldFill] = [
        FieldFill(name="First name",
                  selectors=["#first_name", "input[autocomplete='given-name']",
                             "input[name='first_name']"],
                  value=profile.first_name, required=True),
        FieldFill(name="Last name",
                  selectors=["#last_name", "input[autocomplete='family-name']",
                             "input[name='last_name']"],
                  value=profile.last_name, required=True),
        FieldFill(name="Email",
                  selectors=["#email", "input[type='email']", "input[name='email']"],
                  value=profile.email, required=True),
        FieldFill(name="Phone",
                  selectors=["#phone", "input[type='tel']", "input[name='phone']"],
                  value=profile.phone),
    ]
    # Common Greenhouse custom questions. Their input ids are numeric and
    # change per posting (e.g. #question_7365218005), so we target the
    # stable aria-label/placeholder instead. Optional: many jobs omit them.
    if profile.linkedin:
        fields.append(FieldFill(
            name="LinkedIn",
            selectors=["input[aria-label*='LinkedIn' i]",
                       "input[placeholder*='LinkedIn' i]"],
            value=profile.linkedin))
    if getattr(profile, "website", "") or profile.github:
        fields.append(FieldFill(
            name="Website",
            selectors=["input[aria-label='Website' i]",
                       "input[aria-label*='Website' i]",
                       "input[placeholder*='Website' i]"],
            value=getattr(profile, "website", "") or profile.github))
    if app.resume_path:
        fields.append(FieldFill(
            name="Resume",
            selectors=["input#resume", "input[type='file'][id*='resume' i]",
                       "input[type='file']"],
            value=app.resume_path, kind="file", required=True))
    if app.cover_letter_path:
        fields.append(FieldFill(
            name="Cover letter",
            selectors=["input#cover_letter", "input[type='file'][id*='cover' i]"],
            value=app.cover_letter_path, kind="file"))
    return FormPlan(
        ats="greenhouse", apply_url=app.url, fields=fields,
        notes=[
            "Greenhouse custom questions + EEO/demographic section are left "
            "for you to review and complete.",
            "Confirm the resume and cover letter attached correctly.",
        ],
    )
