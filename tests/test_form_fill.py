"""
Tests for the form-fill engine core (Phase 3.2): recipe dispatch, plan
building, and execute_plan against a mock page. No real browser. Key
guarantee asserted: execute_plan NEVER submits.
"""

from __future__ import annotations


from agents.applier import form_fill as ff
from agents.applier.application import Application, ApplicantProfile

PROFILE = ApplicantProfile(
    full_name="Andy Jiang", first_name="Andy", last_name="Jiang",
    email="andyjiang100@gmail.com", phone="555-010-0000",
    linkedin="https://lnkd.in/x", github="https://github.com/AndyJCode",
)


class MockPage:
    """Records interactions. Has no click/submit methods on purpose — if
    execute_plan ever tried to submit, it would surface here."""

    def __init__(self, existing: set[str]):
        self.existing = existing
        self.calls: list[tuple] = []

    def query_selector(self, sel):
        self.calls.append(("query", sel))
        return object() if sel in self.existing else None

    def fill(self, sel, val):
        self.calls.append(("fill", sel, val))

    def set_input_files(self, sel, path):
        self.calls.append(("set_input_files", sel, path))

    def check(self, sel):
        self.calls.append(("check", sel))

    def type(self, sel, val, delay=0):
        self.calls.append(("type", sel, val))

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))


class MockFrame:
    """A single frame (used as a child iframe in the frame-traversal test)."""

    def __init__(self, existing: set[str]):
        self.existing = existing
        self.calls: list[tuple] = []

    def query_selector(self, sel):
        self.calls.append(("query", sel))
        return object() if sel in self.existing else None

    def fill(self, sel, val):
        self.calls.append(("fill", sel, val))

    def set_input_files(self, sel, path):
        self.calls.append(("set_input_files", sel, path))

    def check(self, sel):
        self.calls.append(("check", sel))

    def type(self, sel, val, delay=0):
        self.calls.append(("type", sel, val))

    def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))


class MockPageWithFrames(MockFrame):
    """Page whose own DOM is empty but a child iframe holds the form.
    `frames` includes the main frame (matches Playwright)."""

    def __init__(self, page_existing: set[str], frame: MockFrame):
        super().__init__(page_existing)
        self.main_frame = self
        self.frames = [self, frame]


def _app(**kw):
    base = dict(company="Datadog", title="Data Analyst",
                url="https://job-boards.greenhouse.io/datadog/jobs/1",
                source="greenhouse")
    base.update(kw)
    return Application(**base)


# ---- recipe dispatch ----------------------------------------------

def test_get_recipe_by_source():
    assert ff.get_recipe("greenhouse").__name__.endswith("greenhouse")
    assert ff.get_recipe("lever").__name__.endswith("lever")
    assert ff.get_recipe("ashby").__name__.endswith("ashby")


def test_get_recipe_by_url_host():
    assert ff.get_recipe("", "https://jobs.lever.co/x/y/apply").__name__.endswith("lever")
    assert ff.get_recipe("", "https://jobs.ashbyhq.com/x/y").__name__.endswith("ashby")


def test_get_recipe_manual_returns_none():
    assert ff.get_recipe("workday", "https://x.wd1.myworkdayjobs.com/y") is None
    assert ff.get_recipe("bespoke", "https://janestreet.com/careers") is None


# ---- build_plan ----------------------------------------------------

def test_build_plan_greenhouse(tmp_path):
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"x")
    plan = ff.build_plan(_app(resume_path=str(resume)), PROFILE)
    assert plan.ats == "greenhouse"
    names = [f.name for f in plan.fields]
    assert "First name" in names and "Email" in names and "Resume" in names
    email = next(f for f in plan.fields if f.name == "Email")
    assert email.value == "andyjiang100@gmail.com"
    # LinkedIn is a custom question with a per-job numeric id, so we target
    # the stable aria-label rather than a hardcoded #question_<id>.
    assert "LinkedIn" in names
    linkedin = next(f for f in plan.fields if f.name == "LinkedIn")
    assert linkedin.value == "https://lnkd.in/x"
    assert any("aria-label" in s and "linkedin" in s.lower()
               for s in linkedin.selectors)
    assert not linkedin.required  # custom questions are optional


def test_build_plan_manual_none():
    assert ff.build_plan(_app(source="workday",
                              url="https://x.myworkdayjobs.com/y"), PROFILE) is None


def test_lever_plan_targets_apply_url():
    # The scraped URL is the posting; the form lives at .../apply.
    plan = ff.build_plan(
        _app(source="lever", url="https://jobs.lever.co/x/abc"), PROFILE)
    assert plan.ats == "lever"
    assert plan.apply_url == "https://jobs.lever.co/x/abc/apply"
    # idempotent when the URL already ends in /apply
    plan2 = ff.build_plan(
        _app(source="lever", url="https://jobs.lever.co/x/abc/apply"), PROFILE)
    assert plan2.apply_url == "https://jobs.lever.co/x/abc/apply"


def test_ashby_plan_targets_application_url():
    plan = ff.build_plan(
        _app(source="ashby", url="https://jobs.ashbyhq.com/x/abc"), PROFILE)
    assert plan.ats == "ashby"
    assert plan.apply_url == "https://jobs.ashbyhq.com/x/abc/application"
    plan2 = ff.build_plan(
        _app(source="ashby", url="https://jobs.ashbyhq.com/x/abc/application"), PROFILE)
    assert plan2.apply_url == "https://jobs.ashbyhq.com/x/abc/application"


# ---- execute_plan --------------------------------------------------

def test_execute_plan_fills_text_and_uploads(tmp_path):
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"x")
    plan = ff.build_plan(_app(resume_path=str(resume)), PROFILE)
    page = MockPage(existing={"#first_name", "#last_name", "#email", "#phone",
                              "input#resume"})
    rep = ff.execute_plan(page, plan)
    assert "First name" in rep["filled"] and "Email" in rep["filled"]
    assert "Resume" in rep["filled"]
    # Text fields are typed char-by-char (defeats reCAPTCHA), not one-shot filled.
    assert ("type", "#email", "andyjiang100@gmail.com") in page.calls
    assert ("set_input_files", "input#resume", str(resume)) in page.calls


def test_execute_plan_skips_missing_resume_file():
    plan = ff.build_plan(_app(resume_path="C:/nope/missing.pdf"), PROFILE)
    page = MockPage(existing={"#first_name", "input#resume", "input[type='file']"})
    rep = ff.execute_plan(page, plan)
    assert "Resume" in rep["missing_files"] and "Resume" in rep["skipped"]
    assert not any(c[0] == "set_input_files" for c in page.calls)


def test_execute_plan_uses_fallback_selector():
    # Only the 2nd-choice selector for email exists.
    plan = ff.build_plan(_app(), PROFILE)
    page = MockPage(existing={"input[type='email']"})
    rep = ff.execute_plan(page, plan)
    assert "Email" in rep["filled"]
    assert ("type", "input[type='email']", "andyjiang100@gmail.com") in page.calls


def test_execute_plan_fills_inside_iframe(tmp_path):
    # Main page DOM is empty; the form lives in a child iframe (the
    # Greenhouse `grnhse_app` embed pattern). execute_plan must reach in.
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"x")
    plan = ff.build_plan(_app(resume_path=str(resume)), PROFILE)
    frame = MockFrame(existing={"#first_name", "#last_name", "#email",
                                "#phone", "input#resume"})
    page = MockPageWithFrames(page_existing=set(), frame=frame)
    rep = ff.execute_plan(page, plan)
    assert {"First name", "Email", "Resume"} <= set(rep["filled"])
    # the typing happened on the FRAME, not the empty main page
    assert ("type", "#email", "andyjiang100@gmail.com") in frame.calls
    assert ("set_input_files", "input#resume", str(resume)) in frame.calls
    assert not any(c[0] == "type" for c in page.calls)


def test_execute_plan_never_submits(tmp_path):
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"x")
    plan = ff.build_plan(_app(resume_path=str(resume)), PROFILE)
    page = MockPage(existing={"#first_name", "#email", "input#resume"})
    ff.execute_plan(page, plan)
    # No submit/click interaction of any kind was attempted. (Allowed:
    # query, fill (to clear), type (the human-like keystrokes),
    # set_input_files (uploads), check (boxes), wait (between-field pauses).)
    assert all(c[0] in {"query", "fill", "type", "set_input_files",
                        "check", "wait"} for c in page.calls)
