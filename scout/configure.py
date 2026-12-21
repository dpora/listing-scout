#!/usr/bin/env python3
"""Set up listing-scout from a fresh copy, step by step.

    python scout/configure.py          # the whole setup; run it again any time
    python scout/configure.py --ebay   # only add or replace the eBay keys

listing-scout searches through two connectors, each its own repo, checked out
next to this folder:

    muse-connector        Facebook Marketplace through your Muse (needs its own setup)
    craigslist-connector  Craigslist (nothing to set up)

You need at least one. For each, this asks whether you want it, downloads it
with git if it isn't there, and for muse-connector runs its setup wizard.
Then it offers eBay price comparison (optional) and starts the search page.
Settings go in listing-scout.json (git-ignored).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import connectors  # noqa: E402
import scout_config  # noqa: E402

NAMES = {"muse": "muse-connector", "craigslist": "craigslist-connector"}
WHAT = {"muse": "Facebook Marketplace, through your Muse",
        "craigslist": "Craigslist"}
NEEDS = {"muse": "It needs a Muse account with the Facebook connector, and a free Cloudflare account.\n"
                 "  Its own setup wizard takes about 30 minutes the first time.",
         "craigslist": "Nothing to set up."}


class SetupError(Exception):
    pass


def check_ebay_keys(client_id: str, client_secret: str) -> None:
    """Ask eBay for an application token with these keys; raises SetupError if it refuses."""
    import market  # noqa: PLC0415 - only needed for this check

    try:
        market.Ebay(client_id, client_secret, cache_path=None)._bearer()
    except market.MarketError as err:
        raise SetupError(str(err)) from None


def find_git() -> str | None:
    """git on PATH, else the copy GitHub Desktop ships with on Windows."""
    found = shutil.which("git")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        copies = sorted(Path(local, "GitHubDesktop").glob("app-*/resources/app/git/cmd/git.exe"))
        if copies:
            return str(copies[-1])
    return None


def run_in_terminal(argv: list[str], cwd: Path) -> int:
    """Run a command attached to this terminal, so its prompts (git sign-in, the wizard) work."""
    return subprocess.run(argv, cwd=cwd).returncode


def read_output(argv: list[str], cwd: Path) -> str:
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class Configure:
    def __init__(self, config_path: Path | None = None, *, ask: Callable[[str], str] = input,
                 ask_secret: Callable[[str], str] | None = None, say: Callable[[str], None] = print,
                 check_ebay: Callable[[str, str], None] = check_ebay_keys,
                 run: Callable[[list[str], Path], int] = run_in_terminal,
                 output: Callable[[list[str], Path], str] = read_output,
                 git: Callable[[], str | None] = find_git,
                 root: Path = scout_config.ROOT):
        self.path = config_path or scout_config.PROJECT_CONFIG
        self.ask, self.say, self.check_ebay = ask, say, check_ebay
        self.ask_secret = ask_secret or (ask if ask is not input else getpass.getpass)
        self.run, self.output, self.find_git = run, output, git
        self.root = root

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

    # ------------------------------------------------------------ main flow

    def main(self, ebay_only: bool = False) -> int:
        try:
            if ebay_only:
                self.ebay(ask_first=False)
                return 0
            self.say("listing-scout setup. Run this again any time; it skips what's already done.\n")
            ready = []
            for number, name in enumerate(("muse", "craigslist"), 1):
                self.say(f"[{number}/4] {NAMES[name]}: {WHAT[name]}")
                if self.connector(name):
                    ready.append(name)
                self.say("")
            if not ready:
                raise SetupError("listing-scout needs at least one of the two. Run this again when you want one.")
            self.say("[3/4] eBay price comparison (optional)")
            self.ebay()
            self.say("\n[4/4] Start the search page")
            self.start_page()
        except SetupError as err:
            self.say(f"\nStopped: {err}")
            return 1
        return 0

    # ------------------------------------------------------------ connectors

    def connector(self, name: str) -> bool:
        """Get one connector ready, downloading and setting it up if wanted. True if usable."""
        try:
            module = connectors.load(name, self.read())
        except connectors.ConnectorMissing:
            module = None
        if module is None:
            self.say(f"  Not found at {connectors.folder(name, self.read())}.\n  {NEEDS[name]}")
            if not self.confirm(f"  Use {WHAT[name]}?"):
                self.say("  Skipped; the page won't offer it. Run this again to add it later.")
                return False
            module = self.fetch(name)
            if module is None:
                return False
        self.say(f"  Found at {connectors.folder(name, self.read())}")
        if name == "muse":
            self.muse_setup(module)
        return True

    def fetch(self, name: str):
        """Download a connector, or take the folder it's in. Returns its module, or None if skipped."""
        while True:
            where = connectors.folder(name, self.read())
            choice = self.ask(f"  Download it into {where} [D], use a copy you already have elsewhere [E], "
                              "or skip [S]? ").strip().lower()[:1] or "d"
            if choice == "s":
                self.say("  Skipped.")
                return None
            if choice == "e":
                answer = self.ask(f"  Folder where {NAMES[name]} is: ").strip().strip('"')
                if answer:
                    self.update(**{connectors.CONNECTORS[name][0]: str(Path(answer).expanduser().resolve())})
            elif choice == "d":
                self.clone(name, where)
            else:
                continue
            try:
                return connectors.load(name, self.read())
            except connectors.ConnectorMissing as err:
                self.say(f"  Still not found: {err}")

    def repo_url(self, name: str) -> str:
        """Suggest the connector's URL from where listing-scout itself came from."""
        git = self.find_git()
        mine = self.output([git, "remote", "get-url", "origin"], self.root) if git else ""
        if mine and "listing-scout" in mine:
            return mine.replace("listing-scout", NAMES[name])
        return ""

    def clone(self, name: str, where: Path) -> None:
        if where.exists() and any(where.iterdir()):
            self.say(f"  {where} already exists and isn't empty, so it can't be downloaded there.\n"
                     f"  Move it aside, or choose [E] and give the folder that holds {NAMES[name]}.")
            return
        suggested = self.repo_url(name)
        hint = f" [{suggested}]" if suggested else ""
        url = self.ask(f"  Git URL of {NAMES[name]}{hint}: ").strip() or suggested
        if not url:
            self.say("  No URL given.")
            return
        git = self.find_git()
        if not git:
            self.say("  git isn't installed. Either install Git (https://git-scm.com/) or GitHub Desktop and\n"
                     "  run this again, or download it yourself with GitHub Desktop:\n"
                     f"    File > Clone repository > URL: {url}\n"
                     f"    Local path: {where}")
            self.ask("  Press Enter once it's downloaded. ")
            return
        self.say(f"  Downloading {url} ...\n  (If the repo is private, git asks you to sign in to GitHub.)")
        where.parent.mkdir(parents=True, exist_ok=True)
        if self.run([git, "clone", url, str(where)], where.parent) != 0:
            self.say("  The download didn't work (see above). Check the URL and your GitHub access, or\n"
                     "  clone it with GitHub Desktop (File > Clone repository) into that folder.")

    def muse_setup(self, module) -> None:
        """Make sure muse-connector has a working bridge; offer to run its wizard if not."""
        try:
            url, _ = module.load_config(None)
            self.say(f"  Set up, using {url}")
            return
        except Exception as err:  # mpbridge.BridgeError
            self.say(f"  Not set up yet ({err}).")
        wizard = connectors.folder("muse", self.read()) / "bridge" / "setup" / "wizard.py"
        if not wizard.is_file():
            self.say(f"  Its setup wizard isn't at {wizard}; follow muse-connector's README instead.")
            return
        if not self.confirm("  Run muse-connector's setup wizard now? You can stop it and resume later."):
            self.say(f"  Later, run:\n    python {wizard}\n  Until then the page offers Craigslist only.")
            return
        self.say("  ---- muse-connector setup wizard ----")
        code = self.run([sys.executable, str(wizard)], wizard.parents[2])
        self.say("  ---- back to listing-scout setup ----")
        try:
            url, _ = module.load_config(None)
        except Exception:
            self.say(f"  The wizard didn't finish. Run this setup again, or the wizard itself, to resume:\n"
                     f"    python {wizard}\n  Until then the page offers Craigslist only.")
            return
        if code == 0:
            self.say(f"  Marketplace is ready, using {url}")
        else:
            self.say(f"  The bridge is configured ({url}), but the wizard didn't finish. To finish:\n"
                     f"    python {wizard}")

    # ------------------------------------------------------------ eBay

    def ebay(self, ask_first: bool = True) -> None:
        cfg = self.read()
        if cfg.get("ebay_client_id") and cfg.get("ebay_client_secret"):
            if ask_first or not self.confirm("eBay keys are already in listing-scout.json. Replace them?",
                                             default=False):
                self.say("  eBay keys already set; keeping them. "
                         "(Replace them with: python scout/configure.py --ebay)")
                return

        old = self.keys_in_muse_connector()
        if old and self.confirm("  Found eBay keys in muse-connector's .mpbridge.json, where they used to live.\n"
                                "  Check them and copy them to listing-scout.json?"):
            self.say("  Checking the keys with eBay...")
            try:
                self.check_ebay(*old)
            except SetupError as err:
                self.say(f"  eBay didn't accept them ({err}); enter new ones below.")
            else:
                self.update(ebay_client_id=old[0], ebay_client_secret=old[1])
                self.say("  eBay keys work. Copied them to listing-scout.json (git-ignored).")
                return

        if ask_first:
            self.say("  For electronics, listing-scout can compare the asking price with the same product\n"
                     "  on eBay. It needs free eBay developer keys. Without them it still compares listings\n"
                     "  with the rest of your search.")
            if not self.confirm("  Add eBay keys now?", default=False):
                self.say("  Skipped. Add them any time with: python scout/configure.py --ebay")
                return

        self.say("""  To get the keys:
    1. Sign in at https://developer.ebay.com/ (make a free developer account if you need one).
    2. Under Application Keysets, create a Production keyset. eBay may first ask about
       marketplace account deletion notifications; listing-scout keeps no eBay user data, so
       you can choose the exemption (opt out).
    3. Copy its App ID (Client ID) and Cert ID (Client Secret).
""")
        while True:
            client_id = self.ask("  App ID (Client ID), or Enter to skip: ").strip()
            if not client_id:
                self.say("  Skipped. Add them any time with: python scout/configure.py --ebay")
                return
            client_secret = self.ask_secret("  Cert ID (Client Secret, not shown as you type): ").strip()
            self.say("  Checking the keys with eBay...")
            try:
                self.check_ebay(client_id, client_secret)
                break
            except SetupError as err:
                self.say(f"  eBay didn't accept them: {err}\n"
                         "  Check you copied the Production keys (not Sandbox), then try again.")
        self.update(ebay_client_id=client_id, ebay_client_secret=client_secret)
        self.say("  eBay keys work. Saved them in listing-scout.json (git-ignored).")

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

    # ------------------------------------------------------------ start

    def ocr_python(self) -> Path | None:
        """A Python with PaddleOCR, if one of the usual environments exists, for reading photo text."""
        scripts = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        for venv in (self.root / ".venv-ocr", connectors.folder("muse", self.read()) / "bridge" / ".venv-ocr"):
            if (venv / scripts).is_file():
                return venv / scripts
        return None

    def start_page(self) -> None:
        python = self.ocr_python()
        server = self.root / "scout" / "server.py"
        if python is None:
            self.say("  (Reading text in listing photos is optional and needs PaddleOCR; see the README.)")
        self.say(f"  Start it any time, from {self.root}, with:\n"
                 f"    {python or 'python'} {Path('scout') / 'server.py'}\n"
                 "  then open http://127.0.0.1:8765/")
        if not self.confirm("  Start it now?"):
            return
        self.say("  Starting. Open http://127.0.0.1:8765/ and press Ctrl+C here to stop it.")
        self.run([str(python or sys.executable), str(server)], self.root)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Set up listing-scout step by step.")
    p.add_argument("--ebay", action="store_true", help="only add or replace the eBay keys (optional)")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return Configure().main(ebay_only=args.ebay)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Run this again to pick up where you left off.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
