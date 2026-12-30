#!/usr/bin/env python3
"""Tests for run_round.py ledger detection and validation.

Standard library only (unittest). Focus: the symmetric_deliberation composite
ledger added alongside the existing objection/response ledgers, plus a
regression check that the original adversarial-review ledgers still validate,
and the ai-review output_schema / read-only codex judge path.

Run:  python3 test_run_round.py
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import run_round as rr  # noqa: E402


def _fenced(obj):
    return "Some prose.\n\n```json\n%s\n```\n" % json.dumps(obj, indent=2)


VALID_DELIBERATION = {
    "options": [
        {"id": "OPT-A", "summary": "Stay asymmetric.", "proposed_by": "claude"},
        {"id": "OPT-B", "summary": "Add symmetric mode.", "proposed_by": "codex"},
    ],
    "claims": [
        {
            "id": "C1",
            "claim": "Convergence stays measurable with a claims ledger.",
            "supports": "OPT-B",
            "decision_critical": True,
            "evidence": "run_round.py:173 validates ledger structure.",
            "challenged_by": [],
            "status": "accepted",
            "resolution_evidence": "codex dropped challenge in round 4.",
        }
    ],
    "positions": [
        {
            "agent": "claude",
            "current_option": "OPT-B",
            "changed_from": "OPT-A",
            "change_evidence": "C1 resolved with evidence.",
            "suspect_flip": False,
        }
    ],
}


class ExpectedKind(unittest.TestCase):
    def test_deliberation_heading(self):
        prompt = "## Deliberation ledger\n\nemit the block"
        self.assertEqual(rr._expected_ledger_kind(prompt), "deliberation")

    def test_deliberation_json_marker(self):
        prompt = 'schema: {\n  "claims": [\n  ]\n}'
        self.assertEqual(rr._expected_ledger_kind(prompt), "deliberation")

    def test_objections_still_detected(self):
        prompt = '## Objection ledger\n\n"objections": ['
        self.assertEqual(rr._expected_ledger_kind(prompt), "objections")

    def test_responses_still_detected(self):
        prompt = '## Objection ledger response\n\n"responses": ['
        self.assertEqual(rr._expected_ledger_kind(prompt), "responses")

    def test_none_when_no_ledger(self):
        self.assertIsNone(rr._expected_ledger_kind("just prose, no ledger"))


class DeliberationValidation(unittest.TestCase):
    def test_valid_block_passes(self):
        verdict = _fenced(VALID_DELIBERATION)
        self.assertIsNone(rr._validate_ledger_block(verdict, "deliberation"))

    def test_missing_array_fails(self):
        bad = {k: v for k, v in VALID_DELIBERATION.items() if k != "positions"}
        err = rr._validate_ledger_block(_fenced(bad), "deliberation")
        self.assertIsNotNone(err)
        self.assertIn("options", err)
        self.assertIn("positions", err)

    def test_non_array_value_fails(self):
        bad = dict(VALID_DELIBERATION, claims={"id": "C1"})
        err = rr._validate_ledger_block(_fenced(bad), "deliberation")
        self.assertEqual(err, "`claims` is not an array")

    def test_item_not_object_fails(self):
        bad = dict(VALID_DELIBERATION, options=["not-an-object"])
        err = rr._validate_ledger_block(_fenced(bad), "deliberation")
        self.assertEqual(err, "options[0] is not an object")

    def test_missing_required_key_fails(self):
        bad_claim = dict(VALID_DELIBERATION["claims"][0])
        del bad_claim["resolution_evidence"]
        bad = dict(VALID_DELIBERATION, claims=[bad_claim])
        err = rr._validate_ledger_block(_fenced(bad), "deliberation")
        self.assertEqual(err, "claims[0] missing resolution_evidence")

    def test_no_fenced_block_fails(self):
        err = rr._validate_ledger_block("prose with no JSON", "deliberation")
        self.assertIn("missing fenced JSON block", err)

    def test_empty_arrays_pass(self):
        verdict = _fenced({"options": [], "claims": [], "positions": []})
        self.assertIsNone(rr._validate_ledger_block(verdict, "deliberation"))


class RetryPrompt(unittest.TestCase):
    def test_deliberation_schema_in_retry(self):
        prompt = rr._ledger_retry_prompt("old", "missing positions", "deliberation")
        self.assertIn('"options"', prompt)
        self.assertIn('"claims"', prompt)
        self.assertIn('"positions"', prompt)
        self.assertIn("missing positions", prompt)

    def test_objections_retry_unchanged(self):
        prompt = rr._ledger_retry_prompt("old", "err", "objections")
        self.assertIn('"objections"', prompt)
        self.assertNotIn('"positions"', prompt)


class AdversarialRegression(unittest.TestCase):
    def test_objections_valid(self):
        block = _fenced({"objections": [{
            "id": "J1-O1", "claim": "x", "required_evidence": "y",
            "severity": "high", "status": "open"}]})
        self.assertIsNone(rr._validate_ledger_block(block, "objections"))

    def test_responses_valid(self):
        block = _fenced({"responses": [{
            "id": "J1-O1", "response": "conceded", "evidence": "e",
            "answer_change": "c"}]})
        self.assertIsNone(rr._validate_ledger_block(block, "responses"))


def _opencode_event(ev_type, session_id, part):
    return json.dumps({"type": ev_type, "timestamp": 1788893338749,
                       "sessionID": session_id, "part": part})


class OpencodeStreamParsing(unittest.TestCase):
    SID = "ses_f7da5f2ddffe1tJKjtlv4RoLBZ"

    def _step_finish(self, tokens, cost):
        part = {"type": "step-finish", "reason": "stop", "tokens": tokens,
                "cost": cost}
        return _opencode_event("step_finish", self.SID, part)

    def _step(self, inp, out, reasoning, cache_read, cache_write, cost):
        tokens = {"total": inp + out + reasoning + cache_read + cache_write,
                  "input": inp, "output": out, "reasoning": reasoning,
                  "cache": {"write": cache_write, "read": cache_read}}
        return self._step_finish(tokens, cost)

    def test_single_step_probe_shape(self):
        # Mirrors a real `opencode run --format json` reply: step_start, one
        # text event, one step_finish.
        stream = "\n".join([
            _opencode_event("step_start", self.SID, {"type": "step-start"}),
            _opencode_event("text", self.SID,
                            {"type": "text", "text": "OK"}),
            self._step(497, 3, 18, 6720, 0, 0.000143325),
        ])
        verdict, sid, tokens, cost = rr._parse_opencode_stream(stream)
        self.assertEqual(verdict, "OK")
        self.assertEqual(sid, self.SID)
        self.assertEqual(tokens, {"input": 497, "output": 21, "cache_read": 6720,
                                  "cache_creation": 0, "total": 7238})
        self.assertEqual(cost, 0.000143)

    def test_multi_step_sums_tokens_and_cost(self):
        stream = "\n".join([
            _opencode_event("step_start", self.SID, {"type": "step-start"}),
            _opencode_event("text", self.SID, {"type": "text", "text": "part 1"}),
            self._step(100, 10, 0, 200, 0, 0.001),
            _opencode_event("text", self.SID, {"type": "text", "text": "part 2"}),
            self._step(50, 5, 5, 30, 7, 0.002),
        ])
        verdict, sid, tokens, cost = rr._parse_opencode_stream(stream)
        self.assertEqual(verdict, "part 1\npart 2")
        self.assertEqual(tokens, {"input": 150, "output": 20, "cache_read": 230,
                                  "cache_creation": 7, "total": 407})
        self.assertEqual(cost, 0.003)

    def test_no_cost_reports_none(self):
        part = {"type": "step-finish", "reason": "stop",
                "tokens": {"input": 1, "output": 1}}
        stream = "\n".join([
            _opencode_event("text", self.SID, {"type": "text", "text": "x"}),
            _opencode_event("step_finish", self.SID, part),
        ])
        verdict, _, tokens, cost = rr._parse_opencode_stream(stream)
        self.assertEqual(verdict, "x")
        self.assertEqual(tokens["total"], 2)
        self.assertIsNone(cost)

    def test_timeout_partial_text_recovered(self):
        # A killed run may have printed text events but no step_finish.
        stream = _opencode_event("text", self.SID,
                                 {"type": "text", "text": "partial"})
        verdict, sid, tokens, cost = rr._parse_opencode_stream(stream)
        self.assertEqual(verdict, "partial")
        self.assertEqual(sid, self.SID)
        self.assertIsNone(tokens)
        self.assertIsNone(cost)

    def test_fallback_text_part_shape(self):
        # Event-shape drift: text under a non-"text" top-level type (e.g.
        # message.part.updated) is used only when no primary text event exists.
        primary = _opencode_event("text", self.SID,
                                  {"type": "text", "text": "primary"})
        updated = _opencode_event("message.part.updated", self.SID,
                                  {"type": "text", "text": "primary"})
        verdict, _, _, _ = rr._parse_opencode_stream(primary + "\n" + updated)
        self.assertEqual(verdict, "primary")  # not counted twice
        verdict, _, _, _ = rr._parse_opencode_stream(updated)
        self.assertEqual(verdict, "primary")  # fallback still finds it

    def test_non_text_parts_ignored(self):
        tool = _opencode_event("message.part.updated", self.SID,
                               {"type": "tool", "tool": "bash",
                                "state": {"status": "completed"}})
        reasoning = _opencode_event("reasoning", self.SID,
                                    {"type": "reasoning", "text": "hmm"})
        verdict, _, _, _ = rr._parse_opencode_stream(tool + "\n" + reasoning)
        self.assertEqual(verdict, "")

    def test_session_id_updates_across_events(self):
        new_sid = "ses_new"
        stream = "\n".join([
            _opencode_event("step_start", self.SID, {"type": "step-start"}),
            _opencode_event("text", new_sid, {"type": "text", "text": "hi"}),
        ])
        _, sid, _, _ = rr._parse_opencode_stream(stream)
        self.assertEqual(sid, new_sid)

    def test_empty_or_garbage_stream(self):
        verdict, sid, tokens, cost = rr._parse_opencode_stream("")
        self.assertEqual((verdict, sid, tokens, cost), ("", None, None, None))
        verdict, sid, tokens, cost = rr._parse_opencode_stream(
            "some warning line\nnot json\n")
        self.assertEqual((verdict, sid, tokens, cost), ("", None, None, None))


class OutputSchema(unittest.TestCase):
    SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "..", "..", "ai-review", "references",
                               "findings.schema.json")

    def setUp(self):
        with open(self.SCHEMA_PATH, encoding="utf-8") as fh:
            self.schema = json.load(fh)
        self.ok = {"summary": "Ship.", "verdict": "CLEAN", "questions": [],
                   "findings": [{"id": "F1", "severity": "nit",
                                 "dimension": "docs", "file": "a.py",
                                 "line": "3", "claim": "c", "evidence": "e",
                                 "fix_suggestion": "f", "confidence": 0.5,
                                 "pre_existing": False, "status": "open"}]}

    def test_bare_json_passes(self):
        obj, err = rr._parse_structured(json.dumps(self.ok), self.schema)
        self.assertIsNone(err)
        self.assertEqual(obj["verdict"], "CLEAN")

    def test_fenced_fallback_passes(self):
        obj, err = rr._parse_structured(_fenced(self.ok), self.schema)
        self.assertIsNone(err)

    def test_bad_enum_confidence_and_missing_key_fail(self):
        for mutate in (lambda o: o.update(verdict="LGTM"),
                       lambda o: o["findings"][0].update(confidence=1.5),
                       lambda o: o["findings"][0].pop("file"),
                       lambda o: o.update(extra=1)):
            bad = json.loads(json.dumps(self.ok))
            mutate(bad)
            obj, err = rr._parse_structured(json.dumps(bad), self.schema)
            self.assertIsNone(obj)
            self.assertIsNotNone(err)

    def test_prose_fails(self):
        self.assertEqual(rr._parse_structured("looks fine", self.schema),
                         (None, "answer is not JSON"))

    def test_codex_read_only_and_schema_flags(self):
        seen = {}
        orig = rr._run
        rr._run = lambda cmd, *a: (seen.setdefault("cmd", cmd), (0, "", "", 0.0, False))[1]
        try:
            rr.run_codex({"name": "j", "cli": "codex", "read_only": True,
                          "session_id": "t1", "output_schema": "/s.json"},
                         "/p", "x", 10, "/nonexistent/last.txt")
        finally:
            rr._run = orig
        cmd = seen["cmd"]
        self.assertEqual(cmd[:4], ["codex", "exec", "resume", "t1"])
        self.assertIn('sandbox_mode="read-only"', cmd)
        self.assertIn('approval_policy="never"', cmd)
        self.assertEqual(cmd[cmd.index("--output-schema") + 1], "/s.json")


class AgyStreamParsing(unittest.TestCase):
    CID = "bfb79ff5-1c44-40a3-822c-820567bcad71"

    def test_single_turn_stream(self):
        stream = "\n".join([
            json.dumps({"event": "init", "conversation_id": self.CID,
                        "init": {"model": "gemini-4-neon-high"}}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": self.CID, "step_index": 1,
                "state": "ACTIVE", "step_type": "agent_response",
                "text_delta": "Hello "}}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": self.CID, "step_index": 1,
                "state": "DONE", "step_type": "agent_response",
                "text_delta": "world\n"}}),
            json.dumps({"event": "result", "result": {
                "conversation_id": self.CID, "status": "SUCCESS",
                "response": "Hello world\n",
                "usage": {"input_tokens": 1000, "output_tokens": 20,
                          "thinking_tokens": 30, "cache_read_tokens": 500,
                          "total_tokens": 1550}}}),
        ])
        obj, verdict, sid, usage, model = rr._parse_agy_stream(stream)
        self.assertEqual(obj["status"], "SUCCESS")
        self.assertEqual(verdict, "Hello world")
        self.assertEqual(sid, self.CID)
        self.assertEqual(model, "gemini-4-neon-high")
        self.assertEqual(rr._token_summary(usage), {
            "input": 1000, "output": 50, "cache_read": 500,
            "cache_creation": 0, "total": 1550,
        })

    def test_structured_output_preferred_over_concatenated_response(self):
        # agy may concatenate earlier intermediate text with the JSON object in
        # result.response; structured_output carries the schema-enforced object.
        stream = json.dumps({"event": "result", "result": {
            "conversation_id": self.CID, "status": "SUCCESS",
            "response": '```json\n{"wrong": 1}\n```\n{"ok":true}\n',
            "structured_output": {"ok": True},
        }})
        _, verdict, sid, _, _ = rr._parse_agy_stream(stream, want_structured=True)
        self.assertEqual(sid, self.CID)
        self.assertEqual(json.loads(verdict), {"ok": True})

    def test_timeout_recovers_partial_deltas_and_conversation_id(self):
        stream = "\n".join([
            json.dumps({"event": "init", "conversation_id": self.CID}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": self.CID, "step_index": 1,
                "state": "ACTIVE", "step_type": "agent_response",
                "text_delta": "part 1 "}}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": self.CID, "step_index": 1,
                "state": "ACTIVE", "step_type": "agent_response",
                "text_delta": "part 2"}}),
        ])
        obj, verdict, sid, _, _ = rr._parse_agy_stream(stream)
        self.assertIsNone(obj)
        self.assertEqual(verdict, "part 1 part 2")
        self.assertEqual(sid, self.CID)

    def test_empty_or_garbage_stream(self):
        self.assertEqual(rr._parse_agy_stream(""), (None, "", None, None, None))
        self.assertEqual(rr._parse_agy_stream("warning: blah\nnot json\n"),
                         (None, "", None, None, None))


class AgyRunner(unittest.TestCase):
    def test_flags_stdin_and_resume(self):
        seen = {}
        orig = rr._run
        res_ev = json.dumps({"event": "result", "result": {
            "conversation_id": "c-2", "status": "SUCCESS", "response": "OK",
            "usage": {"input_tokens": 10, "output_tokens": 5,
                      "thinking_tokens": 2, "cache_read_tokens": 3},
        }})

        def fake_run(cmd, cwd, stdin_text, timeout):
            seen["cmd"] = cmd
            seen["stdin"] = stdin_text
            return 0, res_ev + "\n", "", 1.2, False

        rr._run = fake_run
        try:
            res = rr.run_agy({
                "name": "agy", "cli": "agy", "session_id": "c-1",
                "model": "gemini-4-neon-high", "effort": "high",
                "output_schema": "/s.json",
            }, "/p", "hello prompt", 30)
        finally:
            rr._run = orig

        cmd = seen["cmd"]
        self.assertEqual(cmd[0], "agy")
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
        self.assertEqual(cmd[cmd.index("--conversation") + 1], "c-1")
        self.assertEqual(cmd[cmd.index("--model") + 1], "gemini-4-neon-high")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        self.assertEqual(cmd[cmd.index("--json-schema") + 1], "/s.json")
        settings = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertIn("write_file(*)", settings["permissions"]["deny"])
        self.assertIn("command(*)", settings["permissions"]["allow"])
        self.assertEqual(json.loads(seen["stdin"]), {
            "event": "user", "message": {"content": "hello prompt"},
        })
        self.assertTrue(res["ok"])
        self.assertEqual(res["session_id"], "c-2")
        self.assertEqual(res["verdict"], "OK")
        self.assertIsNone(res["cost_usd"])
        self.assertEqual(res["tokens"], {
            "input": 10, "output": 7, "cache_read": 3,
            "cache_creation": 0, "total": 20,
        })

    def test_denied_actions_and_error_status(self):
        orig = rr._run
        denied_ev = json.dumps({"event": "result", "result": {
            "conversation_id": "c-1", "status": "SUCCESS", "response": "",
            "denied_actions": [{"action": "command", "display_name": "Bash"}],
        }})
        rr._run = lambda *a: (0, denied_ev + "\n", "", 0.5, False)
        try:
            res = rr.run_agy({"name": "agy", "cli": "agy"}, "/p", "x", 10)
        finally:
            rr._run = orig
        self.assertFalse(res["ok"])
        self.assertIn("denied_actions", res["error"])

        err_ev = json.dumps({"event": "result", "result": {
            "conversation_id": "", "status": "ERROR", "response": "",
            "error": "auth failed",
        }})
        rr._run = lambda *a: (1, err_ev + "\n", "", 0.1, False)
        try:
            res = rr.run_agy({"name": "agy", "cli": "agy"}, "/p", "x", 10)
        finally:
            rr._run = orig
        self.assertFalse(res["ok"])
        self.assertIn("auth failed", res["error"])
        self.assertFalse(rr._is_retryable(res))


if __name__ == "__main__":
    unittest.main()
