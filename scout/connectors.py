"""Find and load the two connectors listing-scout searches through.

- muse-connector: Facebook Marketplace through your Muse (its bridge/client/mpbridge.py).
- craigslist-connector: Craigslist's own search (its cl_scan.py).

Each is a separate repo, checked out next to this one by default
(../muse-connector and ../craigslist-connector); listing-scout.json can point
elsewhere. Either can be missing: the page then offers only the other source.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

from scout_config import ROOT

CONNECTORS = {
    # name: (config key, default folder, folder inside it holding the module, module)
    "muse": ("muse_connector", ROOT.parent / "muse-connector", Path("bridge") / "client", "mpbridge"),
    "craigslist": ("craigslist_connector", ROOT.parent / "craigslist-connector", Path("."), "cl_scan"),
}


class ConnectorMissing(Exception):
    pass


def folder(name: str, cfg: dict) -> Path:
    key, default, _, _ = CONNECTORS[name]
    configured = cfg.get(key)
    return Path(configured).expanduser() if configured else default


def load(name: str, cfg: dict) -> ModuleType:
    """Import a connector's module from its folder. Raises ConnectorMissing with a hint."""
    key, _, inner, module = CONNECTORS[name]
    base = folder(name, cfg)
    code = (base / inner).resolve()
    if not (code / f"{module}.py").is_file():
        raise ConnectorMissing(f"{module}.py not found in {code}. Check out the {base.name or name} repo "
                               f"next to listing-scout, or set \"{key}\" in listing-scout.json.")
    # Appended, not prepended, so listing-scout's own modules win any name clash.
    if str(code) not in sys.path:
        sys.path.append(str(code))
    importlib.invalidate_caches()  # the folder may have just been cloned
    return importlib.import_module(module)
