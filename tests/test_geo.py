"""Tests for agents.matcher.geo — offline geocoding + radius filter.

Pure functions over a curated coordinate table; no network, no DB.
"""

from __future__ import annotations

from agents.matcher import geo


def test_distance_miles_known_pair():
    # NYC <-> Philadelphia is ~80 miles.
    d = geo.distance_miles(geo.AREAS["New York City"], geo.AREAS["Philadelphia"])
    assert 75 <= d <= 90


def test_geocode_nyc_variants_resolve():
    for s in ["New York, NY", "New York, New York, United States",
              "New York City", "New York, NY (HQ)", "253 Broadway New York Ny",
              "Brooklyn", "Manhattan"]:
        assert geo.geocode(s) is not None, s


def test_geocode_rejects_international():
    for s in ["London", "Paris", "Tokyo, Japan", "Bengaluru",
              "Dublin, Ireland", "Singapore", "Sydney, Australia"]:
        assert geo.geocode(s) is None, s


def test_word_boundary_no_false_positive():
    # 'queens' (NYC borough alias) must not match 'Queensland'.
    assert geo.geocode("Queensland, Australia") is None


def test_in_area_nyc_keeps_metro_and_drops_far():
    keep = ["New York, NY", "Jersey City", "Newark", "Stamford",
            "White Plains", "Hicksville"]
    for s in keep:
        assert geo.in_area(s, "New York City", 50), s
    for s in ["San Francisco", "Boston", "Chicago", "London"]:
        assert not geo.in_area(s, "New York City", 50), s


def test_multi_location_post_kept_for_nyc():
    # Dual/triple-location posts that include NYC are kept under an NYC filter.
    for s in ["San Francisco, CA | New York City, NY",
              "San Francisco, CA • New York, NY • United States",
              "San Francisco, CA | New York City, NY | Seattle, WA"]:
        assert geo.in_area(s, "New York City", 50), s


def test_remote_included_only_when_requested():
    assert geo.in_area("Remote", "New York City", 25, include_remote=True)
    assert geo.in_area("United States", "New York City", 25, include_remote=True)
    assert not geo.in_area("Remote", "New York City", 25, include_remote=False)


def test_radius_tightening_drops_suburbs():
    # Princeton NJ (~43 mi from NYC) is in at 50 mi, out at 25 mi.
    assert geo.in_area("Princeton, NJ", "New York City", 50)
    assert not geo.in_area("Princeton, NJ", "New York City", 25)


def test_allowed_locations_subsets():
    locs = ["New York, NY", "San Francisco", "Remote", "London", "Newark"]
    allowed = geo.allowed_locations(locs, "New York City", 50, include_remote=True)
    assert allowed == {"New York, NY", "Remote", "Newark"}


def test_unknown_area_is_no_filter():
    assert geo.in_area("San Francisco", "Any", 50)


def test_foreign_remote_not_treated_as_us_remote():
    # Regression: 'remote' must not smuggle in foreign-remote postings.
    for s in ["Germany, Remote", "Ireland-remote, UK-remote",
              "Berlin office OR Remote (Germany)", "Remote (Canada)"]:
        assert not geo.in_area(s, "New York City", 50), s
    # …but a foreign mention alongside an in-radius NYC location still qualifies.
    assert geo.in_area("London, UK; New York City, NY", "New York City", 50)


def test_empty_location_is_kept():
    # Unknown location -> keep (it could be in-area); same keep-on-unknown
    # policy as the scraper's country filter.
    assert geo.in_area("", "New York City", 50)
    assert geo.in_area("   ", "New York City", 50, include_remote=False)


def test_nyc_metro_membership():
    assert "New York City" in geo.NYC_METRO_AREAS
    assert "Northern New Jersey" in geo.NYC_METRO_AREAS
    assert "Boston" not in geo.NYC_METRO_AREAS
    assert "San Francisco Bay Area" not in geo.NYC_METRO_AREAS
