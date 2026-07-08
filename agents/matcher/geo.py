"""
Offline geocoder + distance filter for job locations.

The ATS scrapers pull postings worldwide, so the DB is full of San Francisco /
London / Tokyo / Bengaluru roles Andy can't take. This module lets the dashboard
filter to "within N miles of <area>" using a *self-contained* coordinate table —
no network, no external geocoding service (CLAUDE.md rule 15), no new dependency.

How it works:
  * ``AREAS`` are the anchor points the user can choose (NYC, Northern NJ, …).
  * ``_PLACES`` maps lowercased place aliases -> (lat, lon). It covers the NYC
    metro in detail (boroughs, NJ, Long Island, Westchester, lower CT) plus the
    major US metros, so other-area presets work and US cities are recognized.
    International cities are deliberately absent -> they geocode to nothing and
    are filtered out, which is exactly what we want.
  * A location string can name *several* places ("San Francisco, CA | New York
    City, NY"); ``_places_in`` returns every match, and a job is "in area" if
    ANY of its places is within the radius — so dual-location SF/NYC posts that
    Andy can actually take in NYC are kept.

Matching is on a punctuation-normalized, space-padded string so "New York, NY",
"New York City", and "253 Broadway New York Ny" all resolve, while word
boundaries stop "queens" matching "queensland".
"""

from __future__ import annotations

import functools
import math
import re
from collections.abc import Iterable

# ── Anchor points the user picks in the sidebar (name -> lat, lon) ──────────
# NYC first so it's the natural default.
AREAS: dict[str, tuple[float, float]] = {
    "New York City": (40.7128, -74.0060),
    "Northern New Jersey": (40.7357, -74.1724),       # Newark
    "Long Island": (40.7891, -73.1350),               # Hicksville
    "Westchester / Hudson Valley": (41.0340, -73.7629),  # White Plains
    "Connecticut (Stamford)": (41.0534, -73.5387),
    "Philadelphia": (39.9526, -75.1652),
    "Boston": (42.3601, -71.0589),
    "Washington, DC": (38.9072, -77.0369),
    "San Francisco Bay Area": (37.7749, -122.4194),
    "Seattle": (47.6062, -122.3321),
}

_NYC = (40.7128, -74.0060)

# Areas that share the NYC commute shed. When one of these is selected, the
# `nycjobs` source (NYC city-government Open Data — every posting is in NYC, but
# the raw location is often a bare street address like "1 Police Plaza, N.Y."
# that won't geocode) is treated as in-area. Non-metro presets (Boston, SF, …)
# don't get that bypass. Consumed by the dashboard's area filter.
NYC_METRO_AREAS = frozenset({
    "New York City", "Northern New Jersey", "Long Island",
    "Westchester / Hudson Valley", "Connecticut (Stamford)",
})

# Foreign location hints used ONLY to veto a "remote" string from counting as
# US-nationwide ("Germany, Remote" / "Ireland-remote" are not US-remote). They
# never override an in-radius US match, so "London, UK; New York, NY" still
# qualifies for NYC via its NYC mention.
_FOREIGN_HINTS = frozenset({
    "germany", "ireland", "france", "uk", "united kingdom", "england",
    "scotland", "canada", "ontario", "quebec", "india", "japan", "singapore",
    "australia", "spain", "netherlands", "poland", "brazil", "mexico", "china",
    "israel", "switzerland", "sweden", "portugal", "italy", "emea", "apac",
    "london", "paris", "dublin", "toronto", "montreal", "vancouver", "berlin",
    "munich", "tokyo", "sydney", "barcelona", "madrid", "amsterdam", "milan",
    "zurich", "bengaluru", "bangalore", "hyderabad", "gurugram", "manila",
    "warsaw", "lisbon", "tel aviv", "sao paulo", "mexico city",
})

# ── Place aliases -> coordinates. Generous around NYC; coarse elsewhere. ────
_PLACES: dict[str, tuple[float, float]] = {
    # NYC + boroughs + common neighborhood mentions (all ~NYC for radius math)
    "new york": _NYC, "new york city": _NYC, "nyc": _NYC, "manhattan": _NYC,
    "brooklyn": (40.6782, -73.9442), "bronx": (40.8448, -73.8648),
    "the bronx": (40.8448, -73.8648), "queens": (40.7282, -73.7949),
    "staten island": (40.5795, -74.1502),
    "long island city": (40.7447, -73.9485), "harlem": (40.8116, -73.9465),
    "flushing": (40.7675, -73.8331), "astoria": (40.7644, -73.9235),
    # Northern / central New Jersey
    "jersey city": (40.7178, -74.0431), "newark": (40.7357, -74.1724),
    "hoboken": (40.7439, -74.0324), "secaucus": (40.7895, -74.0565),
    "hackensack": (40.8859, -74.0435), "fort lee": (40.8509, -73.9701),
    "paramus": (40.9445, -74.0754), "edison": (40.5187, -74.4121),
    "new brunswick": (40.4862, -74.4518), "princeton": (40.3573, -74.6672),
    "paterson": (40.9168, -74.1718), "elizabeth": (40.6639, -74.2107),
    "montclair": (40.8259, -74.2090), "parsippany": (40.8579, -74.4260),
    "morristown": (40.7968, -74.4815), "iselin": (40.5754, -74.3232),
    "jersey": (40.7357, -74.1724),  # bare "New Jersey" mentions
    # Long Island
    "long island": (40.7891, -73.1350), "nassau": (40.7283, -73.5895),
    "suffolk": (40.9849, -72.6151), "hicksville": (40.7684, -73.5251),
    "hempstead": (40.7062, -73.6187), "garden city": (40.7268, -73.6343),
    "melville": (40.7934, -73.4151), "mineola": (40.7493, -73.6407),
    "uniondale": (40.7001, -73.5929), "plainview": (40.7765, -73.4673),
    "farmingdale": (40.7326, -73.4454), "bethpage": (40.7440, -73.4823),
    "ronkonkoma": (40.8151, -73.1126), "stony brook": (40.9257, -73.1409),
    "islandia": (40.8001, -73.1670),
    # Westchester / Hudson Valley
    "white plains": (41.0340, -73.7629), "yonkers": (40.9312, -73.8987),
    "tarrytown": (41.0762, -73.8587), "harrison": (40.9690, -73.7126),
    "purchase": (41.0404, -73.7140), "valhalla": (41.0762, -73.7757),
    "new rochelle": (40.9115, -73.7824), "mount vernon": (40.9126, -73.8371),
    "armonk": (41.1265, -73.7140), "rye": (40.9807, -73.6837),
    "hawthorne": (41.1076, -73.7960),
    # Lower Connecticut
    "stamford": (41.0534, -73.5387), "greenwich": (41.0262, -73.6282),
    "norwalk": (41.1177, -73.4079), "westport": (41.1415, -73.3579),
    "danbury": (41.3948, -73.4540), "bridgeport": (41.1865, -73.1952),
    "new haven": (41.3083, -72.9279), "wilton": (41.1954, -73.4379),
    "shelton": (41.3165, -73.0932), "hartford": (41.7658, -72.6734),
    # ── Major US metros (far from NYC; for other presets + US recognition) ──
    "san francisco": (37.7749, -122.4194), "bay area": (37.7749, -122.4194),
    "oakland": (37.8044, -122.2712), "palo alto": (37.4419, -122.1430),
    "mountain view": (37.3861, -122.0839), "san jose": (37.3382, -121.8863),
    "sunnyvale": (37.3688, -122.0363), "menlo park": (37.4530, -122.1817),
    "redwood city": (37.4852, -122.2364), "santa clara": (37.3541, -121.9552),
    "seattle": (47.6062, -122.3321), "bellevue": (47.6101, -122.2015),
    "redmond": (47.6740, -122.1215),
    "boston": (42.3601, -71.0589), "cambridge": (42.3736, -71.1097),
    "waltham": (42.3765, -71.2356), "somerville": (42.3876, -71.0995),
    "washington dc": (38.9072, -77.0369), "district of columbia": (38.9072, -77.0369),
    "arlington": (38.8799, -77.1068), "mclean": (38.9339, -77.1773),
    "reston": (38.9586, -77.3570), "bethesda": (38.9847, -77.0947),
    "philadelphia": (39.9526, -75.1652), "philly": (39.9526, -75.1652),
    "austin": (30.2672, -97.7431), "dallas": (32.7767, -96.7970),
    "houston": (29.7604, -95.3698), "san antonio": (29.4241, -98.4936),
    "chicago": (41.8781, -87.6298), "denver": (39.7392, -104.9903),
    "boulder": (40.0150, -105.2705), "atlanta": (33.7490, -84.3880),
    "los angeles": (34.0522, -118.2437), "san diego": (32.7157, -117.1611),
    "miami": (25.7617, -80.1918), "phoenix": (33.4484, -112.0740),
    "portland": (45.5152, -122.6784), "minneapolis": (44.9778, -93.2650),
    "pittsburgh": (40.4406, -79.9959), "raleigh": (35.7796, -78.6382),
    "durham": (35.9940, -78.8986), "nashville": (36.1627, -86.7816),
    "salt lake city": (40.7608, -111.8910), "detroit": (42.3314, -83.0458),
    "columbus": (39.9612, -82.9988), "charlotte": (35.2271, -80.8431),
    "baltimore": (39.2904, -76.6122), "st louis": (38.6270, -90.1994),
    "kansas city": (39.0997, -94.5786), "tampa": (27.9506, -82.4572),
}

# Aliases checked longest-first so multi-word names win in single-coord lookups.
_ALIASES_BY_LEN = sorted(_PLACES, key=len, reverse=True)

_EARTH_RADIUS_MI = 3958.7613


def _normalize(s: str) -> str:
    """Lowercase, replace runs of non-alphanumerics with one space, trim."""
    s = re.sub(r"[^a-z0-9]+", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def distance_miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lon) points, in miles."""
    lat1, lon1 = a
    lat2, lon2 = b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_MI * math.asin(math.sqrt(h))


@functools.lru_cache(maxsize=8192)
def _places_in(location: str) -> tuple[tuple[float, float], ...]:
    """Every recognized place coordinate named in ``location`` (deduped).

    Space-padded substring match over the normalized string gives word-ish
    boundaries without regex per alias. Handles multi-location posts like
    'San Francisco, CA | New York City, NY' -> both SF and NYC."""
    norm = _normalize(location)
    if not norm:
        return ()
    padded = f" {norm} "
    found: list[tuple[float, float]] = []
    for alias in _ALIASES_BY_LEN:
        if f" {alias} " in padded:
            coord = _PLACES[alias]
            if coord not in found:
                found.append(coord)
    return tuple(found)


@functools.lru_cache(maxsize=8192)
def geocode(location: str) -> tuple[float, float] | None:
    """Single best (longest-alias) coordinate for a location, or None."""
    places = _places_in(location)
    return places[0] if places else None


def is_remote_or_nationwide(location: str) -> bool:
    """True for remote / US-nationwide postings (no specific city to anchor)."""
    norm = _normalize(location)
    if not norm:
        return False
    tokens = norm.split()
    if "remote" in tokens or "anywhere" in tokens or "nationwide" in tokens:
        return True
    return norm in {"united states", "usa", "us", "u s a", "us remote",
                    "remote us", "united states of america"}


def _has_foreign_hint(location: str) -> bool:
    """True if the string names a country/city outside the US (vetoes treating
    a 'remote' posting as US-nationwide)."""
    padded = f" {_normalize(location)} "
    return any(f" {h} " in padded for h in _FOREIGN_HINTS)


def in_area(location: str, area: str, miles: float,
            include_remote: bool = True) -> bool:
    """True if ``location`` is within ``miles`` of ``area`` (any named place
    counts). Remote/nationwide is included when ``include_remote`` — but a
    *foreign* remote ('Germany, Remote') is not. An unknown ``area`` means no
    geo filter (everything passes). An EMPTY location is kept — unknown means
    "could be here", same keep-on-unknown policy as the scraper country filter."""
    center = AREAS.get(area)
    if center is None:
        return True
    if not _normalize(location):
        return True
    # A US place within radius always qualifies (also handles SF|NYC dual posts
    # and outranks any foreign mention in the same string).
    if any(distance_miles(center, c) <= miles for c in _places_in(location)):
        return True
    # Otherwise remote/nationwide qualifies, unless it's a foreign-remote post.
    return (include_remote and is_remote_or_nationwide(location)
            and not _has_foreign_hint(location))


def allowed_locations(locations: Iterable[str], area: str, miles: float,
                      include_remote: bool = True) -> set[str]:
    """The subset of ``locations`` that pass :func:`in_area` — used to build a
    ``location IN (...)`` SQL clause over the DB's distinct location strings."""
    return {loc for loc in locations if in_area(loc, area, miles, include_remote)}


def reset_cache() -> None:
    """Drop the geocode caches (tests / after editing the place table)."""
    _places_in.cache_clear()
    geocode.cache_clear()
