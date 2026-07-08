"""
Nightly GitHub refresh — re-ingests repos and updates Qdrant embeddings.

Intended to run as a Windows Scheduled Task at 04:00 NYC time.
Setup (run once from admin PowerShell):
    schtasks /create /tn "JobSprout GitHub Refresh" /tr "C:\\Users\\Andy\\OneDrive\\Desktop\\AI Job Searcher\\Job Searcher AI\\.venv\\Scripts\\python.exe C:\\Users\\Andy\\OneDrive\\Desktop\\AI Job Searcher\\Job Searcher AI\\scripts\\refresh_github.py" /sc daily /st 04:00

Usage (manual):
    uv run python scripts/refresh_github.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.extractor.github import embed_repo_facts, ingest_all_repos

if __name__ == "__main__":
    results = ingest_all_repos(force=True)
    print(f"Ingested {len(results)} repos")

    count = embed_repo_facts()
    print(f"Embedded {count} repos into Qdrant")
