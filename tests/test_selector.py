"""
Tests for the resume selector decision tree (RESUME_SELECTION_RULES.md).
Pure logic — no mocks, no network.
"""

from __future__ import annotations

from agents.matcher.selector import (
    RESUME_AI_ENGINEER,
    RESUME_BUSINESS,
    RESUME_DATA_ANALYST,
    RESUME_FINANCE,
    RESUME_HEALTHCARE,
    RESUME_HYBRID,
    RESUME_MARKETING,
    RESUME_OPERATIONS_RISK,
    RESUME_PRODUCT,
    RESUME_PUBLIC_SECTOR,
    RESUME_SURVEILLANCE,
    select_resume,
)


def test_rule1_ai_engineer():
    c = select_resume("Machine Learning Engineer", "Anthropic")
    assert c.resume == RESUME_AI_ENGINEER
    assert c.archetype == "AI_ML_ENGINEER"
    assert c.stretch is False


def test_rule1_beats_rule5_senior_ml():
    # "Senior Machine Learning Engineer" must hit rule 1, not the
    # senior-data-scientist rule. Senior still flags review.
    c = select_resume("Senior Machine Learning Engineer", "Datadog")
    assert c.resume == RESUME_AI_ENGINEER
    assert c.review_required is True  # "senior"


def test_rule2_finance():
    c = select_resume("Credit Research Analyst", "Bank of America")
    assert c.resume == RESUME_FINANCE
    assert c.archetype == "FINANCE_RESEARCH"


def test_rule3_quant_at_quant_firm():
    c = select_resume("Quantitative Researcher", "Two Sigma")
    assert c.resume == RESUME_AI_ENGINEER
    assert c.stretch is True
    assert c.review_required is True


def test_rule3_quant_at_non_quant_firm_falls_through():
    # "Quantitative Analyst" at a non-quant firm: no rule 1/2/3 match,
    # no BA/DS/DA title -> fallback hybrid + review.
    c = select_resume("Quantitative Analyst", "Some Startup")
    assert c.resume == RESUME_HYBRID
    assert c.review_required is True


def test_rule4_business_analyst_light():
    c = select_resume("Business Analyst", "McKinsey", jd_text="stakeholder strategy work")
    assert c.resume == RESUME_BUSINESS


def test_rule4_business_analyst_heavy_pysql_falls_through():
    # BA title but JD is heavy Python+SQL -> not BA; no other title rule
    # matches -> fallback hybrid.
    c = select_resume(
        "Business Analyst", "Stripe",
        jd_text="must be expert in python and advanced sql pipelines",
    )
    assert c.resume == RESUME_HYBRID
    assert "heavy Python+SQL" in " ".join(c.reasons)


def test_rule5_senior_data_scientist():
    c = select_resume("Senior Data Scientist", "Spotify")
    assert c.resume == RESUME_AI_ENGINEER
    assert c.stretch is True
    assert c.review_required is True


def test_rule6_data_scientist_hybrid():
    c = select_resume("Data Scientist", "Etsy")
    assert c.resume == RESUME_HYBRID
    assert c.stretch is False


def test_marketing_analyst_variant():
    c = select_resume("Marketing Analyst", "Spotify")
    assert c.resume == RESUME_MARKETING
    assert c.archetype == "TECH_DATA"


def test_product_analyst_variant():
    c = select_resume("Product Analyst", "Notion")
    assert c.resume == RESUME_PRODUCT


def test_surveillance_variant():
    c = select_resume("Surveillance Analyst", "Kalshi")
    assert c.resume == RESUME_SURVEILLANCE
    assert c.archetype == "SURVEILLANCE_COMPLIANCE"


def test_compliance_title_routes_surveillance():
    c = select_resume("Compliance Analyst", "Polymarket")
    assert c.resume == RESUME_SURVEILLANCE


def test_operations_risk_variant():
    c = select_resume("Risk Analyst", "Brex")
    assert c.resume == RESUME_OPERATIONS_RISK


def test_policy_analyst_routes_public_sector():
    c = select_resume("Policy Analyst", "Recidiviz")
    assert c.resume == RESUME_PUBLIC_SECTOR
    assert c.archetype == "PUBLIC_SECTOR"


def test_data_analyst_healthcare_signal_picks_healthcare_variant():
    c = select_resume(
        "Data Analyst", "Flatiron Health",
        jd_text="work with clinical data and patient outcomes under HIPAA",
    )
    assert c.resume == RESUME_HEALTHCARE
    assert c.archetype == "HEALTHCARE_ANALYTICS"


def test_data_analyst_public_sector_fit_picks_public_variant():
    c = select_resume("Data Analyst", "Recidiviz", company_fit="PUBLIC_SECTOR")
    assert c.resume == RESUME_PUBLIC_SECTOR


def test_rule7_data_analyst():
    c = select_resume("Data Analyst", "Datadog")
    assert c.resume == RESUME_DATA_ANALYST


def test_rule7_senior_data_analyst_flags_review_and_stretch():
    # Policy update: any senior-level title is stretch + review for a
    # 0-YOE candidate (was: senior != stretch). The post-process in
    # _finalize_stretch sets both flags so the 🚀 badge fires.
    c = select_resume("Senior Data Analyst", "MongoDB")
    assert c.resume == RESUME_DATA_ANALYST
    assert c.review_required is True
    assert c.stretch is True


def test_rule8_fallback():
    # A title matching no family rule falls to the hybrid fallback (always review).
    c = select_resume("Veterinary Technician", "Acme")
    assert c.resume == RESUME_HYBRID
    assert c.review_required is True


def test_archetype_signal_beats_company_fit():
    c = select_resume(
        "Data Analyst", "Oscar Health",
        jd_text="work with clinical data and patient outcomes under HIPAA",
        company_fit="TECH_DATA",
    )
    assert c.archetype == "HEALTHCARE_ANALYTICS"


def test_archetype_uses_company_fit_when_no_signal():
    c = select_resume("Data Analyst", "Recidiviz", company_fit="PUBLIC_SECTOR")
    assert c.archetype == "PUBLIC_SECTOR"


def test_archetype_defaults_tech_data():
    c = select_resume("Data Analyst", "MysteryCo")
    assert c.archetype == "TECH_DATA"


def test_years_required_3plus_flags_review():
    c = select_resume("Data Analyst", "Datadog", years_required="3+")
    assert c.review_required is True


def test_low_salary_flags_review():
    c = select_resume("Data Analyst", "Datadog", salary_usd=52000)
    assert c.review_required is True


def test_required_skills_drive_ba_fallthrough():
    c = select_resume(
        "Strategy Analyst", "BCG",
        required_skills=["Python", "SQL", "dbt"],
    )
    # heavy py+sql via required_skills -> not BA -> fallback hybrid
    assert c.resume == RESUME_HYBRID


# ── broadened Econ-grad families (deepen build) ────────────────────


def test_broad_finance_analyst():
    c = select_resume("Financial Analyst", "Acme")
    assert c.resume == RESUME_FINANCE and c.archetype == "FINANCE_RESEARCH"


def test_fpa_analyst_maps_to_finance():
    assert select_resume("FP&A Analyst", "Acme").resume == RESUME_FINANCE


def test_operations_coordinator_to_ops_variant():
    c = select_resume("Operations Coordinator", "Acme")
    assert c.resume == RESUME_OPERATIONS_RISK
    assert c.archetype == "BUSINESS_OPERATIONS"


def test_customer_success_to_business():
    c = select_resume("Customer Success Associate", "SaaSCo")
    assert c.resume == RESUME_BUSINESS and c.archetype == "CUSTOMER_SUCCESS"


def test_research_associate_to_public_sector():
    assert select_resume("Research Associate", "ThinkTank").resume == RESUME_PUBLIC_SECTOR


def test_marketing_coordinator_to_marketing_resume():
    assert select_resume("Marketing Coordinator", "Acme").resume == RESUME_MARKETING


def test_sales_development_to_business():
    assert select_resume("Sales Development Representative", "Acme").resume == RESUME_BUSINESS


def test_admin_assistant_to_generic():
    assert select_resume("Executive Assistant", "Acme").resume == RESUME_HYBRID


def test_new_archetypes_have_word_windows():
    # New archetypes must be known to the quality gate (no default surprise).
    from agents.writer.quality import ARCHETYPE_WORDS
    assert "BUSINESS_OPERATIONS" in ARCHETYPE_WORDS
    assert "CUSTOMER_SUCCESS" in ARCHETYPE_WORDS
