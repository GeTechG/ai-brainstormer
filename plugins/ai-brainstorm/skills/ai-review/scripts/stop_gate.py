#!/usr/bin/env python3
"""
stop_gate.py - opt-in Claude Code Stop hook for ai-review.

When enabled for a repo, every time Claude is about to end a turn and the
working tree changed since the last gate review, a read-only judge of another
model family reviews the uncommitted change and either lets the stop through
(ALLOW) or blocks it with its reason (BLOCK). Disabled repos cost one
`git rev-parse` per stop.

USAGE
  python3 stop_gate.py                 # hook mode: reads the Stop hook JSON on stdin
  python3 stop_gate.py --enable [--cli codex|claude|opencode] [--model M] [--effort E]
  python3 stop_gate.py --disable
  python3 stop_gate.py --status

Settings + state live in `<git-dir>/ai-review-stop-gate.json`: per-repo, never
committed, no restart needed. A tree fingerprint is recorded as reviewed only
after the judge returns a valid ALLOW/BLOCK, so an unchanged tree is never
reviewed twice (bounding the block/answer loop) while a failed review is
retried on the next stop. While a judge runs, an `in_flight` marker (expiring
after the judge timeout) stops a nested `claude -p` judge from re-triggering
the gate. Gate failures fail open with a visible warning.

Standard library only; reuses the CLI runners from ai-brainstorm/run_round.py.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "ai-brainstorm", "scripts"))
import run_round as rr  # noqa: E402

SETTINGS_NAME = "ai-review-stop-gate.json"
JUDGE_TIMEOUT = 840  # stays under the hook's 900s timeout in hooks.json

PROMPT = """You are a code-review JUDGE running as a stop-time gate: another model
(Claude) is about to end its turn, and you decide whether the current
uncommitted change is fit to stop on.

READ-ONLY: investigate freely (read, search, `git diff HEAD`, `git status`) but
do NOT modify, create, or delete any file. Do not read `reviews/` or
`brainstorms/`.

Run `git status` and `git diff HEAD` yourself (include new untracked files) and
review the change adversarially - try to break confidence in it, not validate
it. Trace bad input, retries, concurrency, and partial failure; check trust
boundaries, data loss, rollback/idempotency, races, empty/null/timeout paths,
compatibility breaks, and whether the change does what Claude claims below.
Check for second-order failures and stale state before you finalize.

BLOCK only for a blocker (breaks production / security hole) or an important
issue (a real bug or missing case) - never for style, naming, or speculative
concerns. Ground every blocking claim in file:line from the code you read; do
not treat Claude's message as proof that anything happened.

{LAST_MESSAGE}

Your FIRST line must be exactly one of:
ALLOW: <short reason>
BLOCK: <short reason>
If BLOCK, follow with one line per issue: `path:line - what is wrong; the fix`.
Nothing before the first line. Keep it compact. Respond in English.
"""


def _git(root, *args):
    res = subprocess.run(["git", "-C", root] + list(args),
                         capture_output=True, text=True, errors="replace")
    return res.stdout if res.returncode == 0 else None


def _repo(cwd):
    root = _git(cwd, "rev-parse", "--show-toplevel")
    if not root:
        return None, None
    root = root.strip()
    path = _git(root, "rev-parse", "--path-format=absolute", "--git-path",
                SETTINGS_NAME)
    return root, (path.strip() if path else None)


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _save(path, cfg):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)


def fingerprint(root):
    """Hash of everything a review would see: status, tracked diff, untracked bytes."""
    h = hashlib.sha256()
    h.update((_git(root, "status", "--porcelain=v1", "--untracked-files=all") or "").encode())
    h.update((_git(root, "diff", "HEAD", "--binary") or "").encode())
    for rel in (_git(root, "ls-files", "--others", "--exclude-standard", "-z") or "").split("\0"):
        if rel:
            h.update(rel.encode())
            try:
                with open(os.path.join(root, rel), "rb") as fh:
                    h.update(fh.read())
            except OSError:
                pass
    return h.hexdigest()


def parse_answer(text):
    """Return ("allow"|"block"|None, reason)."""
    text = (text or "").strip()
    first = text.split("\n", 1)[0].strip()
    if first.startswith("ALLOW:"):
        return "allow", first[len("ALLOW:"):].strip()
    if first.startswith("BLOCK:"):
        return "block", text[len("BLOCK:"):].strip()[:4000]
    return None, text[:300]


def run_judge(root, cfg, last_message):
    agent = {"name": "stop-gate", "cli": cfg.get("cli", "codex"),
             "model": cfg.get("model"), "effort": cfg.get("effort"),
             "session_id": None, "read_only": True}
    block = ("Claude's last message (context only, not evidence):\n" + last_message
             if last_message else "")
    prompt = PROMPT.replace("{LAST_MESSAGE}", block)
    cli = agent["cli"]
    if cli == "claude":
        return rr.run_claude(agent, root, prompt, JUDGE_TIMEOUT)
    if cli == "opencode":
        return rr.run_opencode(agent, root, prompt, JUDGE_TIMEOUT)
    with tempfile.TemporaryDirectory() as tmp:
        return rr.run_codex(agent, root, prompt, JUDGE_TIMEOUT,
                            os.path.join(tmp, "last.txt"))


def _emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n")


def hook(inp):
    cwd = inp.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    root, path = _repo(cwd)
    if not path:
        return
    cfg = _load(path)
    if not cfg or not cfg.get("enabled"):
        return
    if not (_git(root, "status", "--porcelain=v1", "--untracked-files=all") or "").strip():
        return  # clean tree: nothing to review
    fp = fingerprint(root)
    if fp == cfg.get("last_fingerprint"):
        return  # already reviewed this exact tree
    flight = cfg.get("in_flight") or {}
    if flight.get("fp") == fp and time.time() - flight.get("since", 0) < JUDGE_TIMEOUT + 60:
        return  # a judge is reviewing this tree right now (e.g. nested claude -p)
    cfg["in_flight"] = {"fp": fp, "since": time.time()}
    _save(path, cfg)
    try:
        res = run_judge(root, cfg, str(inp.get("last_assistant_message") or "").strip())
    finally:
        cfg = _load(path) or cfg  # --disable/--enable may have run meanwhile
        cfg.pop("in_flight", None)
        if cfg.get("enabled"):
            _save(path, cfg)
    name = "ai-review stop gate (%s)" % cfg.get("cli", "codex")
    if fingerprint(root) != fp:
        _emit({"systemMessage": "%s: the judge MODIFIED the working tree despite "
               "read-only mode - inspect `git status`." % name})
        return
    if not res.get("ok"):
        _emit({"systemMessage": "%s did not run (%s); stop allowed." % (name, res.get("error"))})
        return
    decision, reason = parse_answer(res.get("verdict"))
    if decision is not None and cfg.get("enabled"):
        cfg["last_fingerprint"] = fp  # only a valid decision marks the tree reviewed
        _save(path, cfg)
    if decision == "block":
        _emit({"decision": "block",
               "reason": "%s found issues to fix (or rebut with evidence) before "
                         "stopping:\n%s" % (name, reason)})
    elif decision is None:
        _emit({"systemMessage": "%s returned an unexpected answer; stop allowed: %s"
               % (name, reason)})


def main():
    ap = argparse.ArgumentParser(description="ai-review stop-time review gate")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--enable", action="store_true")
    group.add_argument("--disable", action="store_true")
    group.add_argument("--status", action="store_true")
    ap.add_argument("--cli", choices=("codex", "claude", "opencode"), default="codex")
    ap.add_argument("--model")
    ap.add_argument("--effort")
    args = ap.parse_args()

    if not (args.enable or args.disable or args.status):
        raw = sys.stdin.read().strip()
        try:
            hook(json.loads(raw) if raw else {})
        except Exception as exc:  # never trap the session on a gate bug
            _emit({"systemMessage": "ai-review stop gate error: %s" % exc})
        return 0

    root, path = _repo(os.getcwd())
    if not path:
        print("not inside a git repository", file=sys.stderr)
        return 1
    if args.enable:
        _save(path, {"enabled": True, "cli": args.cli, "model": args.model,
                     "effort": args.effort, "last_fingerprint": None})
    elif args.disable and os.path.exists(path):
        os.remove(path)
    cfg = _load(path)
    print(json.dumps({"repo": root, "settings": path,
                      "enabled": bool(cfg and cfg.get("enabled")),
                      "cli": cfg and cfg.get("cli"), "model": cfg and cfg.get("model"),
                      "effort": cfg and cfg.get("effort")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
