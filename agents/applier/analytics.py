"""
Application funnel analytics (Phase 5).

Turns the raw ``{status: count}`` map from
``data.db.application_status_counts()`` into a job-search funnel: how many
applications actually went out, how many drew any employer response, how many
reached an interview, and how many became offers — plus the response /
interview / offer rates.

Pure functions over a counts dict (no DB, no I/O), so they are cheap to call
on every dashboard render and easy to test. The status vocabulary matches the
Applications page (submitted / interview / offer / rejected / withdrawn) plus
the pre-submission draft / ready states.

Assumes status moves forward (submitted -> interview -> offer, or -> rejected),
so each application sits in exactly one current-status bucket. That lets us
read "reached an interview" as interview + offer, etc.
"""

from __future__ import annotations

from dataclasses import dataclass

# Statuses that mean the application actually left the building (was filed).
# draft / ready are pre-submission and do NOT count toward "sent".
_SENT_STATUSES = ("submitted", "interview", "offer", "rejected", "withdrawn")
# Employer took an action beyond receiving it (good or bad). 'withdrawn' is
# candidate-initiated, so it is NOT a response; 'submitted' is still awaiting.
_RESPONDED_STATUSES = ("interview", "offer", "rejected")
# Reached at least the interview stage (an offer implies an interview happened).
_INTERVIEWED_STATUSES = ("interview", "offer")


@dataclass(frozen=True)
class Funnel:
    """One snapshot of the application funnel. Counts are integers; rates are
    percentages (0–100, one decimal) taken over ``sent``."""
    not_sent: int          # draft + ready — in progress, not filed yet
    sent: int              # applications actually submitted
    responded: int         # employer replied at all (interview/offer/rejected)
    interviewed: int       # reached interview or offer
    offers: int            # offers received
    response_rate: float   # responded / sent, as a percentage
    interview_rate: float  # interviewed / sent, as a percentage
    offer_rate: float      # offers / sent, as a percentage


def _pct(n: int, d: int) -> float:
    """``n / d`` as a percentage rounded to one decimal. Returns 0.0 when
    ``d == 0`` so 'no applications yet' reads as 0% (and never divides by 0)."""
    return round(100.0 * n / d, 1) if d else 0.0


def application_funnel(counts: dict[str, int]) -> Funnel:
    """Build a :class:`Funnel` from a ``{status: count}`` map (as returned by
    ``data.db.application_status_counts()``). Status keys are matched
    case-insensitively; unknown statuses are ignored and missing ones count
    as zero."""
    c = {str(k).strip().lower(): int(v or 0) for k, v in (counts or {}).items()}

    def total(statuses: tuple[str, ...]) -> int:
        return sum(c.get(s, 0) for s in statuses)

    not_sent = c.get("draft", 0) + c.get("ready", 0)
    sent = total(_SENT_STATUSES)
    responded = total(_RESPONDED_STATUSES)
    interviewed = total(_INTERVIEWED_STATUSES)
    offers = c.get("offer", 0)

    return Funnel(
        not_sent=not_sent,
        sent=sent,
        responded=responded,
        interviewed=interviewed,
        offers=offers,
        response_rate=_pct(responded, sent),
        interview_rate=_pct(interviewed, sent),
        offer_rate=_pct(offers, sent),
    )


def funnel_by_resume(
    counts_by_resume: dict[str, dict[str, int]],
) -> dict[str, Funnel]:
    """Apply :func:`application_funnel` to each résumé's status map. Returns
    ``{resume: Funnel}``, omitting résumés with zero sent applications so a
    'best résumé' view only ranks variants that have real data."""
    out: dict[str, Funnel] = {}
    for resume, counts in (counts_by_resume or {}).items():
        funnel = application_funnel(counts)
        if funnel.sent:
            out[resume] = funnel
    return out
