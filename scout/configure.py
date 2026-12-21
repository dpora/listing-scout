#!/usr/bin/env python3
"""Set up listing-scout: find the connectors, and optionally add eBay keys.

    python scout/configure.py          # check everything, fix what's missing
    python scout/configure.py --ebay   # only add or replace the eBay keys

listing-scout searches through two connectors, each its own repo:
muse-connector (Facebook Marketplace through your Muse) and craigslist-connector
(Craigslist). By default they're checked out next to this folder. You need at
least one. This saves where they are, and your eBay keys if you add them, in
listing-scout.json (git-ignored).
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import connectors  # noqa: E402
import scout_config  # noqa: E402

NAMES = {"muse": "muse-connector (Facebook Marketplace through Muse)",
         "craigslist": "craigslist-connector (Craigslist)"}
REPO_HINT = {"muse": "muse-connector", "craigslist": "craigslist-connector"}


class SetupError(Exception):
    pass


def check_ebay_keys(client_id: str, client_secret: str) -> None:
    """Ask eBay for an application token with these keys; raises SetupError if it refuses."""
    import market  # noqa: PLC0415 - only needed for this check

    try:
        market.Ebay(client_id, client_secret, cache_path=None)._bearer()
    except market.MarketError as err:
        raise SetupError(str(err)) from None


class Configure:
    def __init__(self, config_path: Path | None = None, *, ask: Callable[[str], str] = input,
                 ask_secret: Callable[[str], str] | None = None, say: Callable[[str], None] = print,
                 check_ebay: Callable[[str, str], None] = check_ebay_keys):
        self.path = config_path or scout_config.PROJECT_CONFIG
        self.ask, self.say, self.check_ebay = ask, say, check_ebay
        self.ask_secret = ask_secret or (ask if ask is not input else getpass.getpass)

    # ------------------------------------------------------------ config file

    def read(self) -> dict:
        return scout_config.load(str(self.path))

    def update(self, **values) -> None:
        cfg = self.read()
        for key, value in values.items():
            if value is None:
                cfg.pop(key, None)
            else:
                cfg[key] = value
        self.path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    def confirm(self, question: str, default: bool = True) -> bool:
        answer = self.ask(f"{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
        return default if not answer else answer in ("y", "yes")

    # ------------------------------------------------------------ steps

    def main(self, ebay_only: bool = False) -> int:
        try:
            if ebay_only:
                self.ebay(ask_first=False)
                return 0
            self.say("listing-scout setup\n")
            found = [name for name in ("muse", "craigslist") if self.connector(name)]
            if not found:
                raise SetupError("listing-scout needs at least one connector. Check out muse-connector or "
                                 "craigslist-connector next to this folder, then run this again.")
            self.say("")
            self.ebay()
        except SetupError as err:
            self.say(f"\nStopped: {err}")
            return 1
        self.say("\nAll set. Start the search page with:\n  python scout/server.py\n"
                 "then open http://127.0.0.1:8765/")
        return 0

    def connector(self, name: str) -> bool:
        """Find one connector, asking for its folder if it isn't where expected. True if usable."""
        key = connectors.CONNECTORS[name][0]
        while True:
            cfg = self.read()
            try:
                module = connectors.load(name, cfg)
            except connectors.ConnectorMissing:
                where = connectors.folder(name, cfg)
                self.say(f"{NAMES[name]}: not found at {where}")
                answer = self.ask(f"  Folder where you checked out {REPO_HINT[name]} (Enter to skip it): ").strip()
                if not answer:
                    self.say("  Skipped; that site won't be offered.")
                    return False
                self.update(**{key: str(Path(answer.strip('"')).expanduser().resolve())})
                continue
            self.say(f"{NAMES[name]}: found at {connectors.folder(name, cfg)}")
            if name == "muse":
                try:
                    url, _ = module.load_config(None)
                    self.say(f"  Set up, using {url}")
                except Exception as err:  # mpbridge.BridgeError
                    self.say(f"  Not set up yet ({err}).\n  Run its setup wizard first:\n"
                             f"    python {connectors.folder(name, cfg) / 'bridge' / 'setup' / 'wizard.py'}\n"
                             "  Until then the page offers Craigslist only.")
            return True

    def ebay(self, ask_first: bool = True) -> None:
        cfg = self.read()
        if cfg.get("ebay_client_id") and cfg.get("ebay_client_secret"):
            if ask_first or not self.confirm("eBay keys are already in listing-scout.json. Replace them?",
                                             default=False):
                self.say("eBay price comparison: keys already set; keeping them.")
                return

        old = self.keys_in_muse_connector()
        if old and self.confirm("Found eBay keys in muse-connector's .mpbridge.json, where they used to live.\n"
                                "Check them and copy them to listing-scout.json?"):
            self.say("Checking the keys with eBay...")
            try:
                self.check_ebay(*old)
            except SetupError as err:
                self.say(f"eBay didn't accept them ({err}); enter new ones below.")
            else:
                self.update(ebay_client_id=old[0], ebay_client_secret=old[1])
                self.say("eBay keys work. Copied them to listing-scout.json (git-ignored). You can delete\n"
                         "ebay_client_id and ebay_client_secret from muse-connector's .mpbridge.json.")
                return

        if ask_first:
            self.say("For electronics, listing-scout can compare the asking price with the same product\n"
                     "on eBay. It needs free eBay developer keys. Without them it still compares listings\n"
                     "with the rest of your search.")
            if not self.confirm("Add eBay keys now?", default=False):
                self.say("Skipped. Add them any time with: python scout/configure.py --ebay")
                return

        self.say("""To get the keys:
  1. Sign in at https://developer.ebay.com/ (make a free developer account if you need one).
  2. Under Application Keysets, create a Production keyset. eBay may first ask about
     marketplace account deletion notifications; listing-scout keeps no eBay user data, so
     you can choose the exemption (opt out).
  3. Copy its App ID (Client ID) and Cert ID (Client Secret).
""")
        while True:
            client_id = self.ask("App ID (Client ID), or Enter to skip: ").strip()
            if not client_id:
                self.say("Skipped. Add them any time with: python scout/configure.py --ebay")
                return
            client_secret = self.ask_secret("Cert ID (Client Secret, not shown as you type): ").strip()
            self.say("Checking the keys with eBay...")
            try:
                self.check_ebay(client_id, client_secret)
                break
            except SetupError as err:
                self.say(f"eBay didn't accept them: {err}\n"
                         "Check you copied the Production keys (not Sandbox), then try again.")
        self.update(ebay_client_id=client_id, ebay_client_secret=client_secret)
        self.say("eBay keys work. Saved them in listing-scout.json (git-ignored).")

    def keys_in_muse_connector(self) -> tuple[str, str] | None:
        """eBay keys left in muse-connector's .mpbridge.json from before the split, if any."""
        cfg = self.read()
        for path in (connectors.folder("muse", cfg) / ".mpbridge.json", Path.home() / ".mpbridge.json"):
            try:
                old = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(old, dict) and old.get("ebay_client_id") and old.get("ebay_client_secret"):
                return old["ebay_client_id"], old["ebay_client_secret"]
        return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Set up listing-scout.")
    p.add_argument("--ebay", action="store_true", help="only add or replace the eBay keys (optional)")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return Configure().main(ebay_only=args.ebay)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
