"""
High-competition employer awareness (July 2026 research).

Entry-level postings at famous-brand employers routinely draw 400+ applicants,
and referred candidates take ~72% of interviews while being ~7% of applicants.
This module powers VISIBILITY-ONLY hints (dashboard caption, Apply-page nudge):
it never changes the evidence score — a Strong fit is still a Strong fit; the
user just deserves to know the odds game they're entering and to pair those
applications with referral outreach.
"""

from __future__ import annotations

# Famous-brand employers whose entry-level postings draw mega applicant pools.
# Matching is case-insensitive substring over the company name, so "Google
# Cloud" or "Amazon Web Services" match their parent brand.
HIGH_COMPETITION_EMPLOYERS = (
    "openai", "anthropic", "google", "deepmind", "meta", "facebook",
    "amazon", "apple", "microsoft", "netflix", "nvidia", "tesla",
    "spotify", "datadog", "stripe", "figma", "scale ai", "notion",
    "airbnb", "uber", "lyft", "doordash", "coinbase", "databricks",
    "palantir", "snowflake", "bloomberg", "jane street", "citadel",
    "two sigma", "goldman sachs", "jpmorgan", "jpmc", "morgan stanley",
    "blackrock", "mistral", "perplexity", "x.ai", "xai",
)

HINT = ("⚠️ Mega applicant pool (entry roles here typically draw 400+ "
        "applicants; referrals take ~72% of interviews). Worth applying — "
        "but pair it with 2-3 LinkedIn notes on the 🤝 Outreach page, and "
        "balance your week with mid-size / startup / government targets.")


def is_high_competition(company: str | None) -> bool:
    """True when the company name matches a famous-brand employer."""
    low = (company or "").lower()
    return any(b in low for b in HIGH_COMPETITION_EMPLOYERS)
