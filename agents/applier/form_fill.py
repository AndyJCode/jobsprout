"""
Form-fill engine (Phase 3.2).

Two layers:
  * PURE/TESTABLE: get_recipe() picks the ATS recipe; build_plan() turns
    an Application+profile into a FormPlan; execute_plan() drives a
    Playwright page from a plan. execute_plan NEVER submits — it only
    fills fields and uploads files (CLAUDE.md rule 12).
  * LIVE (Andy's machine): prefill_live() opens a VISIBLE browser
    (headless=False, rule 13), navigates to the apply URL, runs the
    plan, then leaves the browser open at the review screen for Andy to
    check and click Submit himself.

Workday/bespoke ATSes have no recipe -> returns None (hand off to manual).
"""

from __future__ import annotations

import random
from pathlib import Path

import structlog

from recipes import ashby, greenhouse, lever
from recipes.base import FormPlan

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
# Persistent (non-incognito) browser profile, reused across runs so cookies
# and autofill accumulate like a normal browser. Only used as a fallback
# when Andy's main Chrome isn't running with --remote-debugging-port=9222.
CHROME_PROFILE_DIR = PROJECT_ROOT / "data" / ".chrome_profile"
_ATS_DOMAINS = ("greenhouse.io", "lever.co", "ashbyhq.com")

# If Andy's normal Chrome is running with --remote-debugging-port=9222
# (see scripts/launch_chrome.ps1), we attach to it via CDP and open the
# apply form as a new TAB in his real browser (with his Google login,
# extensions, cookies). Otherwise we fall back to our own persistent
# Chrome profile.
CDP_URL = "http://localhost:9222"

_RECIPES = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}
_URL_HINTS = {
    "greenhouse.io": "greenhouse",
    "lever.co": "lever",
    "ashbyhq.com": "ashby",
}


def get_recipe(source: str = "", url: str = ""):
    """Resolve the recipe module by source, then by URL host. None if manual."""
    s = (source or "").strip().lower()
    if s in _RECIPES:
        return _RECIPES[s]
    low_url = (url or "").lower()
    for hint, name in _URL_HINTS.items():
        if hint in low_url:
            return _RECIPES[name]
    return None


def build_plan(app, profile) -> FormPlan | None:
    """Build the fill plan for an application, or None for a manual ATS."""
    recipe = get_recipe(app.source, app.url)
    if recipe is None:
        log.info("no_recipe_manual_ats", source=app.source, url=app.url)
        return None
    return recipe.build_plan(app, profile)


def _search_contexts(page) -> list:
    """Return [main page] + any child iframes, so selectors can be found
    inside embedded forms (e.g. Greenhouse's `grnhse_app` iframe). Built
    defensively with getattr so the MockPage in tests (no .frames) still
    works exactly as before."""
    ctxs = [page]
    main = getattr(page, "main_frame", None)
    for fr in getattr(page, "frames", []) or []:
        if fr is not main:
            ctxs.append(fr)
    return ctxs


def _wait_for_any(page, selectors, *, timeout_ms: int = 15000,
                  poll_ms: int = 500) -> bool:
    """Poll until any of `selectors` exists in any frame, or timeout.
    Used to wait for a JS-rendered form to actually appear before filling
    (a fixed sleep fires too early on SPA/branded sites). Re-reads frames
    each loop so it survives a post-load redirect."""
    import time
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        for ctx in _search_contexts(page):
            for sel in selectors:
                try:
                    if ctx.query_selector(sel):
                        return True
                except Exception:
                    pass
        try:
            page.wait_for_timeout(poll_ms)
        except Exception:
            break
    return False


def execute_plan(page, plan: FormPlan) -> dict:
    """
    Fill a Playwright `page` from a plan. Tries each field's selectors in
    order, searching the main page AND any iframes, until one works. NEVER
    submits. Returns {filled, skipped, missing_files}. File fields whose
    path doesn't exist are skipped (logged) rather than crashing the run.
    """
    filled: list[str] = []
    skipped: list[str] = []
    missing_files: list[str] = []
    contexts = _search_contexts(page)

    for field in plan.fields:
        if field.kind == "file":
            if not field.value or not Path(field.value).exists():
                missing_files.append(field.name)
                skipped.append(field.name)
                continue

        done = False
        for sel in field.selectors:
            for ctx in contexts:
                try:
                    el = ctx.query_selector(sel)
                except Exception:
                    el = None
                if not el:
                    continue
                try:
                    if field.kind == "file":
                        ctx.set_input_files(sel, field.value)
                    elif field.kind == "checkbox":
                        ctx.check(sel)
                    else:
                        # Human-like fill: clear any prior value, then TYPE
                        # the new value character-by-character. The events
                        # (keydown/keypress/input per char) look like real
                        # typing to reCAPTCHA/anti-bot heuristics — atomic
                        # fill() in one shot is exactly what spam scoring
                        # treats as a bot signature (Ashby flagged us).
                        try:
                            ctx.fill(sel, "")
                        except Exception:
                            pass
                        ctx.type(sel, field.value, delay=50)
                    filled.append(field.name)
                    done = True
                    break
                except Exception as e:  # selector matched but fill failed
                    log.warning("field_fill_failed", field=field.name,
                                selector=sel, error=str(e))
            if done:
                break
        if not done:
            skipped.append(field.name)
            if field.required:
                log.warning("required_field_unfilled", field=field.name)
        else:
            # A small random pause between fields — humans don't fly from
            # one input to the next in 10 ms. Adds ~3 s total across a
            # typical form, well worth defeating spam scoring.
            try:
                page.wait_for_timeout(random.randint(180, 520))
            except Exception:
                pass

    return {"filled": filled, "skipped": skipped, "missing_files": missing_files}


def is_cdp_available(cdp_url: str = CDP_URL) -> bool:
    """True if a Chrome instance is reachable via CDP at this URL.

    Used by the UI to show 'will open in your existing Chrome' vs 'will
    open a separate window' before the user clicks the pre-fill button.

    Raw socket connect_ex is used (not an HTTP GET) because httpx's
    timeout doesn't reliably cover the connect phase on Windows — a
    refused-connection probe via httpx was taking ~900 ms per call. A
    socket probe with a 150 ms cap returns in single-digit ms whether
    the port is listening or refused.
    """
    import socket
    from urllib.parse import urlparse
    try:
        parsed = urlparse(cdp_url)
        host = parsed.hostname or "localhost"
        port = parsed.port or 9222
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            return s.connect_ex((host, port)) == 0
    except Exception:
        return False


def launch_debug_chrome(*, force: bool = True,
                        wait_seconds: int = 15) -> tuple[bool, str]:
    """One-click setup for CDP attach. Launches a DEDICATED automation Chrome
    (its own persistent profile + the remote-debugging port) via
    scripts/launch_chrome.ps1, then polls is_cdp_available() until the endpoint
    is live or `wait_seconds` elapses. Your everyday Chrome is never closed or
    touched (that abrupt close used to look like a crash). Windows-only.

    Returns (success, message). If the debug port is already live it is reused
    immediately — no second window is spawned.
    """
    import os
    import subprocess
    import time

    if os.name != "nt":
        return False, "launch_debug_chrome is Windows-only"
    # Already connected? Reuse it rather than spawning a duplicate window.
    if is_cdp_available():
        return True, "Chrome debug port already live — reusing it."
    script = PROJECT_ROOT / "scripts" / "launch_chrome.ps1"
    if not script.exists():
        return False, f"launch script missing at {script}"
    args = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if force:
        args.append("-Force")
    try:
        r = subprocess.run(
            args, cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode != 0:
            return False, (r.stderr or r.stdout or "powershell exited nonzero")
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    # Poll for the CDP endpoint to come online (Chrome takes a moment).
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if is_cdp_available():
            return True, "Chrome launched and debug port is live."
        time.sleep(0.7)
    return False, ("Chrome was launched but the debug port didn't come "
                   "online in time. Try again or check that Chrome opened.")


def close_report_handles(report: dict) -> None:
    """Best-effort close of the handles a prefill_live report carries.

    In CDP-attached mode (`_using_cdp`), closes ONLY the tab we opened —
    Andy's main browser stays running with all his other tabs intact.
    In legacy launched-context mode, also closes our owned persistent
    context (which is the whole window). Always stops Playwright last.
    """
    try:
        if report.get("_page"):
            report["_page"].close()
    except Exception:
        pass
    if not report.get("_using_cdp"):
        try:
            if report.get("_context"):
                report["_context"].close()
        except Exception:
            pass
    try:
        if report.get("_pw"):
            report["_pw"].stop()
    except Exception:
        pass


def prefill_live(app, profile, *, headless: bool = False) -> dict:
    """
    LIVE: open a VISIBLE Chrome, navigate to the apply URL, fill the form,
    and STOP. Never submits, never closes the browser — Andy reviews and
    submits himself. Runs on Andy's machine.

    Preferred path (CDP attach): if Andy's normal Chrome is running with
    --remote-debugging-port=9222 (see scripts/launch_chrome.ps1), open the
    form as a NEW TAB in his existing browser — so his Google login,
    extensions, and cookies are already present.

    Fallback path: launch our own non-incognito persistent context under
    data/.chrome_profile (a separate Chrome window; user has to log into
    Google there once).

    Also detects branded redirects (many big companies' ATS links bounce
    to a custom careers site that has no standard form) — in that case
    the report carries a 'warning' so we don't silently fill nothing.

    Returns the fill report (with _pw / _context / _page / _using_cdp
    handles for the caller; use close_report_handles() to tidy up).
    """
    plan = build_plan(app, profile)
    if plan is None:
        return {"error": "manual ATS (no recipe) — apply by hand", "filled": []}

    from playwright.sync_api import sync_playwright

    p = sync_playwright().start()
    context = None
    using_cdp = False

    # Try CDP attach first (only in headed mode — headless runs are tests).
    if not headless:
        try:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=2000)
            context = (browser.contexts[0]
                       if browser.contexts else browser.new_context())
            using_cdp = True
            log.info("cdp_attached_to_existing_chrome", url=CDP_URL)
        except Exception as e:
            log.info("cdp_unavailable_falling_back_to_own_chrome",
                     error=str(e)[:160])

    if context is None:
        CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        launch_kwargs = dict(
            user_data_dir=str(CHROME_PROFILE_DIR),
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
            no_viewport=True,
        )
        try:
            # channel="chrome" uses Andy's installed Chrome rather than
            # the bundled Chromium.
            context = p.chromium.launch_persistent_context(
                channel="chrome", **launch_kwargs)
        except Exception as e:
            log.warning("chrome_channel_unavailable_using_chromium",
                        error=str(e))
            context = p.chromium.launch_persistent_context(**launch_kwargs)

    # CDP mode → open a NEW tab in his existing browser. Launched-context
    # mode → reuse the blank page that opens with the window.
    if using_cdp:
        page = context.new_page()
        try:
            page.bring_to_front()
        except Exception:
            pass
    else:
        page = context.pages[0] if context.pages else context.new_page()

    page.goto(plan.apply_url, wait_until="domcontentloaded", timeout=60000)
    # Let any post-load redirect / XHR settle before we look for the form.
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass

    # Wait for the form to ACTUALLY render before filling. A fixed sleep
    # fires too early on SPA/branded careers sites whose form is drawn by
    # JS (that's why Brex pre-filled nothing). Anchor on the first text
    # field's selectors.
    anchor = next((f.selectors for f in plan.fields
                   if f.kind not in ("file", "checkbox")), [])
    form_ready = _wait_for_any(page, anchor, timeout_ms=15000) if anchor else True

    final_url = page.url
    report = execute_plan(page, plan)
    report["notes"] = plan.notes
    report["final_url"] = final_url

    ats_ok = any(d in final_url.lower() for d in _ATS_DOMAINS)
    if not report["filled"]:
        report["warning"] = (
            f"No fields were filled. The form at {final_url} either didn't "
            f"render in time or isn't the standard {plan.ats} form (branded/"
            f"custom or embedded careers site). Complete this one by hand."
        )
        log.warning("prefill_filled_nothing", final_url=final_url,
                    ats=plan.ats, form_ready=form_ready)
    elif not ats_ok:
        report["warning"] = (
            f"Redirected to {final_url} — looks like a branded/custom careers "
            f"site, not the standard {plan.ats} form. Some fields filled; "
            f"verify every field carefully before you submit."
        )
        log.warning("branded_redirect_detected", final_url=final_url, ats=plan.ats)
    log.info("prefill_complete", ats=plan.ats, filled=report["filled"],
             skipped=report["skipped"], form_ready=form_ready)
    # Caller keeps it open while Andy reviews + submits. close_report_handles()
    # uses these to decide what to close (the tab only, or the whole context).
    report["_pw"] = p
    report["_context"] = context
    report["_page"] = page
    report["_using_cdp"] = using_cdp
    return report
