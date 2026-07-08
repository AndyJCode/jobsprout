"""
Voice Anchor Loader — embeds Andy's real writing into Qdrant for retrieval.

Two collections:
    voice_anchors_real     — Andy's unassisted writing (DEFAULT voice source)
    voice_anchors_polished — AI-generated cover letters (Premium polish reference only)

The writer agent retrieves from voice_anchors_real in default mode.
Premium mode retrieves from voice_anchors_polished as style reference.

Usage:
    from agents.writer.voice_loader import load_all_anchors, retrieve_voice_anchors
    load_all_anchors()  # call once at startup or after adding new samples
    anchors = retrieve_voice_anchors("Data Analyst at Stripe...", top_k=2)
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import structlog
import yaml
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from agents.router.model_registry import registry

log = structlog.get_logger()

# Paths relative to project root.
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REAL_SAMPLES_DIR = PROJECT_ROOT / "data" / "voice_anchors" / "real_samples"
POLISHED_DIR = PROJECT_ROOT / "data" / "voice_anchors" / "polished_examples"
CONSTRAINTS_PATH = PROJECT_ROOT / "data" / "voice_anchors" / "system_constraints.md"

# Qdrant connection.
QDRANT_URL = "http://localhost:6333"

# Collection names.
COLLECTION_REAL = "voice_anchors_real"
COLLECTION_POLISHED = "voice_anchors_polished"


def _parse_md_with_frontmatter(path: Path) -> dict:
    """
    Parse a markdown file that has YAML frontmatter (--- delimited).
    Returns dict with 'metadata' and 'body' keys.
    """
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")

    # Split on the frontmatter delimiters.
    parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.MULTILINE)

    if len(parts) >= 3:
        metadata = yaml.safe_load(parts[1]) or {}
        body = parts[2].strip()
    else:
        metadata = {}
        body = text.strip()

    return {"metadata": metadata, "body": body, "filename": path.name}


def _embed_text(text: str) -> list[float]:
    """
    Embed a single text using the embedder model from the registry.
    Calls Ollama's /api/embed endpoint.
    """
    embedder_config = registry.get("embedder")

    response = httpx.post(
        "http://localhost:11434/api/embed",
        json={"model": embedder_config.model, "input": text},
        timeout=60.0,
    )
    response.raise_for_status()

    data = response.json()
    return data["embeddings"][0]


def _ensure_collection(client: QdrantClient, name: str, dim: int) -> None:
    """Create a Qdrant collection if it doesn't exist."""
    collections = [c.name for c in client.get_collections().collections]
    if name not in collections:
        client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )
        log.info("qdrant_collection_created", name=name, dim=dim)


def load_real_samples() -> int:
    """
    Load Andy's real writing samples into the voice_anchors_real collection.
    Returns number of samples loaded.
    """
    if not REAL_SAMPLES_DIR.exists():
        log.warning("real_samples_dir_missing", path=str(REAL_SAMPLES_DIR))
        return 0

    md_files = sorted(REAL_SAMPLES_DIR.glob("*.md"))
    # Skip README files.
    md_files = [f for f in md_files if f.name.lower() != "readme.md"]

    if not md_files:
        log.warning("no_real_samples_found", path=str(REAL_SAMPLES_DIR))
        return 0

    # Get embedding dimension from registry.
    embedder_config = registry.get("embedder")
    dim = embedder_config.embedding_dim or 1024

    client = QdrantClient(url=QDRANT_URL)
    _ensure_collection(client, COLLECTION_REAL, dim)

    points = []
    for i, path in enumerate(md_files):
        doc = _parse_md_with_frontmatter(path)
        log.info("embedding_voice_anchor", file=path.name, body_len=len(doc["body"]))

        vector = _embed_text(doc["body"])
        points.append(
            PointStruct(
                id=i + 1,
                vector=vector,
                payload={
                    "filename": doc["filename"],
                    "context": doc["metadata"].get("context", "unknown"),
                    "source": doc["metadata"].get("source", "unknown"),
                    "date": doc["metadata"].get("date", "unknown"),
                    "body": doc["body"],
                },
            )
        )

    # Upsert all points (replaces existing on re-run).
    client.upsert(collection_name=COLLECTION_REAL, points=points)
    log.info("real_samples_loaded", count=len(points))
    return len(points)


def load_polished_examples() -> int:
    """
    Load AI-generated cover letters into voice_anchors_polished collection.
    These are used ONLY as polish reference in Premium mode.
    """
    if not POLISHED_DIR.exists():
        log.warning("polished_dir_missing", path=str(POLISHED_DIR))
        return 0

    md_files = sorted(POLISHED_DIR.glob("*.md"))
    md_files = [f for f in md_files if f.name.lower() != "readme.md"]

    if not md_files:
        log.warning("no_polished_examples_found", path=str(POLISHED_DIR))
        return 0

    embedder_config = registry.get("embedder")
    dim = embedder_config.embedding_dim or 1024

    client = QdrantClient(url=QDRANT_URL)
    _ensure_collection(client, COLLECTION_POLISHED, dim)

    points = []
    for i, path in enumerate(md_files):
        doc = _parse_md_with_frontmatter(path)
        log.info("embedding_polished_example", file=path.name)

        vector = _embed_text(doc["body"])
        points.append(
            PointStruct(
                id=i + 1,
                vector=vector,
                payload={
                    "filename": doc["filename"],
                    "body": doc["body"],
                },
            )
        )

    client.upsert(collection_name=COLLECTION_POLISHED, points=points)
    log.info("polished_examples_loaded", count=len(points))
    return len(points)


def load_all_anchors() -> dict[str, int]:
    """Load both real samples and polished examples. Call at startup."""
    return {
        "real_samples": load_real_samples(),
        "polished_examples": load_polished_examples(),
    }


def retrieve_voice_anchors(
    query_text: str,
    top_k: int = 2,
    collection: str = COLLECTION_REAL,
) -> list[dict]:
    """
    Retrieve the most relevant voice anchors for a given query (e.g., a JD).

    Args:
        query_text: The text to find similar anchors for.
        top_k: Number of results to return.
        collection: Which collection to search (default: real samples).

    Returns:
        List of dicts with 'filename', 'body', 'score', and other metadata.
    """
    query_vector = _embed_text(query_text)

    client = QdrantClient(url=QDRANT_URL)
    results = client.query_points(
        collection_name=collection,
        query=query_vector,
        limit=top_k,
    )

    anchors = []
    for point in results.points:
        anchors.append({
            "filename": point.payload["filename"],
            "body": point.payload["body"],
            "score": point.score,
            **{k: v for k, v in point.payload.items() if k not in ("filename", "body")},
        })

    return anchors


def get_system_constraints() -> str:
    """Load the system_constraints.md content for use as writer system prompt."""
    if CONSTRAINTS_PATH.exists():
        return CONSTRAINTS_PATH.read_text(encoding="utf-8")
    log.warning("system_constraints_missing", path=str(CONSTRAINTS_PATH))
    return ""
