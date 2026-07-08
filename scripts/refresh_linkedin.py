"""
Weekly LinkedIn self-sync — refreshes Andy's profile snapshot.

Intended to run as a Windows Scheduled Task Sunday 23:00 NYC time.
Setup (run once from admin PowerShell):
    schtasks /create /tn "JobSprout LinkedIn Sync" /tr "C:\\Users\\Andy\\OneDrive\\Desktop\\AI Job Searcher\\Job Searcher AI\\.venv\\Scripts\\python.exe C:\\Users\\Andy\\OneDrive\\Desktop\\AI Job Searcher\\Job Searcher AI\\scripts\\refresh_linkedin.py" /sc weekly /d SUN /st 23:00

Note: if the saved session has expired, this opens a visible browser
and waits for a manual login. Run it manually the first time.

Usage (manual):
    uv run python scripts/refresh_linkedin.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.scout.linkedin_self import sync_linkedin

if __name__ == "__main__":
    snapshot = sync_linkedin()
    print(f"Headline: {snapshot.get('headline', '(none)')}")
    print(f"About: {len(snapshot.get('about', ''))} chars")
    print(f"Skills: {snapshot.get('skills_top10', [])}")
    print(f"Source: {snapshot.get('_source', 'playwright')}")
