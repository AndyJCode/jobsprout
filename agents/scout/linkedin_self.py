"""
LinkedIn Self-Sync — scrapes ONLY Andy's own LinkedIn profile.

Scope is deliberately narrow: this module never searches LinkedIn and
never visits any profile other than Andy's own. It exists to keep the
voice corpus fresh with Andy's own self-description (his "about" text),
which is some of his most authentic unassisted writing.

Session handling:
    - First run: opens a VISIBLE browser, Andy logs in by hand.
    - Session state is encrypted with a Fernet key kept in the OS
      keychain (keyring). The encrypted blob lives in data/cookies/
      which is gitignored. The key never touches disk or git.
    - Later runs: restore the session and scrape silently.

Manual fallback:
    Drop a JSON file at data/voice_anchors/linkedin_manual_{YYYY-MM-DD}.json
    matching the snapshot schema and it is used instead of scraping.

Usage:
    from agents.scout.linkedin_self import sync_linkedin
    sync_linkedin()  # opens browser on first run, silent after
"""

from __future__ import annotations

import json
import time
from datetime import datetime, UTC
from pathlib import Path

import httpx
import keyring
import structlog
from cryptography.fernet import Fernet
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct

from agents.router.model_registry import registry

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
VOICE_DIR = PROJECT_ROOT / "data" / "voice_anchors"
COOKIES_DIR = PROJECT_ROOT / "data" / "cookies"
SESSION_FILE = COOKIES_DIR / "linkedin_session.enc"

# The ONLY profile this module is ever allowed to visit.
PROFILE_URL = "https://www.linkedin.com/in/andy-jiang-35591a1b8/"

# keyring identifiers for the Fernet key.
KEYRING_SERVICE = "jobsprout-linkedin"
KEYRING_USERNAME = "session-encryption-key"

QDRANT_URL = "http://localhost:6333"
COLLECTION_REAL = "voice_anchors_real"
# Fixed high id so it never collides with real_samples (ids 1..N).
LINKEDIN_ABOUT_POINT_ID = 9001


# ──────────────────────────────────────────────────────────────
# Encrypted session storage
# ──────────────────────────────────────────────────────────────

def _get_or_create_key() -> bytes:
    """Fetch the Fernet key from the OS keychain, creating one if absent."""
    existing = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    if existing:
        return existing.encode("utf-8")

    key = Fernet.generate_key()
    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, key.decode("utf-8"))
    log.info("linkedin_session_key_created")
    return key


def _save_session(storage_state: dict) -> None:
    """Encrypt Playwright storage_state and write it to the gitignored blob."""
    COOKIES_DIR.mkdir(parents=True, exist_ok=True)
    fernet = Fernet(_get_or_create_key())
    blob = fernet.encrypt(json.dumps(storage_state).encode("utf-8"))
    SESSION_FILE.write_bytes(blob)
    log.info("linkedin_session_saved", path=str(SESSION_FILE))


def _load_session() -> dict | None:
    """Decrypt and return the saved storage_state, or None if unavailable."""
    if not SESSION_FILE.exists():
        return None
    try:
        fernet = Fernet(_get_or_create_key())
        decrypted = fernet.decrypt(SESSION_FILE.read_bytes())
        return json.loads(decrypted.decode("utf-8"))
    except Exception as e:
        log.warning("linkedin_session_load_failed", error=str(e))
        return None


# ──────────────────────────────────────────────────────────────
# Profile extraction
# ──────────────────────────────────────────────────────────────

def _safe_text(page, selector: str) -> str:
    """Return trimmed text of the first match, or '' if not found."""
    try:
        loc = page.locator(selector).first
        if loc.count() > 0:
            return (loc.inner_text(timeout=3000) or "").strip()
    except Exception:
        pass
    return ""


def _extract_profile(page) -> dict:
    """
    Extract Andy's profile fields from the rendered page.

    LinkedIn's DOM is unstable, so every field has fallbacks and a
    field that can't be found is logged and left blank rather than
    crashing the whole sync.
    """
    data: dict = {}

    # Headline — the line under the name in the top card.
    data["headline"] = (
        _safe_text(page, "div.text-body-medium.break-words")
        or _safe_text(page, "div.text-body-medium")
    )

    # About — the free-text self-description. Most important for voice.
    about = ""
    try:
        about_section = page.locator("section:has(div#about)").first
        if about_section.count() > 0:
            about = (
                about_section.locator("span[aria-hidden='true']").first.inner_text(timeout=3000)
                or ""
            ).strip()
    except Exception:
        pass
    if not about:
        about = _safe_text(page, "section:has(div#about) .inline-show-more-text")
    if not about:
        # Last resort: find the #about anchor, take its section's text,
        # drop the leading "About" heading. Resilient to class churn.
        try:
            about = (
                page.evaluate(
                    """() => {
                        const a = document.querySelector('#about');
                        const sec = a && a.closest('section');
                        if (!sec) return '';
                        let t = (sec.innerText || '').trim();
                        return t.replace(/^About\\s*/i, '').trim();
                    }"""
                )
                or ""
            ).strip()
        except Exception:
            pass
    data["about"] = about
    if not about:
        log.warning("linkedin_about_not_found")

    # Current role — first entry in the Experience section.
    current = {"title": "", "company": ""}
    try:
        exp = page.locator("section:has(div#experience)").first
        if exp.count() > 0:
            current["title"] = (
                exp.locator("span[aria-hidden='true']").first.inner_text(timeout=3000) or ""
            ).strip()
            spans = exp.locator("span[aria-hidden='true']")
            if spans.count() > 1:
                current["company"] = (spans.nth(1).inner_text(timeout=3000) or "").strip()
    except Exception:
        pass
    data["current_role"] = current

    # Education — school names in the Education section.
    education: list[str] = []
    try:
        edu = page.locator("section:has(div#education)").first
        if edu.count() > 0:
            names = edu.locator("span[aria-hidden='true']")
            for i in range(min(names.count(), 6)):
                txt = (names.nth(i).inner_text(timeout=2000) or "").strip()
                if txt and txt not in education:
                    education.append(txt)
    except Exception:
        pass
    data["education"] = education

    # Featured projects — titles in the Featured section.
    featured: list[str] = []
    try:
        feat = page.locator("section:has(div#featured)").first
        if feat.count() > 0:
            items = feat.locator("span[aria-hidden='true']")
            for i in range(min(items.count(), 10)):
                txt = (items.nth(i).inner_text(timeout=2000) or "").strip()
                if txt and txt not in featured:
                    featured.append(txt)
    except Exception:
        pass
    data["featured_projects"] = featured[:5]

    # Top skills — first entries in the Skills section.
    skills: list[str] = []
    try:
        sk = page.locator("section:has(div#skills)").first
        if sk.count() > 0:
            items = sk.locator("span[aria-hidden='true']")
            for i in range(min(items.count(), 20)):
                txt = (items.nth(i).inner_text(timeout=2000) or "").strip()
                if txt and len(txt) < 60 and txt not in skills:
                    skills.append(txt)
    except Exception:
        pass
    data["skills_top10"] = skills[:10]

    return data


# ──────────────────────────────────────────────────────────────
# Snapshot persistence
# ──────────────────────────────────────────────────────────────

def _save_snapshot(data: dict) -> Path:
    """Write the dated snapshot plus a stable linkedin_current.json copy."""
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).strftime("%Y-%m-%d")

    dated = VOICE_DIR / f"linkedin_snapshot_{today}.json"
    dated.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # Windows symlinks need elevated rights, so use a plain copy instead.
    current = VOICE_DIR / "linkedin_current.json"
    current.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    log.info("linkedin_snapshot_saved", dated=dated.name, current=current.name)
    return current


def load_manual_fallback() -> dict | None:
    """
    Use the most recent data/voice_anchors/linkedin_manual_*.json if present.
    Lets Andy hand-supply profile data when scraping is blocked.
    """
    if not VOICE_DIR.exists():
        return None
    manual_files = sorted(VOICE_DIR.glob("linkedin_manual_*.json"))
    if not manual_files:
        return None

    chosen = manual_files[-1]
    try:
        data = json.loads(chosen.read_text(encoding="utf-8"))
        data["_source"] = "manual"
        log.info("linkedin_manual_fallback_used", file=chosen.name)
        return data
    except Exception as e:
        log.warning("linkedin_manual_fallback_failed", file=chosen.name, error=str(e))
        return None


# ──────────────────────────────────────────────────────────────
# Qdrant embedding
# ──────────────────────────────────────────────────────────────

def _embed_text(text: str) -> list[float]:
    """Embed text with the registry's embedder model via Ollama."""
    embedder_config = registry.get("embedder")
    response = httpx.post(
        "http://localhost:11434/api/embed",
        json={"model": embedder_config.model, "input": text},
        timeout=60.0,
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]


def embed_about_into_voice(about_text: str) -> bool:
    """
    Embed the profile 'about' text into voice_anchors_real.

    Uses a fixed point id so re-syncing updates in place and never
    collides with the real_samples points (ids 1..N).
    """
    if not about_text.strip():
        log.warning("linkedin_about_empty_skip_embed")
        return False

    vector = _embed_text(about_text)
    client = QdrantClient(url=QDRANT_URL)

    collections = [c.name for c in client.get_collections().collections]
    if COLLECTION_REAL not in collections:
        log.warning("voice_anchors_real_missing_run_loader_first")
        return False

    client.upsert(
        collection_name=COLLECTION_REAL,
        points=[
            PointStruct(
                id=LINKEDIN_ABOUT_POINT_ID,
                vector=vector,
                payload={
                    "filename": "linkedin_about",
                    "context": "linkedin_self_sync",
                    "source": "linkedin",
                    "date": datetime.now(UTC).strftime("%Y-%m-%d"),
                    "body": about_text,
                },
            )
        ],
    )
    log.info("linkedin_about_embedded", chars=len(about_text))
    return True


# ──────────────────────────────────────────────────────────────
# Main sync flow
# ──────────────────────────────────────────────────────────────

def _is_authenticated(page) -> bool:
    """
    True if the page shows the authenticated LinkedIn chrome.

    LinkedIn often serves a sign-in wall WITHOUT changing the URL, so
    checking location.href is unreliable. Instead we look at the DOM:
    the #global-nav top bar only renders when logged in, and a visible
    session_password input means we're on the sign-in wall.
    """
    try:
        return bool(
            page.evaluate(
                """() => {
                    const out = document.querySelector(
                        'input#session_password, input[name="session_password"], '
                        + '.authwall, form.login__form, .guest-homepage'
                    );
                    if (out) return false;
                    return !!document.querySelector('#global-nav');
                }"""
            )
        )
    except Exception:
        return False


def sync_linkedin(login_timeout_sec: int = 240) -> dict:
    """
    Sync Andy's LinkedIn profile into the voice corpus.

    Flow:
        1. If a manual fallback file exists, use it (no browser).
        2. Otherwise open a VISIBLE browser.
        3. Restore a saved session if present.
        4. Navigate to Andy's profile ONLY.
        5. If logged out, wait (up to login_timeout_sec) for Andy to log
           in by hand, then save the new session.
        6. Extract fields, save snapshot, embed 'about' into Qdrant.

    Returns the snapshot dict.
    """
    manual = load_manual_fallback()
    if manual:
        _save_snapshot(manual)
        embed_about_into_voice(manual.get("about", ""))
        return manual

    # Imported here so the rest of the app doesn't require the browser binary.
    from playwright.sync_api import sync_playwright

    snapshot: dict = {
        "profile_url": PROFILE_URL,
        "scraped_at": datetime.now(UTC).isoformat(),
        "_source": "playwright",
    }

    with sync_playwright() as p:
        # Rule 13: never headless for flows using Andy's logged-in accounts.
        # The flag + UA make this present as a normal browser so LinkedIn's
        # native email/password login works reliably. (This does NOT defeat
        # Google's OAuth automation block — use LinkedIn email/password.)
        browser = p.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )

        saved_state = _load_session()
        context_kwargs = {
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/147.0.0.0 Safari/537.36"
            ),
            "viewport": {"width": 1366, "height": 900},
        }
        if saved_state:
            context_kwargs["storage_state"] = saved_state
        context = browser.new_context(**context_kwargs)
        page = context.new_page()

        log.info("linkedin_navigating", url=PROFILE_URL)
        page.goto(PROFILE_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)

        if not _is_authenticated(page):
            log.info("linkedin_login_required", waiting_sec=login_timeout_sec)
            print(
                "\n  ============================================================\n"
                "   A Chromium window is open. Please LOG IN to LinkedIn there.\n"
                "   When you reach your feed or profile, the sync continues\n"
                f"   automatically. Waiting up to {login_timeout_sec} seconds...\n"
                "  ============================================================\n",
                flush=True,
            )
            # Poll the DOM (not the URL) until the authenticated nav appears.
            deadline = time.monotonic() + login_timeout_sec
            while time.monotonic() < deadline:
                page.wait_for_timeout(2000)
                if _is_authenticated(page):
                    break

            if not _is_authenticated(page):
                log.warning("linkedin_login_timeout")
                browser.close()
                raise RuntimeError(
                    "LinkedIn login not completed in time. Re-run, or drop a "
                    "data/voice_anchors/linkedin_manual_<date>.json file."
                )

            log.info("linkedin_login_detected")
            # Persist the freshly authenticated session.
            _save_session(context.storage_state())
            page.goto(PROFILE_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

        # Let lazy sections render, then nudge them with a scroll.
        page.wait_for_timeout(2500)
        try:
            page.mouse.wheel(0, 2000)
            page.wait_for_timeout(1500)
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(1500)
        except Exception:
            pass

        fields = _extract_profile(page)
        snapshot.update(fields)

        # Refresh the saved session (cookies may have rotated).
        try:
            _save_session(context.storage_state())
        except Exception as e:
            log.warning("linkedin_session_refresh_failed", error=str(e))

        browser.close()

    _save_snapshot(snapshot)
    embed_about_into_voice(snapshot.get("about", ""))
    log.info(
        "linkedin_sync_complete",
        headline_len=len(snapshot.get("headline", "")),
        about_len=len(snapshot.get("about", "")),
        skills=len(snapshot.get("skills_top10", [])),
    )
    return snapshot
