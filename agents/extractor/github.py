"""
GitHub README Ingestion — fetches public repos and extracts structured facts.

Hits the GitHub REST API (no auth needed for public repos) to list
repos for AndyJCode, fetches each README, then uses the local extractor
model to produce structured JSON with:
    - tech_stack: languages and frameworks used
    - key_metrics: any numeric results mentioned (ROC-AUC, accuracy, etc.)
    - problem_solved: one-sentence summary of what the project does
    - architecture_summary: high-level design description
    - last_updated: ISO date of last push

Results stored as JSON in data/repo_facts/ and embedded into Qdrant
collection 'github_repos' for similarity matching against job descriptions.

Usage:
    from agents.extractor.github import ingest_all_repos
    ingest_all_repos()  # call once at setup, or nightly via cron
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import structlog
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from agents.router.model_registry import registry

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REPO_FACTS_DIR = PROJECT_ROOT / "data" / "repo_facts"
QDRANT_URL = "http://localhost:6333"
COLLECTION_NAME = "github_repos"

GITHUB_USERNAME = "AndyJCode"
GITHUB_API_BASE = "https://api.github.com"

EXTRACTION_PROMPT = """You are a GitHub repository analyzer. Given the README content of a repository, extract structured information as JSON. Be precise — only include information actually present in the README.

Return ONLY valid JSON with this exact structure (no markdown, no explanation):
{{
  "tech_stack": ["language_or_framework_1", "language_or_framework_2"],
  "key_metrics": {{"metric_name": "metric_value"}},
  "problem_solved": "one sentence describing what this project does",
  "architecture_summary": "2-3 sentence description of the project's design and approach",
  "last_updated": "YYYY-MM-DD or 'unknown' if not mentioned"
}}

If the README is sparse, fill what you can and use empty lists/objects for missing fields.

Repository name: {repo_name}
README content:
"""


def _github_headers() -> dict[str, str]:
    return {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "JobSprout/1.0",
    }


def fetch_public_repos() -> list[dict]:
    """Fetch all public repos for the configured GitHub user."""
    url = f"{GITHUB_API_BASE}/users/{GITHUB_USERNAME}/repos"
    params = {"type": "public", "sort": "updated", "per_page": 100}

    response = httpx.get(url, headers=_github_headers(), params=params, timeout=30.0)
    response.raise_for_status()

    repos = response.json()
    log.info("github_repos_fetched", count=len(repos), user=GITHUB_USERNAME)
    return repos


def fetch_readme(repo_name: str) -> str | None:
    """Fetch the decoded README content for a repo. Returns None if no README."""
    url = f"{GITHUB_API_BASE}/repos/{GITHUB_USERNAME}/{repo_name}/readme"

    try:
        response = httpx.get(url, headers=_github_headers(), timeout=30.0)
        if response.status_code == 404:
            log.warning("no_readme", repo=repo_name)
            return None
        response.raise_for_status()
    except httpx.HTTPStatusError as e:
        log.warning("readme_fetch_failed", repo=repo_name, status=e.response.status_code)
        return None

    data = response.json()
    content_b64 = data.get("content", "")
    if not content_b64:
        return None

    return base64.b64decode(content_b64).decode("utf-8", errors="replace")


def _call_extractor(repo_name: str, readme_text: str) -> dict:
    """Send README text to the local extractor model for structured parsing."""
    extractor_config = registry.get("extractor")

    prompt = EXTRACTION_PROMPT.format(repo_name=repo_name) + readme_text

    response = httpx.post(
        "http://localhost:11434/api/chat",
        json={
            "model": extractor_config.model,
            "messages": [
                {"role": "system", "content": "You are a precise JSON extractor. Return only valid JSON."},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": {"num_predict": 1500, "temperature": 0.1},
        },
        timeout=600.0,
    )
    response.raise_for_status()

    content = response.json()["message"]["content"]

    # Strip markdown code fences if present.
    content = content.strip()
    if content.startswith("```"):
        lines = content.split("\n")
        lines = [ln for ln in lines[1:] if not ln.strip().startswith("```")]
        content = "\n".join(lines)

    return json.loads(content)


def _embed_text(text: str) -> list[float]:
    """Embed text using the embedder model from the registry."""
    embedder_config = registry.get("embedder")
    response = httpx.post(
        "http://localhost:11434/api/embed",
        json={"model": embedder_config.model, "input": text},
        timeout=60.0,
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]


def ingest_single_repo(repo_info: dict) -> dict | None:
    """
    Ingest one repo: fetch README, extract facts, save JSON.
    Returns the extracted facts dict, or None if skipped.
    """
    repo_name = repo_info["name"]
    log.info("ingesting_repo", repo=repo_name)

    readme = fetch_readme(repo_name)
    if not readme or not readme.strip():
        log.warning("skipping_repo_no_readme", repo=repo_name)
        return None

    log.info("readme_fetched", repo=repo_name, chars=len(readme))

    # Extract structured facts via LLM.
    try:
        facts = _call_extractor(repo_name, readme)
    except (json.JSONDecodeError, KeyError, httpx.ReadTimeout, httpx.ConnectError) as e:
        log.error("extraction_failed", repo=repo_name, error=str(e))
        facts = {
            "tech_stack": [],
            "key_metrics": {},
            "problem_solved": f"Repository: {repo_name}",
            "architecture_summary": "",
            "last_updated": "unknown",
        }

    # Add metadata from the GitHub API response.
    facts["_repo_name"] = repo_name
    facts["_repo_url"] = repo_info.get("html_url", "")
    facts["_description"] = repo_info.get("description", "") or ""
    facts["_language"] = repo_info.get("language", "") or ""
    facts["_pushed_at"] = repo_info.get("pushed_at", "")
    facts["_readme_chars"] = len(readme)

    # Override last_updated with GitHub's pushed_at if extractor couldn't find it.
    if facts.get("last_updated") == "unknown" and facts["_pushed_at"]:
        facts["last_updated"] = facts["_pushed_at"][:10]

    # Save to JSON.
    REPO_FACTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = REPO_FACTS_DIR / f"{repo_name}.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(facts, f, indent=2, ensure_ascii=False)

    log.info("repo_facts_saved", repo=repo_name, file=out_path.name)
    return facts


def ingest_all_repos(force: bool = False) -> list[dict]:
    """
    Ingest all public repos. Skips repos already in data/repo_facts/
    unless force=True.

    Returns list of extracted facts dicts.
    """
    repos = fetch_public_repos()
    if not repos:
        log.warning("no_public_repos_found", user=GITHUB_USERNAME)
        return []

    REPO_FACTS_DIR.mkdir(parents=True, exist_ok=True)
    results = []

    for repo_info in repos:
        repo_name = repo_info["name"]

        # Skip if already ingested (unless forcing re-extraction).
        existing = REPO_FACTS_DIR / f"{repo_name}.json"
        if existing.exists() and not force:
            log.info("repo_already_ingested", repo=repo_name)
            with open(existing, encoding="utf-8") as f:
                results.append(json.load(f))
            continue

        facts = ingest_single_repo(repo_info)
        if facts:
            results.append(facts)

    log.info("github_ingestion_complete", total_repos=len(repos), ingested=len(results))
    return results


def embed_repo_facts() -> int:
    """
    Embed all repo facts into Qdrant for similarity matching.
    Each repo gets one vector based on problem_solved + tech_stack + architecture.
    """
    if not REPO_FACTS_DIR.exists():
        log.warning("repo_facts_dir_missing", path=str(REPO_FACTS_DIR))
        return 0

    json_files = sorted(REPO_FACTS_DIR.glob("*.json"))
    if not json_files:
        log.warning("no_repo_facts_found")
        return 0

    embedder_config = registry.get("embedder")
    dim = embedder_config.embedding_dim or 1024

    client = QdrantClient(url=QDRANT_URL)

    # Create collection if needed.
    collections = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in collections:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )

    points = []
    for i, json_path in enumerate(json_files):
        with open(json_path, encoding="utf-8") as f:
            facts = json.load(f)

        # Build text for embedding.
        embed_parts = [facts.get("problem_solved", "")]
        if facts.get("tech_stack"):
            embed_parts.append("Tech: " + ", ".join(facts["tech_stack"]))
        if facts.get("architecture_summary"):
            embed_parts.append(facts["architecture_summary"])
        if facts.get("_description"):
            embed_parts.append(facts["_description"])

        embed_text = "\n".join(embed_parts)

        log.info("embedding_repo", repo=facts.get("_repo_name", json_path.stem), text_len=len(embed_text))
        vector = _embed_text(embed_text)

        points.append(
            PointStruct(
                id=i + 1,
                vector=vector,
                payload={
                    "repo_name": facts.get("_repo_name", json_path.stem),
                    "repo_url": facts.get("_repo_url", ""),
                    "problem_solved": facts.get("problem_solved", ""),
                    "tech_stack": facts.get("tech_stack", []),
                    "key_metrics": facts.get("key_metrics", {}),
                },
            )
        )

    client.upsert(collection_name=COLLECTION_NAME, points=points)
    log.info("repo_facts_embedded", count=len(points))
    return len(points)
