"""Offline regressions at the CLI, ledger and working-tree boundaries."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import run_round as rr


class RoundContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.prompt = self.root / "prompt"
        self.cfg = {"project_dir": tmp.name, "raw_dir": tmp.name, "round": 2}
        self.agent = {"name": "one", "cli": "claude", "prompt_file": str(self.prompt)}

    def invoke(self, prompt, answer, **opts):
        self.prompt.write_text(prompt)
        stream = json.dumps({"type": "result", "subtype": "success", "session_id": "s",
                             "result": answer})
        with patch.object(rr, "_run", return_value=(0, stream, "", 1, False)), \
                patch("sys.stderr", io.StringIO()):
            return rr.run_agent(dict(self.agent, **opts), self.cfg)

    def test_final_stance_with_claims_in_input(self):
        stance = {"agent": "one", "recommended_option": "A", "supporting_claims": ["C1"],
                  "is_synthesis": False, "cross_side_claims": [], "dissents_from": [],
                  "unresolved_at_close": []}
        result = self.invoke('{"claims": []}\n## FINAL STANCE', '```json\n' + json.dumps(stance) + '\n```')
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(len(result["attempts"]), 1)

    def test_pasted_text_does_not_select_contract(self):
        result = self.invoke('Study this schema: {"claims": []}', 'A concise answer.', ledger=None)
        self.assertTrue(result["ok"], result["error"])

    def test_format_repair_examples_validate(self):
        for kind in ("deliberation", "stance", "responses", "objections"):
            with self.subTest(kind=kind):
                example = rr._ledger_retry_prompt("bad", "error", kind)
                self.assertIsNone(rr._validate_ledger_block(example, kind))
                self.assertIsNotNone(rr._validate_ledger_block(example * 2, kind))

    def test_one_ledger_with_code_but_no_second_record(self):
        raw = '{"objections":[]}'
        block = '```json\n' + raw + '\n```'
        answer = "```python\nprint('test')\n```\n" + block + "\n## JUDGE STATUS\nOK"
        self.assertIsNone(rr._validate_ledger_block(answer, "objections"))
        for other in (raw, '```json\n{broken}\n```', '{"objections":[1],"objections":[]}'):
            self.assertIsNotNone(rr._validate_ledger_block(answer + "\n" + other, "objections"))

    def test_ambiguous_review_never_clean(self):
        schema = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
        raw = json.dumps(dict(summary="Checked.", findings=[], verdict="CLEAN", questions=[]))
        clean = '```json\n' + raw + '\n```'
        missing = clean.replace("CLEAN", "INCOMPLETE")
        for answer in (clean + "\n" + missing, missing + "\n" + clean, raw + "\n" + clean,
                       clean + "\n" + raw, clean + "\n```json\n{broken}\n```",
                       raw.replace('"CLEAN"', '"INCOMPLETE","verdict":"CLEAN"')):
            with self.subTest(answer=answer):
                result = self.invoke("review", answer, output_schema=str(schema))
                self.assertFalse(result["ok"])
                self.assertIsNone(result["structured"])
                self.assertEqual(len(result["attempts"]), 2)
        embedded = raw.replace("Checked.", "Checked ```json {}```.")
        self.assertTrue(self.invoke("review", embedded, output_schema=str(schema))["ok"])

    def test_native_structured_output_cannot_hide_duplicate_keys(self):
        schema = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
        self.prompt.write_text("review")
        body = ('{"summary":"Checked","findings":[],"questions":[],'
                '"verdict":"INCOMPLETE","verdict":"CLEAN"}')
        for cli, event in (
            ("claude", '{"type":"result","subtype":"success","structured_output":%s}'),
            ("agy", '{"event":"result","result":{"status":"SUCCESS","structured_output":%s}}'),
        ):
            with self.subTest(cli=cli), patch.object(rr, "_run", return_value=(
                    0, event % body, "", 1, False)), patch("sys.stderr", io.StringIO()):
                result = rr.run_agent(dict(self.agent, cli=cli, output_schema=str(schema)), self.cfg)
                self.assertFalse(result["ok"])
                self.assertIn("duplicate JSON key", result["error"])
                self.assertEqual(len(result["attempts"]), 2)

    def test_single_corrected_answer_after_ambiguous_ledger(self):
        self.prompt.write_text("review")
        answer = '```json\n{"objections":[]}\n```\n'
        events = [(0, json.dumps(dict(type="result", subtype="success", session_id="s",
                                      result=body)), "", 1, False)
                  for body in (answer * 2, answer)]
        with patch.object(rr, "_run", side_effect=events) as invoke, patch("sys.stderr", io.StringIO()):
            result = rr.run_agent(dict(self.agent, ledger="objections"), self.cfg)
        self.assertTrue(result["ok"], result["error"])
        self.assertTrue(result["ledger_retry"])
        self.assertIn("--resume", invoke.call_args.args[0])

    def test_missing_id_and_empty_evidence_do_not_close(self):
        for items in ([], [{"id": "J1-O1", "claim": "x", "required_evidence": "test",
                             "severity": "high", "status": "closed", "closed_by": "r3",
                             "closure_evidence": " "}]):
            answer = '```json\n' + json.dumps({"objections": items}) + '\n```'
            result = self.invoke("## Objection ledger", answer, ledger="objections",
                                 required_ids=["J1-O1"])
            self.assertFalse(result["ok"])
            self.assertEqual(len(result["attempts"]), 2)

    def test_reject_unsupported_critical_resolution(self):
        for evidence, challengers in [("", []), ("verified", ["P2"])]:
            claim = dict(id="C1", claim="x", supports="A", decision_critical=True,
                         evidence="y", status="accepted", resolution_evidence=evidence,
                         challenged_by=challengers)
            answer = '```json\n' + json.dumps(dict(options=[], claims=[claim], positions=[])) + '\n```'
            self.assertIsNotNone(rr._validate_ledger_block(answer, "deliberation"))

    def test_invalid_synthesis(self):
        verdict = '```json\n{"agent": "one", "recommended_option": "A", "supporting_claims": ["C1"], "is_synthesis": true, "cross_side_claims": [], "dissents_from": [], "unresolved_at_close": []}\n```'
        self.assertIsNotNone(rr._validate_ledger_block(verdict, "stance"))
        result = self.invoke("## FINAL STANCE", "no stance", ledger="stance")
        self.assertFalse(result["ok"])

    def test_findings_consistency(self):
        schema = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
        finding = dict(id="F1", severity="important", dimension="tests", file="a", line="1",
                       claim="bug", evidence="test", fix_suggestion="fix", confidence=0.7,
                       pre_existing=False, status="open")

        def review(items):
            obj = dict(summary="Reviewed a.", findings=items, verdict="CLEAN", questions=[])
            return self.invoke("review", json.dumps(obj), output_schema=str(schema),
                               required_ids=["F1"])["ok"]

        self.assertFalse(review([finding]))
        self.assertFalse(review([]))
        resolved = dict(finding, status="resolved")
        self.assertFalse(review([resolved, resolved]))
        self.assertFalse(review([dict(resolved, evidence=" ")]))
        self.assertTrue(review([resolved]))
        self.assertTrue(review([dict(finding, pre_existing=True)]))

    def test_review_prompt_inputs_keep_history_out_of_frozen_diffs(self):
        refs = Path(__file__).resolve().parents[2] / "ai-review/references"
        templates = (refs / "review-prompts.md").read_text()
        shared, live, specialist, frozen, update, decision = (
            block.split("```", 1)[0] for block in templates.split("```text\n")[1:])

        # A fresh frozen judge must need only the artifact and the id prefix.
        diff = "+    job.finish(result)"
        blind = (shared + decision + frozen).format(DIFF=diff, ID_PREFIX="F")
        self.assertIn(diff, blind)

        for scope, inputs in (
            (live, dict(SCOPE_AND_COMMANDS="git diff HEAD", DIMENSIONS="correctness")),
            (specialist, dict(AREA_SCOPE="jobs", SPECIALTY_DIMENSIONS="correctness")),
        ):
            prior = "Earlier finding and respondent reply"
            resumed = (shared + decision + scope + update).format(
                **inputs, ID_PREFIX="F", USER_FOCUS="", USER_ANSWERS="",
                PRIOR_FINDINGS_AND_RESPONSES=prior)
            self.assertIn(prior, resumed)

    def test_grouped_counterexamples_preserve_individual_closure(self):
        refs = Path(__file__).resolve().parents[2] / "ai-review/references"
        schema = json.loads((refs / "findings.schema.json").read_text())
        first = dict(id="F1", severity="important", dimension="correctness",
                     file="worker.py", line="2", claim="Only the first event may notify",
                     evidence="Cancel then complete or fail emits a second notification",
                     fix_suggestion="Enforce this in Job.finish", confidence=1,
                     pre_existing=False, status="open")
        second = dict(first, id="F2", file="ui.py",
                      evidence="Complete then cancel also emits a second notification")

        def check(verdict, findings):
            answer = dict(summary="Checked event orderings.", questions=[],
                          verdict=verdict, findings=findings)
            return rr._parse_structured(json.dumps(answer), schema, required_ids=["F1", "F2"])[1]

        fixed = dict(first, status="resolved", evidence="Late worker callbacks now return early")
        self.assertIsNotNone(check("CLEAN", [fixed]))
        self.assertIsNotNone(check("CLEAN", [fixed, second]))
        self.assertIsNone(check("CHANGES_REQUESTED", [fixed, second]))

    def test_incomplete_is_not_clean_or_a_format_retry(self):
        schema = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
        answer = json.dumps(dict(summary="Cannot resolve the base commit", findings=[],
                                 verdict="INCOMPLETE", questions=[]))
        result = self.invoke("review", answer, output_schema=str(schema), required_ids=["F1"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["structured"]["verdict"], "INCOMPLETE")
        self.assertEqual(len(result["attempts"]), 1)

    def test_claude_structured_result(self):
        event = json.dumps({"type": "result", "subtype": "success", "result": "Done",
                            "structured_output": {"verdict": "CLEAN"}})
        with patch.object(rr, "_run", return_value=(0, event, "", 1, False)) as run:
            res = rr.run_claude(dict(self.agent, _schema_text="{}"), "/", "review", 1)
        self.assertEqual(json.loads(res["verdict"]), {"verdict": "CLEAN"})
        self.assertNotIn("bypassPermissions", run.call_args.args[0])

    def test_codex_failed_after_intermediate_message(self):
        stream = '\n'.join(map(json.dumps, [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Checking"}},
            {"type": "turn.failed", "error": {"message": "quota exceeded"}}]))
        with patch.object(rr, "_run", return_value=(0, stream, "", 1, False)):
            result = rr.run_codex(dict(self.agent, cli="codex"), "/", "review", 1,
                                  str(self.root / "last"))
        self.assertFalse(result["ok"])
        self.assertIn("quota", result["error"])

    def test_claude_records_reported_model_in_round_and_attempt(self):
        self.prompt.write_text("review")
        stream = "\n".join(map(json.dumps, [
            {"type": "system", "subtype": "init", "model": "opus"},
            {"type": "assistant", "message": {"model": "claude-test-id"}},
            {"type": "result", "subtype": "success", "result": "Reviewed"},
        ]))
        with patch.object(rr, "_run", return_value=(0, stream, "", 1, False)), \
                patch("sys.stderr", io.StringIO()):
            result = rr.run_agent(dict(self.agent, model="opus"), self.cfg)
        self.assertTrue(result["ok"])
        for item in (result, result["attempts"][0]):
            self.assertEqual(item["model"], "claude-test-id")
            self.assertEqual(item["model_source"], "reported")

    def test_model_fallback_does_not_treat_cli_name_as_model(self):
        for selector, source in ((None, "unknown"), ("opus", "configured")):
            with self.subTest(selector=selector):
                result = self.invoke("review", "Reviewed", model=selector)
                self.assertEqual(result["model"], selector)
                self.assertEqual(result["model_source"], source)

    def test_codex_uses_only_current_turn_model(self):
        session_id = "bfb79ff5-1c44-40a3-822c-820567bcad71"
        sessions = self.root / "sessions/1970/01/01"
        sessions.mkdir(parents=True)
        rollout = sessions / f"rollout-1970-01-01T00-00-00-{session_id}.jsonl"
        old = {"type": "turn_context", "timestamp": "1970-01-01T00:00:01Z",
               "payload": {"model": "old-model"}}
        current = dict(old, timestamp="1970-01-01T00:00:03Z",
                       payload={"model": "current-model"})
        stream = "\n".join(map(json.dumps, [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Reviewed"}},
            {"type": "turn.completed"},
        ]))
        agent = dict(self.agent, cli="codex", session_id=session_id)
        for entries, model, source in (([old], None, "unknown"),
                                       ([old, current], "current-model", "reported")):
            with self.subTest(entries=entries), patch.dict(os.environ, CODEX_HOME=str(self.root)), \
                    patch.object(rr.time, "time", return_value=2), \
                    patch.object(rr, "_run", return_value=(0, stream, "", 1, False)):
                rollout.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
                result = rr.run_codex(agent, str(self.root), "review", 1, str(self.root / "last"))
                self.assertTrue(result["ok"])
                self.assertEqual(result["model"], model)
                self.assertEqual(result["model_source"], source)

    def test_missing_binary_isolated(self):
        self.prompt.write_text("review")
        with patch.object(rr, "_run", side_effect=FileNotFoundError()), patch("sys.stderr", io.StringIO()):
            result = rr.run_agent(self.agent, self.cfg)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["attempts"]), 1)

    def test_opencode_variants(self):
        for help_text, expected in [("provider/model#variant", ["-m", "org/test#high"]),
                                    ("--variant", ["--variant", "high", "-m", "org/test"])]:
            with self.subTest(help_text=help_text), patch("subprocess.run", return_value=
                    subprocess.CompletedProcess([], 0, help_text, "")), patch.object(
                    rr, "_run", return_value=(0, "", "", 1, False)) as run:
                rr.run_opencode(dict(self.agent, cli="opencode", model="org/test", effort="high"),
                                "/", "answer", 10)
                self.assertEqual(run.call_args.args[0][6:], expected)

    def test_opencode_auth_does_not_expose_providers(self):
        self.assertEqual(rr._opencode_auth_summary('[{"connections":["private"]}]', ""),
                         "1 connection(s) configured")
        self.assertEqual(rr._opencode_auth_summary("", "2 credentials"),
                         "2 provider credential(s) configured")

    def test_preflight_only_selected_and_no_paid_call(self):
        def fake(cmd, **kwargs):
            self.assertEqual(cmd[0], "claude")
            self.assertNotIn("-p", cmd)
            out = "2.1" if "--version" in cmd else '{"loggedIn":true,"email":"private"}'
            return subprocess.CompletedProcess(cmd, 0, out, "")

        with patch("shutil.which", return_value="/bin/claude"), patch("subprocess.run", side_effect=fake), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(rr.do_check(clis=["claude"]), 0)
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["clis"]["claude"]["auth"], "logged in")


class Guard(unittest.TestCase):
    def judge(self, name):
        schema = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
        return dict(name=name, cli="claude", read_only=True, output_schema=str(schema))

    incomplete = dict(ok=True, structured=dict(verdict="INCOMPLETE", findings=[]))

    def test_only_one_judge_per_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            config = Path(tmp, ".raw", "round.json")
            config.parent.mkdir()
            cfg = dict(project_dir=tmp, raw_dir=str(Path(tmp, ".raw")),
                       agents=[{"name":"a"}, {"name":"b"}])
            for scope, calls in [({"mode": "uncommitted"}, 0), ({"mode": "branch"}, 0),
                                 ({"mode": "full-codebase"}, 2), (None, 2)]:
                with self.subTest(scope=scope), \
                        patch("sys.argv", ["rr", "--config", str(config)]), \
                        patch("sys.stderr", io.StringIO()), patch("sys.stdout", io.StringIO()) as out, \
                        patch.object(rr, "run_agent", return_value=self.incomplete) as invoke:
                    actual = dict(cfg)
                    if scope:
                        actual["agents"] = [self.judge("a"), self.judge("b")]
                        actual.update(scope=scope, work=dict(id="audit", cycle="a", after=0), round=1)
                        actual["expected_fingerprint"] = rr.git_guard_before(actual)["fingerprint"]
                    config.write_text(json.dumps(actual))
                    self.assertEqual(rr.main(), 0 if calls else 1)
                    self.assertEqual(invoke.call_count, calls)
                    if not calls:
                        self.assertIn("one judge", json.loads(out.getvalue())["error"])

    def test_resume_pins_scope_and_snapshot_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "reviews/run/.raw"
            raw.mkdir(parents=True)
            config = raw / "round.json"
            cfg = dict(project_dir=tmp, raw_dir=str(raw), round=1,
                       scope={"mode": "branch", "base": "base", "branch": "HEAD"},
                       work=dict(id="test", cycle="a", after=0), agents=[self.judge("judge")])

            def git(*args):
                subprocess.run(["git", "-C", tmp, "-c", "user.name=T", "-c",
                                "user.email=t@example.org", *args], capture_output=True, check=True)

            def run(*args, calls=0):
                config.write_text(json.dumps(cfg))
                with patch("sys.argv", ["rr", "--config", str(config), *args]), \
                        patch("sys.stderr", io.StringIO()), patch("sys.stdout", io.StringIO()) as out, \
                        patch.object(rr, "run_agent", return_value=self.incomplete) as invoke:
                    status = rr.main()
                    result = json.loads(out.getvalue())
                    self.assertEqual(status, 0 if result["ok"] else 1)
                    self.assertEqual(invoke.call_count, calls)
                    return result

            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "one")
            git("branch", "base")
            git("commit", "--allow-empty", "-qm", "two")
            new = root / "new"
            new.write_text("before")
            cfg["expected_fingerprint"] = run("--fingerprint")["git_guard"]["fingerprint"]
            saved = run(calls=1)["git_guard"]["fingerprint"]
            cfg["expected_fingerprint"] = saved
            for file in ("state.json", "findings.json"):
                (raw.parent / file).write_text("{}")
            self.assertTrue(run("--fingerprint")["ok"])
            self.assertTrue(run(calls=1)["ok"])
            before = rr.git_guard_before(cfg)
            (raw.parent / "state.json").write_text("changed during a call")
            self.assertTrue(rr.git_guard_after(cfg, before)["mutated_tree"])
            new.write_text("after")
            self.assertFalse(run()["ok"])
            self.assertFalse(run("--fingerprint")["ok"])
            new.write_text("before")
            cfg["scope"]["paths"] = ["src"]
            self.assertFalse(run()["ok"])
            del cfg["scope"]["paths"]
            git("branch", "-f", "base", "HEAD")
            self.assertFalse(run()["ok"])
            git("branch", "-D", "base")
            self.assertFalse(run()["ok"])

    def test_reject_raw_dir_symlink_outside_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp, "work")
            project.mkdir()
            (project / "link").symlink_to(tmp)
            self.assertIsNotNone(rr.validate_raw_dir(project, project / "link" / "logs"))

    def test_dirty_and_untracked_bytes_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                subprocess.run(["git", "-C", tmp, *args], capture_output=True, check=True)

            git("init", "-q")
            tracked = Path(tmp, "a")
            tracked.write_text("base")
            git("add", "a")
            git("-c", "user.name=T", "-c", "user.email=t@example.org", "commit", "-qm", "base")
            tracked.write_text("dirty")
            new = Path(tmp, "новый -> файл")
            new.write_text("one")
            raw = Path(tmp, "обсуждение/.raw")
            raw.mkdir(parents=True)
            cfg = dict(project_dir=tmp, raw_dir=str(raw))

            for file in (tracked, new):
                before = rr.git_guard_before(cfg)
                saved = rr.git_guard_after(cfg, before)["fingerprint"]
                file.write_text("other")
                result = rr.git_guard_after(cfg, before)
                self.assertTrue(result["mutated_tree"])
                self.assertIsNone(result["fingerprint"])
                self.assertNotEqual(saved, rr.git_guard_before(cfg)["fingerprint"])
            git("add", "a")
            tracked.write_text("dirty")
            before = rr.git_guard_before(cfg)
            (raw / "log").write_text("log")
            self.assertFalse(rr.git_guard_after(cfg, before)["mutated_tree"])
            tracked.write_text("staged")
            git("add", "a")
            tracked.write_text("dirty")
            self.assertTrue(rr.git_guard_after(cfg, before)["mutated_tree"])


if __name__ == "__main__":
    unittest.main()
