"""Run full review cycles with real Git trees and a fake CLI."""
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import run_round as rr
import review_work as rw
from diff_review import version_delta


SCHEMA = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"


def answer(status):
    findings = []
    if status in ("open", "resolved"):
        findings.append(dict(id="F1", severity="important", dimension="correctness",
                             file="a", line="1", claim="incorrect", evidence="observed",
                             fix_suggestion="fix", confidence=1, pre_existing=False, status=status))
    verdict = {"open": "CHANGES_REQUESTED", "gap": "INCOMPLETE"}.get(status, "CLEAN")
    return dict(summary="Checked a", findings=findings, verdict=verdict, questions=[])


class ReviewCycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q")
        self.file = self.root / "a"
        self.file.write_text("original\n")
        self.git("add", "a")
        self.git("commit", "-qm", "base")
        self.file.write_text("bad\n" + "".join(f"retained body {i}\n" for i in range(100)))
        self.raw = self.root / "reviews/demo/.raw"
        self.raw.mkdir(parents=True)
        self.agent = dict(name="judge", cli="claude", read_only=True, output_schema=str(SCHEMA))
        self.options = dict(phase="initial")
        self.cfg = dict(project_dir=temp.name, raw_dir=str(self.raw), round=1,
                        work=dict(id="task", cycle="first", after=0),
                        scope=dict(mode="uncommitted"), agents=[self.agent], diff_review=self.options)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, "-c", "user.name=T",
                                        "-c", "user.email=t@example.org", *args])

    def invoke(self, status, sid="one", repin=True, mutate=False):
        if repin:
            self.cfg["expected_fingerprint"] = rr.git_guard_before(self.cfg)["fingerprint"]
        config = self.raw / "cfg.json"
        config.write_text(json.dumps(self.cfg))

        def respond(*args):
            if mutate:
                (self.root / "unexpected").write_text("oops")
            event = dict(type="result", session_id=sid, structured_output=answer(status))
            return 0, json.dumps(event), "", 1, False

        with patch("sys.argv", ["run_round", "--config", str(config)]), \
                patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()), \
                patch.object(rr, "_run", side_effect=respond) as run:
            code = rr.main()
            result = json.loads(out.getvalue())
        self.assertEqual(code, 0 if result["ok"] else 1)
        self.calls = [c.args for c in run.call_args_list]
        if self.calls:
            self.cmd, _, self.sent, _ = self.calls[0]
        if result["ok"] and status != "gap":
            self.cfg["round"] += 1
            work = self.cfg["work"]
            work["after"] = result["work"]["total"]
            work.pop("responses", None)
            if status == "open":
                cause = dict(invariant="correct body", owner="writer", mechanism="bad first line")
                mapping = {i: cause for i in result["work"]["pending"]}
                classified = rw.run(self.cfg, rr.git_guard_before(self.cfg), None, "classify", mapping)
                self.assertTrue(classified["ok"], classified)
                work["responses"] = {rw.cause_key(cause):
                                     dict(action="fixed", evidence="replaced first line")}
        return result

    def freeze(self, *args):
        artifact = self.raw / ("round-%d.diff" % self.cfg["round"])
        artifact.write_bytes(self.git("diff", *(args or ["HEAD"]), "--", "a"))
        self.options["file"] = str(artifact)
        return artifact.read_text()

    def start(self):
        first = self.freeze()
        result = self.invoke("open")
        self.assertTrue(result["ok"], result)
        self.assertIn(first, self.sent)
        self.assertNotIn("--resume", self.cmd)
        self.options.update(phase="update", checkpoint=result["diff_review"]["checkpoint"],
                            fix_paths=["a"], replies={"F1": "Private fix evidence"})
        self.agent["session_id"] = "one"
        self.file.write_text(self.file.read_text().replace("bad", "fixed"))
        self.freeze()

    def test_update_then_independent_final(self):
        self.start()
        self.git("add", "a")
        index = (self.root / ".git/index").read_bytes()
        objects = self.git("count-objects")
        result = self.invoke("resolved")
        self.assertTrue(result["ok"], result)
        info = result["diff_review"]
        self.assertEqual(info["status"], "FINAL_REQUIRED")
        self.assertLess(info["sent_bytes"], info["full_bytes"])
        self.assertIn("-bad\n+fixed", self.sent)
        self.assertNotIn("retained body 99", self.sent)
        self.assertIn("Private fix evidence", self.sent)
        self.assertEqual(self.cmd[self.cmd.index("--resume") + 1], "one")
        self.assertEqual(self.git("count-objects"), objects)
        self.assertEqual((self.root / ".git/index").read_bytes(), index)

        self.options.clear()
        self.options.update(phase="final")
        self.agent.pop("session_id")
        current = self.freeze()
        result = self.invoke("clean", sid="two", repin=False)
        self.assertEqual(result["diff_review"]["status"], "CLEAN")
        self.assertIn(current, self.sent)
        self.assertNotIn("Private fix evidence", self.sent)
        self.assertNotIn("--resume", self.cmd)

    def test_threshold_does_not_skip_or_block_independent_final(self):
        self.cfg["work"]["policy"] = dict(review_at=2, block_at=3)
        self.start()
        self.assertEqual(self.invoke("resolved")["work"]["action"], "FINAL_REQUIRED")
        self.options.clear()
        self.options.update(phase="final")
        self.agent.pop("session_id")
        self.freeze()
        final = self.invoke("clean", sid="two", repin=False)
        self.assertEqual(final["work"]["total"], 3)
        self.assertEqual(final["work"]["action"], "CLEAN")
        self.assertNotIn("correct body", self.sent)
        self.assertNotIn("replaced first line", self.sent)
        self.assertNotIn("--resume", self.cmd)
        self.assertEqual(final["work"]["open"], ["1"])

    def test_only_last_successful_version_is_used(self):
        self.start()
        second = self.invoke("open")
        self.options["checkpoint"] = second["diff_review"]["checkpoint"]
        self.file.write_text(self.file.read_text().replace("fixed", "again"))
        self.freeze()
        self.assertEqual(self.invoke("resolved")["diff_review"]["phase"], "update")
        self.assertIn("-fixed\n+again", self.sent)

    def test_unchanged_rebuttal_does_not_repeat_diff(self):
        self.start()
        self.file.write_text(self.file.read_text().replace("fixed", "bad"))
        self.freeze()
        next(iter(self.cfg["work"]["responses"].values()))["action"] = "rebutted"
        self.options["fix_paths"] = []
        result = self.invoke("resolved")
        self.assertEqual(result["diff_review"]["sent_bytes"], 0)
        self.assertNotIn("retained body", self.sent)

    def assert_restart(self):
        result = self.invoke("clean", sid="fresh")
        self.assertEqual(result["diff_review"]["phase"], "restart", result)
        self.assertNotIn("--resume", self.cmd)
        self.assertNotIn("Private fix evidence", self.sent)
        self.assertIn("retained body 99", self.sent)

    def test_unrelated_dirty_path_forces_full(self):
        self.start()
        (self.root / "other").write_text("unexpected")
        self.assert_restart()

    def test_scope_model_session_and_checkpoint_are_bound(self):
        for change in (lambda: self.agent.update(model="new"),
                       lambda: self.agent.update(session_id=None),
                       lambda: self.agent.update(session_id="wrong"),
                       lambda: self.cfg["scope"].update(paths=["a"]),
                       lambda: self.options.update(checkpoint="unknown"),
                       lambda: self.options.update(fix_paths=[]),
                       lambda: self.options.update(replies={})):
            with self.subTest(change=change):
                # Each independent case starts with its own repository and work log.
                self.setUp()
                self.start()
                change()
                self.assert_restart()

    def test_stale_pin_stops_before_launch(self):
        self.start()
        self.assertFalse(self.invoke("resolved", repin=False)["ok"])
        self.assertEqual(self.calls, [])

    def test_missing_prior_id_cannot_be_clean(self):
        self.start()
        result = self.invoke("clean")
        self.assertFalse(result["ok"])
        self.assertEqual(result["diff_review"]["status"], "INCOMPLETE")
        self.assert_restart()

    def test_mutation_prevents_checkpoint(self):
        self.freeze()
        result = self.invoke("open", mutate=True)
        self.assertFalse(result["ok"])
        self.assertNotIn("checkpoint", result["diff_review"])

    def test_lost_context_invalidates_old_checkpoint(self):
        self.start()
        self.assertEqual(self.invoke("gap")["diff_review"]["status"], "INCOMPLETE")
        self.assert_restart()

    def test_switched_session_rejects_delta_verdict(self):
        self.start()
        self.assertFalse(self.invoke("resolved", sid="wrong")["ok"])
        self.assert_restart()

    def test_final_rejects_history(self):
        self.start()
        self.options.update(phase="final")
        self.assertFalse(self.invoke("clean")["ok"])
        self.assertFalse(self.calls)

    def test_final_is_bound_to_clean_update_artifact_even_inside_raw_dir(self):
        self.start()
        self.assertEqual(self.invoke("resolved")["diff_review"]["status"], "FINAL_REQUIRED")
        artifact = self.options["file"]
        self.options.clear()
        self.options.update(phase="final", file=artifact)
        self.agent.pop("session_id")
        Path(artifact).write_text("wrong diff")
        result = self.invoke("clean", repin=False)
        self.assertFalse(result["ok"])
        self.assertIn("final input changed", result["error"])
        self.assertFalse(self.calls)

    def test_small_fix_without_size_gain_restarts(self):
        self.start()
        self.file.write_text("small\n")
        current = self.freeze()
        result = self.invoke("clean", sid="two")
        self.assertEqual(result["diff_review"]["phase"], "restart")
        self.assertIn("as large", result["diff_review"]["fallback"])
        self.assertIn(current, self.sent)
        self.assertNotIn("--resume", self.cmd)

    def test_unapplicable_patch_never_submits_partial_delta(self):
        self.start()
        current = Path(self.options["file"])
        current.write_text(current.read_text().replace("-original", "-not-in-the-base"))
        self.assert_restart()

    def test_committed_branch_fast_forward(self):
        self.git("branch", "base")
        self.git("commit", "-qam", "initial")
        self.cfg["scope"] = dict(mode="branch", base="base", branch="HEAD")
        self.freeze("base...HEAD")
        info = self.invoke("open")["diff_review"]
        self.agent.update(session_id="one")
        self.options.update(phase="update", checkpoint=info["checkpoint"],
                            fix_paths=["a"], replies={"F1": "fixed"})
        self.file.write_text(self.file.read_text().replace("bad", "fixed"))
        self.git("commit", "-qam", "fix")
        self.freeze("base...HEAD")
        self.assertEqual(self.invoke("resolved")["diff_review"]["phase"], "update")

    def test_rewritten_branch_with_same_merge_base_restarts(self):
        self.git("branch", "base")
        self.git("commit", "-qam", "initial")
        self.cfg["scope"] = dict(mode="branch", base="base", branch="HEAD")
        self.freeze("base...HEAD")
        info = self.invoke("open")["diff_review"]
        self.agent.update(session_id="one")
        self.options.update(phase="update", checkpoint=info["checkpoint"],
                            fix_paths=["a"], replies={"F1": "Private fix evidence"})
        self.file.write_text(self.file.read_text().replace("bad", "fixed"))
        self.git("commit", "--amend", "-qam", "rewritten")
        self.freeze("base...HEAD")
        self.assert_restart()

    def test_added_deleted_and_reverted_files(self):
        first = self.git("diff", "HEAD").decode()
        self.file.unlink()
        (self.root / "b").write_text("added\n")
        self.git("add", "b")
        second = self.git("diff", "HEAD").decode()
        delta, names = version_delta(self.root, "HEAD", first, second)
        self.assertEqual(names, {"a", "b"})
        self.assertIn("-bad", delta)
        self.assertIn("+added", delta)
        self.file.write_text("original\n")
        third = self.git("diff", "HEAD").decode()
        delta, names = version_delta(self.root, "HEAD", second, third)
        self.assertEqual(names, {"a"})
        self.assertIn("+original", delta)


if __name__ == "__main__":
    unittest.main()
