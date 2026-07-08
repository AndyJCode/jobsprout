"""Tests for agents.matcher.evidence_score — hard filters + evidence weights.

Pure functions over JD text; no DB/network/fixtures.
"""

from __future__ import annotations

from agents.matcher.evidence_score import parse_jd, score_job


# ── hard filters (drop entirely) ───────────────────────────────────


def test_drop_three_plus_years_required():
    r = score_job("Data Analyst",
                  "Requirements: 4+ years of experience required with SQL.")
    assert r.dropped and r.flag == "Skip"
    assert any("yrs" in d for d in r.drop_reasons)


def test_drop_senior_title_with_high_salary():
    r = score_job("Senior Machine Learning Engineer",
                  "Compensation: $150,000 - $180,000. Build ML systems.")
    assert r.dropped
    assert any("senior title" in d for d in r.drop_reasons)


def test_senior_title_without_salary_not_dropped_by_that_rule():
    r = score_job("Senior Data Analyst", "Work with dashboards and SQL.")
    assert not any("senior title" in d for d in r.drop_reasons)


def test_drop_masters_required():
    r = score_job("Research Scientist",
                  "Master's degree required in Computer Science. Python.")
    assert r.dropped and any("Master" in d for d in r.drop_reasons)


def test_bachelors_or_masters_alternative_is_not_a_drop():
    # 'or'-alternatives mean the MINIMUM level qualifies (Andy has a BA).
    r = score_job("Summer Analyst",
                  "Required Qualifications: Pursuing a bachelor's or master's "
                  "degree from an accredited university. Excel and SQL.")
    assert not r.dropped
    assert r.parse.degree_required == "bachelor"
    # BoA's exact phrasing: 'bachelor's or bachelor's direct to master's'.
    r2 = score_job("Summer Analyst Program",
                   "Required Qualifications: Pursuing a bachelor's or "
                   "bachelor's direct to master's degree from an accredited "
                   "college with a graduation timeframe between 2027 and 2028.")
    assert not r2.dropped
    assert r2.parse.degree_required == "bachelor"


def test_masters_preferred_is_not_a_drop():
    r = score_job("Data Analyst",
                  "Bachelor's degree required. Master's degree preferred. SQL.")
    assert not r.dropped
    assert r.parse.degree_required == "bachelor"


def test_drop_security_clearance():
    r = score_job("Analyst", "An active TS/SCI security clearance is required.")
    assert r.dropped and any("clearance" in d.lower() for d in r.drop_reasons)


def test_no_sponsorship_is_not_a_drop():
    # Andy is US-work-authorized; a 'no visa sponsorship' statement is
    # irrelevant to him and must NOT drop the job (it only buried valid US roles).
    r = score_job("Data Analyst",
                  "We are unable to sponsor visas for this position. SQL, Python.")
    assert not r.dropped
    assert r.parse.no_sponsorship is True   # still parsed, shown for transparency
    assert not any("sponsor" in d.lower() for d in r.drop_reasons)


# ── evidence scoring ───────────────────────────────────────────────


def test_strong_entry_econ_role_scores_high():
    jd = ("We welcome recent graduates. Bachelor's degree in Economics, "
          "Finance, or Statistics preferred. Requirements: strong Excel "
          "financial modeling, SQL, and Python. Salary: $80,000 - $95,000. "
          "Or equivalent experience considered.")
    r = score_job("Junior Data Analyst", jd)
    assert not r.dropped
    # +30 field, +25*3 skills, +20 entry, +15 equiv, +10 salary = 150
    assert r.score >= 100 and r.flag == "Strong fit"
    assert set(r.parse.required_skills) == {"Excel", "SQL", "Python"}
    assert r.parse.degree_field_match
    assert r.parse.entry_signals and r.parse.equivalent_signals
    assert r.parse.salary_min == 80_000


def test_years_required_penalty_at_two_no_drop():
    r = score_job("Data Analyst",
                  "Minimum 2 years of experience required. SQL and Python.")
    assert not r.dropped                       # 2 < 3
    assert r.parse.required_years == 2
    assert ("2 yrs required (>1)", -10) in r.breakdown


def test_preferred_years_not_treated_as_required():
    r = score_job("Data Analyst",
                  "3 years of experience preferred. Bachelor's required. SQL.")
    assert not r.dropped
    assert r.parse.required_years is None
    assert r.parse.preferred_years == 3


def test_salary_k_suffix_parsed():
    p = parse_jd("X", "The pay range is $90k to $110k per year.")
    assert p.salary_min == 90_000 and p.salary_max == 110_000


def test_skill_only_under_nice_to_have_not_counted():
    jd = ("Requirements: Bachelor's degree.\n"
          "Nice to have:\nPython and SQL experience.")
    r = score_job("Data Analyst", jd)
    assert "Python" not in r.parse.required_skills
    assert "SQL" not in r.parse.required_skills


def test_flag_stretch_band_single_skill():
    r = score_job("Data Analyst", "Requirements: SQL proficiency.")
    assert r.flag == "Stretch" and 20 <= r.score < 50


def test_year_like_numbers_not_misread_as_experience():
    # "$120,000" and "401k" shouldn't be parsed as years of experience.
    p = parse_jd("Data Analyst", "Salary $120,000. We offer a 401k. SQL.")
    assert p.required_years is None


# ── title tiers: drop Staff+, cap 'Senior' at Stretch ──────────────


def test_drop_staff_title():
    r = score_job("Staff Data Analyst", "Build dashboards with SQL and Python.")
    assert r.dropped and any("senior-level title" in d for d in r.drop_reasons)


def test_drop_manager_and_level_three_titles():
    assert score_job("Engineering Manager", "Lead the team. Python.").dropped
    assert score_job("Data Analyst III", "SQL and Excel. 2 years.").dropped


def test_fellow_title_not_dropped_as_senior():
    # 'Fellow' is an early-career fellowship, not a senior research fellow.
    r = score_job("Claude Corps Fellow",
                  "Early-career fellowship. Build AI solutions. $85,000.")
    assert not r.dropped
    assert not r.parse.title_drop_tier


def test_distinguished_fellow_still_dropped():
    # The genuinely-senior variant still drops (via 'distinguished').
    r = score_job("Distinguished Fellow", "Lead AI research. Python. $210,000.")
    assert r.dropped and any("senior-level title" in d for d in r.drop_reasons)


def test_senior_title_capped_at_stretch_not_strong():
    jd = ("Bachelor's in Economics preferred. Requirements: Excel, SQL, "
          "Python. Salary $90,000.")
    r = score_job("Senior Data Analyst", jd)
    assert not r.dropped               # 'Senior' alone, salary <= 110k
    assert r.score >= 50               # earns Strong-fit points…
    assert r.flag == "Stretch"         # …but capped because the title is Senior


def test_senior_with_high_salary_still_dropped():
    r = score_job("Senior Analyst", "Compensation $130,000. SQL, Python.")
    assert r.dropped and any("senior title at" in d for d in r.drop_reasons)


# ── role breadth: surface non-analyst Econ-grad roles ──────────────


def test_marketing_role_surfaces_not_skip():
    jd = ("Recent grads welcome. Bachelor's degree in Marketing or "
          "Communications. Excel reporting and market research.")
    r = score_job("Marketing Coordinator", jd)
    assert not r.dropped and r.flag in ("Strong fit", "Stretch")
    assert r.parse.role_family == "Marketing / Growth"


def test_finance_role_detects_family():
    r = score_job("Financial Analyst",
                  "Build financial models in Excel. Bachelor in Finance. 1-2 years.")
    assert not r.dropped and r.parse.role_family == "Finance / FP&A"
    assert r.flag in ("Strong fit", "Stretch")


def test_customer_success_no_core_skills_is_stretch():
    r = score_job("Customer Success Associate",
                  "Support customers and manage accounts. Bachelor preferred.")
    assert not r.dropped
    assert r.parse.role_family == "Customer Success / Account"
    # family credit alone (+20) lands at Stretch, never Strong.
    assert r.flag == "Stretch"


def test_bonus_skill_credited_in_breakdown():
    r = score_job("Operations Analyst",
                  "Requirements: forecasting and data visualization. Bachelor degree.")
    # 'Forecasting' / 'Data Visualization' are in Andy's vocab -> +15 each.
    assert any("(your skill)" in reason for reason, _ in r.breakdown)
    assert r.parse.bonus_skills


def test_communication_skill_not_misread_as_degree_field():
    r = score_job("Coordinator",
                  "Bachelor preferred. Strong communication skills.")
    assert not r.parse.degree_field_match


def test_senior_marketing_manager_still_dropped():
    r = score_job("Senior Marketing Manager", "Own the org. 8+ years. Excel.")
    assert r.dropped


# ── scam filter wired into score_job ───────────────────────────────


def test_scam_posting_dropped_via_score_job():
    jd = ("Earn $3,000/week from home. No experience required. Be your own boss. "
          "Contact us on WhatsApp.")
    r = score_job("Data Entry", jd, company="", source="linkedin_guest")
    assert r.dropped and any("scam" in d for d in r.drop_reasons)
    assert r.legit is not None and r.legit.flag == "Likely scam"


def test_legit_startup_from_ats_not_scam_dropped():
    jd = ("Fast-growing startup. Excel, SQL, A/B testing, marketing analytics. "
          "Bachelor's degree. $75,000.")
    r = score_job("Marketing Analyst", jd, company="CoolStartup",
                  source="greenhouse:coolstartup")
    assert not r.dropped and r.legit.trusted_source
    assert r.flag in ("Strong fit", "Stretch")


# ── parsed-JD skill coverage (do I have what THEY listed) ──────────


def test_coverage_bonus_when_skills_named_in_several_requirements(monkeypatch):
    from agents.matcher import evidence_score as ev
    monkeypatch.setattr(ev.skills_match, "requirement_coverage", lambda s: (4, 5))
    r = score_job("Data Analyst", "Requirements: SQL.",
                  jd_skills=["sql", "excel", "pandas", "tableau", "python"])
    assert r.skill_coverage == (4, 5)
    assert any(pts == ev.COVERAGE_BONUS for _, pts in r.breakdown)


def test_coverage_penalty_only_when_zero_of_many(monkeypatch):
    from agents.matcher import evidence_score as ev
    monkeypatch.setattr(ev.skills_match, "requirement_coverage", lambda s: (0, 6))
    r = score_job("Registered Nurse", "Requirements: BLS, ACLS, patient care.",
                  jd_skills=["a", "b", "c", "d", "e", "f"])
    assert any(pts == ev.COVERAGE_PENALTY for _, pts in r.breakdown)


def test_coverage_partial_match_is_neutral(monkeypatch):
    # 1 of 6 named -> NOT penalized (the old fraction rule wrongly did).
    from agents.matcher import evidence_score as ev
    monkeypatch.setattr(ev.skills_match, "requirement_coverage", lambda s: (1, 6))
    r = score_job("Data Analyst", "Requirements: SQL plus soft skills.",
                  jd_skills=["a", "b", "c", "d", "e", "f"])
    assert r.skill_coverage == (1, 6)
    assert not any(pts in (ev.COVERAGE_BONUS, ev.COVERAGE_PENALTY)
                   for _, pts in r.breakdown)


def test_tiny_skill_list_not_judged():
    r = score_job("Data Analyst", "Requirements: SQL.", jd_skills=["sql"])
    assert r.skill_coverage is None   # below COVERAGE_MIN_SKILLS


# ── early-career detection + AI/ML family (Andy's primary targets) ──


def test_hyphenated_early_career_and_fewer_than_years_count_as_entry():
    r = score_job("Program Fellow",
                  "An early-career fellowship for people with fewer than two "
                  "years of full-time experience. $80,000.")
    assert not r.dropped
    assert r.parse.entry_signals          # entry credit fired
    assert r.flag in ("Stretch", "Strong fit")


def test_ai_ml_role_family_detected():
    for title in ["Machine Learning Engineer", "Data Scientist",
                  "Applied Scientist", "AI Engineer"]:
        p = parse_jd(title, "Build models. Bachelor's degree.")
        assert p.role_family == "AI / ML / Data Science", title


def test_fellowship_program_boosts_to_strong(monkeypatch):
    from agents.matcher import evidence_score as ev
    # A Claude-Corps-style experience-building fellowship: program + entry +
    # in-band salary should clear STRONG_AT even without hard skills named.
    r = score_job("Claude Corps Fellow",
                  "An early-career fellowship placing fellows at nonprofits to "
                  "build with AI. Fewer than two years of experience. $85,000.")
    assert not r.dropped
    assert r.parse.program_role
    assert any(pts == ev.PROGRAM_BONUS and "program" in reason
               for reason, pts in r.breakdown)
    assert r.flag == "Strong fit"


def test_program_title_signals_detected():
    for title in ["Data Analyst Apprentice", "Finance Rotational Program",
                  "AI Residency", "Research Fellow"]:
        assert parse_jd(title, "Bachelor's degree.").program_role, title


def test_resident_facilities_title_is_not_a_program():
    # 'Resident' = on-site/live-in facilities roles, not a residency program.
    for title in ["Resident Building Superintendent", "Resident Engineer"]:
        assert not parse_jd(title, "Maintain the building.").program_role, title


def test_fellow_teammates_in_body_is_not_a_program():
    # 'fellow' as an adjective in body prose must NOT trigger the program boost.
    p = parse_jd("Data Analyst",
                 "Collaborate with your fellow analysts and fellow engineers.")
    assert not p.program_role
