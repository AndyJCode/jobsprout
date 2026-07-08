"""
Healthcheck — verifies all services are running and models are available.

Run anytime to check system status:
    uv run python scripts/healthcheck.py

Checks:
    1. Ollama is running
    2. All 3 production models are pulled
    3. Qdrant is reachable
    4. Anthropic API key status (just reports present/absent, not required)
    5. Data files exist in expected locations
"""

import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

# Load .env from project root.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# Models we expect to be pulled (read from registry for display, but check Ollama directly).
REQUIRED_MODELS = ["qwen3:14b", "qwen2.5-coder:14b", "bge-m3"]

OLLAMA_URL = "http://localhost:11434"
QDRANT_URL = "http://localhost:6333"


def check_ollama() -> tuple[bool, str]:
    """Verify Ollama is running and all models are pulled."""
    try:
        resp = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=5.0)
        if resp.status_code != 200:
            return False, "Ollama returned non-200"
    except (httpx.ConnectError, httpx.TimeoutException):
        return False, "Ollama not running at localhost:11434"

    pulled = [m["name"] for m in resp.json().get("models", [])]
    missing = []
    for model in REQUIRED_MODELS:
        # Ollama often appends :latest, so check prefix match.
        if not any(p.startswith(model.split(":")[0]) for p in pulled):
            missing.append(model)

    if missing:
        return False, f"Missing models: {', '.join(missing)}"
    return True, f"All {len(REQUIRED_MODELS)} models available"


def check_qdrant() -> tuple[bool, str]:
    """Verify Qdrant is reachable."""
    try:
        resp = httpx.get(f"{QDRANT_URL}/collections", timeout=5.0)
        if resp.status_code == 200:
            collections = resp.json()["result"]["collections"]
            return True, f"Running, {len(collections)} collection(s)"
        return False, f"Returned status {resp.status_code}"
    except (httpx.ConnectError, httpx.TimeoutException):
        return False, "Not reachable at localhost:6333 — run: uv run python scripts/setup_qdrant.py"


def check_anthropic() -> tuple[bool, str]:
    """Check if API key is configured (not required, just informational)."""
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if key:
        return True, "API key configured (cloud models available)"
    return True, "No API key — running in local-only mode (this is fine)"


def check_data_files() -> tuple[bool, str]:
    """Verify critical data files exist."""
    data_dir = PROJECT_ROOT / "data"
    checks = {
        "models.yaml": data_dir / "models.yaml",
        "voice anchors": data_dir / "voice_anchors" / "real_samples",
        "resumes": data_dir / "resumes",
    }

    issues = []
    for name, path in checks.items():
        if not path.exists():
            issues.append(f"{name} missing at {path}")
        elif path.is_dir() and not any(path.iterdir()):
            issues.append(f"{name} directory is empty")

    if issues:
        return False, "; ".join(issues)
    return True, "All data files present"


def main() -> None:
    print("=" * 50)
    print("  JobSprout Healthcheck")
    print("=" * 50)
    print()

    all_ok = True
    checks = [
        ("Ollama", check_ollama),
        ("Qdrant", check_qdrant),
        ("Anthropic", check_anthropic),
        ("Data Files", check_data_files),
    ]

    for name, check_fn in checks:
        ok, msg = check_fn()
        icon = "+" if ok else "X"
        print(f"  [{icon}] {name:12s} — {msg}")
        if not ok and name != "Anthropic":
            all_ok = False

    print()
    if all_ok:
        print("  All systems ready.")
    else:
        print("  Some checks failed. Fix the issues above before running the pipeline.")
        sys.exit(1)


if __name__ == "__main__":
    main()
