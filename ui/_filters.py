"""
Shared dashboard/Generate/Apply filter helpers.

Keeping the area + distance filter in ONE place is what makes the three pages
behave identically — previously each page rolled its own location handling, which
is exactly the "doesn't unify" feeling. The geocoding itself lives in
agents.matcher.geo (pure, offline); this module wraps it for the UI: render the
controls, and turn a chosen area into a SQL fragment.
"""

from __future__ import annotations

import streamlit as st

from agents.matcher import geo
from data.db import get_connection

_ANY = "Any (no distance filter)"


@st.cache_data(ttl=120, show_spinner=False)
def _area_allowed_locations(area: str, radius_miles: int,
                            include_remote: bool) -> list[str]:
    """DB location strings within `radius_miles` of `area` (offline geocoded).
    Cached briefly so it isn't recomputed on every Streamlit rerun."""
    with get_connection() as conn:
        distinct = [r[0] for r in conn.execute(
            "SELECT DISTINCT location FROM jobs").fetchall()]
    return sorted(geo.allowed_locations(distinct, area, radius_miles,
                                        include_remote))


def area_clause(area: str, radius_miles: int,
                include_remote: bool) -> tuple[str, list]:
    """(SQL fragment, params) restricting jobs to `area`, or ('', []) when no
    distance filter is active. NYC-metro areas also keep the nycjobs source,
    whose raw street addresses ("1 Police Plaza, N.Y.") don't geocode but are
    all in NYC by construction."""
    if area not in geo.AREAS:
        return "", []
    allowed = [loc for loc in
               _area_allowed_locations(area, radius_miles, include_remote)
               if loc]   # NULL/'' handled below — IN (NULL) never matches
    parts: list[str] = []
    params: list = []
    if allowed:
        parts.append("location IN (" + ",".join("?" * len(allowed)) + ")")
        params.extend(allowed)
    # Unknown location -> keep (could be in-area); mirrors geo.in_area's
    # keep-on-unknown policy. SQL 'IN' can't express this: NULL never matches.
    parts.append("(location IS NULL OR location = '')")
    if area in geo.NYC_METRO_AREAS:
        parts.append("source = 'nycjobs'")
    return "(" + " OR ".join(parts) + ")", params


def area_controls(container, key_prefix: str) -> tuple[str, int, bool]:
    """Render the 📍 Area + radius + US-remote controls in `container`, keyed by
    `key_prefix` (unique per page). Returns (area, radius_miles, include_remote).
    """
    opts = list(geo.AREAS.keys()) + [_ANY]
    area = container.selectbox(
        "📍 Area", opts, index=0, key=f"{key_prefix}_area",
        help="Keep only jobs within the chosen distance of this metro, using "
             "offline geocoding of each job's location. International and "
             "foreign-remote postings are excluded; NYC-metro areas also "
             "include NYC city-government jobs whose raw street addresses "
             "don't geocode. Choose “Any” to disable the distance filter.",
    )
    radius = container.slider(
        "Within (miles)", min_value=5, max_value=150, value=50, step=5,
        key=f"{key_prefix}_radius", disabled=(area not in geo.AREAS),
        help="Radius around the selected area.",
    )
    include_remote = container.checkbox(
        "Include US-remote / nationwide", value=True,
        key=f"{key_prefix}_remote", disabled=(area not in geo.AREAS),
        help="Also surface remote or US-nationwide postings.",
    )
    return area, radius, include_remote
