"""
Resume Parser — extracts text and structured facets from Andy's resume PDFs.

Reads each PDF in data/resumes/, extracts raw text with pdfplumber, then
uses the local extractor model to split into structured facets:
    - summary: one-paragraph professional summary
    - skills: list of technical and soft skills
    - recent_roles: work experience entries
    - projects: bootcamp and personal projects
    - education: degrees and certifications
    - metrics: any numeric achievements mentioned

Results stored as JSON in data/resume_facts/ and embedded into Qdrant
for similarity matching against job descriptions.

Usage:
    from agents.matcher.resume import parse_all_resumes
    parse_all_resumes()  # call once at setup, or after resume updates
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pdfplumber
import structlog
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from agents.router.model_registry import registry

log = structlog.get_logger()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESUMES_DIR = PROJECT_ROOT / "data" / "resumes"
FACTS_DIR = PROJECT_ROOT / "data" / "resume_facts"
QDRANT_URL = "http://localhost:6333"
COLLECTION_NAME = "resume_facets"

# The prompt we send to the extractor model to structure resume text.
EXTRACTION_PROMPT = """You are a resume parser. Given the raw text of a resume, extract the following structured information as JSON. Be precise — only include information actually present in the text.

Return ONLY valid JSON with this exact structure (no markdown, no explanation):
{
  "summary": "one paragraph professional summary based on the resume content",
  "skills": ["skill1", "skill2", ...],
  "recent_roles": [
    {"title": "...", "company": "...", "dates": "...", "highlights": ["...", "..."]}
  ],
  "projects": [
    {"name": "...", "description": "...", "tech_stack": ["..."], "metrics": {"key": "value"}}
  ],
  "education": [
    {"degree": "...", "school": "...", "date": "...", "details": "..."}
  ],
  "metrics": {"metric_name": "metric_value"}
}

Resume text:
"""


def extract_pdf_text(pdf_path: Path) -> str:
    """Extract all text from a PDF using pdfplumber."""
    text_parts = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text_parts.append(page_text)
    return "\n\n".join(text_parts)


def _call_extractor(raw_text: str) -> dict:
    """
    Send resume text to the local extractor model for structured parsing.
    Uses the model assigned to 'extractor' role in the registry.
    """
    extractor_config = registry.get("extractor")

    response = httpx.post(
        "http://localhost:11434/api/chat",
        json={
            "model": extractor_config.model,
            "messages": [
                {"role": "system", "content": "You are a precise JSON extractor. Return only valid JSON."},
                {"role": "user", "content": EXTRACTION_PROMPT + raw_text},
            ],
            "stream": False,
            # num_ctx 8192 keeps the model + KV cache in 16 GB VRAM (32k would
            # overflow to shared memory and crawl at ~1 tok/s, timing out).
            "options": {"num_predict": 2000, "temperature": 0.1, "num_ctx": 8192},
        },
        timeout=600.0,
    )
    response.raise_for_status()

    content = response.json()["message"]["content"]

    # Strip markdown code fences if present.
    content = content.strip()
    if content.startswith("```"):
        lines = content.split("\n")
        # Remove first line (```json) and last line (```).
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


def parse_single_resume(pdf_path: Path) -> dict:
    """
    Parse one resume PDF into structured facets.
    Saves JSON to data/resume_facts/ and returns the parsed data.
    """
    log.info("parsing_resume", file=pdf_path.name)

    # Extract raw text.
    raw_text = extract_pdf_text(pdf_path)
    if not raw_text.strip():
        log.warning("empty_pdf", file=pdf_path.name)
        return {}

    log.info("pdf_text_extracted", file=pdf_path.name, chars=len(raw_text))

    # Structure with extractor model.
    try:
        facets = _call_extractor(raw_text)
    except (json.JSONDecodeError, KeyError, httpx.ReadTimeout, httpx.ConnectError) as e:
        log.error("extraction_failed", file=pdf_path.name, error=str(e))
        # Fallback: store raw text as summary.
        facets = {
            "summary": raw_text[:500],
            "skills": [],
            "recent_roles": [],
            "projects": [],
            "education": [],
            "metrics": {},
        }

    # Add metadata.
    facets["_source_file"] = pdf_path.name
    facets["_raw_text"] = raw_text

    # Save to JSON.
    FACTS_DIR.mkdir(parents=True, exist_ok=True)
    out_name = pdf_path.stem + ".json"
    out_path = FACTS_DIR / out_name
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(facets, f, indent=2, ensure_ascii=False)

    log.info("resume_facts_saved", file=out_name)
    return facets


def parse_all_resumes() -> list[dict]:
    """Parse all PDFs in data/resumes/. Returns list of parsed facets."""
    if not RESUMES_DIR.exists():
        log.warning("resumes_dir_missing", path=str(RESUMES_DIR))
        return []

    pdfs = sorted(RESUMES_DIR.glob("*.pdf"))
    if not pdfs:
        log.warning("no_pdfs_found", path=str(RESUMES_DIR))
        return []

    results = []
    for pdf in pdfs:
        # Skip if already parsed.
        existing = FACTS_DIR / (pdf.stem + ".json")
        if existing.exists():
            log.info("resume_already_parsed", file=pdf.name)
            with open(existing, encoding="utf-8") as f:
                results.append(json.load(f))
            continue
        facets = parse_single_resume(pdf)
        if facets:
            results.append(facets)

    return results


def embed_resume_facets() -> int:
    """
    Embed all resume facts into Qdrant for similarity matching.
    Each resume gets one vector based on its combined summary + skills.
    """
    if not FACTS_DIR.exists():
        log.warning("facts_dir_missing", path=str(FACTS_DIR))
        return 0

    json_files = sorted(FACTS_DIR.glob("*.json"))
    if not json_files:
        log.warning("no_facts_found")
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
            facets = json.load(f)

        # Build a text representation for embedding: summary + skills + projects.
        embed_text_parts = [facets.get("summary", "")]
        if facets.get("skills"):
            embed_text_parts.append("Skills: " + ", ".join(facets["skills"]))
        for proj in facets.get("projects", []):
            embed_text_parts.append(f"Project: {proj.get('name', '')} - {proj.get('description', '')}")

        embed_text = "\n".join(embed_text_parts)

        log.info("embedding_resume", file=json_path.name, text_len=len(embed_text))
        vector = _embed_text(embed_text)

        points.append(
            PointStruct(
                id=i + 1,
                vector=vector,
                payload={
                    "filename": facets.get("_source_file", json_path.stem),
                    "summary": facets.get("summary", ""),
                    "skills": facets.get("skills", []),
                },
            )
        )

    client.upsert(collection_name=COLLECTION_NAME, points=points)
    log.info("resume_facets_embedded", count=len(points))
    return len(points)
