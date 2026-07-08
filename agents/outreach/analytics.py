"""
Outreach funnel analytics (Phase 5).

Turns the ``{status: count}`` map from ``data.db.outreach_status_counts()`` into
a LinkedIn-outreach funnel: notes drafted, notes sent by hand, and the share
that drew a response (accepted / replied) versus were ignored or are still
awaiting one — plus the acceptance rate.

Pure functions over a counts dict (no DB, no I/O). The status vocabulary
matches ``linkedin_targets``: drafted / sent / accepted / ignored. Both
'accepted' and 'ignored' imply the note was sent, so "sent" totals all three.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OutreachFunnel:
    """One snapshot of the outreach funnel. Counts are integers; the rate is a
    percentage (0–100, one decimal) taken over ``sent``."""
    drafted: int           # note saved, not sent yet
    sent: int              # notes sent by hand (incl. ones since resolved)
    awaiting: int          # sent, no outcome recorded yet
    accepted: int          # they accepted the connection / replied
    ignored: int           # recorded as no response
    acceptance_rate: float  # accepted / sent, as a percentage


def _pct(n: int, d: int) -> float:
    """``n / d`` as a percentage rounded to one decimal; 0.0 when ``d == 0``."""
    return round(100.0 * n / d, 1) if d else 0.0


def outreach_funnel(counts: dict[str, int]) -> OutreachFunnel:
    """Build an :class:`OutreachFunnel` from a ``{status: count}`` map (as
    returned by ``data.db.outreach_status_counts()``). Status keys are matched
    case-insensitively; unknown statuses are ignored and missing ones are 0."""
    c = {str(k).strip().lower(): int(v or 0) for k, v in (counts or {}).items()}
    drafted = c.get("drafted", 0)
    awaiting = c.get("sent", 0)        # still 'sent' = no outcome recorded yet
    accepted = c.get("accepted", 0)
    ignored = c.get("ignored", 0)
    sent = awaiting + accepted + ignored
    return OutreachFunnel(
        drafted=drafted,
        sent=sent,
        awaiting=awaiting,
        accepted=accepted,
        ignored=ignored,
        acceptance_rate=_pct(accepted, sent),
    )
