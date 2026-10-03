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
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto"})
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

    def test_opencode_defers_marking_until_delivered(self):
        with tempfile.TemporaryDirectory() as root:
            run = lambda *a: subprocess.run(["git", "-C", root] + list(a),
                                            check=True, capture_output=True)
            run("init", "-q")
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto"})
            calls = []
            orig = sg.run_judge
            sg.run_judge = lambda *a: (calls.append(1), {"ok": True, "verdict": "BLOCK: bug"})[1]
            try:
                sg.hook({"cwd": root, "host": "opencode"})
                sg.hook({"cwd": root, "host": "opencode"})  # not delivered -> retried
            finally:
                sg.run_judge = orig
            self.assertEqual(len(calls), 2)
            self.assertIsNone(sg._load(path).get("last_fingerprint"))
            subprocess.run([sys.executable, sg.__file__, "--mark-reviewed", "abc"],
                           cwd=root, check=True, capture_output=True)
            self.assertEqual(sg._load(path)["last_fingerprint"], "abc")

    def test_linked_worktree_follows_main_settings_with_own_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wt = os.path.join(tmp, "main"), os.path.join(tmp, "wt")
            os.mkdir(root)
            run = lambda *a: subprocess.run(["git", "-C", root] + list(a),
                                            check=True, capture_output=True)
            gate = lambda cwd, flag: subprocess.run(
                [sys.executable, sg.__file__, flag], cwd=cwd, check=True, capture_output=True)
            run("init", "-q")
            run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i",
                "--allow-empty")
            run("worktree", "add", "-q", wt)
            with open(os.path.join(wt, "a.txt"), "w") as fh:
                fh.write("1\n")
            calls = []
            orig = sg.run_judge
            sg.run_judge = lambda *a: (calls.append(1), {"ok": True, "verdict": "ALLOW: ok"})[1]
            try:
                sg.hook({"cwd": wt})                 # not enabled anywhere
                self.assertEqual(len(calls), 0)
                gate(root, "--enable")
                sg.hook({"cwd": wt})                 # main's --enable covers the worktree
                sg.hook({"cwd": wt})                 # same tree: reviewed once
                self.assertEqual(len(calls), 1)
                _, main_path, _ = sg._repo(root)
                self.assertIsNone(sg._load(main_path)["last_fingerprint"])  # state stays local
                with open(os.path.join(wt, "a.txt"), "w") as fh:
                    fh.write("2\n")
                gate(wt, "--disable")                # from a worktree: repo-wide
                sg.hook({"cwd": wt})
                sg.hook({"cwd": root})
                self.assertEqual(len(calls), 1)
            finally:
                sg.run_judge = orig

    def test_headless_judges_are_never_gated(self):
        calls = []
        orig = sg.run_judge
        sg.run_judge = lambda *a: calls.append(1)
        os.environ["AI_REVIEW_JUDGE"] = "1"
        try:
            sg.hook({"cwd": os.getcwd()})
        finally:
            del os.environ["AI_REVIEW_JUDGE"]
            sg.run_judge = orig
        self.assertEqual(calls, [])


class JudgeCli(unittest.TestCase):
    def test_auto_picks_other_family_per_host(self):
        auto = {"cli": "auto"}
        self.assertEqual(sg.judge_cli(auto, {}), "codex")                 # Claude Code
        self.assertEqual(sg.judge_cli(auto, {"turn_id": "t"}), "claude")  # Codex
        self.assertEqual(sg.judge_cli(auto, {"host": "opencode"}), "codex")
        self.assertEqual(sg.judge_cli({"cli": "opencode"}, {"turn_id": "t"}), "opencode")


if __name__ == "__main__":
    unittest.main()
