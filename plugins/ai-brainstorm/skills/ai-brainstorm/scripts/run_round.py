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
  python3 run_round.py --check                        # preflight CLIs + auth
  python3 run_round.py --check --no-probe-claude      # skip paid claude probe

ROUND CONFIG JSON
{
  "project_dir": "/abs/path/to/project",   # agents run with this as cwd / -C
  "raw_dir":     "/abs/path/.../<slug>/.raw",  # debug logs go here
  "timeout_seconds": 1800,                 # per-agent wall-clock cap
  "round": 1,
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
  - read_only true          -> codex only: force `sandbox_mode="read-only"` and
                               `approval_policy="never"` for this run instead
                               of inheriting ~/.codex/config.toml (claude,
                               opencode, and agy are already read-only via
                               disabled edit tools / the `plan` agent /
                               `write_file(*)` deny permission rule)
  - output_schema <abs path> -> JSON Schema the final answer must match. claude
                               and agy get it via --json-schema, codex via
                               --output-schema (enforced by the CLI);
                               opencode gets it appended to the prompt. The
                               answer is validated, retried once in the same
                               session on mismatch, and returned parsed as
                               `structured`.
  - model null/absent       -> the CLI's default model
  - effort null/absent      -> the CLI's default reasoning effort; else the
                               reasoning-effort level (claude and agy:
                               low|medium|high|xhigh|max via --effort; codex:
                               minimal|low|medium|high via -c
                               model_reasoning_effort=...; opencode: a
                               provider-specific --variant level, e.g.
                               minimal|low|medium|high|max)

RESULT JSON (printed to stdout)
{
  "ok": true,
  "round": 1,
  "git_guard": {"available": true, "mutated_tree": false, ...},
  "results": [
    {"name": "claude", "cli": "claude", "ok": true,
     "session_id": "<feed this into next round's config>",
     "verdict": "<full text of the agent's answer>",
     "structured": null,        # parsed JSON when output_schema was set
     "prompt_chars": 12000,
     "prompt_hash": "sha256:...",
     "exit_code": 0, "duration_seconds": 123.4, "timed_out": false,
     "cost_usd": 0.42,
     "tokens": {"input": 12, "output": 800, "cache_read": 40000,
                "cache_creation": 0, "total": 40812},
     "error": null}

`cost_usd` is the dollar cost when the CLI reports one (claude and opencode),
else null (codex and agy report none). `tokens` is a normalized usage summary
for all CLIs, so cost can be logged symmetrically even when `cost_usd` is null.
Either may be null if the CLI did not report usage.
  ]
}

This script writes ONLY into raw_dir (raw stdout/stderr for debugging). It
never touches the curated brainstorms/ files - that is the orchestrator's job.
Standard library only; no dependencies.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor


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
        env=dict(os.environ, AI_REVIEW_JUDGE="1"),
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


def _iter_json_lines(text):
    """Yield every parseable JSON object found line-by-line in text."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except Exception:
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


def _fenced_json_objects(text):
    """Yield parseable JSON objects from fenced ```json blocks."""
    for match in re.finditer(r"```(?:json)?\s*(.*?)```", text,
                             re.DOTALL | re.IGNORECASE):
        raw = match.group(1).strip()
        if not raw:
            continue
        try:
            yield json.loads(raw)
        except Exception:
            continue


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


def _parse_structured(verdict, schema):
    """Return (obj, error): the answer parsed and checked against schema.

    Accepts a bare JSON answer (what --json-schema/--output-schema produce) or,
    as a fallback for prompt-only enforcement, a fenced JSON block.
    """
    text = (verdict or "").strip()
    candidates = []
    try:
        candidates.append(json.loads(text))
    except Exception:
        pass
    candidates.extend(_fenced_json_objects(text))
    if not candidates:
        return None, "answer is not JSON"
    error = None
    for obj in candidates:
        error = _schema_errors(obj, schema)
        if error is None:
            return obj, None
    return None, error


def _schema_retry_prompt(previous_verdict, validation_error, schema):
    return """READ-ONLY: do not modify, create, or delete files.

Your previous answer could not be used because it does not match the required JSON schema.

Validation error: %s

Return ONLY the corrected JSON object - no prose, no code fences - keeping the substantive content. Schema:

%s

Previous answer:

--- BEGIN PREVIOUS ANSWER ---
%s
--- END PREVIOUS ANSWER ---
""" % (validation_error, json.dumps(schema, indent=2), previous_verdict)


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
    # Symmetric-deliberation mode emits one composite ledger (options/claims/
    # positions). Detect it first — it is a distinct heading from the
    # adversarial-review objection/response ledgers.
    if (prompt_text.rfind("## Deliberation ledger") >= 0
            or '"claims": [' in prompt_text):
        return "deliberation"
    response_pos = prompt_text.rfind("## Objection ledger response")
    objection_pos = prompt_text.rfind("## Objection ledger")
    if response_pos >= 0 or objection_pos >= 0:
        if response_pos >= objection_pos:
            return "responses"
        return "objections"
    response_pos = prompt_text.rfind('"responses": [')
    objection_pos = prompt_text.rfind('"objections": [')
    if response_pos >= 0 or objection_pos >= 0:
        if response_pos >= objection_pos:
            return "responses"
        return "objections"
    if '"responses": [' in prompt_text:
        return "responses"
    if '"objections": [' in prompt_text:
        return "objections"
    return None


def _validate_deliberation_block(verdict):
    """Validate the composite symmetric-deliberation ledger.

    Unlike the objection/response ledgers (one top-level array), this ledger
    carries three arrays — options, claims, positions — in one fenced JSON
    block. All three must be present and every item must carry its required
    keys, so the orchestrator's machine convergence check (every
    decision_critical claim resolved, no suspect_flip) has the fields it needs.
    """
    for obj in _fenced_json_objects(verdict):
        if not isinstance(obj, dict):
            continue
        if not all(key in obj for key in _DELIBERATION_SCHEMAS):
            continue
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
        return None
    return ("missing fenced JSON block with top-level `options`, `claims`, and "
            "`positions` arrays")


def _validate_ledger_block(verdict, expected):
    """Return None when the expected fenced JSON ledger block is valid."""
    if not expected:
        return None
    if expected == "deliberation":
        return _validate_deliberation_block(verdict)
    required = ("id", "claim", "required_evidence", "severity", "status")
    if expected == "responses":
        required = ("id", "response", "evidence", "answer_change")

    for obj in _fenced_json_objects(verdict):
        value = obj.get(expected) if isinstance(obj, dict) else None
        if not isinstance(value, list):
            continue
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                return "%s[%d] is not an object" % (expected, idx)
            missing = [key for key in required if key not in item]
            if missing:
                return "%s[%d] missing %s" % (
                    expected, idx, ", ".join(missing))
        return None
    return "missing fenced JSON block with top-level `%s` array" % expected


def _ledger_retry_prompt(previous_verdict, validation_error, expected):
    if expected == "deliberation":
        schema = """```json
{
  "options": [
    {"id": "OPT-A", "summary": "One concrete direction the project could take.", "proposed_by": "claude"}
  ],
  "claims": [
    {
      "id": "C1",
      "claim": "A decision-relevant assertion.",
      "supports": "OPT-A",
      "decision_critical": true,
      "evidence": "Concrete file/line/command/measurement evidence.",
      "challenged_by": [],
      "status": "open|accepted|rejected|unresolved",
      "resolution_evidence": null
    }
  ],
  "positions": [
    {
      "agent": "claude",
      "current_option": "OPT-A",
      "changed_from": null,
      "change_evidence": null,
      "suspect_flip": false
    }
  ]
}
```"""
    elif expected == "responses":
        schema = """```json
{
  "responses": [
    {
      "id": "J1-O1",
      "response": "conceded|rebutted",
      "evidence": "Concrete file/line/command/section evidence.",
      "answer_change": "What changed, or why no change is needed."
    }
  ]
}
```"""
    else:
        schema = """```json
{
  "objections": [
    {
      "id": "J1-O1",
      "claim": "Specific lead claim or omission being challenged.",
      "required_evidence": "What would close this objection.",
      "severity": "high|medium|low",
      "status": "open|closed",
      "closed_by": null,
      "closure_evidence": null
    }
  ]
}
```"""
    return """READ-ONLY: do not modify, create, or delete files. Do not read `brainstorms/`. Stay inside the project.

Your previous answer could not be used by the orchestrator because its machine-readable objection ledger was invalid.

Validation error: %s

Return a corrected answer now. Keep the substantive content, but include exactly one fenced JSON block matching this schema:

%s

Previous answer:

--- BEGIN PREVIOUS ANSWER ---
%s
--- END PREVIOUS ANSWER ---
""" % (validation_error, schema, previous_verdict)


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


def _parse_claude_stream(stdout):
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

    for ev in _iter_json_lines(stdout):
        if ev.get("session_id"):
            session_id = ev["session_id"]
        if isinstance(ev.get("usage"), dict):
            usage = ev.get("usage")
        if isinstance(ev.get("total_cost_usd"), (int, float)):
            cost_usd = ev.get("total_cost_usd")

        typ = ev.get("type")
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
    return result_obj, verdict, session_id, usage, cost_usd


def run_claude(agent, project_dir, prompt_text, timeout):
    """Run the Claude Code CLI headless, with file-editing tools disabled.

    The Claude CLI exposes no OS-level read-only sandbox flag, so the agent
    runs in bypassPermissions mode (so a headless run never hangs on a
    permission prompt) with the Write/Edit/NotebookEdit tools denied - it can
    investigate the project freely but cannot modify files via its editing
    tools (`Bash` remains for read-only use; this is not an OS sandbox like
    codex's).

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
        "--permission-mode", "bypassPermissions",
        "--disallowedTools", "Write,Edit,MultiEdit,NotebookEdit",
    ]
    if agent.get("session_id"):
        cmd += ["--resume", agent["session_id"]]
    if agent.get("model"):
        cmd += ["--model", agent["model"]]
    if agent.get("effort"):
        # claude reasoning effort: low|medium|high|xhigh|max
        cmd += ["--effort", agent["effort"]]
    if agent.get("_schema_text"):
        # the result event's `result` then holds the schema-valid JSON string
        cmd += ["--json-schema", agent["_schema_text"]]

    code, out, err, secs, timed_out = _run(cmd, project_dir, prompt_text, timeout)

    obj, verdict, session_id, usage, cost_usd = _parse_claude_stream(out)
    if obj is None and not verdict:
        tail = (err or out)[-600:].strip()
        return _result(agent, code, secs, timed_out, out, err, ok=False,
                       verdict="", session_id=agent.get("session_id"),
                       cost_usd=None,
                       error="could not parse claude stream-json output. tail: " + tail)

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
        error = "claude reported error (subtype=%s)" % (obj or {}).get("subtype")
    elif not verdict:
        error = "claude returned an empty result"
    res = _result(agent, code, secs, timed_out, out, err, ok=ok,
                  verdict=verdict,
                  session_id=session_id or agent.get("session_id"),
                  cost_usd=cost_usd,
                  tokens=_token_summary(usage), error=error)
    res["usage"] = usage
    return res


# --------------------------------------------------------------------------
# codex
# --------------------------------------------------------------------------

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
        # codex reasoning effort: minimal|low|medium|high (none for gpt-5.5)
        cmd += ["-c", "model_reasoning_effort=%s" % agent["effort"]]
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

    code, out, err, secs, timed_out = _run(cmd, project_dir, prompt_text, timeout)

    session_id = agent.get("session_id")
    usage = None
    last_agent_msg = ""
    for ev in _iter_json_lines(out):
        if ev.get("thread_id"):
            session_id = ev["thread_id"]
        elif ev.get("session_id"):
            session_id = ev["session_id"]
        if ev.get("type") == "item.completed":
            item = ev.get("item", {})
            if item.get("type") == "agent_message" and item.get("text"):
                last_agent_msg = item["text"]
        if ev.get("type") == "turn.completed":
            usage = ev.get("usage")

    verdict = ""
    try:
        with open(last_msg_file, "r", encoding="utf-8") as fh:
            verdict = fh.read().strip()
    except Exception:
        pass
    if not verdict:
        verdict = last_agent_msg.strip()

    ok = bool(verdict) and not timed_out
    error = None
    if timed_out and not verdict:
        error = "timed out after %ds (no answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif not verdict:
        tail = (err or out)[-600:].strip()
        error = "codex produced no agent message. tail: " + tail
    # codex reports no dollar cost, so surface its tokens in the symmetric
    # `tokens` field; keep the raw usage object too for full fidelity.
    res = _result(agent, code, secs, timed_out, out, err, ok=ok,
                  verdict=verdict, session_id=session_id, cost_usd=None,
                  tokens=_token_summary(usage), error=error)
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
    git guard are the backstops. `--variant` is opencode's reasoning-effort
    override (provider-specific level, e.g. minimal|low|medium|high|max).
    """
    cmd = ["opencode", "run", "--format", "json", "--agent", "plan"]
    if agent.get("session_id"):
        # resume keeps the original session's working directory.
        cmd += ["-s", agent["session_id"]]
    if agent.get("model"):
        # opencode model format: provider/model, e.g. anthropic/claude-opus-4-8
        cmd += ["-m", agent["model"]]
    if agent.get("effort"):
        cmd += ["--variant", agent["effort"]]

    code, out, err, secs, timed_out = _run(cmd, project_dir, prompt_text, timeout)

    verdict, session_id, tokens, cost_usd = _parse_opencode_stream(out)
    ok = bool(verdict) and not timed_out
    error = None
    if timed_out and not verdict:
        error = "timed out after %ds (no answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif not verdict:
        tail = (err or out)[-600:].strip()
        error = "opencode produced no assistant text. tail: " + tail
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
    step_order = []
    step_texts = {}

    for ev in _iter_json_lines(stdout):
        cid = ev.get("conversation_id")
        if isinstance(cid, str) and cid:
            session_id = cid

        ev_type = ev.get("event")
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
    return result_obj, verdict, session_id, usage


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
    obj, verdict, session_id, usage = _parse_agy_stream(
        out, want_structured=want_structured)
    if obj is None and not verdict:
        tail = (err or out)[-600:].strip()
        return _result(agent, code, secs, timed_out, out, err, ok=False,
                       verdict="", session_id=agent.get("session_id"),
                       cost_usd=None,
                       error="could not parse agy stream-json output. tail: " + tail)

    status = (obj or {}).get("status")
    is_error = bool(obj and (status not in (None, "SUCCESS") or obj.get("error")))
    ok = (not is_error) and bool(verdict) and not timed_out
    error = None
    if timed_out and verdict:
        error = "timed out after %ds (partial answer recovered)" % timeout
    elif timed_out:
        error = "timed out after %ds" % timeout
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
                  tokens=_token_summary(usage), error=error)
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
    total = inp + out + cache_read + cache_create
    if total == 0:
        return None
    return {"input": inp, "output": out, "cache_read": cache_read,
            "cache_creation": cache_create, "total": total}


def _result(agent, code, secs, timed_out, stdout, stderr, *, ok, verdict,
            session_id, cost_usd, error, tokens=None):
    return {
        "name": agent["name"],
        "cli": agent["cli"],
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
    if res["ok"] or res["timed_out"]:
        return False
    err = (res.get("error") or "").lower()
    if not err:
        return False
    auth_markers = ("auth", "login", "logged in", "unauthor", "401", "403",
                    "credential", "api key", "api-key", "forbidden",
                    "permission denied")
    if any(m in err for m in auth_markers):
        return False
    return True


def run_agent(agent, cfg):
    project_dir = cfg["project_dir"]
    raw_dir = cfg["raw_dir"]
    timeout = int(cfg.get("timeout_seconds", 1800))
    rnd = cfg.get("round", 0)

    try:
        with open(agent["prompt_file"], "r", encoding="utf-8") as fh:
            prompt_text = fh.read()
    except Exception as exc:
        return _result(agent, -1, 0.0, False, "", "", ok=False, verdict="",
                       session_id=agent.get("session_id"), cost_usd=None,
                       error="could not read prompt_file: %s" % exc)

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
            prompt_text += ("\n\n# Output format\n\nReturn ONLY one JSON object "
                            "(no prose, no code fences) matching this JSON "
                            "Schema:\n\n" + schema_text)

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

    def _invoke(prompt_override=None, agent_override=None):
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
        last_msg = os.path.join(raw_dir, "round-%s-%s.codex-last.txt"
                                % (rnd, agent["name"]))
        return _stamp_prompt_telemetry(
            run_codex(active_agent, project_dir, active_prompt, timeout, last_msg),
            active_prompt)

    attempts = []

    def _record_attempt(res):
        attempts.append({
            "ok": res.get("ok"),
            "timed_out": res.get("timed_out"),
            "exit_code": res.get("exit_code"),
            "duration_seconds": res.get("duration_seconds"),
            "error": res.get("error"),
            "_stdout": res.get("_stdout", ""),
            "_stderr": res.get("_stderr", ""),
        })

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
            obj, schema_error = _parse_structured(res.get("verdict"), schema)
        if schema_error and not res.get("timed_out"):
            sys.stderr.write("  [%s] answer does not match schema (%s) - retrying...\n"
                             % (agent["name"], schema_error))
            sys.stderr.flush()
            retry_agent = dict(agent)
            retry_agent["session_id"] = res.get("session_id") or agent.get("session_id")
            res = _invoke(prompt_override=_schema_retry_prompt(
                res.get("verdict") or "", schema_error, schema),
                agent_override=retry_agent)
            res["schema_retry"] = True
            _record_attempt(res)
            obj, schema_error = (None, None)
            if res.get("ok"):
                obj, schema_error = _parse_structured(res.get("verdict"), schema)
        if schema_error:
            res["ok"] = False
            res["error"] = "answer does not match output_schema: " + schema_error
        res["structured"] = obj
        expected_ledger = None  # the schema replaces the fenced-ledger check
    else:
        expected_ledger = _expected_ledger_kind(prompt_text)
    validation_error = None
    if res.get("ok") and expected_ledger:
        validation_error = _validate_ledger_block(res.get("verdict") or "",
                                                  expected_ledger)
    if validation_error and not res.get("timed_out"):
        sys.stderr.write("  [%s] invalid ledger (%s) - retrying with schema...\n"
                         % (agent["name"], validation_error))
        sys.stderr.flush()
        retry_agent = dict(agent)
        retry_agent["session_id"] = res.get("session_id") or agent.get("session_id")
        retry_prompt = _ledger_retry_prompt(res.get("verdict") or "",
                                            validation_error, expected_ledger)
        res = _invoke(prompt_override=retry_prompt, agent_override=retry_agent)
        res["ledger_retry"] = True
        res["ledger_validation_error"] = _validate_ledger_block(
            res.get("verdict") or "", expected_ledger)
        if res["ledger_validation_error"]:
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
                attempt_path = os.path.join(raw_dir, "round-%s-%s.attempt%s.%s.log"
                                            % (rnd, agent["name"], attempt_no, suffix))
                with open(attempt_path, "w", encoding="utf-8") as fh:
                    fh.write(data)
                attempts[attempt_no - 1]["log_files"][suffix] = attempt_path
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

def do_check(probe_claude=True):
    report = {"ok": True, "clis": {}}
    for cli in ("claude", "codex", "opencode", "agy"):
        path = shutil.which(cli)
        info = {"installed": bool(path), "path": path, "version": None}
        if path:
            try:
                ver = subprocess.run([cli, "--version"], capture_output=True,
                                     text=True, timeout=20)
                info["version"] = (ver.stdout or ver.stderr).strip().splitlines()[0]
            except Exception as exc:
                info["version"] = "could not read version: %s" % exc
        else:
            report["ok"] = False
        report["clis"][cli] = info

    # codex exposes an explicit auth check; claude has none headless-friendly,
    # so its auth is verified implicitly by the first real round.
    if report["clis"]["codex"]["installed"]:
        try:
            st = subprocess.run(["codex", "login", "status"],
                                capture_output=True, text=True, timeout=20)
            text = (st.stdout + st.stderr).strip()
            lines = text.splitlines()
            logged_in = [line for line in lines if "Logged in" in line]
            report["clis"]["codex"]["auth"] = (
                logged_in[-1] if logged_in else (lines[-1] if lines else "unknown"))
            if not logged_in:
                report["ok"] = False
        except Exception as exc:
            report["clis"]["codex"]["auth"] = "could not check: %s" % exc

    # opencode lists configured provider credentials for free (no paid probe).
    # A count of 0 is only a warning, not a failure: opencode also accepts
    # provider API keys via environment variables, which `auth list` does not
    # show; auth is then verified implicitly by the first real round.
    if report["clis"]["opencode"]["installed"]:
        try:
            st = subprocess.run(["opencode", "auth", "list"],
                                capture_output=True, text=True, timeout=20)
            text = (st.stdout + st.stderr).strip()
            match = re.search(r"(\d+)\s+credentials?\b", text)
            if match:
                count = int(match.group(1))
                report["clis"]["opencode"]["auth"] = (
                    "%d provider credential(s) configured" % count)
            else:
                report["clis"]["opencode"]["auth"] = (
                    "could not parse auth status (exit %s); provider API keys "
                    "via env vars are still fine" % st.returncode)
        except Exception as exc:
            report["clis"]["opencode"]["auth"] = "could not check: %s" % exc

    # agy fetches the live model catalog via `agy models` for free (no paid
    # turn), which verifies both authentication and backend connectivity.
    if report["clis"]["agy"]["installed"]:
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

    # claude has no headless auth-status command, so auth/connectivity requires
    # a tiny paid round-trip unless the caller explicitly opts out.
    if probe_claude and report["clis"]["claude"]["installed"]:
        try:
            pr = subprocess.run(
                ["claude", "-p", "--output-format", "json",
                 "--permission-mode", "bypassPermissions"],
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


def _status_paths(project_dir, raw_dir):
    root = _git_root(project_dir)
    if not root:
        return None, None
    try:
        rel_raw = os.path.relpath(os.path.abspath(raw_dir), root)
    except Exception:
        rel_raw = None
    try:
        res = subprocess.run(["git", "-C", root, "status", "--porcelain=v1", "--untracked-files=all"],
                             capture_output=True, text=True, timeout=30)
    except Exception:
        return root, None
    if res.returncode != 0:
        return root, None

    entries = []
    for line in res.stdout.splitlines():
        path = line[3:] if len(line) > 3 else line
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if rel_raw and (path == rel_raw or path.startswith(rel_raw.rstrip("/") + "/")):
            continue
        entries.append(line)
    return root, sorted(entries)


def git_guard_before(cfg):
    project_dir = cfg["project_dir"]
    raw_dir = cfg["raw_dir"]
    root, entries = _status_paths(project_dir, raw_dir)
    if root is None:
        return {
            "available": False,
            "mutated_tree": None,
            "warning": "mutation detection unavailable: project_dir is not inside a git worktree",
        }
    if entries is None:
        return {
            "available": False,
            "mutated_tree": None,
            "git_root": root,
            "warning": "mutation detection unavailable: could not read git status",
        }
    return {"available": True, "git_root": root, "before": entries}


def git_guard_after(cfg, before):
    if not before.get("available"):
        return before
    root, after = _status_paths(cfg["project_dir"], cfg["raw_dir"])
    if after is None:
        return {
            "available": False,
            "mutated_tree": None,
            "git_root": before.get("git_root") or root,
            "warning": "mutation detection unavailable: could not read git status after round",
        }
    before_entries = before.get("before") or []
    added = [x for x in after if x not in before_entries]
    removed = [x for x in before_entries if x not in after]
    return {
        "available": True,
        "git_root": before.get("git_root") or root,
        "mutated_tree": bool(added or removed),
        "before_dirty": bool(before_entries),
        "added_or_changed": added,
        "removed_or_reverted": removed,
        "note": "Uses git status; gitignored files are not detected.",
    }


def validate_raw_dir(project_dir, raw_dir):
    """Return an error string if raw_dir is not an allowed script-write path."""
    project_abs = os.path.abspath(project_dir)
    raw_abs = os.path.abspath(raw_dir)
    try:
        common = os.path.commonpath([project_abs, raw_abs])
    except ValueError:
        return "raw_dir must be inside project_dir"
    if common != project_abs:
        return "raw_dir must be inside project_dir"
    return None


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Run one round of an AI brainstorm.")
    ap.add_argument("--config", help="path to round config JSON")
    ap.add_argument("--check", action="store_true",
                    help="verify the CLIs are installed and authenticated")
    ap.add_argument("--probe-claude", action="store_true",
                    help="with --check, run a tiny (paid) claude round-trip "
                         "to verify its auth/connectivity (default)")
    ap.add_argument("--no-probe-claude", action="store_true",
                    help="with --check, skip the tiny paid claude auth probe")
    args = ap.parse_args()

    if args.check:
        return do_check(probe_claude=(not args.no_probe_claude))

    if not args.config:
        ap.error("either --config or --check is required")

    with open(args.config, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)

    raw_dir_error = validate_raw_dir(cfg["project_dir"], cfg["raw_dir"])
    if raw_dir_error:
        print(json.dumps({"ok": False, "error": raw_dir_error}, ensure_ascii=False))
        return 1

    os.makedirs(cfg["raw_dir"], exist_ok=True)
    agents = cfg["agents"]
    if not agents:
        print(json.dumps({"ok": False, "error": "no agents in config"}))
        return 1

    sys.stderr.write("Running round %s with %d agent(s) in parallel...\n"
                     % (cfg.get("round", "?"), len(agents)))
    sys.stderr.flush()

    guard_before = git_guard_before(cfg)

    with ThreadPoolExecutor(max_workers=len(agents)) as pool:
        results = list(pool.map(lambda a: run_agent(a, cfg), agents))

    git_guard = git_guard_after(cfg, guard_before)

    out = {
        "ok": all(r["ok"] for r in results),
        "round": cfg.get("round"),
        "git_guard": git_guard,
        "results": results,
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
