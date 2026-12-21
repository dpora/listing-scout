"""Tests for scout/configure.py, with scripted answers, a stand-in for git and the
muse-connector wizard, and no network."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scout"))

import configure  # noqa: E402
import connectors  # noqa: E402

ORIGIN = "https://github.com/someone/listing-scout.git"


class Script:
    """Answers questions in order; fails the test if asked more than it was given."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked: list[str] = []

    def __call__(self, question: str) -> str:
        self.asked.append(question)
        if not self.answers:
            raise AssertionError(f"unexpected question: {question}")
        return self.answers.pop(0)


class FakeConnector:
    """Stands in for mpbridge / cl_scan: present when its folder has a marker file."""

    def __init__(self, base: Path):
        self.base = base

    def load_config(self, _path):
        cfg = self.base / ".mpbridge.json"
        if not cfg.is_file():
            raise RuntimeError("no bridge config")
        return json.loads(cfg.read_text())["url"], "key"


def fake_load(name, cfg):
    base = connectors.folder(name, cfg)
    if not (base / "marker").is_file():
        raise connectors.ConnectorMissing(f"nothing in {base}")
    return FakeConnector(base)


def make_checkout(where: Path, muse_ready=False):
    (where / "bridge" / "setup").mkdir(parents=True)
    (where / "marker").write_text("x")
    (where / "bridge" / "setup" / "wizard.py").write_text("")
    if muse_ready:
        (where / ".mpbridge.json").write_text(json.dumps({"url": "https://mp-bridge.x.workers.dev"}))


class ConfigureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "repos" / "listing-scout"
        self.root.mkdir(parents=True)
        self.config = self.root / "listing-scout.json"
        self.said: list[str] = []
        self.checked: list[tuple] = []
        self.bad_keys: set[str] = set()
        self.commands: list[list[str]] = []
        self.on_run = {}  # first word of a command's purpose -> what it does
        self.git = "git"
        for name, entry in connectors.CONNECTORS.items():
            patched = (entry[0], self.root.parent / configure.NAMES[name], *entry[2:])
            p = mock.patch.dict(connectors.CONNECTORS, {name: patched})
            p.start()
            self.addCleanup(p.stop)
        for target, value in ((connectors, ("load", fake_load)), (Path, ("home", lambda: self.tmp / "home"))):
            p = mock.patch.object(target, value[0], value[1])
            p.start()
            self.addCleanup(p.stop)

    def check(self, client_id, secret):
        self.checked.append((client_id, secret))
        if client_id in self.bad_keys:
            raise configure.SetupError("invalid_client")

    def fake_run(self, argv, cwd):
        self.commands.append(argv)
        if argv[1:2] == ["clone"]:
            return self.on_run.get("clone", lambda a: 0)(argv)
        if argv[-1].endswith("wizard.py"):
            return self.on_run.get("wizard", lambda a: 0)(argv)
        return 0

    def make(self, script: Script) -> configure.Configure:
        return configure.Configure(self.config, ask=script, ask_secret=script, say=self.said.append,
                                   check_ebay=self.check, run=self.fake_run, root=self.root,
                                   output=lambda argv, cwd: ORIGIN, git=lambda: self.git)

    def text(self) -> str:
        return "\n".join(self.said)

    def saved(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8")) if self.config.exists() else {}

    def folder(self, name: str) -> Path:
        return self.root.parent / configure.NAMES[name]

    # ------------------------------------------------------------ connectors

    def test_skipping_both_stops(self):
        self.assertEqual(self.make(Script("n", "n")).main(), 1)
        self.assertIn("needs at least one", self.text())
        self.assertEqual(self.commands, [])

    def test_downloads_craigslist_next_to_listing_scout(self):
        cl = self.folder("craigslist")
        self.on_run["clone"] = lambda argv: make_checkout(cl) or 0
        # muse: no / craigslist: yes, download, default URL / eBay: no / start: no
        self.assertEqual(self.make(Script("n", "y", "", "", "n", "n")).main(), 0, self.text())
        self.assertEqual(self.commands, [["git", "clone", "https://github.com/someone/craigslist-connector.git",
                                          str(cl)]])
        self.assertIn(f"Found at {cl}", self.text())
        self.assertEqual(self.saved(), {})   # the default place needs no setting

    def test_failed_download_can_be_skipped(self):
        self.on_run["clone"] = lambda argv: 128
        self.assertEqual(self.make(Script("n", "y", "d", "https://example.com/cl.git", "s")).main(), 1)
        self.assertIn("didn't work", self.text())
        self.assertEqual(self.commands[0][2], "https://example.com/cl.git")

    def test_existing_copy_elsewhere_is_saved(self):
        elsewhere = self.tmp / "code" / "cl"
        make_checkout(elsewhere)
        self.assertEqual(self.make(Script("n", "y", "e", f'"{elsewhere}"', "n", "n")).main(), 0, self.text())
        self.assertEqual(self.saved(), {"craigslist_connector": str(elsewhere.resolve())})
        self.assertEqual(self.commands, [])

    def test_wont_clone_over_a_folder_in_the_way(self):
        cl = self.folder("craigslist")
        cl.mkdir()
        (cl / "something").write_text("x")
        self.make(Script("d", "s")).fetch("craigslist")
        self.assertIn("isn't empty", self.text())
        self.assertEqual(self.commands, [])

    def test_without_git_explains_github_desktop(self):
        self.git = None
        self.make(Script("d", "https://example.com/cl.git", "", "s")).fetch("craigslist")
        self.assertIn("File > Clone repository", self.text())
        self.assertEqual(self.commands, [])

    def test_downloads_muse_then_runs_its_wizard(self):
        muse = self.folder("muse")
        self.on_run["clone"] = lambda argv: make_checkout(muse) or 0
        self.on_run["wizard"] = lambda argv: (muse / ".mpbridge.json").write_text(
            json.dumps({"url": "https://mp-bridge.you.workers.dev"})) and 0
        make_checkout(self.folder("craigslist"))
        # muse: yes, download, default URL, run wizard / eBay: no / start: no
        self.assertEqual(self.make(Script("y", "", "", "y", "n", "n")).main(), 0, self.text())
        self.assertEqual(self.commands[1], [sys.executable, str(muse / "bridge" / "setup" / "wizard.py")])
        self.assertIn("Marketplace is ready, using https://mp-bridge.you.workers.dev", self.text())

    def test_unfinished_wizard_says_how_to_resume(self):
        make_checkout(self.folder("muse"))
        make_checkout(self.folder("craigslist"))
        self.on_run["wizard"] = lambda argv: 130
        self.assertEqual(self.make(Script("y", "n", "n")).main(), 0)
        self.assertIn("didn't finish", self.text())
        self.assertIn("Craigslist only", self.text())

    def test_set_up_connectors_ask_nothing(self):
        make_checkout(self.folder("muse"), muse_ready=True)
        make_checkout(self.folder("craigslist"))
        script = Script("n", "n")  # only eBay and start
        self.assertEqual(self.make(script).main(), 0, self.text())
        self.assertIn("Set up, using https://mp-bridge.x.workers.dev", self.text())
        self.assertEqual(len(script.asked), 2)

    def test_starts_the_page_with_the_ocr_python_when_there_is_one(self):
        make_checkout(self.folder("craigslist"))
        venv = self.root / ".venv-ocr" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        venv.parent.mkdir(parents=True)
        venv.write_text("")
        self.assertEqual(self.make(Script("n", "n", "y")).main(), 0, self.text())
        self.assertEqual(self.commands[-1], [str(venv), str(self.root / "scout" / "server.py")])

    # ------------------------------------------------------------ eBay

    def test_ebay_keys_checked_then_saved(self):
        self.bad_keys = {"wrong-id"}
        self.make(Script("y", "wrong-id", "s1", "right-id", "s2")).ebay()
        self.assertEqual(self.checked, [("wrong-id", "s1"), ("right-id", "s2")])
        self.assertEqual(self.saved(), {"ebay_client_id": "right-id", "ebay_client_secret": "s2"})

    def test_ebay_is_optional(self):
        self.make(Script("n")).ebay()
        self.assertEqual((self.checked, self.saved()), ([], {}))

    def test_keeps_existing_keys_unless_asked(self):
        self.config.write_text(json.dumps({"ebay_client_id": "a", "ebay_client_secret": "b"}), encoding="utf-8")
        self.make(Script()).ebay()
        self.assertEqual(self.make(Script("n")).main(ebay_only=True), 0)   # --ebay, decline to replace
        self.assertEqual(self.saved(), {"ebay_client_id": "a", "ebay_client_secret": "b"})
        self.assertEqual(self.checked, [])

    def test_copies_keys_left_in_muse_connector(self):
        muse = self.folder("muse")
        muse.mkdir()
        (muse / ".mpbridge.json").write_text(json.dumps({"url": "https://x", "client_key": "k" * 40,
                                                          "ebay_client_id": "old-id",
                                                          "ebay_client_secret": "old-secret"}), encoding="utf-8")
        self.make(Script("y")).ebay()
        self.assertEqual(self.checked, [("old-id", "old-secret")])
        # Only the eBay keys move; the bridge key stays where it was.
        self.assertEqual(self.saved(), {"ebay_client_id": "old-id", "ebay_client_secret": "old-secret"})


if __name__ == "__main__":
    unittest.main()
