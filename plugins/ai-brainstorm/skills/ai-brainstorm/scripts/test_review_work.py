"""Offline transition tests through the public runner, using real temporary Git repos."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import review_work as rw
import run_round as rr
from test_diff_review import answer, SCHEMA


AUTH = dict(invariant="Only the owner may overwrite", owner="metadata writer",
            mechanism="parser success substitutes for ownership")
OTHER = dict(AUTH, mechanism="rename loses permissions")


def decision(ticket, proof="ownership fixture 1"):
    return dict(ticket=ticket, addresses=ticket["repeated"], **AUTH,
                acceptance="preserve foreign metadata", attempts="format checks",
                counterexamples="foreign valid files", false_assumption="valid implies owned",
                alternative="disable overwrites", narrowing="write new files only",
                compatibility="legacy updates stop", choice="use explicit consent",
                evidence=proof, continue_if="foreign files preserved",
                stop_if="any unauthorized write", tests="test_foreign, test_owned",
                consultation="project design review", strategy="redesign")


class Work(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.git("commit", "--allow-empty", "-qm", "base")
        self.file = self.root / "writer"
        self.file.write_text("0")
        self.work = dict(id="private-task", cycle="first", after=0)
        self.agent = dict(name="judge", cli="codex", read_only=True, output_schema=str(SCHEMA))
        self.cfg = dict(project_dir=tmp.name, agents=[self.agent], scope=dict(mode="uncommitted"),
                        work=self.work, round=1)
        self.move("one")
        self.calls = []
        self.pin()

    def move(self, name):
        self.raw = self.root / "reviews" / name / ".raw"
        self.raw.mkdir(parents=True)
        self.artifact = self.raw / "full.diff"
        self.artifact.write_text("+current artifact")
        self.agent["frozen_diff_file"] = str(self.artifact)
        self.cfg["raw_dir"] = str(self.raw)

    def pin(self):
        self.cfg["expected_fingerprint"] = rr.git_guard_before(self.cfg)["fingerprint"]

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, "-c", "user.name=T",
                                        "-c", "user.email=t@example.org", *args])

    def invoke(self, action=None, record=None, findings=(), ok=True, fake=None):
        config = self.raw / "round.json"
        config.write_text(json.dumps(self.cfg))
        argv = ["run_round", "--config", str(config)]
        if action:
            argv += ["--work", action]
        if record is not None:
            path = self.raw / "record.json"
            path.write_text(json.dumps(record))
            argv += ["--record", str(path)]

        def respond(cmd, cwd, prompt, timeout):
            self.assertIsNone(action)
            output = Path(cmd[cmd.index("-o") + 1])
            self.calls.append((output, prompt))
            if fake:
                return fake(output)
            result = answer("open" if findings else "clean")
            result["findings"] = [dict(answer("open")["findings"][0], id=i, file=file,
                                       evidence="trigger " + i) for i, file in findings]
            output.write_text(json.dumps(result))
            return 0, "", "", 1, False

        with patch("sys.argv", argv), patch("sys.stdout", io.StringIO()) as out, \
                patch("sys.stderr", io.StringIO()), patch.object(rr, "_run", side_effect=respond):
            code = rr.main()
        data = json.loads(out.getvalue())
        self.assertEqual(data["ok"], ok, data)
        self.assertEqual(code, 0 if ok else 1)
        return data

    def classify(self, result, *causes):
        ids = result["work"]["pending"]
        self.assertEqual(len(ids), len(causes))
        return self.invoke("classify", dict(zip(ids, causes)))["work"]

    def advance(self, status, cycle=None):
        self.work["after"] = status["total"]
        self.cfg["round"] += 1
        if cycle:
            self.work["cycle"] = cycle
            self.cfg["round"] = 1
        self.work["responses"] = {c: dict(action="fixed", evidence="test " + str(status["total"]))
                                  for c in status["unanswered"]}
        self.file.write_text(str(status["total"]))
        self.artifact.write_text("+" + self.file.read_text())
        self.pin()

    def close(self, info):
        record = dict(coverage="full, plan verified", resolutions={
            i: dict(status="resolved", evidence="tested " + i) for i in info["open"]})
        return self.invoke("close", record)["work"]

    def test_37_rounds(self):
        # A counterfactual replay. Each pause below actually rejects the next call.
        pauses = []
        self.work["policy"] = dict(max_total=37)
        for n in range(1, 38):
            with self.subTest(n=n):
                fmt = {1: "WAV", 2: "Ogg", 3: "MP3", 4: "PNG"}.get(n, "writer")
                finding = [("F" + str(n), fmt)]
                if n in (10, 18, 37):
                    result = self.invoke()["work"]
                    self.assertEqual(result["action"], "CLEAN")
                    info = self.close(result)
                    self.assertEqual(info["action"], "CLOSED")
                    self.invoke(ok=False)
                else:
                    cause = AUTH if n <= 4 else dict(OTHER, mechanism="distinct defect " + str(n))
                    info = self.classify(self.invoke(findings=finding), cause)
                    if n in (9, 19):
                        self.assertEqual(info["action"], "continue")
                    if info["action"] == "decide":
                        pauses.append(n)
                        ticket = info["request"]
                        self.assertEqual(ticket["kind"], "architecture" if n < 20 else "exception")
                        self.advance(info, "new-" + str(n))
                        self.assertEqual(self.invoke(ok=False)["work"]["action"], "decide")
                        for invalid in ({}, {"consultation": "more PNG checks"}, decision(ticket, " ")):
                            self.invoke("decide", invalid, ok=False)
                        record = dict(decision(ticket, "tested change " + str(n)), **cause)
                        if n > 3:
                            record.update(strategy="retain", new_grounds="fixture " + str(n))
                        if n >= 20:
                            self.invoke("decide", record, ok=False)
                            record["authorization"] = "one trial approved " + str(n)
                        if n > 3:
                            self.invoke("decide", dict(record, evidence=" TESTED CHANGE  3 "), ok=False)
                        info = self.invoke("decide", record)["work"]
                        self.assertEqual(info["action"], "continue")
                        self.invoke("decide", record, ok=False)
                self.assertEqual(info["total"], n)
                if n != 37 and n not in pauses:
                    self.advance(info, "cycle-" + str(n) if n % 5 == 0 else None)
        self.assertEqual(pauses, [3, 4, 11] + list(range(20, 37)))
        self.assertEqual(len(self.calls), 37)
        self.assertEqual(self.invoke("status")["work"]["open"], [])
        for _, prompt in self.calls:
            for private in ("private-task", "tested change", "ownership", "foreign", "trigger F"):
                self.assertNotIn(private, prompt)

    def test_boundaries_and_handoff(self):
        for start in (9, 19):
            with self.subTest(start=start):
                self.work.update(id="case" + str(start), after=start)
                self.move(str(start))
                self.pin()
                before = self.invoke("import", dict(total=start, source="verified rounds", issues=[]))
                if start == 19:
                    before = self.invoke("decide", decision(before["work"]["request"]))
                self.assertEqual(before["work"]["action"], "continue")
                info = self.classify(self.invoke(findings=[("F1", "writer")]), AUTH)
                self.assertEqual(info["total"], start + 1)
                self.assertEqual(info["action"], "decide")
                self.assertEqual(info["request"]["kind"], "architecture" if start == 9 else "exception")
                self.work["policy"] = {"review_at": 99, "block_at": 100}
                self.invoke(ok=False)
                self.work.pop("policy")
                self.work.update(id="clean" + str(start))
                self.move("clean-" + str(start))
                self.pin()
                before = self.invoke("import", dict(total=start, source="verified rounds", issues=[]))
                if start == 19:
                    self.invoke("decide", decision(before["work"]["request"]))
                result = self.invoke()["work"]
                self.assertEqual(self.close(result)["action"], "CLOSED")

    def test_cleanup_merge_closed_regression_and_independent_cause(self):
        info = self.classify(self.invoke(findings=[("F1", "writer"), ("F2", "writer")]), AUTH, OTHER)
        self.assertEqual(len(info["unanswered"]), 2)
        self.advance(info)
        info = self.invoke()["work"]
        self.invoke("close", dict(coverage="all"), ok=False)
        self.close(info)
        shutil.rmtree(self.raw.parent)
        self.git("checkout", "-qb", "topic")
        self.git("add", "writer")
        self.git("commit", "-qm", "fix")
        self.git("checkout", "-q", "-")
        self.git("merge", "--no-ff", "-qm", "merge", "topic")
        self.agent.update(name="different", model="replacement")
        self.move("after-merge")
        self.advance(info, "queue")
        self.assertEqual(self.invoke("status")["work"]["action"], "reopen_full")
        info = self.classify(self.invoke(findings=[("F99", "other")]), AUTH)
        self.assertEqual(info["total"], 3)
        self.advance(info)
        info = self.classify(self.invoke(findings=[("X", "writer")]), AUTH)
        self.assertEqual(info["action"], "decide")
        history = self.invoke("status")["history"]
        self.assertEqual(history["issues"]["1"]["closure"]["status"], "resolved")
        self.assertEqual(history["issues"]["3"]["id"], "F99")
        self.assertEqual(history["issues"]["3"]["evidence"], "trigger F99")
        self.assertEqual(sorted(c["failures"] for c in history["causes"].values()), [0, 2])
        self.assertEqual(len(info["open"]), 2)
        self.work.update(id="independent", after=0, cycle="new")
        self.cfg["round"] = 1
        self.invoke(ok=False)  # cannot reuse another task's raw directory
        self.move("new-task")
        self.pin()
        self.assertEqual(self.invoke("status")["work"]["total"], 0)

    def test_reopened_pre_existing_advisory_and_stale_handoff(self):
        def old_defect(path):
            result = answer("open")
            result["findings"][0]["pre_existing"] = True
            result["verdict"] = "CLEAN"
            path.write_text(json.dumps(result))
            return 0, "", "", 1, False

        self.advance(self.close(self.invoke()["work"]), "merge-candidate")
        info = self.invoke(fake=old_defect)["work"]
        self.assertEqual(info["action"], "CLEAN")
        self.assertEqual(info["open"], [])
        self.artifact.write_text("+different")
        self.invoke("close", dict(coverage="full"), ok=False)
        self.file.write_text("changed before delivery")
        self.invoke("close", dict(coverage="full"), ok=False)
        self.pin()
        self.invoke("close", dict(coverage="full"), ok=False)
        self.work["after"] = info["total"]
        self.cfg["round"] += 1
        self.assertEqual(self.close(self.invoke()["work"])["action"], "CLOSED")

    def test_timeout_late_writer_and_repair_are_isolated(self):
        timeout = self.invoke(fake=lambda path: (-9, "", "", 1, True), ok=False)
        self.assertEqual(timeout["work"]["total"], 0)
        first = self.calls[0][0]

        def late_write(path):
            first.write_text(json.dumps(answer("clean")))
            return 0, "", "", 1, False

        failed = self.invoke(fake=late_write, ok=False)
        self.assertEqual(failed["work"]["action"], "resume")
        self.assertEqual(failed["work"]["total"], 0)
        self.assertNotIn("CLEAN", failed["results"][0]["verdict"])
        result = self.invoke(findings=[("F7", "a")])
        self.assertEqual(result["work"]["total"], 1)
        self.assertEqual(len({p for p, _ in self.calls}), len(self.calls))
        logs = [a["log_files"]["stdout"] for r in (timeout, failed, result)
                for a in r["results"][0]["attempts"]]
        self.assertEqual(len(logs), len(set(logs)))
        self.assertEqual(self.invoke("status")["history"]["last"]["attempts"], 3)

    def test_concurrent_launch_and_interruption(self):
        entered, release = threading.Event(), threading.Event()
        guard = rr.git_guard_before(self.cfg)

        def launch():
            entered.set()
            self.assertTrue(release.wait(5))
            raise KeyboardInterrupt

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(rw.run, self.cfg, guard, launch)
            try:
                self.assertTrue(entered.wait(5))
                self.assertIn("busy", self.invoke(ok=False)["error"])
            finally:
                release.set()
            with self.assertRaises(KeyboardInterrupt):
                future.result()
        self.assertEqual(self.invoke("status")["work"]["total"], 0)
        self.assertEqual(self.invoke()["work"]["total"], 1)
        self.invoke(ok=False)
        self.assertEqual(len(self.calls), 1)

    def test_failed_specialist_cannot_erase_another_judges_finding(self):
        self.cfg["scope"] = {"mode": "full-codebase"}
        self.agent["prompt_file"] = self.agent.pop("frozen_diff_file")
        self.cfg["agents"].append(dict(self.agent, name="second"))
        self.pin()

        def partial(path):
            if "-second-" in path.name:
                return -9, "", "", 1, True
            path.write_text(json.dumps(answer("open")))
            return 0, "", "", 1, False

        self.assertEqual(self.invoke(fake=partial, ok=False)["work"]["total"], 0)
        recovered = self.invoke()
        self.assertEqual(recovered["work"]["total"], 1)
        self.assertEqual(recovered["work"]["action"], "classify")
        self.invoke("close", dict(coverage="full"), ok=False)
        self.assertEqual(self.classify(recovered, AUTH)["open"], ["1"])

    def test_linked_worktree_and_stale_concurrent_cycle(self):
        first = self.invoke(findings=[("F1", "writer")])
        self.classify(first, AUTH)
        with tempfile.TemporaryDirectory() as tmp:
            self.git("worktree", "add", "-q", "--detach", tmp, "HEAD")
            self.assertTrue(rw.location(tmp, self.work["id"]).samefile(
                rw.location(self.root, self.work["id"])))
        self.work["cycle"] = "stale"
        self.assertIn("stale", self.invoke(ok=False)["error"])
        self.assertEqual(len(self.calls), 1)

    def test_parts_and_partial_drift(self):
        self.work.update(parts=["a", "b"], part="a")
        first = self.invoke(findings=[("F1", "a")])
        self.assertEqual(first["work"]["action"], "resume")
        self.invoke(ok=False)
        self.work["part"] = "b"
        second = self.invoke(findings=[("F1", "b")])
        self.assertEqual(second["work"]["total"], 1)
        info = self.classify(second, AUTH, AUTH)
        self.assertEqual(len(info["unanswered"]), 1)
        self.advance(info)
        self.invoke(findings=[("F9", "b")])
        self.file.write_text("drift")
        self.invoke(ok=False)
        self.pin()
        self.invoke(ok=False)
        info = self.invoke("abandon", dict(reason="merge"))["work"]
        self.assertEqual(info["total"], 2)
        self.assertEqual(info["action"], "classify")
        self.assertEqual(len(info["open"]), 3)

    def test_migration_and_decision_validation(self):
        record = dict(total=6, source="state.json verified", issues=[
            dict(AUTH, round=6, status="open", evidence="overwrite", failures=2,
                 id="legacy", file="writer", line="1")])
        info = self.invoke("import", record)["work"]
        self.assertEqual(info["action"], "decide")
        self.invoke("import", record, ok=False)
        form = dict(decision(info["request"]), strategy="retain")
        self.invoke("decide", form, ok=False)
        self.invoke("decide", dict(form, new_grounds="   "), ok=False)
        valid = dict(form, new_grounds="fixture shows authenticated owner")
        self.assertEqual(self.invoke("decide", valid)["work"]["open"], ["1"])
        self.invoke("close", dict(coverage="approved"), ok=False)
        self.advance(info, "migrated")
        self.assertEqual(self.invoke()["work"]["total"], 7)

    def test_missing_identity_read_only_local_and_user_limits(self):
        for bad in (None, "", "   "):
            self.work.update(id=bad)
            self.invoke(ok=False)
        self.work.update(id="test", policy=dict(review_at=1, block_at=2, max_total=2))
        self.agent["read_only"] = False
        self.invoke(ok=False)
        self.assertFalse(self.calls)
        self.agent["read_only"] = True
        self.cfg["max_rounds"] = 1
        info = self.classify(self.invoke(findings=[("F1", "a")]), AUTH)
        self.invoke("decide", decision(info["request"]))
        self.advance(info)
        self.assertIn("max_rounds", self.invoke(ok=False)["error"])
        self.cfg["round"] = 1
        self.work["cycle"] = "two"
        info = self.classify(self.invoke(findings=[("F2", "a")]), OTHER)
        self.assertEqual(info["action"], "limit")
        self.advance(info, "three")
        self.invoke(ok=False)
        self.assertEqual(len(self.calls), 2)

    def test_owner_budget_extension_preserves_history_and_gates(self):
        self.work.update(id="budget-ext", policy=dict(review_at=2, block_at=3, max_total=2))
        self.cfg["max_rounds"] = 2
        info = self.classify(self.invoke(findings=[("F1", "writer")]), AUTH)
        self.assertEqual(info["action"], "continue")
        self.advance(info)
        info = self.classify(self.invoke(findings=[("F2", "writer")]), AUTH)
        self.assertEqual(info["action"], "limit")
        ticket = info["request"]
        self.assertEqual(ticket["kind"], "budget")
        self.assertEqual(ticket["max_total"], 2)
        self.assertEqual(ticket["max_rounds"], 2)
        self.assertEqual(ticket["extensions"], 0)

        # Normal launch, decide, and silent config relaxation all stay blocked.
        self.invoke(ok=False)
        self.invoke("decide", dict(ticket=ticket), ok=False)
        self.work["policy"]["max_total"] = 5
        self.invoke(ok=False)
        self.work["policy"]["max_total"] = 2
        self.cfg["max_rounds"] = 5
        self.invoke(ok=False)
        self.cfg["max_rounds"] = 2

        valid = dict(ticket=ticket, max_total=4, max_rounds=4,
                     authorization="owner-approval-secret-1",
                     reason="owner-reason-secret need fix and final verification")
        for bad in (
            None,
            dict(valid, ticket=dict(ticket, extensions=1)),
            dict(valid, authorization="   "),
            dict(valid, authorization="n/a"),
            dict(valid, reason="todo"),
            dict(ticket=ticket, authorization="owner-ok", reason="missing limits"),
            dict(valid, review_at=99),
            dict(valid, block_at=99),
            dict(valid, max_total=None),
            dict(valid, max_total=2),
            dict(valid, max_total=1),
            dict(valid, max_total=True),
            dict(valid, max_rounds=2),
        ):
            self.invoke("extend", bad, ok=False)

        # Cannot sneak relaxed review_at/block_at via cfg during --work extend.
        self.work["policy"]["review_at"] = 99
        self.invoke("extend", valid, ok=False)
        self.work["policy"]["review_at"] = 2

        # Extend succeeds using existing config; history and review/block gates stay intact.
        extended = self.invoke("extend", valid)["work"]
        self.assertEqual(extended["total"], 2)
        self.assertEqual(extended["policy"], dict(review_at=2, block_at=3, max_total=4))
        self.assertEqual(extended["max_rounds"], 4)
        self.assertEqual(extended["open"], ["1", "2"])
        self.assertEqual(extended["action"], "decide")
        self.assertEqual(extended["request"]["kind"], "architecture")

        # Stale ticket cannot be replayed.
        self.invoke("extend", valid, ok=False)

        # --work status reports persisted extended limits even before updating round config.
        st = self.invoke("status")
        self.assertEqual(st["work"]["policy"]["max_total"], 4)
        self.assertEqual(st["work"]["max_rounds"], 4)
        self.assertEqual(st["budget_request"]["extensions"], 1)
        self.assertEqual(len(st["history"]["extensions"]), 1)
        self.assertEqual(st["history"]["extensions"][0]["before"], dict(max_total=2, max_rounds=2))
        self.assertEqual(st["history"]["extensions"][0]["after"], dict(max_total=4, max_rounds=4))

        # Cannot launch until architecture review is completed.
        self.work.pop("policy")
        self.cfg.pop("max_rounds")
        self.advance(extended)
        self.invoke(ok=False)
        decided = self.invoke("decide", decision(extended["request"]))["work"]
        self.assertEqual(decided["action"], "continue")

        # Round 3 hits block_at=3 (exception) and cannot reuse the budget extension authorization.
        info = self.classify(self.invoke(findings=[("F3", "other")]), OTHER)
        self.assertEqual(info["total"], 3)
        self.assertEqual(info["action"], "decide")
        self.assertEqual(info["request"]["kind"], "exception")
        exc_record = dict(decision(info["request"], "proof 3"), **OTHER,
                          strategy="retain", new_grounds="new fixture 3",
                          authorization="OWNER-APPROVAL-SECRET-1")
        self.invoke("decide", exc_record, ok=False)
        exc_record["authorization"] = "owner-exception-approval-3"
        info = self.invoke("decide", exc_record)["work"]
        self.assertEqual(info["action"], "continue")

        # Round 4 finishes CLEAN and closes with full history intact.
        self.advance(info)
        info = self.invoke()["work"]
        self.assertEqual(info["total"], 4)
        self.assertEqual(info["action"], "CLEAN")
        self.assertEqual(self.close(info)["action"], "CLOSED")
        history = self.invoke("status")["history"]
        self.assertEqual(len(history["rounds"]), 4)
        self.assertEqual(len(history["issues"]), 3)
        self.assertEqual(len(history["decisions"]), 2)
        self.assertEqual(len(history["extensions"]), 1)
        for _, prompt in self.calls:
            for secret in ("owner-approval-secret", "owner-reason-secret"):
                self.assertNotIn(secret, prompt)

    def test_owner_extend_max_rounds_reopen_active_slot_and_reuse(self):
        # Cannot extend an unused work identity.
        self.work.update(id="never-started")
        self.invoke("extend", dict(ticket={}, max_rounds=12, authorization="a", reason="b"), ok=False)
        self.assertFalse(rw.location(self.root, "never-started").exists())

        # Extend max_rounds alone when max_total is unset, staying in the same cycle.
        self.work.update(id="local-budget")
        self.cfg["max_rounds"] = 1
        info = self.classify(self.invoke(findings=[("F1", "writer")]), AUTH)
        self.advance(info)
        self.assertIn("max_rounds", self.invoke(ok=False)["error"])
        st = self.invoke("status")
        ticket = st["budget_request"]
        self.assertIsNone(ticket["max_total"])
        self.assertEqual(ticket["max_rounds"], 1)
        self.invoke("extend", dict(ticket=ticket, max_total=5, authorization="ext-bad",
                                   reason="cannot extend unset max_total"), ok=False)
        ext = self.invoke("extend", dict(ticket=ticket, max_rounds=3, authorization="ext-rounds-1",
                                         reason="allow repair and final check in same cycle"))["work"]
        self.assertEqual(ext["max_rounds"], 3)
        self.assertEqual(ext["action"], "continue")
        self.cfg["max_rounds"] = 3
        self.work["policy"] = dict(max_total=2)
        info = self.invoke()["work"]
        self.assertEqual(info["total"], 2)
        self.assertEqual(info["cycle"], "first")
        self.assertEqual(info["round"], 2)
        self.assertEqual(self.close(info)["action"], "CLOSED")

        # After CLOSED + code change at max_total, status is limit; extending transitions to reopen_full.
        self.advance(info, "reopen")
        st = self.invoke("status")
        self.assertEqual(st["work"]["action"], "limit")
        self.assertEqual(st["work"]["request"], st["budget_request"])
        # Reusing prior extension authorization is rejected.
        self.invoke("extend", dict(ticket=st["work"]["request"], max_total=4,
                                   authorization="EXT-ROUNDS-1", reason="reopen check"), ok=False)
        ext2 = self.invoke("extend", dict(ticket=st["work"]["request"], max_total=4,
                                          authorization="ext-reopen-2",
                                          reason="owner approved post-merge recheck"))["work"]
        self.assertEqual(ext2["action"], "reopen_full")
        self.assertEqual(ext2["policy"]["max_total"], 4)

        # Cannot extend while an incomplete multi-part round slot is active.
        self.work.update(parts=["a", "b"], part="a", repartition="split for recheck",
                         policy=dict(max_total=4))
        first_part = self.invoke(findings=[("F2", "writer")])["work"]
        self.assertEqual(first_part["action"], "resume")
        active_status = self.invoke("status")
        self.assertNotIn("budget_request", active_status)
        self.invoke("extend", dict(ticket=st["work"]["request"], max_total=6,
                                   authorization="ext-active-3", reason="mid-slot"), ok=False)
        self.work["part"] = "b"
        second_part = self.invoke(findings=[("F3", "writer")])["work"]
        self.assertEqual(second_part["total"], 3)
        # Recurring AUTH after previous closure and extension still counts as a failed fix.
        after_classify = self.classify(dict(work=second_part), AUTH, OTHER)
        history = self.invoke("status")["history"]
        self.assertEqual(len(history["extensions"]), 2)
        self.assertEqual(sorted(c["failures"] for c in history["causes"].values()), [0, 1])
        self.assertEqual(after_classify["action"], "continue")

        # Tightening max_total below completed rounds requires extending strictly above total.
        self.work.update(id="tightened-below-total", cycle="first", after=0, parts=["main"], part="main",
                         policy=dict(review_at=10, block_at=20, max_total=3))
        self.work.pop("repartition", None)
        self.work.pop("responses", None)
        self.cfg["round"] = 1
        self.cfg["max_rounds"] = 5
        self.move("tightened")
        self.pin()
        imported = self.invoke("import", dict(total=5, source="verified legacy", issues=[]))["work"]
        self.assertEqual(imported["action"], "limit")
        self.invoke("extend", dict(ticket=imported["request"], max_total=5,
                                   authorization="ext-too-small", reason="still at total"), ok=False)
        raised = self.invoke("extend", dict(ticket=imported["request"], max_total=6,
                                            authorization="ext-above-total",
                                            reason="grant one more round above imported total"))["work"]
        self.assertEqual(raised["action"], "continue")
        self.assertEqual(raised["policy"]["max_total"], 6)


if __name__ == "__main__":
    unittest.main()
