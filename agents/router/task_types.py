"""
Task types and their default routing tier.

Each task type declares whether it prefers cloud (Sonnet 4) or local (Qwen 3).
The router uses this to decide which model to call — but always falls back to
local if cloud is unavailable or over budget.
"""

from enum import Enum


class Tier(str, Enum):
    LOCAL = "local"
    CLOUD = "cloud"


class TaskType(str, Enum):
    """Every kind of LLM call the system makes, with its default tier."""

    # Cloud-preferred tasks (recruiter-facing text).
    COVER_LETTER_POLISH = "cover_letter_polish"
    RESUME_BULLET_REWRITE = "resume_bullet_rewrite"
    LINKEDIN_NOTE = "linkedin_note"
    APPLICATION_ANSWER = "application_answer"

    # Local-preferred tasks (bulk processing, not recruiter-facing).
    COVER_LETTER_DRAFT = "cover_letter_draft"
    JD_PARSING = "jd_parsing"
    MATCH_SCORING = "match_scoring"
    JD_SUMMARIZATION = "jd_summarization"
    GITHUB_EXTRACTION = "github_extraction"


# Which tasks would benefit from cloud models (when available).
CLOUD_PREFERRED_TASKS: set[TaskType] = {
    TaskType.COVER_LETTER_POLISH,
    TaskType.RESUME_BULLET_REWRITE,
    TaskType.LINKEDIN_NOTE,
    TaskType.APPLICATION_ANSWER,
}
