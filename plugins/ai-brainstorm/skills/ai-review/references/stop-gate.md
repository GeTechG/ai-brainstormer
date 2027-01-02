# Stop-review gate (Claude Code, Codex, opencode, Antigravity)

Read this when the user asks to toggle, configure, or diagnose the opt-in
stop-review gate ("turn on the review gate", "review every turn", "turn off the
review gate", "review gate status").

An opt-in gate that makes a cross-model judge look at the uncommitted change
**every time the agent is about to end a turn**, and blocks the stop with the
judge's reason if it finds a blocker/important problem. It is off by default —
a judge run can take minutes per turn. One script, `scripts/stop_gate.py`,
serves all four hosts:

## How each host runs the gate

- **Claude Code / Codex:** the plugin's `Stop` command hook
  (`hooks/hooks.json`; Codex reads it via `"hooks"` in
  `.codex-plugin/plugin.json` and speaks the same hook JSON). Codex runs plugin
  hooks only after the user trusts them once in `/hooks`.
- **Antigravity:** the plugin's root `hooks.json` registers the same
  `stop_gate.py` as a `Stop` command hook. `stop_gate.py` detects Antigravity's
  camelCase payload (`conversationId`/`hookEventName`), skips non-normal
  terminations (`terminationReason != "NO_TOOL_CALL"`), emits
  `{"decision": "continue", "reason": "..."}` on a BLOCK, and emits `{}` on
  ALLOW (writing fail-open warnings to stderr).
- **opencode:** the `opencode/ai-review-stop-gate.js` plugin (installed by
  `install-opencode.sh`) runs the script when a root session finishes a turn
  and turns a BLOCK into a follow-up prompt, since opencode has no hook that can
  veto a stop. One default export serves both plugin APIs: v2 `setup(ctx)`
  (`session.execution.succeeded` via `ctx.event.subscribe`) and v1 `server()`
  (`session.idle`). That needs a live session (the TUI): one-shot `opencode run`
  exits before the judge answers. The plugin marks the tree reviewed only after
  it delivered the verdict, so such a lost BLOCK is re-raised by the next
  session's review.
- Headless agents launched by `run_round.py` (judges, brainstorm participants)
  carry `AI_REVIEW_JUDGE=1` and are never gated, so an enabled gate does not
  multiply review or brainstorm rounds.

## CLI commands and behavior

- **Enable:**
  ```bash
  python3 <skill-dir>/scripts/stop_gate.py --enable [--cli auto|codex|claude|agy] [--model M] [--effort E]
  ```
  Default `auto` picks the other model family per host: Claude Code → `codex`
  (then `agy`), Codex → `claude` (then `agy`), opencode → `codex` (then
  `claude`, `agy`), Antigravity → `codex` (then `claude`). If no other provider
  is available (missing, unauthenticated, or failing with an availability/quota
  error), `auto` falls back to a fresh same-family judge with the strongest
  model/effort defaults (`claude`: `opus` + `high`; `codex`/`agy`: `high`
  reasoning effort, respecting any explicit `--model`/`--effort`), labeling
  verdicts with `same-family fallback`.
- **Disable:** `python3 <skill-dir>/scripts/stop_gate.py --disable`
- **Status:** `python3 <skill-dir>/scripts/stop_gate.py --status`
- The setting lives in the repo's common git dir
  (`.git/ai-review-stop-gate.json`), so it is per-repo, never committed, and
  needs no restart. Linked worktrees follow the main checkout's setting and keep
  only their own review state (`last_fingerprint`, `in_flight`).
- It only runs when the tree changed since its last review (a fingerprint of HEAD,
  Git status, staged object ids and dirty or untracked file contents), so turns without
  edits cost nothing, and a BLOCK is raised once — if you answer it without
  changing code, the next stop passes (no infinite loop). A tree counts as
  reviewed only after a valid ALLOW/BLOCK, so a failed judge run is retried on
  the next stop.
- In Codex and Claude Code, the third blocking verdict in the same Stop
  continuation chain surfaces the unresolved findings as a warning and lets
  the turn end. A new turn starts a fresh count. Explicit reviews have their
  own limits.
- The judge is read-only (same `read_only` enforcement), fed the agent's last
  message as context when available, and answers `ALLOW:`/`BLOCK:` on its first
  line. Any gate failure (CLI missing, timeout, incomplete review, unparseable answer) **fails
  open** with a visible warning rather than trapping the session.
- On a block, verify the cited behavior and rebut errors with evidence.
  For authorized fixes follow the [shared fix and regression checks](../SKILL.md#fix-the-cause).
  Compare mechanisms using earlier blocks and fixes in the current session.
  The gate needs no separate review directory or extra judge call.

## Interaction with explicit reviews

The hook remains an opt-in check of a turn. It never advances an explicit
[work history](work-history.md), approves another trial, extends a budget
or substitutes for an independent full CLEAN. An adapter may pass `work_id` on the hook
payload or set `AI_REVIEW_WORK_ID` for the relevant host session only.
When the identified review is awaiting classification, a decision, missing
parts, a final pass or stopped by a user budget, the hook yields with a
warning and allows handoff. Busy or unavailable storage follows the normal
fail-open warning path. Without identity it cannot infer a relationship.
Honor any explicit review pause before acting on a hook finding.
