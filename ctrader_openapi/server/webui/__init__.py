"""WebUI static assets for the cTrader Open API dashboard.

Templates and static files are accessed via importlib.resources so they work
when the package is installed from GitHub or PyPI.
"""

from __future__ import annotations

from pathlib import Path

def _template_path() -> Path:
    """Return the directory containing HTML templates."""
    return Path(__file__).parent / "templates"


def _static_path() -> Path:
    """Return the directory containing static assets (JS, CSS)."""
    return Path(__file__).parent / "static"
