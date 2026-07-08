"""
Evidence-overlap job scoring (Phase 5 — matcher refactor).

The old scorer measured embedding similarity between a JD and Andy's résumé,
which rewards textual overlap — not whether he actually QUALIFIES. So a
"Senior/Staff ML Engineer, 7+ yrs, PhD" reads like his skills and scored 0.85.

This scorer is rule-based and offline. It parses concrete requirements out of
the JD text (years, degree, salary, skills, clearance/visa) and scores EVIDENCE
that Andy fits, with HARD FILTERS that drop postings he can't realistically get.

Andy's profile (CLAUDE.md Owner Profile):
  2026 Econ grad (Queens College) + AI/ML bootcamp; Excel financial modeling,
  SQL, Python, 4 ML projects; ~0 yrs formal post-grad experience; NYC / remote;
  no visa sponsorship needed; realistic salary band ~$65k–$115k.

Pure functions over JD text — no DB, no network, no LLM — so it runs over the
whole backlog and instantly on a quick-added job. All knobs live at the top so
Andy can tune them.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

from agents.matcher import legitimacy, skills_match

# ── Tunable profile knobs ──────────────────────────────────────────

# Core skills worth +25 each when they appear in the requirements.
# Each maps to the regexes that count as "this skill is named".
CORE_SKILLS: dict[str, list[str]] = {
    "Excel": [r"\bexcel\b", r"financial model"],
    "SQL": [r"\bsql\b"],
    "Python": [r"\bpython\b"],
}

# Degree fields a BA in Economics + analytics plausibly fits (+30). Broadened
# well past econ/finance: an Econ BA is a relevant degree for business,
# marketing, comms, policy, social-science and general analytics roles too.
DEGREE_FIELDS = [r"econom", r"finance", r"financial", r"statistic",
                 r"econometric", r"quantitative", r"\bmath", r"\bbusiness\b",
                 r"\bmarketing\b", r"communicat", r"\bmanagement\b",
                 r"administration", r"account(?:ing|ancy)", r"\bpolicy\b",
                 r"political science", r"social science", r"liberal arts",
                 r"\bpsychology\b", r"sociology", r"\banalytics\b",
                 r"data science", r"public (?:policy|administration|affairs)",
                 r"\bhumanities\b"]

SALARY_BAND = (65_000, 115_000)   # +10 if the floor lands in this band

# Generalized skill credit: each of Andy's *other* résumé skills (beyond the 3
# core) named in the REQUIRED section earns this, capped so data roles still
# lead. Sourced from skills_match.andy_skill_vocab() — grows with the résumés.
BONUS_SKILL_POINTS = 15
BONUS_SKILL_CAP = 60

# Coverage of the LLM-parsed requirement list (when the nightly extractor has
# run): in how many of the JD's requirement bullets does Andy have a named
# skill? Counted in ABSOLUTE terms, not as a fraction — the extractor's
# requirement bullets are padded with soft/experience items ("strong
# communication", "7-9 years") that no hard skill matches, so a fraction
# unfairly penalizes good fits. So: a bonus when his skills show up in several
# requirements (clear technical fit), and a penalty ONLY when they show up in
# NONE of many (a genuine domain mismatch) — never for a partial match.
COVERAGE_MIN_SKILLS = 3        # need >= this many parsed requirements to judge
COVERAGE_BONUS_HITS = 3        # skills named in >= this many requirements -> +
COVERAGE_ZERO_AT = 5           # 0 of >= this many requirements named -> −
COVERAGE_BONUS = 15
COVERAGE_PENALTY = -15

# Role families a BA-Economics-with-analytics can credibly fill. When the JOB
# TITLE names a family, the posting earns a transferable-background credit —
# this is what lifts Marketing / Finance / Ops / Customer-Success / Research
# roles out of "Skip" even when they don't name Excel/SQL/Python. Points are
# sized so a bare single-core-skill data role stays a Stretch (25 + 20 = 45 <
# STRONG_AT): family credit alone never makes a Strong fit. Each entry is
# (family label, [title keyword regexes], background points).
ROLE_FAMILIES: list[tuple[str, list[str], int]] = [
    # AI/ML is one of Andy's two PRIMARY targets (TripleTen bootcamp + 4 ML
    # projects). These titles previously earned no family credit — "Data
    # Scientist" doesn't match the Data/Analytics keywords below — so AI/ML
    # roles relied solely on naming Python. First so it wins over generic ones.
    ("AI / ML / Data Science",
     [r"machine learning", r"\bml engineer", r"\bai engineer", r"data scientist",
      r"applied scientist", r"research engineer", r"\bnlp\b", r"deep learning",
      r"computer vision", r"\bllm", r"generative ai", r"\bgenai\b", r"ai/ml"], 20),
    ("Data / Analytics",
     [r"data analyst", r"\banalytics\b", r"business intelligence", r"\bbi\b",
      r"reporting analyst", r"\binsights\b", r"data analytics"], 20),
    ("Marketing / Growth",
     [r"\bmarketing\b", r"\bgrowth\b", r"\bseo\b", r"social media",
      r"\bcontent\b", r"\bbrand\b", r"communications", r"\bcampaign"], 20),
    ("Finance / FP&A",
     [r"financial analyst", r"fp&a", r"\bfinance\b", r"accounting",
      r"budget analyst", r"\binvestment\b", r"treasury", r"underwrit"], 20),
    ("Operations / Coordinator",
     [r"operations", r"coordinator", r"program associate", r"logistics",
      r"supply chain", r"\bops\b", r"program manager"], 20),
    ("Customer Success / Account",
     [r"customer success", r"account (?:manager|coordinator|associate|executive)",
      r"client (?:success|services|relations)", r"customer experience",
      r"support specialist", r"customer service"], 20),
    ("Research / Policy",
     [r"research analyst", r"policy analyst", r"research associate",
      r"program analyst", r"\beconomist\b", r"research assistant"], 20),
    ("Business / Strategy",
     [r"business analyst", r"\bstrategy\b", r"strategic", r"\bconsultant\b",
      r"operations analyst"], 20),
    ("Sales / Business Development",
     [r"\bsales\b", r"business development", r"account executive", r"\bsdr\b",
      r"\bbdr\b", r"partnerships"], 10),
    ("HR / People",
     [r"human resources", r"\bhr\b", r"recruit", r"talent acquisition",
      r"people operations"], 10),
    ("Admin / Assistant",
     [r"administrative", r"executive assistant", r"office (?:manager|coordinator)",
      r"receptionist", r"\bdata entry\b", r"office assistant"], 10),
]

# Hard-filter thresholds
DROP_YEARS_AT = 3                 # required experience >= this -> drop
SENIOR_SALARY_DROP = 110_000      # senior title AND salary above this -> drop

# Score -> flag thresholds
STRONG_AT = 50
STRETCH_AT = 20

# Boost for experience-building programs / fellowships (see _PROGRAM_* below).
# Sized so a fellowship's program + entry + in-band-salary credit clears
# STRONG_AT — these roles are built for ~0-yr candidates, so they should rank up.
PROGRAM_BONUS = 20

# ── Regexes ────────────────────────────────────────────────────────

# Titles out of reach for a ~0-years grad — dropped outright.
# NOTE: 'fellow' is intentionally NOT here. A "Fellow" is usually an
# early-career *fellowship* (Claude Corps Fellow, Research/Teaching Fellow); the
# genuinely senior cases carry 'distinguished'/'principal'/'senior', which are
# already covered, so dropping every "Fellow" buried real entry-level roles.
_TITLE_DROP = re.compile(
    r"\b(staff|principal|lead|manager|director|vp|vice\s+president|"
    r"head\s+of|architect|distinguished|iii|iv)\b", re.I)
# 'Senior' is sometimes reachable (e.g. a 2-yr senior analyst), so it is kept
# but can never rank above 'Stretch'.
_TITLE_SENIOR = re.compile(r"\b(senior|sr\.?)\b", re.I)

_YEARS = re.compile(r"(\d{1,2})\s*(?:\+|–|-|to)?\s*(\d{1,2})?\+?\s*years?", re.I)

# Degree mentions — deliberately avoid bare "MS"/"BA"/"MA" (Microsoft, states…).
_DEG_PHD = re.compile(r"\b(ph\.?\s?d\.?|doctorate|doctoral)\b", re.I)
_DEG_MASTER = re.compile(
    r"(master'?s?\b|master of|\bm\.s\.\b|\bm\.b\.a\.?\b|\bmba\b|graduate degree)",
    re.I)
_DEG_BACHELOR = re.compile(
    r"(bachelor'?s?\b|bachelor of|\bb\.s\.\b|\bb\.a\.\b|undergraduate degree)",
    re.I)

_SALARY = re.compile(r"\$\s*(\d{1,3}(?:,\d{3})*)(?:\.\d+)?\s*([kK])?")

_ENTRY = [r"recent grad", r"new grad", r"entry[- ]level", r"0\s*[-–to]+\s*2\s*years",
          r"early[- ]career", r"early[- ]in[- ](?:your[- ])?career", r"0-2 years",
          r"fewer than (?:two|2|three|3) years", r"less than (?:two|2|three|3) years",
          r"recent (?:college )?graduate", r"\bfellowship\b"]
_EQUIV = [r"or equivalent (?:practical )?experience",
          r"equivalent (?:practical )?experience",
          r"non[- ]traditional background", r"or equivalent combination",
          r"in lieu of a degree"]

# Experience-building early-career programs (fellowships, apprenticeships,
# rotational / new-grad programs, residencies). They exist specifically to take
# someone with ~0 years and grow them — exactly Andy's situation — so they earn
# an extra boost on top of the generic entry credit. 'fellow' is trusted only in
# the TITLE ("Claude Corps Fellow"); in body prose it's usually "fellow
# teammates", so the body list uses only unambiguous program phrases.
# 'residency' only (NOT bare 'resident' — that matches "Resident Building
# Superintendent" / "Resident Engineer", which are on-site facilities roles,
# not residency programs). AI/medical "residency" JDs still match via the body.
_PROGRAM_TITLE = re.compile(
    r"\b(fellow|fellowship|apprentice|apprenticeship|trainee|rotational|"
    r"residency)\b", re.I)
_PROGRAM_BODY = [
    r"\bfellowship\b", r"\bapprenticeship\b", r"rotational program",
    r"new[- ]?grad(?:uate)? program", r"graduate (?:program|scheme|programme)",
    r"early[- ]career program", r"leadership development program",
    r"\bresidency program\b", r"analyst rotation",
]
_CLEARANCE = [r"security clearance", r"\bts/sci\b", r"top secret",
              r"\bsecret clearance\b", r"\bpolygraph\b", r"active clearance",
              r"clearance (?:is )?required", r"must be a u\.?s\.? citizen"]
_NO_SPONSOR = [r"(?:not|unable to|cannot|do not|will not|don'?t)\b[^.]{0,40}sponsor",
               r"no (?:visa )?sponsorship", r"without (?:visa )?sponsorship",
               r"sponsorship is not (?:available|offered|provided)"]

_PREF_MARK = re.compile(
    r"(preferred|nice to have|nice-to-have|bonus|a plus|plus if|ideal|"
    r"desirable|we'?d love)", re.I)
_REQ_MARK = re.compile(
    r"(require|must have|must be|minimum|at least|need to have|you have|"
    r"qualifications)", re.I)
_PREF_HEAD = re.compile(
    r"(preferred|nice to have|bonus|what we offer|benefits|perks|"
    r"compensation|about (?:us|the|our))", re.I)
_REQ_HEAD = re.compile(
    r"(requirements?|qualifications?|what you'?ll need|minimum|must have|"
    r"basic qualifications|who you are|you have|what you bring|skills)", re.I)


def _any(patterns: list[str], text: str) -> list[str]:
    """Return the patterns that match (so we can show what was found)."""
    return [p for p in patterns if re.search(p, text, re.I)]


# ── Parsing ────────────────────────────────────────────────────────


@dataclass
class JDParse:
    required_years: int | None = None
    preferred_years: int | None = None
    degree_required: str | None = None     # 'bachelor'|'master'|'phd' if HARD
    degree_field_match: bool = False
    salary_min: int | None = None
    salary_max: int | None = None
    needs_clearance: bool = False
    no_sponsorship: bool = False
    title_senior: bool = False        # 'Senior'/'Sr' — capped at Stretch
    title_drop_tier: bool = False     # Staff/Lead/Manager/… — dropped
    entry_signals: list[str] = field(default_factory=list)
    equivalent_signals: list[str] = field(default_factory=list)
    program_role: bool = False        # fellowship / apprenticeship / rotation
    required_skills: list[str] = field(default_factory=list)
    bonus_skills: list[str] = field(default_factory=list)   # Andy's other skills named
    role_family: str | None = None                          # detected from title
    role_family_points: int = 0


def _classify_window(text: str, start: int, end: int) -> str:
    """Is the requirement near this position 'preferred' or 'required'?"""
    window = text[max(0, start - 60):end + 30]
    if _PREF_MARK.search(window):
        return "preferred"
    return "required"   # unmarked years/degrees are treated as hard (conservative)


def _extract_years(text: str) -> tuple[int | None, int | None]:
    req: list[int] = []
    pref: list[int] = []
    for m in _YEARS.finditer(text):
        floor = int(m.group(1))
        if floor > 25:           # "401k", "2024", etc. — not an experience count
            continue
        if _classify_window(text, m.start(), m.end()) == "preferred":
            pref.append(floor)
        else:
            req.append(floor)
    return (max(req) if req else None, max(pref) if pref else None)


# "Bachelor's or Master's degree" style alternatives — the MINIMUM level
# qualifies, so a master/phd mention inside such a construction must not be
# read as master-required. (A BoA program saying "Pursuing a bachelor's or
# bachelor's direct to master's degree" was wrongly dropped as Master-required.)
_APOS = "['’]"      # ASCII or curly apostrophe
_DEG_ALT = re.compile(
    rf"bachelor{_APOS}?s?[^.\n]{{0,120}}?(?:\bor\b|/)[^.\n]{{0,120}}?"
    rf"(?:master(?:{_APOS}?s)?\b|mba\b|graduate degree|doctorate|ph\.?\s?d\.?)"
    rf"|(?:master(?:{_APOS}?s)?\b|mba\b|ph\.?\s?d\.?)[^.\n]{{0,120}}?"
    rf"(?:\bor\b|/)[^.\n]{{0,120}}?bachelor{_APOS}?s?", re.IGNORECASE)


def _extract_degree(text: str) -> str | None:
    """Highest degree that is HARD-required (not merely preferred). A degree
    named as an 'or'-alternative to a bachelor's counts as bachelor — the
    minimum level that qualifies."""
    alt_spans = [(m.start(), m.end()) for m in _DEG_ALT.finditer(text)]

    def _in_alt(s: int, e: int) -> bool:
        return any(a <= s and e <= b for a, b in alt_spans)

    best = None
    rank = {"bachelor": 1, "master": 2, "phd": 3}
    for level, rx in (("phd", _DEG_PHD), ("master", _DEG_MASTER),
                      ("bachelor", _DEG_BACHELOR)):
        for m in rx.finditer(text):
            if _classify_window(text, m.start(), m.end()) == "required":
                lvl = ("bachelor" if level in ("master", "phd")
                       and _in_alt(m.start(), m.end()) else level)
                if best is None or rank[lvl] > rank[best]:
                    best = lvl
    return best


# A field only counts when it sits inside a real degree construction
# ("degree in <field>", "<field> degree", "major/background in <field>") within
# the SAME sentence — so a soft skill like "communication" one sentence away
# from "Bachelor's degree" is NOT mistaken for a communications *degree*.
_DEGREE_CUE = (r"degree|bachelor'?s?|master'?s?|b\.?s\.?\b|b\.?a\.?\b|"
               r"major(?:ed)?|background|studies|field of study|discipline|"
               r"concentration")
_FIELDS_ALT = "(?:" + "|".join(DEGREE_FIELDS) + ")"


def _degree_field_match(text: str) -> bool:
    """True when a degree FIELD Andy fits is named inside a real degree
    construction in the same sentence as a degree cue."""
    low = text.lower()
    # "degree / bachelor / major / background … in <field>"
    if re.search(r"(?:" + _DEGREE_CUE + r")[^.;:\n]{0,30}?\b" + _FIELDS_ALT, low):
        return True
    # "<field> degree" — tight adjacency only.
    return bool(
        re.search(_FIELDS_ALT + r"[^.;:\n]{0,12}?(?:" + _DEGREE_CUE + r")", low))


def _extract_salary(text: str) -> tuple[int | None, int | None]:
    vals: list[int] = []
    for m in _SALARY.finditer(text):
        num = int(m.group(1).replace(",", ""))
        if m.group(2):           # 'k' suffix
            num *= 1000
        if 20_000 <= num <= 600_000:   # plausible annual salary (skip hourly/equity)
            vals.append(num)
    if not vals:
        return None, None
    return min(vals), max(vals)


@functools.lru_cache(maxsize=1)
def _vocab_pattern() -> tuple[re.Pattern | None, dict[str, str]]:
    """Compiled alternation of Andy's non-core résumé skills (longest-first so
    multi-word skills win). Cached; cleared via reset_caches() after a re-parse.
    Returns (pattern_or_None, {lowercased: display})."""
    vocab = skills_match.andy_skill_vocab()
    if not vocab:
        return None, {}
    terms = sorted(vocab.keys(), key=len, reverse=True)
    pat = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b",
                     re.I)
    return pat, vocab


def reset_caches() -> None:
    """Drop cached résumé-derived state (the skill vocab + compiled pattern).
    Call after re-parsing résumés so new skills are credited."""
    skills_match.reset_cache()
    _vocab_pattern.cache_clear()


def _requirement_skills(text: str) -> tuple[list[str], list[str]]:
    """Skills named in a requirements-like context, split into (core, bonus).
    A simple section state machine: short heading lines flip between 'required'
    and 'preferred'; skills under 'preferred' earn nothing. Before any heading
    we assume required (responsibilities/intro lists name real skills too).
    `core` = the 3 hardcoded core skills (+25 each); `bonus` = Andy's *other*
    résumé skills (+15 each), so non-data roles get credit for what he has."""
    section = "required"
    core_found: set[str] = set()
    pat, vocab = _vocab_pattern()
    bonus_found: list[str] = []
    bonus_seen: set[str] = set()
    for line in re.split(r"[\n\r]+|(?<=[.:])\s+", text):
        ln = line.strip()
        if not ln:
            continue
        if len(ln) < 70 and _PREF_HEAD.search(ln):
            section = "preferred"
        elif len(ln) < 70 and _REQ_HEAD.search(ln):
            section = "required"
        if section != "required":
            continue
        low = ln.lower()
        for skill, pats in CORE_SKILLS.items():
            if any(re.search(p, low) for p in pats):
                core_found.add(skill)
        if pat is not None:
            for m in pat.finditer(low):
                key = m.group(0).lower()
                if key not in bonus_seen:
                    bonus_seen.add(key)
                    bonus_found.append(vocab.get(key, m.group(0)))
    # Preserve a stable, readable order for the core skills.
    core = [s for s in CORE_SKILLS if s in core_found]
    return core, bonus_found


def _detect_role_family(title: str) -> tuple[str | None, int]:
    """First role family whose keywords appear in the title -> (label, points).
    Title-only (cheap); a posting is credited for at most one family."""
    t = (title or "").lower()
    for label, pats, pts in ROLE_FAMILIES:
        if any(re.search(p, t) for p in pats):
            return label, pts
    return None, 0


def parse_jd(title: str, jd_text: str) -> JDParse:
    """Extract the concrete fit signals from a job title + cleaned JD text."""
    t = jd_text or ""
    req_y, pref_y = _extract_years(t)
    sal_min, sal_max = _extract_salary(t)
    core_skills, bonus_skills = _requirement_skills(t)
    family, family_pts = _detect_role_family(title or "")
    return JDParse(
        required_years=req_y,
        preferred_years=pref_y,
        degree_required=_extract_degree(t),
        degree_field_match=_degree_field_match(t),
        salary_min=sal_min,
        salary_max=sal_max,
        needs_clearance=bool(_any(_CLEARANCE, t)),
        no_sponsorship=bool(_any(_NO_SPONSOR, t)),
        title_senior=bool(_TITLE_SENIOR.search(title or "")),
        title_drop_tier=bool(_TITLE_DROP.search(title or "")),
        entry_signals=[p for p in _ENTRY if re.search(p, t, re.I)],
        equivalent_signals=[p for p in _EQUIV if re.search(p, t, re.I)],
        program_role=bool(_PROGRAM_TITLE.search(title or "")
                          or _any(_PROGRAM_BODY, t)),
        required_skills=core_skills,
        bonus_skills=bonus_skills,
        role_family=family,
        role_family_points=family_pts,
    )


# ── Scoring ────────────────────────────────────────────────────────


@dataclass
class FitResult:
    score: int
    flag: str                 # 'Strong fit' | 'Stretch' | 'Skip'
    dropped: bool
    drop_reasons: list[str]
    breakdown: list[tuple[str, int]]   # [(reason, points), …] for transparency
    parse: JDParse
    legit: legitimacy.LegitResult | None = None   # scam / source-trust screen
    skill_coverage: tuple[int, int] | None = None  # (matched, total) of jd_skills


def _hard_filters(p: JDParse) -> list[str]:
    """Reasons (if any) the posting should be dropped entirely."""
    reasons: list[str] = []
    if p.required_years is not None and p.required_years >= DROP_YEARS_AT:
        reasons.append(f"requires {p.required_years}+ yrs experience")
    if p.title_drop_tier:
        reasons.append("senior-level title (Staff/Lead/Manager/Director/…)")
    elif p.title_senior and p.salary_min and p.salary_min > SENIOR_SALARY_DROP:
        reasons.append(f"senior title at ${p.salary_min:,}")
    if p.degree_required in ("master", "phd"):
        reasons.append(f"{p.degree_required.title()} degree required")
    if p.needs_clearance:
        reasons.append("security clearance / citizenship required")
    # NOTE: 'no visa sponsorship' is intentionally NOT a drop. Andy is
    # US-work-authorized (no sponsorship needed), so a posting stating it won't
    # sponsor is irrelevant to him — dropping those discarded valid US jobs.
    # The parsed `no_sponsorship` flag is kept for display only.
    return reasons


def score_job(title: str, jd_text: str, *, company: str = "",
              source: str = "", url: str = "",
              jd_skills: list[str] | None = None,
              company_known: bool | None = None) -> FitResult:
    """Parse + hard-filter + evidence-score one posting for Andy.

    `company`/`source`/`url` feed the scam/legitimacy screen (defaults keep the
    pure two-arg call working): a posting that looks like a job scam is dropped
    like any other hard-filter, and the legit verdict rides along on the result.

    `jd_skills` is the LLM-extracted required-skills list (parsed_jd_json),
    when available: coverage of it against Andy's résumés earns a bonus or a
    penalty, so "do I actually have what THEY listed" outweighs friendly
    posting language.
    """
    p = parse_jd(title, jd_text)
    drops = _hard_filters(p)
    legit = legitimacy.assess(title, company, jd_text, source=source, url=url,
                              company_known=company_known)
    coverage: tuple[int, int] | None = None
    if jd_skills and len(jd_skills) >= COVERAGE_MIN_SKILLS:
        # requirement_coverage looks for Andy's skills INSIDE each requirement
        # phrase (the extractor emits requirement sentences, not atomic skills),
        # so this reflects "do I have what they ask for", not phrase equality.
        coverage = skills_match.requirement_coverage(jd_skills)

    breakdown: list[tuple[str, int]] = []
    if p.degree_field_match:
        breakdown.append(("relevant degree field named (Econ/business/quant…)", 30))
    for skill in p.required_skills:
        breakdown.append((f"{skill} in requirements", 25))
    # Generalized skill overlap — Andy's other real skills named in the
    # requirements, +15 each up to the cap (keeps data roles ahead).
    bonus_total = 0
    for sk in p.bonus_skills:
        if bonus_total + BONUS_SKILL_POINTS > BONUS_SKILL_CAP:
            break
        breakdown.append((f"{sk} (your skill) in requirements", BONUS_SKILL_POINTS))
        bonus_total += BONUS_SKILL_POINTS
    if p.role_family and p.role_family_points:
        breakdown.append((f"relevant background: {p.role_family}",
                          p.role_family_points))
    if coverage is not None:
        matched, total = coverage
        if matched >= COVERAGE_BONUS_HITS:
            breakdown.append(
                (f"you have skills named in {matched} of the JD's requirements",
                 COVERAGE_BONUS))
        elif matched == 0 and total >= COVERAGE_ZERO_AT:
            breakdown.append(
                (f"none of the {total} listed requirements name a skill you have",
                 COVERAGE_PENALTY))
    if p.entry_signals:
        breakdown.append(("entry-level / new-grad language", 20))
    if p.program_role:
        breakdown.append(("experience-building program / fellowship",
                          PROGRAM_BONUS))
    if p.equivalent_signals:
        breakdown.append(("'or equivalent experience' accepted", 15))
    if p.salary_min and SALARY_BAND[0] <= p.salary_min <= SALARY_BAND[1]:
        breakdown.append((f"salary floor ${p.salary_min:,} in band", 10))
    if p.required_years and p.required_years > 1:
        penalty = -10 * (p.required_years - 1)
        breakdown.append((f"{p.required_years} yrs required (>1)", penalty))

    score = sum(pts for _, pts in breakdown)

    # A likely-scam posting is excluded from the ranked list just like the
    # over-senior / clearance hard filters.
    if legit.drop:
        drops = drops + [f"possible scam: {r}" for r in legit.scam_signals]

    if drops:
        flag = "Skip"
    elif score >= STRONG_AT:
        flag = "Strong fit"
    elif score >= STRETCH_AT:
        flag = "Stretch"
    else:
        flag = "Skip"

    # A 'Senior' title (not already dropped) is at best a Stretch for a ~0-yr
    # grad — never a top "Strong fit" pick.
    if not drops and p.title_senior and flag == "Strong fit":
        flag = "Stretch"
        breakdown.append(("'Senior' title — capped at Stretch", 0))

    return FitResult(score=score, flag=flag, dropped=bool(drops),
                     drop_reasons=drops, breakdown=breakdown, parse=p,
                     legit=legit, skill_coverage=coverage)


def to_display_dict(res: FitResult) -> dict:
    """Compact, JSON-serialisable view of a result for the dashboard — the
    parsed signals, flag, drop reasons, and score breakdown ('why')."""
    p = res.parse
    d = {
        "score": res.score,
        "flag": res.flag,
        "dropped": res.dropped,
        "drop_reasons": res.drop_reasons,
        "required_years": p.required_years,
        "preferred_years": p.preferred_years,
        "degree_required": p.degree_required,
        "degree_field_match": p.degree_field_match,
        "salary_min": p.salary_min,
        "salary_max": p.salary_max,
        "required_skills": p.required_skills,
        "bonus_skills": p.bonus_skills,
        "role_family": p.role_family,
        "entry": bool(p.entry_signals),
        "program_role": p.program_role,
        "equivalent": bool(p.equivalent_signals),
        "title_senior": p.title_senior,
        "breakdown": [[reason, pts] for reason, pts in res.breakdown],
    }
    if res.legit is not None:
        d["legit_flag"] = res.legit.flag
        d["trusted_source"] = res.legit.trusted_source
        d["scam_signals"] = res.legit.scam_signals
        if res.legit.company_known is not None:
            d["company_known"] = res.legit.company_known
    if res.skill_coverage is not None:
        d["skill_coverage"] = list(res.skill_coverage)
    return d
