"""Offline prompt and token accounting tests for the shared runner."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_round as rr


SID = "bfb79ff5-1c44-40a3-822c-820567bcad71"
SCHEMA = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
CLEAN = json.dumps(dict(summary="Checked.", findings=[], verdict="CLEAN", questions=[]))


def codex(answer, inputs, cached, outputs):
    events = [
        dict(type="thread.started", thread_id=SID),
        dict(type="item.completed", item=dict(type="agent_message", text=answer)),
        dict(type="turn.completed", usage=dict(input_tokens=inputs, cached_input_tokens=cached,
                                               output_tokens=outputs, reasoning_output_tokens=2)),
    ]
    return 0, "\n".join(map(json.dumps, events)), "", 1, False


class PromptCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = dict(project_dir=tmp.name, raw_dir=tmp.name, round=1)
        self.prompt = self.root / "prompt"
        self.prompt.write_text("Check the callers.")
        self.agent = dict(name="judge", cli="codex", prompt_file=str(self.prompt))
        env = patch.dict(os.environ, CODEX_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def invoke(self, *events, **overrides):
        with patch.object(rr, "_run", side_effect=events) as run, patch("sys.stderr", io.StringIO()):
            result = rr.run_agent(dict(self.agent, **overrides), self.cfg)
        self.calls = [c.args for c in run.call_args_list]
        return result

    def test_prefix_hash_and_codex_accounting(self):
        prefix = self.root / "prefix"
        prefix.write_text("Read only.\nShared facts.")
        result = self.invoke(codex("Done", 100, 80, 6), prefix_file=str(prefix))
        self.assertTrue(result["ok"], result["error"])
        sent = self.calls[0][2]
        self.assertEqual(sent, prefix.read_text() + "\n\n" + self.prompt.read_text())
        self.assertEqual(result["prompt_hash"], "sha256:" + hashlib.sha256(sent.encode()).hexdigest())
        self.assertEqual(result["tokens"], dict(input=20, output=6, cache_read=80,
                                                cache_creation=0, total=106))
        self.assertEqual(result["cache_read_fraction"], 0.8)
        self.assertEqual(result["usage"]["input_tokens"], 100)
        self.assertFalse(any("tool_output_token_limit" in arg for arg in self.calls[0][0]))

    def test_resume_uses_only_prelaunch_counts(self):
        sessions = self.root / "sessions/1970/01/01"
        sessions.mkdir(parents=True)

        def count(second, inputs, cached, outputs):
            total = dict(input_tokens=inputs, cached_input_tokens=cached, output_tokens=outputs)
            return json.dumps(dict(type="event_msg", timestamp=f"1970-01-01T00:00:0{second}Z",
                                   payload=dict(type="token_count", info=dict(total_token_usage=total))))

        (sessions / f"rollout-stamp-{SID}.jsonl").write_text("\n".join([
            count(1, 100, 80, 5), count(2, 200, 150, 8), count(4, 300, 240, 20)]))
        with patch.object(rr.time, "time", return_value=3):
            res = self.invoke(codex("Done", 300, 240, 20), session_id=SID, tool_output_token_limit=4000)
        self.assertEqual(res["tokens"], dict(input=10, output=12, cache_read=90, cache_creation=0, total=112))
        self.assertEqual(res["cache_read_fraction"], 0.9)
        self.assertIn("tool_output_token_limit=4000", self.calls[0][0])

    def test_unknown_or_inconsistent_codex_delta_is_not_a_full_thread(self):
        res = self.invoke(codex("Done", 120, 100, 20), session_id=SID)
        self.assertTrue(res["ok"])
        self.assertIsNone(res["tokens"])
        self.assertIsNone(res["cache_read_fraction"])
        self.assertEqual(res["usage"]["cached_input_tokens"], 100)
        for inputs, cached, outputs in [(121, 100, 3), (110, 70, 10), (10, 1, 21), (10, 11, 5)]:
            before = dict(input_tokens=inputs, cached_input_tokens=cached, output_tokens=outputs)
            self.assertIsNone(rr._codex_tokens(res["usage"], before))

    def test_schema_repair_keeps_native_schema_and_uses_attempt_delta(self):
        bad = "Long invalid answer. " * 1000
        result = self.invoke(codex(bad, 1000, 800, 50), codex(CLEAN, 1100, 875, 70),
                             output_schema=str(SCHEMA), read_only=True, tool_output_token_limit=4000)
        self.assertTrue(result["ok"], result["error"])
        cmd, _, sent, _ = self.calls[1]
        self.assertEqual(cmd[:4], ["codex", "exec", "resume", SID])
        self.assertIn("--output-schema", cmd)
        self.assertIn('sandbox_mode="read-only"', cmd)
        self.assertIn("tool_output_token_limit=4000", cmd)
        self.assertNotIn(bad, sent)
        self.assertNotIn("ai-review findings", sent)
        self.assertIn("answer is not JSON", sent)
        first, second = result["attempts"]
        self.assertEqual(first["tokens"]["total"], 1050)
        self.assertEqual(second["tokens"]["total"], 120)
        self.assertEqual(second["cache_read_fraction"], .75)
        self.assertEqual(result["tokens"], second["tokens"])
        self.assertEqual(second["prompt_chars"], len(sent))
        self.assertNotEqual(first["prompt_hash"], second["prompt_hash"])

    def test_ledger_repair_without_session_keeps_answer(self):
        def claude(body, sid):
            usage = dict(input_tokens=20, cache_creation_input_tokens=10, cache_read_input_tokens=70,
                         output_tokens=5)
            return 0, json.dumps(dict(type="result", session_id=sid, result=body, usage=usage,
                                      total_cost_usd=.03)), "", 1, False

        for sid in (None, "same"):
            bad = "Unique invalid ledger"
            res = self.invoke(claude(bad, sid), claude('```json\n{"objections":[]}\n```', sid),
                              cli="claude", ledger="objections")
            self.assertTrue(res["ok"], res["error"])
            self.assertEqual(bad in self.calls[1][2], sid is None)
            self.assertEqual(res["attempts"][0]["cost_usd"], .03)
            self.assertEqual(res["tokens"]["total"], 105)
            self.assertEqual(res["cache_read_fraction"], .7)

    def test_opencode_schema_prefix_and_sessionless_fallback(self):
        for sid in (None, "opencode-session"):
            def event(text):
                return 0, json.dumps(dict(type="text", sessionID=sid, part=dict(text=text))), "", 1, False

            result = self.invoke(event("malformed"), event(CLEAN), cli="opencode", output_schema=str(SCHEMA))
            self.assertTrue(result["ok"], result["error"])
            initial, repair = (call[2] for call in self.calls)
            self.assertLess(initial.index("ai-review findings"), initial.index(self.prompt.read_text()))
            self.assertEqual("ai-review findings" in repair, sid is None)
            self.assertEqual("malformed" in repair, sid is None)

    def test_codex_failure_has_separate_usage_before_transient_retry(self):
        failed = dict(type="turn.failed", error="connection dropped",
                      usage=dict(input_tokens=100, cached_input_tokens=75, output_tokens=1))
        result = self.invoke((1, json.dumps(failed), "", 1, False), codex("OK", 50, 0, 2))
        self.assertTrue(result["ok"])
        first, second = result["attempts"]
        self.assertEqual(first["tokens"]["total"], 101)
        self.assertEqual(first["cache_read_fraction"], .75)
        self.assertEqual(second["cache_read_fraction"], 0)
        self.assertEqual(second["tokens"]["total"], 52)

    def test_frozen_diff_is_literal_last_and_blind(self):
        self.cfg["scope"] = dict(mode="paths")
        self.agent.pop("prompt_file")
        self.agent.update(frozen_diff_file=str(self.prompt), read_only=True, output_schema=str(SCHEMA))
        prefixes = []
        for diff in ("+{DIFF} {ID_PREFIX}\r\n", "-old\n+new\n"):
            self.prompt.write_bytes(diff.encode())
            result = self.invoke(codex(CLEAN, 10, 0, 5))
            self.assertTrue(result["ok"], result["error"])
            sent = self.calls[0][2]
            self.assertTrue(sent.endswith("<diff>\n" + diff + "\n</diff>\n"))
            prefix = sent.split("<diff>")[0]
            self.assertIn("F1, F2", prefix)
            self.assertNotIn("prior_issues", sent)
            prefixes.append(prefix)
        self.assertEqual(*prefixes)
        for overrides in (dict(session_id=SID), dict(required_ids=["F1"]), dict(read_only=False),
                          dict(prefix_file="extra"), dict(prompt_file="manual")):
            self.assertFalse(self.invoke(**overrides)["ok"])
            self.assertEqual(self.calls, [])

    def test_no_immediate_retry_of_exhausted_quota(self):
        error = "Individual quota reached. Resets in 122h0m27s."
        event = dict(event="result", result=dict(status="ERROR", error=error))
        res = self.invoke((1, json.dumps(event), "", 1, False), cli="agy")
        self.assertFalse(res["ok"])
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(rr._is_retryable(dict(res, error="429 rate limit, retry now")))


if __name__ == "__main__":
    unittest.main()
