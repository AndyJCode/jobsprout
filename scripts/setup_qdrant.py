"""
Setup Qdrant — starts the vector database via Docker.

Run this once during initial setup, or anytime after Docker restarts:
    uv run python scripts/setup_qdrant.py

What it does:
    1. Checks if Qdrant container already exists
    2. If running: prints status and exits
    3. If stopped: restarts it
    4. If missing: creates a new container with persistent storage
"""

import subprocess
import sys
import time

import httpx

CONTAINER_NAME = "qdrant"
QDRANT_IMAGE = "qdrant/qdrant:latest"
QDRANT_URL = "http://localhost:6333"


def container_status() -> str:
    """Check if the qdrant container exists and its state."""
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Status}}", CONTAINER_NAME],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return "missing"
    return result.stdout.strip()


def start_existing_container() -> None:
    """Restart a stopped container."""
    subprocess.run(["docker", "start", CONTAINER_NAME], check=True)


def create_new_container() -> None:
    """Create and start a fresh Qdrant container with persistent storage."""
    subprocess.run(
        [
            "docker", "run", "-d",
            "--name", CONTAINER_NAME,
            "-p", "6333:6333",
            "-p", "6334:6334",
            "-v", "qdrant_storage:/qdrant/storage",
            QDRANT_IMAGE,
        ],
        check=True,
    )


def wait_for_ready(timeout_seconds: int = 30) -> bool:
    """Poll Qdrant until it responds or timeout."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{QDRANT_URL}/collections", timeout=3.0)
            if resp.status_code == 200:
                return True
        except httpx.HTTPError:
            # Includes RemoteProtocolError ("server disconnected") that Qdrant
            # emits while still booting — keep polling, don't crash.
            pass
        time.sleep(1)
    return False


def main() -> None:
    status = container_status()

    if status == "running":
        print(f"Qdrant is already running at {QDRANT_URL}")
        return

    if status in ("exited", "created", "paused"):
        print(f"Qdrant container exists but is {status}. Restarting...")
        start_existing_container()
    elif status == "missing":
        print("Creating new Qdrant container...")
        create_new_container()
    else:
        print(f"Unexpected container status: {status}. Removing and recreating...")
        subprocess.run(["docker", "rm", "-f", CONTAINER_NAME], check=True)
        create_new_container()

    print("Waiting for Qdrant to be ready...")
    if wait_for_ready():
        print(f"Qdrant is ready at {QDRANT_URL}")
    else:
        print("ERROR: Qdrant did not start within 30 seconds.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
