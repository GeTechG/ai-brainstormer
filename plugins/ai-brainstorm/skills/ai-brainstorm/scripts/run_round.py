#!/usr/bin/env python3
"""
run_round.py - run one round of an AI brainstorm.

Invokes each participating CLI agent (claude, codex, opencode, agy, ...) in PARALLEL,
capturing each agent's verdict text and its CLI session id.
This is the mechanical core of the ai-brainstorm skill: the orchestrator
(Claude running the skill) decides *what* prompt each agent gets and *whether*
to run another round; this script just runs the calls reliably.

Why a script and not raw Bash from the orchestrator:
  - Parallel subprocess management with timeouts is fiddly and error-prone.
  - The CLIs have different flags, output formats, and failure modes.
    In particular `codex exec` can exit 0 even when it failed, so success
    must be judged by "did we actually get an answer", not the exit code.
  - Centralising that here means the orchestrator never has to remember CLI
    flags - it just writes a config and reads back structured JSON.

USAGE
  python3 run_round.py --config <round-config.json>   # run a round
  python3 run_round.py --config <round-config.json> --fingerprint  # no agents
  python3 run_round.py --check                        # preflight CLIs + auth
  python3 run_round.py --check --cli claude --cli codex  # just these CLIs
  python3 run_round.py --check --probe-claude         # opt in to paid test

ROUND CONFIG JSON
{
  "project_dir": "/abs/path/to/project",   # agents run with this as cwd / -C
  "raw_dir":     "/abs/path/.../<slug>/.raw",  # debug logs go here
  "timeout_seconds": 1800,                 # per-agent wall-clock cap
  "round": 1,
  "scope": {"mode":"branch","base":"main","branch":"HEAD"},  # optional review scope
  "expected_fingerprint": "sha256:...",    # required for scoped launches
  "work": {"id":"stable-task-key","cycle":"first","after":0},  # scoped reviews only
  "agents": [
    {"name": "claude", "cli": "claude", "model": null, "effort": null,
     "session_id": null, "prompt_file": "/abs/prompt-claude.md"},
    {"name": "codex",  "cli": "codex",  "model": null, "effort": null,
     "session_id": null, "prompt_file": "/abs/prompt-codex.md"},
    {"name": "opencode", "cli": "opencode", "model": null, "effort": null,
     "session_id": null, "prompt_file": "/abs/prompt-opencode.md"},
    {"name": "agy", "cli": "agy", "model": null, "effort": null,
     "session_id": null, "prompt_file": "/abs/prompt-agy.md"}
  ]
}
  - session_id null/absent  -> fresh session (round 1)
  - session_id set          -> resume that session (round 2+)
  - prefix_file             -> optional stable instructions before prompt_file
  - frozen_diff_file        -> use the bundled blind review prompt and this
                               artifact instead of prefix_file and prompt_file
  - top-level diff_review   -> pinned full/update/final workflow, see
                               ai-review/references/incremental-review.md
  - tool_output_token_limit -> optional positive per-tool limit for Codex
  - read_only true          -> codex only: force `sandbox_mode="read-only"` and
                               `approval_policy="never"` for this run instead
                               of inheriting ~/.codex/config.toml (claude,
                               opencode, and agy are already read-only via
                               disabled edit tools / the `plan` agent /
                               `write_file(*)` deny permission rule)
  - output_schema <abs path> -> JSON Schema the final answer must match. claude
                               and agy get it via --json-schema, codex via
                               --output-schema (enforced by the CLI);
                               opencode gets it before the prompt body. The
                               answer is validated, retried once in the same
                               session on mismatch, and returned parsed as
                               `structured`.
  - model null/absent       -> the CLI's default model
  - effort null/absent      -> CLI default, otherwise model-dependent
  - ledger                  -> objections, responses, deliberation, stance or
                               null for prose. Omit for legacy autodetection.
  - required_ids            -> previously open ids required in this finding,
                               objection or response array

RESULT JSON (printed to stdout)
{
  "ok": true,
  "round": 1,
  "git_guard": {"available": true, "mutated_tree": false, ...},
  "results": [
    {"name": "claude", "cli": "claude", "ok": true,
     "model": "<reported model or configured selector>",
     "model_source": "reported",  # reported, configured, or unknown
     "session_id": "<feed this into next round's config>",
     "verdict": "<full text of the agent's answer>",
     "structured": null,        # parsed JSON when output_schema was set
     "prompt_chars": 12000,
     "prompt_hash": "sha256:...",
     "exit_code": 0, "duration_seconds": 123.4, "timed_out": false,
     "cost_usd": 0.42,
     "cache_read_fraction": 0.8,
     "tokens": {"input": 200, "output": 50, "cache_read": 800,
                "cache_creation": 0, "total": 1050},
     "error": null}

`cost_usd` is the dollar cost when the CLI reports one (claude and opencode),
else null (codex and agy report none). `tokens` is a normalized usage summary
for all CLIs, so cost can be logged symmetrically even when `cost_usd` is null.
Either may be null if the CLI did not report usage.
  ]
}

Explicit reviews also keep respondent state in the Git common directory. It
never touches the curated brainstorms/ files - that is the orchestrator's job.
Standard library only; no dependencies.
"""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path


# --------------------------------------------------------------------------
# subprocess helper
# --------------------------------------------------------------------------

def _run(cmd, cwd, stdin_text, timeout):
    """Run a command, feed stdin_text, return (code, stdout, stderr, secs, timed_out).

    Uses Popen so that on timeout we can kill the process and still recover
    whatever partial output it produced - a long investigation that overran
    may still have written a usable verdict.
    """
    start = time.time()
    proc = subprocess.Popen(
        cmd, cwd=cwd,
        # Marks headless agents so the ai-review stop gate (a Stop hook /
        # opencode plugin they would otherwise load) skips their turns.
        env=dict({k: v for k, v in os.environ.items() if k != "AI_REVIEW_WORK_ID"},
                 AI_REVIEW_JUDGE="1"),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        try:
            stdout, stderr = proc.communicate(timeout=30)
        except Exception:
            stdout, stderr = "", ""
    return proc.returncode, stdout or "", stderr or "", time.time() - start, timed_out


def _iter_json_lines(text, *, strict=False):
    """Yield every parseable JSON object found line-by-line in text."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                # Native structured_output is already an object in the
                # transport. A normal decode would silently lose duplicate keys.
                yield json.loads(line, object_pairs_hook=_unique_object if strict else None)
            except json.JSONDecodeError:
                continue


def _last_json_object(text):
    """Return the last parseable top-level JSON object in text, or None.

    `claude -p --output-format json` prints a single compact JSON object, but
    scanning from the end is robust to any stray warning lines printed first.
    """
    text = text.strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    found = None
    for obj in _iter_json_lines(text):
        found = obj
    return found


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key: %s" % key)
        result[key] = value
    return result


def _ledger_object(text):
    """Require one fenced ledger. Allow prose and other code samples."""
    blocks = []

    def collect(match):
        label, body = match.groups()
        if label.lower() == "json" or (not label and body.lstrip().startswith(("{", "["))):
            blocks.append(body)
        return ""

    prose = re.sub(r"^[ \t]*```([^\s`]*)[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*\r?$",
                   collect, text, flags=re.MULTILINE | re.DOTALL)
    if not blocks:
        raise ValueError("missing fenced JSON block")
    if len(blocks) != 1 or re.search(r'```json|\{\s*"[^"]+"\s*:', prose, re.I):
        raise ValueError("ambiguous answer: return exactly one JSON ledger")
    return json.loads(blocks[0], object_pairs_hook=_unique_object)


def _schema_errors(value, schema, path="$"):
    """Return the first mismatch of value against a small JSON Schema subset.

    Covers what the review schemas use: type (incl. type lists), enum,
    required, properties, additionalProperties=false, items, minimum/maximum.
    The CLIs enforce the schema themselves; this is the runner's backstop
    (and the only check for opencode, which has no schema flag).
    """
    types = schema.get("type")
    if types:
        types = types if isinstance(types, list) else [types]
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "boolean": lambda v: isinstance(v, bool),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "null": lambda v: v is None,
        }
        if not any(checks.get(t, lambda v: True)(value) for t in types):
            return "%s: expected %s" % (path, "|".join(types))
    if "enum" in schema and value not in schema["enum"]:
        return "%s: %r not in %s" % (path, value, schema["enum"])
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return "%s: not a finite number" % path
        if "minimum" in schema and value < schema["minimum"]:
            return "%s: below minimum %s" % (path, schema["minimum"])
        if "maximum" in schema and value > schema["maximum"]:
            return "%s: above maximum %s" % (path, schema["maximum"])
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                return "%s: missing `%s`" % (path, key)
        if schema.get("additionalProperties") is False:
            extra = [k for k in value if k not in props]
            if extra:
                return "%s: unexpected `%s`" % (path, extra[0])
        for key, sub in props.items():
            if key in value:
                err = _schema_errors(value[key], sub, "%s.%s" % (path, key))
                if err:
                    return err
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for idx, item in enumerate(value):
            err = _schema_errors(item, schema["items"], "%s[%d]" % (path, idx))
            if err:
                return err
    return None


def _check_ids(items, required_ids):
    seen = set()
    for item in items:
        ident = item.get("id")
        if not isinstance(ident, str) or not ident.strip() or ident in seen:
            return "empty or duplicate id: %r" % ident
        seen.add(ident)
    missing = set(required_ids) - seen
    if missing:
        return "missing prior ids: " + ", ".join(sorted(missing))


def _check_findings(obj, required_ids):
    items = obj["findings"]
    # Missing coverage cannot close prior issues. Keep those ids in the
    # respondent's ledger without asking a blocked judge to fabricate them.
    error = _check_ids(items, () if obj["verdict"] == "INCOMPLETE" else required_ids)
    if error:
        return error
    blocking = False
    for item in items:
        for key in ("file", "line", "claim", "evidence"):
            if not item[key].strip():
                return "%s: empty %s" % (item["id"], key)
        if not item["pre_existing"] and item["severity"] in ("important", "blocker"):
            if item["status"] == "acknowledged":
                return "%s: acknowledged cannot close a material issue" % item["id"]
            blocking |= item["status"] == "open"
    if not obj["summary"].strip():
        return "summary must identify coverage or missing inputs"
    if obj["verdict"] == "INCOMPLETE":
        return None
    expected = "CHANGES_REQUESTED" if blocking else "CLEAN"
    if obj["verdict"] != expected:
        return "verdict inconsistent with open in-scope findings, expected " + expected


def _parse_structured(verdict, schema, required_ids=()):
    """Return (obj, error): the answer parsed and checked against schema.

    Accepts a bare JSON answer (what --json-schema/--output-schema produce) or,
    as a fallback for prompt-only enforcement, a fenced JSON block.
    """
    text = (verdict or "").strip()
    # A fallback fence can have a short prose introduction. Never select
    # a winning candidate from several answers, even if only one validates.
    match = re.fullmatch(r"[^`{}\[\]]*```(?:json)?\s*(.*?)```", text, re.I | re.S)
    try:
        obj = json.loads(match.group(1) if match else text, object_pairs_hook=_unique_object)
    except json.JSONDecodeError:
        return None, "answer is not JSON"
    except ValueError as exc:
        return None, str(exc)
    error = _schema_errors(obj, schema)
    if not error and schema.get("title") == "ai-review findings":
        error = _check_findings(obj, required_ids)
    return (None, error) if error else (obj, None)


def _repair_context(previous_verdict):
    if previous_verdict is None:
        return "Correct your immediately preceding answer in this session."
    return "<previous_answer>\n%s\n</previous_answer>" % previous_verdict


def _schema_retry_prompt(previous_verdict, validation_error, schema):
    return """Read only. Do not use tools. Correct this validation error: %s
%s
Return exactly one JSON object matching the schema. Preserve evidence and
outstanding issues. Report incomplete coverage if conflicting verdicts
cannot be reconciled from the available evidence.
%s
""" % (validation_error, _repair_context(previous_verdict),
       json.dumps(schema, separators=(",", ":")) if schema is not None else "")


# Composite ledger used by the symmetric_deliberation mode. Unlike the
# adversarial-review ledgers (one top-level array), this is three arrays in one
# fenced JSON block; each maps to its required item keys.
_DELIBERATION_SCHEMAS = {
    "options": ("id", "summary", "proposed_by"),
    "claims": ("id", "claim", "supports", "decision_critical", "evidence",
               "challenged_by", "status", "resolution_evidence"),
    "positions": ("agent", "current_option", "changed_from", "change_evidence",
                  "suspect_flip"),
}


def _expected_ledger_kind(prompt_text):
    # Compatibility for configs predating the explicit ledger field. An input
    # ledger may contain "claims" even on a final stance turn.
    headings = {"## Deliberation ledger": "deliberation",
                "## Objection ledger": "objections",
                "## Objection ledger response": "responses",
                "## FINAL STANCE": "stance"}
    for line in reversed(prompt_text.splitlines()):
        title = line.split(" {#", 1)[0].strip()
        if title in headings:
            return headings[title]
    for key in ("claims", "responses", "objections"):
        if '"%s": [' % key in prompt_text:
            return "deliberation" if key == "claims" else key
    return None


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _validate_stance(obj):
    for key in ("agent", "recommended_option"):
        if not _nonempty(obj.get(key)):
            return "missing stance " + key
    for key in ("supporting_claims", "cross_side_claims", "dissents_from", "unresolved_at_close"):
        ids = obj.get(key)
        if not isinstance(ids, list) or not all(map(_nonempty, ids)):
            return "expected an array of ids for " + key
    if not isinstance(obj.get("is_synthesis"), bool):
        return "missing boolean is_synthesis"
    if obj["is_synthesis"] and len(set(obj["cross_side_claims"])) < 2:
        return "synthesis needs distinct accepted claims from multiple sides"
    if not obj["supporting_claims"] and not obj["unresolved_at_close"]:
        return "cite supporting or unresolved claims"
    return None


def _validate_deliberation_block(obj):
    if not all(key in obj for key in _DELIBERATION_SCHEMAS):
        return "expected `options`, `claims`, and `positions` arrays"
    for key, required in _DELIBERATION_SCHEMAS.items():
        value = obj.get(key)
        if not isinstance(value, list):
            return "`%s` is not an array" % key
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                return "%s[%d] is not an object" % (key, idx)
            missing = [k for k in required if k not in item]
            if missing:
                return "%s[%d] missing %s" % (key, idx, ", ".join(missing))
        if key != "positions":
            error = _check_ids(value, ())
            if error:
                return error
    for claim in obj["claims"]:
        if not isinstance(claim["decision_critical"], bool) or not isinstance(claim["challenged_by"], list):
            return "invalid decision_critical or challenged_by"
        status = claim["status"]
        if status not in ("open", "accepted", "rejected", "unresolved"):
            return "invalid claim status"
        if status == "accepted" and claim["challenged_by"]:
            return "cannot accept an outstanding challenge"
        if (claim["decision_critical"] and status in ("accepted", "rejected")
                and not _nonempty(claim["resolution_evidence"])):
            return "critical resolution needs evidence"
    return None


def _validate_ledger_block(verdict, expected, required_ids=()):
    """Return None when the expected fenced JSON ledger block is valid."""
    if not expected:
        return None
    try:
        obj = _ledger_object(verdict)
    except ValueError as exc:
        return str(exc)
    if not isinstance(obj, dict):
        return "expected a JSON ledger object"
    if expected == "stance":
        return _validate_stance(obj)
    if expected == "deliberation":
        return _validate_deliberation_block(obj)
    required = ("id", "claim", "required_evidence", "severity", "status")
    if expected == "responses":
        required = ("id", "response", "evidence", "answer_change")

    value = obj.get(expected)
    if not isinstance(value, list):
        return "missing fenced JSON block with top-level `%s` array" % expected
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            return "%s[%d] is not an object" % (expected, idx)
        missing = [key for key in required if key not in item]
        if missing:
            return "%s[%d] missing %s" % (
                expected, idx, ", ".join(missing))
        if not all(_nonempty(item[key]) for key in required):
            return "empty or non-string field in %s[%d]" % (expected, idx)
        if expected == "responses":
            if item["response"] not in ("conceded", "rebutted"):
                return "invalid response"
        else:
            if item["status"] not in ("open", "closed") or item["severity"] not in ("high", "medium", "low"):
                return "invalid objection status or severity"
            if item["status"] == "closed" and not all(
                    _nonempty(item.get(k)) for k in ("closed_by", "closure_evidence")):
                return "closed objection needs closed_by and closure_evidence"
    return _check_ids(value, required_ids)


def _ledger_retry_prompt(previous_verdict, validation_error, expected):
    example = {
        "deliberation": """{"options":[{"id":"P1-A","summary":"Direction","proposed_by":"P1"}],
"claims":[{"id":"P1-C1","claim":"Assertion","supports":"P1-A","decision_critical":true,
"evidence":"Observation","challenged_by":[],"status":"open","resolution_evidence":null}],
"positions":[{"agent":"P1","current_option":"P1-A","changed_from":null,
"change_evidence":null,"suspect_flip":false}]}""",
        "stance": """{"agent":"P1","recommended_option":"P1-A","supporting_claims":["P1-C1"],
"is_synthesis":false,"cross_side_claims":[],"dissents_from":[],"unresolved_at_close":[]}""",
        "responses": """{"responses":[{"id":"J1-O1","response":"rebutted",
"evidence":"Check and result","answer_change":"Reason to keep the answer"}]}""",
        "objections": """{"objections":[{"id":"J1-O1","claim":"Contested claim",
"required_evidence":"Decisive check","severity":"high","status":"open",
"closed_by":null,"closure_evidence":null}]}""",
    }[expected]
    return """Read only. Do not use tools. Preserve your substantive answer.
Validation error: %s
%s
Return the corrected answer with one fenced JSON block. Follow the example
shape with your actual ids and values. Leave unsupported closures open.
```json
%s
```
""" % (validation_error, _repair_context(previous_verdict), example)


# --------------------------------------------------------------------------
# claude
# --------------------------------------------------------------------------

def _extract_text_from_content(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict):
            text = item.get("text") or item.get("content")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def _parse_claude_stream(stdout, want_structured=False):
    """Best-effort parser for `claude --output-format stream-json`.

    Claude Code stream events have changed over time, so this accepts both the
    documented result object and common assistant/content/delta shapes. The
    important reliability property is that timeout runs can still return the
    session id and any assistant text printed before the process was killed.
    """
    session_id = None
    usage = None
    cost_usd = None
    result_obj = None
    text_parts = []
    assistant_text = ""
    model = None

    for ev in _iter_json_lines(stdout, strict=want_structured):
        if ev.get("session_id"):
            session_id = ev["session_id"]
        if isinstance(ev.get("usage"), dict):
            usage = ev.get("usage")
        if isinstance(ev.get("total_cost_usd"), (int, float)):
            cost_usd = ev.get("total_cost_usd")

        typ = ev.get("type")
        if typ == "system" and ev.get("subtype") == "init" and _nonempty(ev.get("model")):
            model = ev["model"]
        if typ == "result" or ev.get("subtype") in ("success", "error"):
            result_obj = ev
            continue

        if isinstance(ev.get("result"), str):
            text_parts.append(ev["result"])
        if isinstance(ev.get("delta"), str):
            text_parts.append(ev["delta"])
        if isinstance(ev.get("text"), str):
            text_parts.append(ev["text"])

        msg = ev.get("message")
        if isinstance(msg, dict):
            if typ == "assistant" and _nonempty(msg.get("model")) and msg["model"] != "<synthetic>":
                model = msg["model"]
            if isinstance(msg.get("usage"), dict):
                usage = msg.get("usage")
            text = _extract_text_from_content(msg.get("content"))
            if text:
                assistant_text = text
        text = _extract_text_from_content(ev.get("content"))
        if text:
            assistant_text = text

    if result_obj:
        if result_obj.get("session_id"):
            session_id = result_obj["session_id"]
        if isinstance(result_obj.get("usage"), dict):
            usage = result_obj.get("usage")
        if isinstance(result_obj.get("total_cost_usd"), (int, float)):
            cost_usd = result_obj.get("total_cost_usd")

    verdict = ""
    if result_obj and isinstance(result_obj.get("result"), str):
        verdict = result_obj.get("result", "").strip()
    if not verdict:
        verdict = (assistant_text or "".join(text_parts)).strip()
    return result_obj, verdict, session_id, usage, cost_usd, model


def run_claude(agent, project_dir, prompt_text, timeout):
    """Run the Claude Code CLI headless, with file-editing tools disabled.

    dontAsk denies actions which require interactive permission. Normal
    read-only commands remain available. This is not an OS sandbox.

    Plan mode is deliberately NOT used: in headless mode it diverts the agent's
    answer into a separate plan file and returns only a short pointer, which
    breaks verdict capture. `stream-json` is used instead of final-only JSON so
    a timeout can still recover the session id and partial assistant text.
    """
    cmd = [
        "claude", "-p", "--output-format", "stream-json",
        # Newer claude CLIs reject `-p --output-format stream-json` without
        # `--verbose`; it streams the same JSONL events the parser already reads.
        "--verbose",
        "--include-partial-messages",
        "--permission-mode", "dontAsk",
        "--disallowedTools", "Write,Edit,MultiEdit,NotebookEdit,Agent,Task",
    ]
    if agent.get("session_id"):
        cmd += ["--resume", agent["session_id"]]
    if agent.get("model"):
        cmd += ["--model", agent["model"]]
    if agent.get("effort"):
        # claude reasoning effort: low|medium|high|xhigh|max
        cmd += ["--effort", agent["effort"]]
    if agent.get("_schema_text"):
        cmd += ["--json-schema", agent["_schema_text"]]

    code, out, err, secs, timed_out = _run(cmd, project_dir, prompt_text, timeout)

    try:
        obj, verdict, session_id, usage, cost_usd, model = _parse_claude_stream(
            out, want_structured=bool(agent.get("_schema_text")))
    except ValueError as exc:
        return _result(agent, code, secs, timed_out, out, err, ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None, error=str(exc))
    if agent.get("_schema_text") and obj and obj.get("structured_output") is not None:
        data = obj["structured_output"]
        verdict = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    if not timed_out and (obj is None or code != 0):
        tail = str(err or (obj or {}).get("result") or out)[-600:].strip()
        return _result(agent, code, secs, timed_out, out, err, ok=False,
                       verdict=verdict, session_id=session_id or agent.get("session_id"),
                       cost_usd=cost_usd, error="claude failed or incomplete: " + tail,
                       tokens=_token_summary(usage), reported_model=model)

    is_error = bool(obj and obj.get("is_error"))
    if obj and obj.get("subtype") not in (None, "success"):
        is_error = True
    ok = (not is_error) and bool(verdict) and not timed_out
    error = None
    if timed_out and verdict:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds" % timeout
    elif is_error:
        error = "claude reported error (subtype=%s): %s" % (
            obj.get("subtype"), str(obj.get("result") or err)[-600:].strip())
    elif not verdict:
        error = "claude returned an empty result"
    res = _result(agent, code, secs, timed_out, out, err, ok=ok,
                  verdict=verdict,
                  session_id=session_id or agent.get("session_id"),
                  cost_usd=cost_usd,
                  tokens=_token_summary(usage), error=error, reported_model=model)
    res["usage"] = usage
    return res


# --------------------------------------------------------------------------
# codex
# --------------------------------------------------------------------------

def _codex_session_info(session_id, started_at):
    """Read the current model and last pre-launch token total in one pass."""
    if not _nonempty(session_id) or not re.fullmatch(r"[0-9a-f-]{36}", session_id):
        return None, None
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    model, model_time = None, started_at
    baseline, baseline_time = None, -math.inf
    try:
        for rollout in (codex_home / "sessions").glob("*/*/*/rollout-*-%s.jsonl" % session_id):
            with rollout.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    if '"turn_context"' not in line and '"token_count"' not in line:
                        continue
                    for event in _iter_json_lines(line):
                        payload = event.get("payload")
                        stamp = event.get("timestamp")
                        if not isinstance(payload, dict) or not isinstance(stamp, str):
                            continue
                        try:
                            event_time = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                        except (OSError, OverflowError, ValueError):
                            continue
                        if (event.get("type") == "turn_context" and event_time >= model_time
                                and _nonempty(payload.get("model"))):
                            model, model_time = payload["model"], event_time
                        elif (event.get("type") == "event_msg" and payload.get("type") == "token_count"
                              and baseline_time <= event_time < started_at
                              and isinstance(payload.get("info"), dict)):
                            baseline = payload["info"].get("total_token_usage")
                            baseline_time = event_time
    except OSError:
        baseline = None
    return model, baseline


def _codex_tokens(usage, baseline):
    """Codex counts cache reads inside input and reasoning inside output."""
    if not isinstance(usage, dict) or not isinstance(baseline, dict):
        return None
    delta = {}
    for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
        after, before = usage.get(key), baseline.get(key)
        if type(after) is not int or type(before) is not int or not 0 <= before <= after:
            return None
        delta[key] = after - before
    if baseline["cached_input_tokens"] > baseline["input_tokens"]:
        return None
    return _token_summary(delta)


def run_codex(agent, project_dir, prompt_text, timeout, last_msg_file):
    """Run the Codex CLI headless, inheriting the user's global permissions.

    By default the runner does not override `sandbox_mode`, `approval_policy`,
    or permission profiles. `~/.codex/config.toml` is the single source of
    truth, so global MCP approvals and network access keep working. An agent
    with `read_only: true` (ai-review judges) is forced into the read-only
    sandbox with approvals off instead. `-o`
    mirrors the final answer to a file. The session id is the `thread_id` from
    the first `thread.started` JSONL event - feed it back to `codex exec resume`
    for later rounds.

    Note: `codex exec` can exit 0 even on failure, so success is judged by
    whether an actual answer came back, not by the exit code.
    """
    common = [
        "--json", "--skip-git-repo-check",
        "-o", last_msg_file,
    ]
    if agent.get("session_id"):
        # resume keeps the original session's working directory; no -C here.
        cmd = ["codex", "exec", "resume", agent["session_id"], "-"] + common
    else:
        cmd = ["codex", "exec"] + common + ["-C", project_dir]
    if agent.get("model"):
        cmd += ["-m", agent["model"]]
    if agent.get("effort"):
        # -c also works on versions predating --effort.
        cmd += ["-c", "model_reasoning_effort=%s" % agent["effort"]]
    limit = agent.get("tool_output_token_limit")
    if limit is not None:
        if type(limit) is not int or limit <= 0:
            return _result(agent, -1, 0, False, "", "", ok=False, verdict="",
                           session_id=agent.get("session_id"), cost_usd=None,
                           error="tool_output_token_limit must be a positive integer")
        cmd += ["-c", "tool_output_token_limit=%d" % limit]
    if agent.get("read_only"):
        # Hard OS sandbox for judges, regardless of the user's global
        # sandbox_mode (e.g. workspace-write). Works for `exec resume` too.
        cmd += ["-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"']
    if agent.get("output_schema"):
        cmd += ["--output-schema", agent["output_schema"]]

    # clear any stale -o file from a previous attempt
    try:
        os.remove(last_msg_file)
    except OSError:
        pass

    started_at = time.time()
    code, out, err, secs, timed_out = _run(cmd, project_dir, prompt_text, timeout)

    session_id = agent.get("session_id")
    usage = None
    last_agent_msg = ""
    completed = False
    failure = None
    for ev in _iter_json_lines(out):
        if ev.get("thread_id"):
            session_id = ev["thread_id"]
        elif ev.get("session_id"):
            session_id = ev["session_id"]
        if ev.get("type") == "item.completed":
            item = ev.get("item", {})
            if item.get("type") == "agent_message" and item.get("text"):
                last_agent_msg = item["text"]
        if ev.get("type") == "turn.failed":
            failure = str(ev.get("error") or "turn.failed")
        if ev.get("type") in ("turn.completed", "turn.failed"):
            completed = ev["type"] == "turn.completed"
            if isinstance(ev.get("usage"), dict):
                usage = ev["usage"]

    verdict = ""
    try:
        with open(last_msg_file, "r", encoding="utf-8") as fh:
            verdict = fh.read().strip()
    except Exception:
        pass
    if not verdict and (completed or timed_out):
        verdict = last_agent_msg.strip()

    ok = bool(verdict) and not timed_out and not failure and code == 0
    error = None
    if timed_out and not verdict:
        error = "timed out after %ds (no answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif failure or code != 0:
        error = "codex failed: " + (failure or err or out)[-600:].strip()
    elif not verdict:
        tail = (err or out)[-600:].strip()
        error = "codex produced no agent message. tail: " + tail
    model, baseline = _codex_session_info(session_id, started_at)
    if not agent.get("session_id"):
        baseline = dict(input_tokens=0, cached_input_tokens=0, output_tokens=0)
    elif session_id != agent["session_id"]:
        baseline = None
    elif agent.get("_previous_usage") is not None:
        baseline = agent["_previous_usage"]
    res = _result(agent, code, secs, timed_out, out, err, ok=ok,
                  verdict=verdict, session_id=session_id, cost_usd=None,
                  tokens=_codex_tokens(usage, baseline), error=error, reported_model=model)
    res["usage"] = usage
    return res


# --------------------------------------------------------------------------
# opencode
# --------------------------------------------------------------------------

def _parse_opencode_stream(stdout):
    """Parse `opencode run --format json` JSONL events.

    Every event carries a top-level `sessionID`. Assistant text arrives as
    `type: "text"` events (`part.text`); each `type: "step_finish"` event
    carries that step's `tokens` (input/output/reasoning/cache.{read,write}) and
    dollar `cost` - these are summed over the run. `reasoning` counts as output.
    As a fallback (for event-shape drift across versions), `part.type == "text"`
    payloads under any other top-level type are collected too, but only used
    when no primary text event was seen - so the same text is never counted
    twice.

    Returns (verdict, session_id, tokens_summary_or_None, cost_usd_or_None).
    """
    session_id = None
    cost = 0.0
    saw_cost = False
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
    text_parts = []
    fallback_parts = []

    for ev in _iter_json_lines(stdout):
        if isinstance(ev.get("sessionID"), str):
            session_id = ev["sessionID"]
        part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
        if ev.get("type") == "text" and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        elif (part.get("type") == "text" and isinstance(part.get("text"), str)
              and ev.get("type") != "text"):
            fallback_parts.append(part["text"])
        if ev.get("type") == "step_finish":
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                cache = tokens.get("cache")
                cache = cache if isinstance(cache, dict) else {}
                totals["input"] += int(tokens.get("input") or 0)
                totals["output"] += (int(tokens.get("output") or 0)
                                     + int(tokens.get("reasoning") or 0))
                totals["cache_read"] += int(cache.get("read") or 0)
                totals["cache_creation"] += int(cache.get("write") or 0)
            if isinstance(part.get("cost"), (int, float)):
                cost += float(part["cost"])
                saw_cost = True

    verdict = "\n".join(text_parts).strip()
    if not verdict and fallback_parts:
        verdict = "\n".join(fallback_parts).strip()
    total = sum(totals.values())
    tokens_summary = dict(totals, total=total) if total else None
    return verdict, session_id, tokens_summary, (round(cost, 6) if saw_cost else None)


def run_opencode(agent, project_dir, prompt_text, timeout):
    """Run the opencode CLI headless (`opencode run`), read-only via `plan`.

    The prompt is fed on stdin (opencode reads it when stdin is not a TTY);
    `--format json` streams the JSONL events `_parse_opencode_stream` reads.
    The session id is the top-level `sessionID` - feed it back via `-s <id>`
    for later rounds.

    Read-only guarantee: the built-in `plan` agent denies file-editing tools
    (`Bash` stays available for read-only use, like the claude runner - this is
    not an OS sandbox like codex's). The prompt instructions and the post-run
    git guard are the backstops. Effort levels are provider-specific.
    """
    cmd = ["opencode", "run", "--format", "json", "--agent", "plan"]
    if agent.get("session_id"):
        # resume keeps the original session's working directory.
        cmd += ["-s", agent["session_id"]]
    model = agent.get("model")
    effort = agent.get("effort")
    if effort:
        # OpenCode v2 moved --variant into the model selector. Probe only
        # when overriding effort, so default turns need no extra process.
        help_result = subprocess.run(["opencode", "run", "--help"], cwd=project_dir,
                                     capture_output=True, text=True, timeout=20)
        help_text = help_result.stdout + help_result.stderr
        if "#variant" in help_text and "--variant" not in help_text:
            if not model:
                return _result(agent, -1, 0, False, "", "", ok=False, verdict="",
                               session_id=agent.get("session_id"), cost_usd=None,
                               error="opencode needs an explicit provider/model to set effort")
            model = model.split("#", 1)[0] + "#" + effort
        else:
            cmd += ["--variant", effort]
    if model:
        cmd += ["-m", model]

    code, out, err, secs, timed_out = _run(cmd, project_dir, prompt_text, timeout)

    verdict, session_id, tokens, cost_usd = _parse_opencode_stream(out)
    ok = bool(verdict) and not timed_out and code == 0
    error = None
    if timed_out and not verdict:
        error = "timed out after %ds (no answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif not ok:
        tail = (err or out)[-600:].strip()
        error = "opencode failed or returned no assistant text. tail: " + tail
    return _result(agent, code, secs, timed_out, out, err, ok=ok,
                   verdict=verdict,
                   session_id=session_id or agent.get("session_id"),
                   cost_usd=cost_usd, tokens=tokens, error=error)


# --------------------------------------------------------------------------
# agy (Antigravity)
# --------------------------------------------------------------------------

# Session-only settings for headless Antigravity runs: Deny > Ask > Allow, so
# `write_file(*)` blocks all file-editing tools while `read_file(*)`,
# `command(*)`, and `mcp(*)` stay available for headless investigation without
# hanging or auto-denying on interactive permission prompts.
_AGY_READONLY_SETTINGS = json.dumps({
    "permissions": {
        "deny": ["write_file(*)"],
        "allow": ["read_file(*)", "command(*)", "mcp(*)"],
    }
}, separators=(",", ":"))


def _parse_agy_stream(stdout, want_structured=False):
    """Parse `agy --output-format stream-json` NDJSON events.

    Events carry `conversation_id` at top level (`init`) or inside
    `step_update` / `result`. Assistant text streams as `step_update` events
    with `step_type == "agent_response"` and `text_delta`; the terminal
    `event == "result"` object carries `status` ("SUCCESS"|"ERROR"), `response`,
    optional `structured_output` (when `--json-schema` was passed), `error`,
    `denied_actions`, and `usage` (`input_tokens`, `output_tokens`,
    `thinking_tokens`, `cache_read_tokens`, `total_tokens`).

    When `--json-schema` is used, `result.response` may concatenate earlier
    intermediate text with the final JSON object, whereas
    `result.structured_output` holds the exact schema-enforced object - prefer
    it when present. On timeout (no `result` event), fall back to accumulated
    `text_delta` chunks so partial answers are still recovered.
    """
    session_id = None
    result_obj = None
    usage = None
    model = None
    step_order = []
    step_texts = {}

    for ev in _iter_json_lines(stdout, strict=want_structured):
        cid = ev.get("conversation_id")
        if isinstance(cid, str) and cid:
            session_id = cid

        ev_type = ev.get("event")
        if ev_type == "init":
            init = ev.get("init")
            if isinstance(init, dict) and _nonempty(init.get("model")):
                model = init["model"]
        if ev_type == "step_update":
            su = ev.get("step_update")
            if isinstance(su, dict):
                su_cid = su.get("conversation_id")
                if isinstance(su_cid, str) and su_cid:
                    session_id = su_cid
                if su.get("step_type") == "agent_response":
                    delta = su.get("text_delta")
                    if isinstance(delta, str) and delta:
                        idx = su.get("step_index")
                        if idx not in step_texts:
                            step_order.append(idx)
                            step_texts[idx] = []
                        step_texts[idx].append(delta)
                    if isinstance(su.get("usage"), dict):
                        usage = su["usage"]
        elif ev_type == "result":
            res = ev.get("result")
            if isinstance(res, dict):
                result_obj = res
                res_cid = res.get("conversation_id")
                if isinstance(res_cid, str) and res_cid:
                    session_id = res_cid
                if isinstance(res.get("usage"), dict):
                    usage = res["usage"]

    verdict = ""
    if result_obj:
        if want_structured and result_obj.get("structured_output") is not None:
            verdict = json.dumps(result_obj["structured_output"], ensure_ascii=False)
        elif isinstance(result_obj.get("response"), str) and result_obj["response"].strip():
            verdict = result_obj["response"].strip()
        elif result_obj.get("structured_output") is not None:
            verdict = json.dumps(result_obj["structured_output"], ensure_ascii=False)
    if not verdict and step_order:
        verdict = "\n".join("".join(step_texts[i]) for i in step_order).strip()
    return result_obj, verdict, session_id, usage, model


def run_agy(agent, project_dir, prompt_text, timeout):
    """Run the Antigravity CLI (`agy`) headless, with file writes denied.

    Uses `--input-format stream-json --output-format stream-json` so prompts of
    any size pass cleanly on stdin as one NDJSON user message (avoiding argv
    size limits) while streaming events so timeouts can still recover
    `conversation_id` and partial assistant text.

    Read-only guarantee: session-only `--settings` sets `write_file(*)` under
    `permissions.deny` (Deny > Ask > Allow) while allowing `read_file(*)`,
    `command(*)`, and `mcp(*)` so headless runs never auto-deny read-only shell
    investigation. Like `claude` and `opencode`, `run_command` stays available
    for read-only use and the post-run git guard is the backstop.
    """
    cmd = [
        "agy",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--settings", _AGY_READONLY_SETTINGS,
        "-p", "",
    ]
    if agent.get("session_id"):
        cmd += ["--conversation", agent["session_id"]]
    if agent.get("model"):
        cmd += ["--model", agent["model"]]
    if agent.get("effort"):
        # agy reasoning effort: low|medium|high|xhigh|max
        cmd += ["--effort", agent["effort"]]
    if agent.get("output_schema"):
        cmd += ["--json-schema", agent["output_schema"]]

    stdin_payload = json.dumps(
        {"event": "user", "message": {"content": prompt_text}},
        ensure_ascii=False,
    ) + "\n"
    code, out, err, secs, timed_out = _run(cmd, project_dir, stdin_payload, timeout)

    want_structured = bool(agent.get("output_schema"))
    try:
        obj, verdict, session_id, usage, model = _parse_agy_stream(
            out, want_structured=want_structured)
    except ValueError as exc:
        return _result(agent, code, secs, timed_out, out, err, ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None, error=str(exc))
    if obj is None and not verdict:
        tail = (err or out)[-600:].strip()
        return _result(agent, code, secs, timed_out, out, err, ok=False,
                       verdict="", session_id=session_id or agent.get("session_id"),
                       cost_usd=None, reported_model=model,
                       error="could not parse agy stream-json output. tail: " + tail)

    status = (obj or {}).get("status")
    is_error = bool(obj and (status not in (None, "SUCCESS") or obj.get("error")))
    ok = bool(obj) and code == 0 and not is_error and bool(verdict) and not timed_out
    error = None
    if timed_out and verdict:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds" % timeout
    elif not obj or (code != 0 and not is_error):
        error = "agy failed or incomplete: " + (err or out)[-600:].strip()
    elif is_error:
        detail = (obj or {}).get("error") or ("status=%s" % status)
        error = "agy reported error: %s" % detail
    elif not verdict:
        denied = (obj or {}).get("denied_actions")
        if denied:
            error = "agy produced no response (denied_actions=%s)" % json.dumps(denied)
        else:
            tail = (err or out)[-600:].strip()
            error = "agy returned an empty result" + (". tail: " + tail if tail else "")
    res = _result(agent, code, secs, timed_out, out, err, ok=ok,
                  verdict=verdict,
                  session_id=session_id or agent.get("session_id"),
                  cost_usd=None,
                  tokens=_token_summary(usage), error=error, reported_model=model)
    res["usage"] = usage
    return res


# --------------------------------------------------------------------------
# shared
# --------------------------------------------------------------------------

def _token_summary(usage):
    """Normalize a CLI usage object to {input, output, cache_*, total} or None.

    claude, codex, and agy report token usage under different key names;
    collapsing them to one small schema lets the orchestrator log usage
    symmetrically - codex and agy return no dollar cost, so their tokens are
    the only comparable signal.
    """
    if not isinstance(usage, dict):
        return None

    def _g(*keys):
        for k in keys:
            v = usage.get(k)
            if isinstance(v, (int, float)):
                return int(v)
        return 0

    inp = _g("input_tokens", "input")
    out = _g("output_tokens", "output") + _g("thinking_tokens")
    cache_read = _g("cache_read_input_tokens", "cached_input_tokens", "cache_read_tokens")
    cache_create = _g("cache_creation_input_tokens")
    if "cached_input_tokens" in usage:
        inp -= cache_read
        if inp < 0:
            return None
    total = inp + out + cache_read + cache_create
    if total == 0:
        return None
    return {"input": inp, "output": out, "cache_read": cache_read,
            "cache_creation": cache_create, "total": total}


def _result(agent, code, secs, timed_out, stdout, stderr, *, ok, verdict,
            session_id, cost_usd, error, tokens=None, reported_model=None):
    configured_model = agent.get("model")
    if reported_model:
        model, model_source = reported_model, "reported"
    elif _nonempty(configured_model):
        model, model_source = configured_model, "configured"
    else:
        model, model_source = None, "unknown"
    inputs = tokens["total"] - tokens["output"] if tokens else 0
    return {
        "name": agent["name"],
        "cli": agent["cli"],
        "model": model,
        "model_source": model_source,
        "ok": ok,
        "session_id": session_id,
        "verdict": verdict,
        "prompt_chars": None,
        "prompt_hash": None,
        "exit_code": code,
        "duration_seconds": round(secs, 1),
        "timed_out": timed_out,
        "cost_usd": cost_usd,
        "tokens": tokens,
        "cache_read_fraction": tokens["cache_read"] / inputs if inputs else None,
        "error": error,
        "_stdout": stdout,
        "_stderr": stderr,
    }


def _is_retryable(res):
    """Decide whether a failed agent run deserves one automatic retry.

    Transient failures (network drop, "socket connection closed", rate limit,
    5xx, an unparseable JSON blob from a half-sent response) are worth one
    retry. Timeouts are NOT - the agent already spent its full wall-clock
    budget, and a second full run would likely overrun again. Auth failures are
    NOT - they will fail identically until the user logs in, so retrying just
    burns time and money.
    """
    if res["ok"] or res["timed_out"] or res.get("exit_code") == -1:
        return False
    err = (res.get("error") or "").lower()
    if not err:
        return False
    permanent = ("auth", "login", "logged in", "unauthor", "401", "403",
                 "credential", "api key", "api-key", "forbidden", "permission denied",
                 "quota reached", "quota exceeded", "quota exhausted", "insufficient_quota",
                 "usage limit reached", "usage_limit_reached", "hit your usage limit",
                 "credit balance is too low", "no conversation found", "no session found",
                 "session not found", "thread not found", "conversation not found")
    if any(m in err for m in permanent):
        return False
    return True


def _frozen_prompt(agent):
    """Build a blind prompt with one stable prefix and the exact artifact last."""
    if ("prompt_file" in agent or "prefix_file" in agent or agent.get("session_id")
            or agent.get("required_ids") or agent.get("read_only") is not True
            or not agent.get("output_schema")
            or agent["cli"] not in ("claude", "codex", "agy", "antigravity")):
        raise ValueError("frozen_diff_file requires a fresh read-only review judge with "
                         "output_schema, no prompt_file or prefix_file and no prior ids")
    diff = Path(agent["frozen_diff_file"]).read_bytes().decode("utf-8")
    if not diff.strip():
        raise ValueError("empty frozen diff")
    return _full_prompt(diff)


def _full_prompt(diff, brief=""):
    path = Path(__file__).resolve().parents[2] / "ai-review/references/review-prompts.md"
    templates = path.read_text(encoding="utf-8")

    def block(heading):
        section = templates.partition("\n## " + heading + "\n")[2].partition("\n## ")[0]
        body, end, _ = section.partition("```text\n")[2].partition("\n```")
        if not end or not body:
            raise ValueError("missing review prompt block: " + heading)
        return body + "\n"

    # Preserve CRLF and literal placeholders in the diff. Never format it twice.
    template = "\n".join((block("Shared block"), block("Decision block"), "{BRIEF}",
                           block("Input · frozen diff")))
    return template.format(ID_PREFIX="F", DIFF=diff, BRIEF=brief)


def run_agent(agent, cfg, review_prompt=None):
    project_dir = cfg["project_dir"]
    raw_dir = cfg["raw_dir"]
    timeout = int(cfg.get("timeout_seconds", 1800))
    rnd = cfg.get("round", 0)

    try:
        if review_prompt is not None:
            prompt_text = review_prompt
        elif "frozen_diff_file" in agent:
            if "scope" not in cfg or cfg["scope"].get("mode") == "full-codebase":
                raise ValueError("frozen_diff_file requires diff review scope")
            prompt_text = _frozen_prompt(agent)
        else:
            prompt_text = Path(agent["prompt_file"]).read_text(encoding="utf-8")
            if "prefix_file" in agent:
                prefix = Path(agent["prefix_file"]).read_text(encoding="utf-8")
                prompt_text = prefix + "\n\n" + prompt_text
    except Exception as exc:
        return _result(agent, -1, 0.0, False, "", "", ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None,
                       error="could not load prompt: %s" % exc)

    schema = None
    if agent.get("output_schema"):
        try:
            with open(agent["output_schema"], "r", encoding="utf-8") as fh:
                schema_text = fh.read()
            schema = json.loads(schema_text)
        except Exception as exc:
            return _result(agent, -1, 0.0, False, "", "", ok=False, verdict="",
                           session_id=agent.get("session_id"), cost_usd=None,
                           error="could not read output_schema: %s" % exc)
        agent = dict(agent, _schema_text=schema_text)
        if agent["cli"] == "opencode":
            # opencode has no schema flag: enforce by instruction + validation.
            prompt_text = ("# Output format\n\nReturn ONLY one JSON object "
                           "(no prose, no code fences) matching this JSON "
                           "Schema:\n\n" + schema_text + "\n\n" + prompt_text)

    required_ids = agent.get("required_ids", [])
    if not isinstance(required_ids, list) or not all(map(_nonempty, required_ids)):
        return _result(agent, -1, 0, False, "", "", ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None,
                       error="required_ids must be an array of nonempty strings")
    expected_ledger = None
    if schema is None:
        expected_ledger = agent["ledger"] if "ledger" in agent else _expected_ledger_kind(prompt_text)
    if expected_ledger not in (None, "stance", "deliberation", "objections", "responses"):
        return _result(agent, -1, 0, False, "", "", ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None,
                       error="unknown ledger: %s" % expected_ledger)

    cli = "agy" if agent["cli"] == "antigravity" else agent["cli"]
    sys.stderr.write("  [%s] starting (%s)...\n" % (agent["name"], cli))
    sys.stderr.flush()

    if cli not in ("claude", "codex", "opencode", "agy"):
        return _result(agent, -1, 0.0, False, "", "", ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None,
                       error="unknown cli: %s (expected claude, codex, opencode or agy)" % cli)

    def _stamp_prompt_telemetry(res, active_prompt):
        res["prompt_chars"] = len(active_prompt)
        res["prompt_hash"] = "sha256:" + hashlib.sha256(
            active_prompt.encode("utf-8")).hexdigest()
        return res

    invocation = uuid.uuid4().hex

    def _invoke(prompt_override=None, agent_override=None):
        try:
            return _dispatch(prompt_override, agent_override)
        except (OSError, subprocess.SubprocessError) as exc:
            # A missing participant must not discard parallel results.
            active_agent = agent_override or agent
            return _result(active_agent, -1, 0, False, "", "", ok=False, verdict="",
                           session_id=active_agent.get("session_id"), cost_usd=None,
                           error="cannot launch %s: %s" % (cli, exc))

    def _dispatch(prompt_override, agent_override):
        active_prompt = prompt_text if prompt_override is None else prompt_override
        active_agent = agent if agent_override is None else agent_override
        if cli == "claude":
            return _stamp_prompt_telemetry(
                run_claude(active_agent, project_dir, active_prompt, timeout),
                active_prompt)
        if cli == "opencode":
            return _stamp_prompt_telemetry(
                run_opencode(active_agent, project_dir, active_prompt, timeout),
                active_prompt)
        if cli == "agy":
            return _stamp_prompt_telemetry(
                run_agy(active_agent, project_dir, active_prompt, timeout),
                active_prompt)
        last_msg = os.path.join(raw_dir, "round-%s-%s-%s.attempt%d.codex-last.txt"
                                % (rnd, agent["name"], invocation, len(attempts) + 1))
        return _stamp_prompt_telemetry(
            run_codex(active_agent, project_dir, active_prompt, timeout, last_msg),
            active_prompt)

    attempts = []

    def _record_attempt(res):
        attempts.append({
            "ok": res.get("ok"),
            "model": res.get("model"),
            "model_source": res.get("model_source"),
            "timed_out": res.get("timed_out"),
            "exit_code": res.get("exit_code"),
            "duration_seconds": res.get("duration_seconds"),
            "tokens": res.get("tokens"),
            "cache_read_fraction": res.get("cache_read_fraction"),
            "cost_usd": res.get("cost_usd"),
            "prompt_chars": res.get("prompt_chars"),
            "prompt_hash": res.get("prompt_hash"),
            "error": res.get("error"),
            "_stdout": res.get("_stdout", ""),
            "_stderr": res.get("_stderr", ""),
        })

    def _repair(res, error):
        # Resume the answer being repaired. Only a sessionless CLI needs a copy.
        sid = res.get("session_id")
        retry_agent = dict(agent, session_id=sid)
        previous = None if sid else res["verdict"]
        if cli == "codex" and sid:
            retry_agent["_previous_usage"] = res.get("usage")
        if schema is not None:
            # Native schema flags are still sent on every attempt.
            inline = schema if cli == "opencode" and not sid else None
            prompt = _schema_retry_prompt(previous, error, inline)
        else:
            prompt = _ledger_retry_prompt(previous, error, expected_ledger)
        return _invoke(prompt, retry_agent)

    # One automatic retry for transient (non-timeout, non-auth) failures - a
    # dropped socket or rate-limit should not cost a whole manual rerun.
    res = _invoke()
    _record_attempt(res)
    if _is_retryable(res):
        sys.stderr.write("  [%s] transient failure (%s) - retrying once...\n"
                         % (agent["name"], res["error"]))
        sys.stderr.flush()
        res = _invoke()
        _record_attempt(res)

    if schema is not None:
        res["structured"] = None
        obj, schema_error = (None, None)
        if res.get("ok"):
            obj, schema_error = _parse_structured(res.get("verdict"), schema, required_ids)
        if schema_error and not res.get("timed_out"):
            sys.stderr.write("  [%s] answer does not match schema (%s) - retrying...\n"
                             % (agent["name"], schema_error))
            sys.stderr.flush()
            res = _repair(res, schema_error)
            res["schema_retry"] = True
            _record_attempt(res)
            obj, schema_error = (None, None)
            if res.get("ok"):
                obj, schema_error = _parse_structured(res.get("verdict"), schema, required_ids)
        if schema_error:
            res["ok"] = False
            res["error"] = "answer does not match output_schema: " + schema_error
        res["structured"] = obj
    validation_error = None
    if res.get("ok") and expected_ledger:
        validation_error = _validate_ledger_block(res.get("verdict") or "",
                                                  expected_ledger, required_ids)
    if validation_error and not res.get("timed_out"):
        sys.stderr.write("  [%s] invalid ledger (%s) - retrying with schema...\n"
                         % (agent["name"], validation_error))
        sys.stderr.flush()
        res = _repair(res, validation_error)
        res["ledger_retry"] = True
        if res.get("ok"):
            res["ledger_validation_error"] = _validate_ledger_block(
                res.get("verdict") or "", expected_ledger, required_ids)
        if res.get("ledger_validation_error"):
            res["ok"] = False
            res["error"] = "invalid ledger after retry: " + res["ledger_validation_error"]
        _record_attempt(res)
    elif validation_error:
        res["ledger_validation_error"] = validation_error
        res["ok"] = False
        res["error"] = "invalid ledger: " + validation_error

    # persist raw output for debugging, then drop it from the returned JSON
    for idx, attempt in enumerate(attempts, start=1):
        attempt["log_files"] = {}

    res.pop("_stdout", "")
    res.pop("_stderr", "")

    for attempt_no, attempt in enumerate(attempts, start=1):
        out_data = attempt.pop("_stdout", "")
        err_data = attempt.pop("_stderr", "")
        for suffix, data in (("stdout", out_data), ("stderr", err_data)):
            try:
                attempt_path = os.path.join(raw_dir, "round-%s-%s-%s.attempt%s.%s.log"
                                            % (rnd, agent["name"], invocation, attempt_no, suffix))
                with open(attempt_path, "w", encoding="utf-8") as fh:
                    fh.write(data)
                attempts[attempt_no - 1]["log_files"][suffix] = attempt_path
                if "scope" in cfg:
                    continue
                legacy_path = os.path.join(raw_dir, "round-%s-%s.%s.log"
                                           % (rnd, agent["name"], suffix))
                with open(legacy_path, "w", encoding="utf-8") as fh:
                    fh.write(data)
            except Exception:
                pass
    res["attempts"] = attempts

    status = "ok" if res["ok"] else ("FAILED: " + str(res["error"]))
    sys.stderr.write("  [%s] done in %ss - %s\n"
                     % (agent["name"], res["duration_seconds"], status))
    sys.stderr.flush()
    return res


# --------------------------------------------------------------------------
# preflight check
# --------------------------------------------------------------------------

CLIS = ("claude", "codex", "opencode", "agy")


def _opencode_auth_summary(stdout, stderr):
    try:
        providers = json.loads(stdout)
    except ValueError:
        providers = None
    if isinstance(providers, list) and all(
            isinstance(p, dict) and isinstance(p.get("connections"), list) for p in providers):
        return "%d connection(s) configured" % sum(len(p["connections"]) for p in providers)
    match = re.search(r"(\d+)\s+credentials?\b", stdout + stderr)
    if match:
        return "%s provider credential(s) configured" % match.group(1)
    return "unknown (provider API keys via env may still work)"


def do_check(probe_claude=False, clis=None):
    report = {"ok": True, "clis": {}}
    for cli in dict.fromkeys(clis or CLIS):
        path = shutil.which(cli)
        info = {"installed": bool(path), "path": path, "version": None}
        if path:
            try:
                ver = subprocess.run([cli, "--version"], capture_output=True,
                                     text=True, timeout=20)
                lines = (ver.stdout or ver.stderr).strip().splitlines()
                info["version"] = lines[0] if lines else None
                if ver.returncode:
                    info["error"] = "version check failed"
                    report["ok"] = False
            except Exception as exc:
                info["version"] = "could not read version: %s" % exc
                report["ok"] = False
        else:
            report["ok"] = False
        report["clis"][cli] = info

    def installed(cli):
        return report["clis"].get(cli, {}).get("installed", False)

    if installed("codex"):
        try:
            st = subprocess.run(["codex", "login", "status"],
                                capture_output=True, text=True, timeout=20)
            text = (st.stdout + st.stderr).strip()
            lines = text.splitlines()
            logged_in = st.returncode == 0 and any("Logged in" in line for line in lines)
            report["clis"]["codex"]["auth"] = "logged in" if logged_in else "not logged in"
            if not logged_in:
                report["ok"] = False
        except Exception as exc:
            report["clis"]["codex"]["auth"] = "could not check: %s" % exc
            report["ok"] = False

    # opencode lists configured provider credentials for free (no paid probe).
    # A count of 0 is only a warning, not a failure: opencode also accepts
    # provider API keys via environment variables, which `auth list` does not
    # show; auth is then verified implicitly by the first real round.
    if installed("opencode"):
        try:
            st = subprocess.run(["opencode", "auth", "list", "--format", "json"],
                                capture_output=True, text=True, timeout=20)
            if st.returncode:
                # Older releases only support the human-readable listing.
                st = subprocess.run(["opencode", "auth", "list"],
                                    capture_output=True, text=True, timeout=20)
            auth = _opencode_auth_summary(st.stdout, st.stderr)
            report["clis"]["opencode"]["auth"] = auth
            if st.returncode:
                report["ok"] = False
        except (OSError, subprocess.SubprocessError):
            report["clis"]["opencode"]["auth"] = "could not check"
            report["ok"] = False

    # agy fetches the live model catalog via `agy models` for free (no paid
    # turn), which verifies both authentication and backend connectivity.
    if installed("agy"):
        try:
            st = subprocess.run(["agy", "models"],
                                capture_output=True, text=True, timeout=25)
            model_lines = [
                line.strip() for line in (st.stdout or "").splitlines()
                if line.strip() and "Fetching available models" not in line
            ]
            if st.returncode == 0 and model_lines:
                report["clis"]["agy"]["auth"] = (
                    "%d model(s) available" % len(model_lines))
            else:
                tail = (st.stderr or st.stdout or "")[-300:].strip()
                report["clis"]["agy"]["auth"] = (
                    "FAILED (exit %s): %s" % (st.returncode, tail or "no models returned"))
                report["ok"] = False
        except Exception as exc:
            report["clis"]["agy"]["auth"] = "could not check: %s" % exc
            report["ok"] = False

    if installed("claude") and not probe_claude:
        # Do not emit the account, organization, or credential metadata.
        try:
            st = subprocess.run(["claude", "auth", "status", "--json"],
                                capture_output=True, text=True, timeout=20)
            logged_in = json.loads(st.stdout)["loggedIn"] is True and st.returncode == 0
            report["clis"]["claude"]["auth"] = "logged in" if logged_in else "not logged in"
            if not logged_in:
                report["ok"] = False
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            report["clis"]["claude"]["auth"] = "unknown (auth status unavailable)"
            report["ok"] = False

    if probe_claude and installed("claude"):
        try:
            pr = subprocess.run(
                ["claude", "-p", "--output-format", "json",
                 "--tools", "", "--no-session-persistence", "--permission-mode", "dontAsk"],
                env=dict({k: v for k, v in os.environ.items() if k != "AI_REVIEW_WORK_ID"},
                 AI_REVIEW_JUDGE="1"),
                input="reply OK", capture_output=True, text=True, timeout=60)
            obj = _last_json_object(pr.stdout or "")
            if obj and obj.get("subtype") == "success" and not obj.get("is_error"):
                report["clis"]["claude"]["probe"] = "ok"
            else:
                tail = (pr.stderr or pr.stdout or "")[-300:].strip()
                report["clis"]["claude"]["probe"] = (
                    "FAILED: " + (tail or "no success response"))
                report["ok"] = False
        except Exception as exc:
            report["clis"]["claude"]["probe"] = "could not probe: %s" % exc
            report["ok"] = False

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] else 1


# --------------------------------------------------------------------------
# git guard
# --------------------------------------------------------------------------

def _git_root(project_dir):
    try:
        res = subprocess.run(["git", "-C", project_dir, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=20)
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return res.stdout.strip() or None


def _file_digest(path):
    """Fingerprint a dirty path without following links or reading devices."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return "deleted"
    digest = hashlib.sha256(str(mode).encode())
    if stat.S_ISLNK(mode):
        digest.update(os.fsencode(os.readlink(path)))
    elif stat.S_ISREG(mode):
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def tree_snapshot(root, raw_dir=None):
    """Capture HEAD, staged object ids and dirty working bytes, including new files."""
    excluded = os.path.relpath(os.path.realpath(raw_dir), root) if raw_dir else None
    # Porcelain v2 includes staged blob ids. -z preserves unusual path names,
    # --no-renames gives a single record per path, even for moves.
    status = subprocess.run(["git", "-C", root, "status", "--porcelain=v2", "--branch",
                             "--untracked-files=all", "--no-renames", "-z"],
                            capture_output=True, timeout=30, check=True).stdout
    entries = {}
    head = None
    for record in status.split(b"\0"):
        if record.startswith(b"# branch.oid "):
            head = record.decode()
        if not record or record.startswith(b"#"):
            continue
        fields = {b"1": 8, b"u": 10, b"?": 1}[record[:1]]
        path = os.fsdecode(record.split(b" ", fields)[fields])
        if excluded and (path == excluded or path.startswith(excluded + os.sep)):
            continue
        entries[path] = (record.decode(errors="surrogateescape"), _file_digest(os.path.join(root, path)))
    return {"entries": entries, "head": head}


def _scope_refs(root, scope):
    """Bind a review to the commits behind its potentially moving refs."""
    refs = {}
    for key in ("base", "branch", "commit"):
        ref = scope.get(key)
        if ref is None:
            continue
        if not _nonempty(ref):
            raise ValueError("invalid scope ref: " + key)
        result = subprocess.run(["git", "-C", root, "rev-parse", "--verify",
                                 "--end-of-options", ref + "^{commit}"],
                                capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise ValueError("cannot resolve scope ref: " + key)
        refs[key] = result.stdout.strip()
    return refs


def _review_snapshot(cfg, root, snapshot):
    """Ignore the respondent's bookkeeping only when comparing across calls."""
    project = os.path.realpath(cfg["project_dir"])
    raw = os.path.realpath(cfg["raw_dir"])
    entries = snapshot["entries"].copy()
    parts = os.path.relpath(raw, project).split(os.sep)
    if len(parts) == 3 and parts[0] == "reviews" and parts[2] == ".raw":
        for name in ("state.json", "findings.json"):
            entries.pop(os.path.relpath(os.path.join(os.path.dirname(raw), name), root), None)
    return dict(snapshot, entries={p: list(v) for p, v in entries.items()},
                root=root, project=project, scope=cfg.get("scope"))


def _fingerprint(cfg, root, snapshot):
    data = _review_snapshot(cfg, root, snapshot)
    return "sha256:" + hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def git_guard_before(cfg):
    root = _git_root(cfg["project_dir"])
    unavailable = {"available": False, "mutated_tree": None, "git_root": root,
                   "fingerprint": None}
    if root is None:
        return dict(unavailable, warning="mutation detection unavailable: not in a git worktree")
    try:
        snapshot = tree_snapshot(root, cfg["raw_dir"])
        snapshot["refs"] = _scope_refs(root, cfg.get("scope", {}))
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, ValueError) as exc:
        return dict(unavailable, warning="cannot snapshot review scope: %s" % exc)
    return {"available": True, "git_root": root, "before": snapshot,
            "fingerprint": _fingerprint(cfg, root, snapshot)}


def git_guard_after(cfg, before):
    if not before.get("available"):
        return before
    current = git_guard_before(cfg)
    if not current["available"]:
        return current
    first, last = before["before"], current["before"]
    old, new = first["entries"], last["entries"]
    mutated = first != last or before["git_root"] != current["git_root"]
    return {
        "available": True,
        "git_root": current["git_root"],
        "mutated_tree": mutated,
        "fingerprint": None if mutated else before["fingerprint"],
        "before_dirty": bool(old),
        "added_or_changed": sorted(p for p in new if new[p] != old.get(p)),
        "removed_or_reverted": sorted(old.keys() - new.keys()),
        "head_changed": first["head"] != last["head"],
        "refs_changed": first["refs"] != last["refs"],
        "note": "Snapshot excludes ignored files and runner logs. Submodule contents are not hashed.",
    }


def validate_raw_dir(project_dir, raw_dir):
    """Return an error string if raw_dir is not an allowed script-write path."""
    project_abs = os.path.realpath(project_dir)
    raw_abs = os.path.realpath(raw_dir)
    try:
        common = os.path.commonpath([project_abs, raw_abs])
    except ValueError:
        return "raw_dir must be inside project_dir"
    if common != project_abs or raw_abs == project_abs:
        return "raw_dir must be inside project_dir"
    return None


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Run one round of an AI brainstorm.")
    ap.add_argument("--config", help="path to round config JSON")
    ap.add_argument("--work", choices=("status", "classify", "decide", "extend", "close", "import", "abandon"),
                    help="respondent-only transition, no agents")
    ap.add_argument("--record", help="private JSON file for --work")
    ap.add_argument("--fingerprint", action="store_true",
                    help="with --config, check the current snapshot without calling agents")
    ap.add_argument("--check", action="store_true",
                    help="verify the CLIs are installed and authenticated")
    ap.add_argument("--cli", choices=CLIS, action="append",
                    help="with --check, select a participant (repeatable, default all)")
    probe = ap.add_mutually_exclusive_group()
    probe.add_argument("--probe-claude", action="store_true",
                       help="with --check, opt in to a paid Claude round-trip")
    probe.add_argument("--no-probe-claude", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if (args.work and (args.fingerprint or args.check)) or (args.record and not args.work):
        ap.error("use --work separately with --config")

    if args.check:
        return do_check(probe_claude=args.probe_claude, clis=args.cli)

    if not args.config:
        ap.error("either --config or --check is required")

    with open(args.config, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)

    raw_dir_error = validate_raw_dir(cfg["project_dir"], cfg["raw_dir"])
    if raw_dir_error:
        print(json.dumps({"ok": False, "error": raw_dir_error}, ensure_ascii=False))
        return 1

    if not isinstance(cfg.get("scope", {}), dict):
        print(json.dumps({"ok": False, "error": "scope must be an object"}))
        return 1

    guard_before = git_guard_before(cfg)
    pinned = "expected_fingerprint" in cfg
    mismatch = pinned and (not guard_before["available"] or
                           guard_before["fingerprint"] != cfg["expected_fingerprint"])
    if args.fingerprint or mismatch or ("scope" in cfg and not guard_before["available"]):
        public = {k: v for k, v in guard_before.items() if k != "before"}
        out = {"ok": guard_before["available"] and not mismatch, "git_guard": public,
               "results": [], "round": cfg.get("round")}
        if not out["ok"]:
            out["error"] = public.get("warning") or "review fingerprint changed: recheck the current scope"
        print(json.dumps(out, indent=2))
        return 0 if out["ok"] else 1

    scoped = "scope" in cfg
    if not scoped and (args.work or "work" in cfg or "diff_review" in cfg
                       or any("frozen_diff_file" in a for a in cfg.get("agents", []))):
        print(json.dumps({"ok": False, "error": "review requires scope"}))
        return 1
    try:
        if not args.work:
            os.makedirs(cfg["raw_dir"], exist_ok=True)
            validate_agents(cfg)
        if scoped:
            import review_work
            record = json.loads(Path(args.record).read_bytes()) if args.record else None
            out = review_work.run(cfg, guard_before, lambda: launch(cfg, guard_before),
                                  args.work, record)
        else:
            out = launch(cfg, guard_before)
    except (OSError, ImportError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        out = {"ok": False, "error": str(exc), "results": []}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out["ok"] else 1


def validate_agents(cfg):
    agents = cfg["agents"]
    if not agents:
        raise ValueError("no agents in config")
    if "scope" in cfg and cfg["scope"].get("mode") != "full-codebase" and len(agents) > 1:
        raise ValueError("diff review requires one judge per config")
    names = [a.get("name") for a in agents]
    if (not all(isinstance(n, str) and n and os.path.basename(n) == n for n in names)
            or len(set(names)) != len(names) or not isinstance(cfg.get("round", 0), int)):
        raise ValueError("expected unique agent names without paths and integer round")
    schema = Path(__file__).resolve().parents[2] / "ai-review/references/findings.schema.json"
    if "scope" not in cfg:
        if any(a.get("output_schema") and Path(a["output_schema"]).resolve() == schema for a in agents):
            raise ValueError("review requires scope")
    else:
        expected = json.loads(schema.read_bytes())
        for a in agents:
            if (a.get("cli") not in ("codex", "claude", "agy", "antigravity")
                    or a.get("read_only") is not True or not a.get("output_schema")
                    or json.loads(Path(a["output_schema"]).read_bytes()) != expected):
                raise ValueError("review requires read-only judges with the findings schema")


def launch(cfg, guard_before):
    agents = cfg["agents"]
    review = None
    if "diff_review" in cfg:
        import diff_review
        snapshot = _review_snapshot(cfg, guard_before["git_root"], guard_before["before"])
        if len(agents) != 1:
            raise ValueError("diff_review requires one judge")
        review = diff_review.Review(cfg, agents[0], snapshot, _full_prompt)

    sys.stderr.write("Running round %s with %d agent(s) in parallel...\n"
                     % (cfg.get("round", "?"), len(agents)))
    sys.stderr.flush()

    if review:
        result = run_agent(review.agent, cfg, review.prompt)
        if review.info["phase"] == "update" and result.get("session_id") != review.agent["session_id"]:
            result.update(ok=False, error="judge session changed during update, restart full review")
        try:
            if review.artifact.read_bytes() != review.patch.encode():
                result.update(ok=False, error="review artifact changed during review")
        except OSError:
            result.update(ok=False, error="review artifact unavailable after review")
        results = [result]
    else:
        with ThreadPoolExecutor(max_workers=len(agents)) as pool:
            results = list(pool.map(lambda a: run_agent(a, cfg), agents))

    git_guard = git_guard_after(cfg, guard_before)

    out = {
        "ok": (all(r["ok"] for r in results) and not git_guard["mutated_tree"]
               and (git_guard["available"] or not guard_before["available"])),
        "round": cfg.get("round"),
        "git_guard": git_guard,
        "results": results,
    }
    if review:
        out["diff_review"] = review.finish(result, out["ok"])
    return out


if __name__ == "__main__":
    sys.exit(main())
