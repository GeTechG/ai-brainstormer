#!/usr/bin/env python3
"""Tests for stop_gate.py answer parsing and tree fingerprinting.

Standard library only (unittest). Run:  python3 test_stop_gate.py
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import stop_gate as sg  # noqa: E402


class ParseAnswer(unittest.TestCase):
    def test_allow(self):
        self.assertEqual(sg.parse_answer("ALLOW: no edits\nmore"), ("allow", "no edits"))

    def test_block_keeps_issue_lines(self):
        decision, reason = sg.parse_answer("BLOCK: bug\na.py:2 - wrong; fix it")
        self.assertEqual(decision, "block")
        self.assertIn("a.py:2", reason)

    def test_empty_decisions_or_unavailable_input_are_not_reviews(self):
        for answer in ("ALLOW:", "BLOCK: ", "ERROR: missing base"):
            self.assertIsNone(sg.parse_answer(answer)[0])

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
    def test_explicit_decision_yields_without_blocking_stop_or_launching_judge(self):
        import review_work as rw
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "init", "-q", root], check=True)
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "claude"})
            state = rw.initial()
            state.update(total=20, policy=rw.DEFAULTS, key="test", max_rounds=10)
            rw.location(root, "task").write_text(json.dumps(state))
            buf = io.StringIO()
            with patch.object(sg, "run_judge") as judge, redirect_stdout(buf):
                sg.hook(dict(host="codex", cwd=root, work_id="task"))
            judge.assert_not_called()
            self.assertIn("decide", json.loads(buf.getvalue())["systemMessage"])
            self.assertNotIn("decision", json.loads(buf.getvalue()))
            self.assertIsNone(rw.stop_reason(root, "other"))

    def test_explicit_limit_yields_until_owner_extends_budget(self):
        import review_work as rw
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "init", "-q", root], check=True)
            state = rw.initial()
            state.pop("extensions")  # verify compatibility with pre-extension v1 journals
            state.update(total=10, policy=dict(review_at=10, block_at=20, max_total=10),
                         key="test", max_rounds=10)
            rw.location(root, "task").write_text(json.dumps(state))
            self.assertIn("limit", rw.stop_reason(root, "task"))
            rw.extend(state, dict(ticket=rw.budget_request(state), max_total=15,
                                  authorization="owner-ext", reason="continue review"))
            rw.location(root, "task").write_text(json.dumps(state))
            self.assertIn("decide", rw.stop_reason(root, "task"))

    def test_block_delivers_fix_guidance_to_respondent_on_each_host(self):
        issue = "job.py:8 - two terminal events notify twice"
        verdict = {"ok": True, "verdict": "BLOCK: duplicate notification\n" + issue}
        for host in ("codex", "claude", "agy", "opencode"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as root:
                subprocess.run(["git", "init", "-q", root], check=True, capture_output=True)
                with open(os.path.join(root, "job.py"), "w") as fh:
                    fh.write("changed")
                _, path, _ = sg._repo(root)
                sg._save(path, {"enabled": True, "cli": "claude"})
                buf = io.StringIO()
                with patch.object(sg.rr, "run_claude", return_value=verdict) as judge, \
                        redirect_stdout(buf):
                    sg.hook({"cwd": root, "host": host, "last_assistant_message": "Finished."})

                judge.assert_called_once()
                agent, _, prompt, _ = judge.call_args.args
                self.assertTrue(agent["read_only"])
                self.assertIsNone(agent["session_id"])
                self.assertIn("Finished.", prompt)
                self.assertIn("root cause", prompt)
                self.assertIn("invariant", prompt)
                out = json.loads(buf.getvalue())
                self.assertEqual(out["decision"], "continue" if host == "agy" else "block")
                self.assertIn(issue, out["reason"])
                self.assertIn(sg.BLOCK_GUIDANCE, out["reason"])
                self.assertNotIn(sg.BLOCK_GUIDANCE, prompt)

    def test_stop_review_limit_ends_continuation_and_resets_on_new_turn(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as root:
                subprocess.run(["git", "init", "-q", root], check=True, capture_output=True)
                _, path, _ = sg._repo(root)
                sg._save(path, {"enabled": True, "cli": "auto"})
                event = {"cwd": root, "session_id": "session-1"}
                if host == "codex":
                    event["turn_id"] = "turn-1"

                def stop(edit, continued):
                    with open(os.path.join(root, "a.txt"), "w") as fh:
                        fh.write(edit)
                    output = io.StringIO()
                    with redirect_stdout(output):
                        sg.hook(dict(event, stop_hook_active=continued))
                    return json.loads(output.getvalue() or "{}")

                verdict = {"ok": True, "verdict": "BLOCK: needs a fix\na.txt:1 - example finding"}
                with patch.object(sg, "run_judge", return_value=verdict) as judge:
                    self.assertEqual(stop("first edit", False)["decision"], "block")
                    self.assertEqual(stop("second edit", True)["decision"], "block")
                    final = stop("third edit", True)
                    self.assertNotIn("decision", final)
                    self.assertIn("a.txt:1 - example finding", final["systemMessage"])
                    self.assertEqual(stop("later edit from another hook", True), {})
                    self.assertEqual(judge.call_count, 3)
                    self.assertEqual(stop("first edit next turn", False)["decision"], "block")
                    self.assertEqual(judge.call_count, 4)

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
        self.assertEqual(sg.judge_cli(auto, {"conversationId": "c1", "hookEventName": "Stop"}), "codex")
        self.assertEqual(sg.judge_cli({"cli": "agy"}, {"turn_id": "t"}), "agy")
        self.assertEqual(sg.judge_cli({"cli": "antigravity"}, {}), "agy")

    def test_opencode_rejected_as_judge_cli(self):
        proc = subprocess.run(
            [sys.executable, sg.__file__, "--enable", "--cli", "opencode"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        with patch.object(sg.rr, "run_opencode") as run_opencode, \
                patch.object(sg.rr, "run_codex") as run_codex:
            res = sg.run_judge("/tmp", {"cli": "opencode"}, "done")
        self.assertFalse(res["ok"])
        self.assertIn("unsupported judge cli", res["error"])
        run_opencode.assert_not_called()
        run_codex.assert_not_called()

    def test_judge_candidates_cross_model_first_then_same_family(self):
        all_installed = lambda c: f"/usr/bin/{c}"
        auto = {"cli": "auto"}
        self.assertEqual(
            sg.judge_candidates(auto, {}, which=all_installed),
            [("codex", False), ("agy", False), ("claude", True)],
        )
        self.assertEqual(
            sg.judge_candidates(auto, {"turn_id": "t"}, which=all_installed),
            [("claude", False), ("agy", False), ("codex", True)],
        )
        self.assertEqual(
            sg.judge_candidates(auto, {"conversationId": "c1", "hookEventName": "Stop"}, which=all_installed),
            [("codex", False), ("claude", False), ("agy", True)],
        )
        self.assertEqual(
            sg.judge_candidates(auto, {"host": "opencode"}, which=all_installed),
            [("codex", False), ("claude", False), ("agy", False)],
        )
        # Only same-family CLI installed
        only_claude = lambda c: "/usr/bin/claude" if c == "claude" else None
        self.assertEqual(
            sg.judge_candidates(auto, {}, which=only_claude),
            [("claude", True)],
        )
        # None installed: keeps primary default so failure reports clearly
        self.assertEqual(
            sg.judge_candidates(auto, {}, which=lambda c: None),
            [("codex", False)],
        )
        # Explicit --cli does not build a fallback chain
        self.assertEqual(
            sg.judge_candidates({"cli": "codex"}, {}, which=all_installed),
            [("codex", False)],
        )

    def test_same_family_auto_fallback_picks_strongest_defaults(self):
        auto = {"cli": "auto", "model": None, "effort": None}
        claude_fb = sg._judge_run_cfg(auto, "claude", same_family=True)
        self.assertEqual(claude_fb["model"], "opus")
        self.assertEqual(claude_fb["effort"], "high")
        codex_fb = sg._judge_run_cfg(auto, "codex", same_family=True)
        self.assertIsNone(codex_fb["model"])
        self.assertEqual(codex_fb["effort"], "high")
        agy_fb = sg._judge_run_cfg(auto, "agy", same_family=True)
        self.assertIsNone(agy_fb["model"])
        self.assertEqual(agy_fb["effort"], "high")
        # Explicit user model/effort are respected
        custom = {"cli": "auto", "model": "custom-model", "effort": "max"}
        custom_fb = sg._judge_run_cfg(custom, "claude", same_family=True)
        self.assertEqual(custom_fb["model"], "custom-model")
        self.assertEqual(custom_fb["effort"], "max")
        # Cross-model run and explicit --cli keep defaults untouched
        cross = sg._judge_run_cfg(auto, "claude", same_family=False)
        self.assertIsNone(cross["model"])
        self.assertIsNone(cross["effort"])
        explicit = sg._judge_run_cfg({"cli": "claude", "model": None, "effort": None},
                                     "claude", same_family=True)
        self.assertIsNone(explicit["model"])
        self.assertIsNone(explicit["effort"])

    def test_hook_falls_back_to_same_family_with_strongest_model(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "-C", root, "init", "-q"], check=True, capture_output=True)
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto", "model": None, "effort": None})
            seen = []

            def fake_judge(r, cfg, msg):
                seen.append((cfg["cli"], cfg.get("model"), cfg.get("effort")))
                if cfg["cli"] == "codex":
                    return {"ok": False, "error": "codex login required (401 unauthorized)"}
                if cfg["cli"] == "agy":
                    return {"ok": False, "error": "503 service unavailable"}
                return {"ok": True, "verdict": "BLOCK: real bug\na.txt:1 - fix it"}

            buf = io.StringIO()
            with patch.object(sg.shutil, "which", side_effect=lambda c: f"/usr/bin/{c}"), \
                    patch.object(sg, "run_judge", side_effect=fake_judge), \
                    redirect_stdout(buf):
                sg.hook({"cwd": root})  # host = claude

            self.assertEqual(seen, [
                ("codex", None, None),
                ("agy", None, None),
                ("claude", "opus", "high"),
            ])
            out = json.loads(buf.getvalue().strip())
            self.assertEqual(out["decision"], "block")
            self.assertIn("claude, same-family fallback", out["reason"])

    def test_hook_does_not_fallback_on_timeout(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "-C", root, "init", "-q"], check=True, capture_output=True)
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto"})
            seen = []

            def fake_judge(r, cfg, msg):
                seen.append(cfg["cli"])
                return {"ok": False, "timed_out": True, "error": "timed out after 840s"}

            buf = io.StringIO()
            with patch.object(sg.shutil, "which", side_effect=lambda c: f"/usr/bin/{c}"), \
                    patch.object(sg, "run_judge", side_effect=fake_judge), \
                    redirect_stdout(buf):
                sg.hook({"cwd": root})

            self.assertEqual(seen, ["codex"])
            out = json.loads(buf.getvalue().strip())
            self.assertIn("timed out", out["systemMessage"])

    def test_run_judge_file_not_found_returns_unavailable_error(self):
        with patch.object(sg.rr, "run_claude", side_effect=FileNotFoundError("claude")):
            res = sg.run_judge("/tmp", {"cli": "claude"}, "done")
        self.assertFalse(res["ok"])
        self.assertTrue(sg._is_provider_unavailable(res))


class AntigravityHook(unittest.TestCase):
    def test_block_emits_continue_and_allow_emits_empty_object(self):
        with tempfile.TemporaryDirectory() as root:
            run = lambda *a: subprocess.run(["git", "-C", root] + list(a),
                                            check=True, capture_output=True)
            run("init", "-q")
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto"})
            orig = sg.run_judge
            try:
                sg.run_judge = lambda *a: {"ok": True, "verdict": "BLOCK: missing check"}
                buf = io.StringIO()
                with redirect_stdout(buf):
                    sg.hook({"conversationId": "c1", "hookEventName": "Stop",
                             "terminationReason": "NO_TOOL_CALL",
                             "workspacePaths": [root]})
                out = json.loads(buf.getvalue().strip())
                self.assertEqual(out["decision"], "continue")
                self.assertIn("missing check", out["reason"])

                # Same tree: already reviewed -> emits {} without re-running judge
                buf = io.StringIO()
                with redirect_stdout(buf):
                    sg.hook({"conversationId": "c1", "hookEventName": "Stop",
                             "terminationReason": "NO_TOOL_CALL", "cwd": root})
                self.assertEqual(json.loads(buf.getvalue().strip()), {})

                # Modify tree and return ALLOW -> emits {}
                with open(os.path.join(root, "a.txt"), "w") as fh:
                    fh.write("2\n")
                sg.run_judge = lambda *a: {"ok": True, "verdict": "ALLOW: clean"}
                buf = io.StringIO()
                with redirect_stdout(buf):
                    sg.hook({"conversationId": "c1", "hookEventName": "Stop",
                             "terminationReason": "NO_TOOL_CALL", "cwd": root})
                self.assertEqual(json.loads(buf.getvalue().strip()), {})
            finally:
                sg.run_judge = orig

    def test_non_normal_termination_skips_judge(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "-C", root, "init", "-q"], check=True, capture_output=True)
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto"})
            calls = []
            orig = sg.run_judge
            sg.run_judge = lambda *a: calls.append(1)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    sg.hook({"conversationId": "c1", "hookEventName": "Stop",
                             "terminationReason": "USER_CANCELED", "cwd": root})
                self.assertEqual(calls, [])
                self.assertEqual(json.loads(buf.getvalue().strip()), {})
            finally:
                sg.run_judge = orig

    def test_fail_open_warning_goes_to_stderr_not_stdout(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "-C", root, "init", "-q"], check=True, capture_output=True)
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("1\n")
            _, path, _ = sg._repo(root)
            sg._save(path, {"enabled": True, "cli": "auto"})
            orig = sg.run_judge
            sg.run_judge = lambda *a: {"ok": False, "error": "cli failed"}
            try:
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    sg.hook({"conversationId": "c1", "hookEventName": "Stop",
                             "terminationReason": "NO_TOOL_CALL", "cwd": root})
                self.assertEqual(json.loads(out_buf.getvalue().strip()), {})
                self.assertIn("cli failed", err_buf.getvalue())
            finally:
                sg.run_judge = orig

    def test_run_judge_dispatches_to_run_agy(self):
        seen = {}
        orig = sg.rr.run_agy
        sg.rr.run_agy = lambda agent, root, prompt, timeout: (
            seen.setdefault("cli", agent["cli"]), {"ok": True, "verdict": "ALLOW: ok"}
        )[1]
        try:
            res = sg.run_judge("/tmp", {"cli": "agy"}, "done")
        finally:
            sg.rr.run_agy = orig
        self.assertEqual(seen["cli"], "agy")
        self.assertTrue(res["ok"])


if __name__ == "__main__":
    unittest.main()
