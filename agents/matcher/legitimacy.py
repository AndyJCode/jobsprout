"""
Scam / legitimacy screen for job postings (offline, rule-based).

Andy is open to startups — but startups are also where most fake / scam
postings live. This module decides, with NO network and NO LLM, whether a
posting looks like a real job or a classic job-scam, so the dashboard can
hide the obvious frauds and flag the borderline ones.

Two ideas combined:

1. **Source trust.** A posting pulled from a real ATS (Greenhouse / Lever /
   Ashby) or from USAJOBS is almost certainly a real employer — those boards
   cost money and represent a verified company / the federal government.
   Postings that arrive from open keyword feeds (LinkedIn-guest, Built In) or
   from a URL Andy pasted into Quick-add are unverified and get more scrutiny.

2. **Content red flags.** Scan the title + company + JD for the tells that
   show up in real job scams: pay quoted per day/week, "earn up to $X",
   reshipping / money-mule / mystery-shopper roles, interviews moved to
   Telegram/WhatsApp, "pay for your own training/equipment", apply-to-a-Gmail,
   missing company name, etc.

Decision:
  * **Egregious** signals (money-mule, reshipping, pay-to-start, asks for SSN/
    bank upfront) -> DROP regardless of source — no legitimate employer does
    these.
  * **Scam-pattern** signals (per-week pay, MLM language, off-platform
    interview, hired-on-the-spot, apply-to-personal-email) -> DROP when the
    source is unverified, FLAG (keep) when it came from a trusted ATS, where
    they're far more likely to be false positives.
  * **Weak** signals (commission-only, missing company) -> only ever FLAG on
    their own; they nudge the badge but never hide a posting by themselves.

Nothing is deleted — a dropped posting is excluded from the ranked list the
same way the evidence scorer's hard filters exclude an over-senior role.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Sources that imply a real employer: they pay for the ATS, or are official
# government feeds. Matched as substrings so "greenhouse:datadog" works.
# - smartrecruiters: paid company ATS, same class as greenhouse/lever/ashby
# - workable: jobs.workable.com lists only Workable (paid ATS) customers
# - nycjobs: the official NYC Open Data postings dataset
TRUSTED_SOURCES = ("greenhouse", "lever", "ashby", "usajobs",
                   "smartrecruiters", "workable", "nycjobs")

# ── Red-flag patterns ──────────────────────────────────────────────
# Kept SPECIFIC (multi-word / anchored) on purpose — bare tokens like "pay"
# or "fee" appear in countless legitimate JDs and would mis-fire.

# Egregious — no real employer does these. Drop no matter the source.
_EGREGIOUS: list[tuple[str, str]] = [
    (r"\bre-?ship(?:ping|per|ment)?\b|package (?:forward|reshipp|mule)|"
     r"parcel (?:mule|forward)|forward (?:packages|parcels)",
     "reshipping / package-mule role"),
    (r"money (?:mule|transfer agent)|payment (?:processing|processor) agent|"
     r"funds? transfer agent|wire transfers?[^.]{0,40}commission",
     "money-mule / payment-transfer role"),
    (r"mystery shopp|secret shopper", "mystery-shopper scheme"),
    (r"envelope[- ]stuffing|assembl(?:e|y)[^.]{0,30}(?:products|kits) at home",
     "classic work-from-home scam"),
    # Explicit money-transfer-to-start — a dollar amount you must pay/send
    # before working is never legit, on any board.
    (r"\b(?:pay|send|wire|deposit|transfer)\b[^.]{0,25}\$\s*\d{2,}"
     r"[^.]{0,25}(?:to (?:start|begin|apply)|upfront|first|before)",
     "asks you to pay/send money upfront to start"),
    (r"(?:send|provide|share|submit)[^.]{0,30}"
     r"(?:ssn|social security (?:number|#)|bank account|routing number|"
     r"credit card)[^.]{0,25}(?:to (?:start|apply|begin|proceed)|upfront|first)",
     "asks for SSN / bank details upfront"),
]

# Scam-pattern — drop on unverified sources, flag on trusted ones.
_SOFT: list[tuple[str, str]] = [
    # Fee / own-equipment mentions are AMBIGUOUS: real postings reference
    # certification "registration fees" or license costs (live example: NYC
    # Parks lifeguard roles were wrongly hard-dropped). Scam-grade on a
    # random board, a footnote on a verified one — so source-aware, not
    # egregious.
    (r"\b(?:registration|onboarding|training|application|starter[- ]kit|"
     r"activation|processing)\s+fee\b",
     "mentions an upfront fee (registration / training / activation)"),
    (r"\bpay\b[^.]{0,15}\b(?:a |an |the )?(?:non-?refundable )?(?:fee|deposit)\b",
     "asks you to pay a fee/deposit"),
    (r"\b(?:purchase|buy)\b[^.]{0,25}\b(?:your own |the )?"
     r"(?:equipment|starter kit|materials|software|supplies)\b"
     r"[^.]{0,20}(?:to (?:start|begin|work)|required|yourself)",
     "asks you to buy your own equipment to start"),
    (r"\bpay (?:for )?your own\b[^.]{0,20}(?:equipment|training|materials|supplies)",
     "asks you to pay for your own equipment / training"),
    (r"\$\s*\d{1,3}(?:,\d{3})*\s*(?:/|\s*per\s*)(?:day|week|wk)\b",
     "pay quoted per day/week (scam framing)"),
    (r"earn up to \$|unlimited (?:income|earning|earnings|earning potential)|"
     r"financial freedom|be your own boss|make money fast|quick cash",
     "MLM / get-rich-quick language"),
    (r"no experience (?:necessary|needed|required)[^.]{0,40}\$\s*\d",
     "no experience required paired with high pay"),
    (r"(?:interview|onboarding|hiring process|chat|contact (?:us|me)?|"
     r"reach (?:us|out)|message (?:us|me)?|text (?:us|me)?)[^.]{0,25}"
     r"(?:via |on |through |over )?(?:telegram|whatsapp|signal app|"
     r"google hangouts|hangouts)",
     "off-platform contact (Telegram / WhatsApp / Signal)"),
    (r"hired (?:on the spot|immediately|today)|no interview (?:required|needed)|"
     r"instant hire|start (?:today|immediately) no interview",
     "hired with no real interview"),
]

# URL shorteners hiding an apply link — mild tell.
_SHORTENER = re.compile(
    r"https?://(?:bit\.ly|tinyurl\.com|goo\.gl|t\.co|is\.gd|rb\.gy|cutt\.ly)/",
    re.I)

# Weak — flag only; never drop a posting on their own.
_COMMISSION_ONLY = re.compile(r"commission[- ]only|100%\s*commission", re.I)
_GENERIC_COMPANY = {
    "", "n/a", "na", "none", "confidential", "company confidential",
    "hiring company", "private", "undisclosed", "private company",
    "staffing", "recruiter", "recruitment",
}

# Personal email used as an apply/contact address (real firms use their domain).
_PERSONAL_EMAIL = re.compile(
    r"\b[a-z0-9._%+-]+@(?:gmail|yahoo|hotmail|outlook|aol|proton(?:mail)?|"
    r"icloud|gmx|mail)\.(?:com|net|org)\b", re.I)


def _personal_email_apply(jd_text: str) -> bool:
    """A personal email is only a red flag when it's how you APPLY/contact."""
    for m in _PERSONAL_EMAIL.finditer(jd_text or ""):
        ctx = jd_text[max(0, m.start() - 70):m.end() + 20].lower()
        if re.search(r"appl(?:y|ication)|send (?:your )?(?:resume|cv|details)|"
                     r"contact|email (?:your|us|me)|reach out|get in touch|"
                     r"text|message me", ctx):
            return True
    return False


def _scan(title: str, company: str, jd_text: str, url: str = "") -> tuple[
        list[str], list[str], list[str]]:
    """Return (egregious, scam_pattern, weak) reason lists for a posting."""
    text = " ".join(x for x in (title, company, jd_text) if x)
    egregious = [label for rx, label in _EGREGIOUS if re.search(rx, text, re.I)]
    soft = [label for rx, label in _SOFT if re.search(rx, text, re.I)]
    if _personal_email_apply(jd_text or ""):
        soft.append("apply to a personal email, not a company domain")
    if url and _SHORTENER.search(url):
        soft.append("application link is a URL shortener")

    weak: list[str] = []
    if _COMMISSION_ONLY.search(text):
        weak.append("commission-only pay")
    if (company or "").strip().lower() in _GENERIC_COMPANY:
        weak.append("missing / generic company name")
    return egregious, soft, weak


@dataclass
class LegitResult:
    """Outcome of the legitimacy screen for one posting."""
    trusted_source: bool
    scam_signals: list[str] = field(default_factory=list)
    drop: bool = False
    flag: str = "OK"   # 'Verified source' | 'OK' | 'Caution' | 'Likely scam'
    company_known: bool | None = None   # corroborated employer (None = unchecked)


def scam_signals(title: str, company: str, jd_text: str, *,
                 source: str = "", url: str = "") -> list[str]:
    """All human-readable scam reasons for a posting (egregious + soft + weak).
    `source`/`url` are accepted for a stable signature; `url` adds the
    shortener check. Empty when nothing looks off."""
    eg, soft, weak = _scan(title, company, jd_text, url)
    return eg + soft + weak


def is_trusted_source(source: str) -> bool:
    src = (source or "").strip().lower()
    return any(t in src for t in TRUSTED_SOURCES)


def assess(title: str, company: str, jd_text: str, *,
           source: str = "", url: str = "",
           company_known: bool | None = None) -> LegitResult:
    """Full legitimacy decision: trust the source, scan for red flags, decide
    drop vs. flag vs. clean.

    `company_known` is the caller's employer-corroboration verdict (vetted
    targets / seen on a verified board / business-index hit; see
    company_verify). An UNVERIFIED-source posting from an employer nobody can
    corroborate earns a caution flag — never a drop by itself. A known name
    does NOT excuse scam signals (impersonating real companies is the classic
    scam), so it never weakens the other checks.
    """
    trusted = is_trusted_source(source)
    eg, soft, weak = _scan(title, company, jd_text, url)
    if company_known is False and not trusted:
        weak = weak + ["employer not recognized (not in your targets, any "
                       "verified board, or the business index)"]
    reasons = eg + soft + weak

    drop = bool(eg) or (bool(soft) and not trusted)
    if drop:
        flag = "Likely scam"
    elif reasons:
        flag = "Caution"
    elif trusted:
        flag = "Verified source"
    else:
        flag = "OK"
    return LegitResult(trusted_source=trusted, scam_signals=reasons,
                       drop=drop, flag=flag, company_known=company_known)
