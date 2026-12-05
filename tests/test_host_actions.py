#!/usr/bin/env python3
"""Tests for the host-action runner in `gent`. Run: python3 tests/test_host_actions.py

The box writes the spool, so most of these plant something hostile in it."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

GENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gent")
loader = importlib.machinery.SourceFileLoader("gent", GENT)
gent = importlib.util.module_from_spec(importlib.util.spec_from_loader("gent", loader))
loader.exec_module(gent)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.outside = self.tmp / "outside"
        self.repo.mkdir()
        self.outside.mkdir()
        self.fleet = {"state_root": self.tmp / "state"}
        self.cfg = {"abs_path": self.repo, "host_actions": {
            "spool": "var/spool", "actions": {"hello": ["echo", "hi"]}}}
        self.spool = self.repo / "var" / "spool"
        gent.host_actions_spool(self.fleet, "demo", self.cfg)

    def ask(self, rid="r1", action="hello"):
        (self.spool / "requests" / f"{rid}.json").write_text(json.dumps({"action": action}))

    def run_actions(self):
        return gent.run_host_actions(self.fleet, "demo", self.cfg, verbose=False)

    def result(self, rid="r1"):
        return json.loads((self.spool / "results" / f"{rid}.json").read_text())


class Works(Base):
    def test_a_named_action_runs_and_is_answered(self):
        self.ask()
        self.run_actions()
        self.assertEqual(self.result()["state"], "done")
        self.assertEqual(self.result()["output"], "hi")
        self.assertEqual(os.listdir(self.spool / "requests"), [])

    def test_the_default_spool(self):
        del self.cfg["host_actions"]["spool"]
        spool = gent.host_actions_spool(self.fleet, "demo", self.cfg)
        (spool / "requests" / "r1.json").write_text('{"action": "hello"}')
        self.assertEqual(self.run_actions()[0]["state"], "done")


class Hostile(Base):
    def test_a_link_where_the_temporary_result_goes(self):
        victim = self.outside / "victim"
        victim.write_text("keep me")
        os.symlink(victim, self.spool / "results" / ".r1.tmp")
        self.ask()
        self.run_actions()
        self.assertEqual(victim.read_text(), "keep me")
        self.assertEqual(self.result()["state"], "done")

    def test_a_results_directory_that_is_a_link(self):
        old = self.outside / "old.json"
        old.write_text("{}")
        os.utime(old, (0, 0))
        os.rmdir(self.spool / "results")
        os.symlink(self.outside, self.spool / "results")
        self.ask()
        self.assertEqual(self.run_actions(), [])
        self.assertEqual(os.listdir(self.outside), ["old.json"])

    def test_a_parent_that_is_a_link(self):
        os.rename(self.repo / "var", self.tmp / "moved")
        os.symlink(self.outside, self.repo / "var")
        self.assertEqual(self.run_actions(), [])
        self.assertEqual(os.listdir(self.outside), [])

    def test_a_request_that_is_a_link_is_not_read(self):
        secret = self.outside / "secret.json"
        secret.write_text('{"action": "hello", "why": "token"}')
        os.symlink(secret, self.spool / "requests" / "r1.json")
        self.run_actions()
        self.assertEqual(self.result()["state"], "refused")
        self.assertNotIn("token", json.dumps(self.result()))
        self.assertTrue(secret.exists())

    def test_a_fifo_does_not_hang_the_runner(self):
        os.mkfifo(self.spool / "requests" / "r1.json")
        started = time.time()
        self.run_actions()
        self.assertLess(time.time() - started, 5)
        self.assertEqual(self.result()["state"], "refused")

    def test_a_directory_posing_as_a_result_does_not_stop_the_others(self):
        (self.spool / "results" / "r1.json").mkdir()
        self.ask("r1")
        self.ask("r2")
        self.run_actions()
        self.assertEqual(self.result("r2")["action"], "hello")


if __name__ == "__main__":
    unittest.main()
