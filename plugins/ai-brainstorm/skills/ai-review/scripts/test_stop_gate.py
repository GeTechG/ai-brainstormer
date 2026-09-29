#!/usr/bin/env python3
"""Tests for stop_gate.py answer parsing and tree fingerprinting.

Standard library only (unittest). Run:  python3 test_stop_gate.py
"""

import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import stop_gate as sg  # noqa: E402


class ParseAnswer(unittest.TestCase):
    def test_allow(self):
        self.assertEqual(sg.parse_answer("ALLOW: no edits\nmore"), ("allow", "no edits"))

    def test_block_keeps_issue_lines(self):
        decision, reason = sg.parse_answer("BLOCK: bug\na.py:2 - wrong; fix it")
        self.assertEqual(decision, "block")
        self.assertIn("a.py:2", reason)

    def test_unexpected(self):
        self.assertEqual(sg.parse_answer("Looks fine")[0], None)
        self.assertEqual(sg.parse_answer("")[0], None)


class Fingerprint(unittest.TestCase):
    def test_changes_with_tracked_and_untracked_edits(self):
        with tempfile.TemporaryDirectory() as root:
            run = lambda *a: subprocess.run(["git", "-C", root] + list(a),
                                            check=True, capture_output=True)
            run("init", "-q")
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            run("add", ".")
            run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i")
            clean = sg.fingerprint(root)
            self.assertEqual(clean, sg.fingerprint(root))
            with open(os.path.join(root, "new.txt"), "w") as fh:
                fh.write("x\n")
            untracked = sg.fingerprint(root)
            self.assertNotEqual(clean, untracked)
            with open(os.path.join(root, "new.txt"), "w") as fh:
                fh.write("y\n")  # same status line, different content
            self.assertNotEqual(untracked, sg.fingerprint(root))


class HookState(unittest.TestCase):
    def test_failed_review_is_retried_valid_one_is_not(self):
        with tempfile.TemporaryDirectory() as root:
            run = lambda *a: subprocess.run(["git", "-C", root] + list(a),
                                            check=True, capture_output=True)
            run("init", "-q")
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "codex"})
            calls = []
            answers = [{"ok": False, "error": "boom"},
                       {"ok": True, "verdict": "ALLOW: fine"}]
            orig = sg.run_judge
            sg.run_judge = lambda *a: (calls.append(1), answers[len(calls) - 1])[1]
            try:
                for _ in range(3):
                    sg.hook({"cwd": root})
            finally:
                sg.run_judge = orig
            self.assertEqual(len(calls), 2)  # failure retried, ALLOW remembered
            cfg = sg._load(path)
            self.assertEqual(cfg["last_fingerprint"], sg.fingerprint(root))
            self.assertNotIn("in_flight", cfg)


if __name__ == "__main__":
    unittest.main()
