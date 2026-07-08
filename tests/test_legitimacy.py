"""Tests for agents.matcher.legitimacy — scam / source-trust screen.

Pure functions over (title, company, jd, source); no DB/network.
"""

from __future__ import annotations

from agents.matcher.legitimacy import assess, is_trusted_source, scam_signals


def test_trusted_source_clean_posting_is_verified():
    r = assess("Marketing Analyst", "CoolStartup",
               "Join our team. Excel, SQL, analytics. Bachelor degree. $80,000/yr.",
               source="greenhouse:coolstartup")
    assert r.trusted_source and not r.drop and r.flag == "Verified source"


def test_classic_scam_dropped_on_untrusted_source():
    jd = ("Earn $2,500/week from home! No experience required. Be your own boss. "
          "Apply via Telegram. Email quickhire@gmail.com to start.")
    r = assess("Data Entry Clerk", "", jd, source="linkedin_guest")
    assert r.drop and r.flag == "Likely scam"
    assert any("week" in s for s in r.scam_signals)


def test_fee_mention_source_aware():
    # Fee mentions are ambiguous (real certification/registration fees exist,
    # e.g. NYC Parks lifeguard roles), so: flagged-but-kept on a verified
    # board, dropped on an unverified source.
    jd = "To begin you must pay a $200 training fee for your equipment."
    trusted = assess("Assistant", "Startup Inc", jd,
                     source="greenhouse:startupinc")
    assert not trusted.drop and trusted.flag == "Caution"
    assert any("fee" in s.lower() for s in trusted.scam_signals)
    untrusted = assess("Assistant", "Startup Inc", jd, source="linkedin_guest")
    assert untrusted.drop and untrusted.flag == "Likely scam"


def test_explicit_money_transfer_dropped_even_from_trusted_source():
    # Wiring a dollar amount before starting is never legit, on any board.
    jd = "Send $300 to start your onboarding and we ship your laptop."
    r = assess("Assistant", "Startup Inc", jd, source="greenhouse:startupinc")
    assert r.drop and any("upfront" in s for s in r.scam_signals)


def test_employer_benefits_not_flagged_as_pay_to_start():
    # Legit benefit/standard phrasing must NOT trip the pay-to-start rule.
    jd = ("We cover the cost of your equipment and pay for professional "
          "training. A background check is required before your start date. "
          "You'll pay close attention to detail.")
    r = assess("Software Engineer", "Anthropic", jd, source="greenhouse:anthropic")
    assert not r.drop
    assert not any("fee" in s.lower() or "equipment" in s.lower()
                   for s in r.scam_signals)


def test_reshipping_role_dropped_regardless_of_source():
    r = assess("Logistics Coordinator", "Global Corp",
               "Receive packages at home and reship them to our partners.",
               source="lever")
    assert r.drop and any("reshipping" in s for s in r.scam_signals)


def test_off_platform_contact_caught():
    r = assess("Remote Assistant", "", "Flexible role. Contact us on WhatsApp.",
               source="linkedin_guest")
    assert r.drop and any("off-platform" in s for s in r.scam_signals)


def test_weekly_pay_on_trusted_source_is_flagged_not_dropped():
    # A weekly-pay quote on a verified ATS is far more likely a real hourly
    # role than a scam, so flag (Caution) instead of hiding it.
    r = assess("Sales Associate", "Real Co",
               "Compensation is $1,000/week plus benefits.", source="ashby")
    assert r.trusted_source and not r.drop and r.flag == "Caution"


def test_clean_unverified_posting_is_ok():
    r = assess("Data Analyst", "Some Startup",
               "Analyze data with SQL and Python. Bachelor degree.",
               source="builtin")
    assert not r.drop and r.flag == "OK"


def test_missing_company_alone_is_weak_not_dropped():
    r = assess("Analyst", "", "Analyze data. SQL, Python.", source="builtin")
    assert not r.drop
    assert any("company" in s for s in r.scam_signals)


def test_personal_email_apply_flagged():
    sigs = scam_signals("Analyst", "Acme",
                        "Send your resume to hr.acme@gmail.com to apply.",
                        source="builtin")
    assert any("personal email" in s for s in sigs)


def test_is_trusted_source():
    assert is_trusted_source("greenhouse:datadog")
    assert is_trusted_source("usajobs")
    assert is_trusted_source("Lever")
    assert is_trusted_source("nycjobs")
    assert is_trusted_source("workable")
    assert is_trusted_source("smartrecruiters")
    assert not is_trusted_source("linkedin_guest")
    assert not is_trusted_source("builtin")
    assert not is_trusted_source("")


# ── employer corroboration (company_known) ─────────────────────────


def test_unknown_company_on_untrusted_source_cautions():
    r = assess("Data Analyst", "Mystery Holdings", "Analyze data. SQL.",
               source="linkedin_guest", company_known=False)
    assert not r.drop and r.flag == "Caution"
    assert any("not recognized" in s for s in r.scam_signals)


def test_unknown_company_on_trusted_source_no_caution():
    # The employer pays for the board — corroboration is irrelevant there.
    r = assess("Data Analyst", "Small Startup", "Analyze data. SQL.",
               source="greenhouse:smallstartup", company_known=False)
    assert r.flag == "Verified source" and not r.scam_signals


def test_known_company_does_not_excuse_scam_signals():
    # Impersonating a real company is the classic scam — recognition must
    # never weaken the content checks.
    r = assess("Data Entry", "Datadog",
               "Earn $2,500/week! Contact us on Telegram.",
               source="linkedin_guest", company_known=True)
    assert r.drop and r.flag == "Likely scam"
