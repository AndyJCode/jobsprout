"""
Per-ATS form-fill recipe primitives (Phase 3.2).

A recipe turns an Application + ApplicantProfile into a FormPlan: an
ordered list of fields to fill. The plan is PURE DATA (no browser), so
recipes are unit-testable. agents/applier/form_fill.py executes a plan
against a live Playwright page.

Critical invariant: a FormPlan NEVER contains a submit action. The form
is filled to the review screen and Andy clicks Submit himself
(CLAUDE.md rule 12).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class FieldFill(BaseModel):
    """One field to fill. `selectors` are tried in order until one hits."""

    name: str                       # human label, for logging/UI
    selectors: list[str]            # CSS/XPath candidates, tried in order
    value: str = ""                 # text value, or file path for kind='file'
    kind: str = "text"              # text | file | select | checkbox
    required: bool = False          # log a warning if it can't be filled
    optional_ok: bool = True        # missing this field is not fatal


class FormPlan(BaseModel):
    """Everything to fill for one application. No submit action, ever."""

    ats: str
    apply_url: str
    fields: list[FieldFill] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # manual steps for Andy
