"""Tests for scout/configure.py, with scripted answers and no network."""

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


class ConfigureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.config = self.tmp / "listing-scout.json"
        self.said: list[str] = []
        self.checked: list[tuple] = []
        self.bad_keys: set[str] = set()
        # Nothing next to the repo unless a test says so; no ~/.mpbridge.json either.
        for name, entry in connectors.CONNECTORS.items():
            patched = (entry[0], self.tmp / "missing" / name, *entry[2:])
            p = mock.patch.dict(connectors.CONNECTORS, {name: patched})
            p.start()
            self.addCleanup(p.stop)
        home = mock.patch.object(Path, "home", return_value=self.tmp / "home")
        home.start()
        self.addCleanup(home.stop)

    def check(self, client_id, secret):
        self.checked.append((client_id, secret))
        if client_id in self.bad_keys:
            raise configure.SetupError("invalid_client")

    def run_it(self, script: Script, ebay_only=False) -> int:
        c = configure.Configure(self.config, ask=script, ask_secret=script, say=self.said.append,
                                check_ebay=self.check)
        return c.main(ebay_only=ebay_only)

    def saved(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8")) if self.config.exists() else {}

    def make_craigslist(self, where: Path) -> Path:
        where.mkdir(parents=True)
        (where / "cl_scan.py").write_text("def run_search(search):\n    return {}\n", encoding="utf-8")
        return where

    def test_no_connectors_stops(self):
        script = Script("", "")
        self.assertEqual(self.run_it(script), 1)
        self.assertIn("needs at least one connector", self.said[-1])
        self.assertEqual(self.saved(), {})

    def test_asks_for_a_connector_folder_and_saves_it(self):
        cl = self.make_craigslist(self.tmp / "elsewhere" / "cl")
        sys.modules.pop("cl_scan", None)
        self.addCleanup(sys.modules.pop, "cl_scan", None)
        script = Script("", f'"{cl}"', "n")   # skip muse; give Craigslist's folder; no eBay
        self.assertEqual(self.run_it(script), 0)
        self.assertEqual(self.saved(), {"craigslist_connector": str(cl.resolve())})
        self.assertTrue(any("craigslist-connector (Craigslist): found" in s for s in self.said))

    def test_ebay_keys_checked_then_saved(self):
        self.bad_keys = {"wrong-id"}
        script = Script("y", "wrong-id", "s1", "right-id", "s2")
        c = configure.Configure(self.config, ask=script, ask_secret=script, say=self.said.append,
                                check_ebay=self.check)
        c.ebay()
        self.assertEqual(self.checked, [("wrong-id", "s1"), ("right-id", "s2")])
        self.assertEqual(self.saved(), {"ebay_client_id": "right-id", "ebay_client_secret": "s2"})

    def test_ebay_is_optional(self):
        c = configure.Configure(self.config, ask=Script("n"), say=self.said.append, check_ebay=self.check)
        c.ebay()
        self.assertEqual((self.checked, self.saved()), ([], {}))

    def test_keeps_existing_keys_unless_asked(self):
        self.config.write_text(json.dumps({"ebay_client_id": "a", "ebay_client_secret": "b"}), encoding="utf-8")
        configure.Configure(self.config, ask=Script(), say=self.said.append, check_ebay=self.check).ebay()
        self.assertEqual(self.run_it(Script("n"), ebay_only=True), 0)   # --ebay, decline to replace
        self.assertEqual(self.saved(), {"ebay_client_id": "a", "ebay_client_secret": "b"})
        self.assertEqual(self.checked, [])

    def test_copies_keys_left_in_muse_connector(self):
        muse = self.tmp / "missing" / "muse"
        muse.mkdir(parents=True)
        (muse / ".mpbridge.json").write_text(json.dumps({"url": "https://x", "client_key": "k" * 40,
                                                          "ebay_client_id": "old-id",
                                                          "ebay_client_secret": "old-secret"}), encoding="utf-8")
        c = configure.Configure(self.config, ask=Script("y"), say=self.said.append, check_ebay=self.check)
        c.ebay()
        self.assertEqual(self.checked, [("old-id", "old-secret")])
        self.assertEqual(self.saved(), {"ebay_client_id": "old-id", "ebay_client_secret": "old-secret"})
        # Only the eBay keys move; the bridge key stays where it was.
        self.assertNotIn("client_key", self.saved())


if __name__ == "__main__":
    unittest.main()
