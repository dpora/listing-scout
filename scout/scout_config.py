"""listing-scout's own settings: where the connectors are, and the optional eBay keys.

They live in listing-scout.json in the project folder (git-ignored), else
~/.listing-scout.json:

    {"muse_connector": "C:/path/to/muse-connector",          (optional)
     "craigslist_connector": "C:/path/to/craigslist-connector",  (optional)
     "ebay_client_id": "...", "ebay_client_secret": "..."}    (optional)

Each connector defaults to a folder of that name next to this project.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT_CONFIG = ROOT / "listing-scout.json"
HOME_CONFIG = Path.home() / ".listing-scout.json"


def config_path(path: str | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    return PROJECT_CONFIG if PROJECT_CONFIG.is_file() else HOME_CONFIG


def load(path: str | None = None) -> dict:
    """The settings, or {} when there's no file or it isn't a JSON object."""
    file = config_path(path)
    try:
        cfg = json.loads(file.read_text(encoding="utf-8-sig"))  # -sig: Windows editors add a BOM
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}
