"""JobSprout agents package.

Configure safe logging on first import so a broken stdout sink (headless
Streamlit with piped stdout, Windows service, closed pipe) can never crash a
user action via a logging call. See agents/logging_setup.py.
"""

from agents.logging_setup import configure_logging

configure_logging()
