# Runner reference (`run_round.py`), CLI options, and edge cases

Read this when configuring models/effort, diagnosing CLI failures, or building
`run_round.py` configs.

## Per-CLI models, effort, read-only enforcement, and auth

| CLI (`cli` field) | Model flag & examples | Effort flag & levels | Read-only mechanism | Auth fix if `--check` fails |
|---|---|---|---|---|
| `claude` | `--model <m>`: `opus`, `sonnet`, `haiku`, `claude-opus-4-8` | `--effort <e>`: `low\|medium\|high\|xhigh\|max` | `--disallowedTools Write,Edit,MultiEdit,NotebookEdit` (`Bash` stays enabled) | Normal Claude Code login (checked via tiny paid probe; `--no-probe-claude` skips it) |
| `codex` | `-m <m>`: `gpt-5-codex` | `-c model_reasoning_effort=<e>`: `minimal\|low\|medium\|high` | Inherits `~/.codex/config.toml` in brainstorms; forced `sandbox_mode="read-only"` when `read_only: true` | `codex login` |
| `opencode` | `-m <m>`: `provider/model` e.g. `anthropic/claude-opus-4-8` (`opencode models`) | `--variant <e>`: provider-specific, e.g. `minimal\|low\|medium\|high\|max` | Built-in read-only `plan` agent (`Bash` stays enabled) | `opencode auth login` or provider API keys in env |
| `agy` (Antigravity; alias `antigravity`) | `--model <m>`: `gemini-4-neon-high`, `gemini-3.8-flash-medium` (`agy models`) | `--effort <e>`: `low\|medium\|high\|xhigh\|max` | Session-only `--settings` denying `write_file(*)` while allowing `read_file(*)`, `command(*)`, `mcp(*)` | Antigravity login (checked free via `agy models`) |

**Model & effort policy:**
- Leave `model: null` for any agent the user did not single out — do not invent a
  model the user did not ask for. When the user names a model (globally, per
  role, or per agent), pass it verbatim.
- **Do not set `effort` unless the user explicitly asked for it.** When unset,
  each CLI runs at its own configured default (e.g. `codex` at `medium`), which
  is usually the best-balanced choice; lowering it can weaken the review.
- Suggest auth fixes as `! <command>` in the prompt.

## Calling `run_round.py`

The script runs one round: it launches the listed agents in parallel,
read-only, with a timeout, and returns structured JSON. It writes only into
`.raw/`. Roles live entirely in the prompts; the script runs whatever agents
the config lists.

**Config** — write it to `.raw/round-N.config.json`:
```json
{
  "project_dir": "/absolute/path/to/project",
  "raw_dir": "/absolute/path/to/brainstorms/<slug>/.raw",
  "timeout_seconds": 1800,
  "round": 2,
  "agents": [
    {"name": "codex", "cli": "codex", "model": null, "effort": null,
     "session_id": "<id from round 1>",
     "prompt_file": "/abs/.raw/round-2-codex.prompt.md"}
  ]
}
```
- List **all agents** for round 1; **only the judges** for a judge turn;
  **only the lead** for a lead turn.
- `session_id`: `null` for round 1 (fresh session); the id returned by the
  previous round for every later turn (resumes that session).
- `timeout_seconds`: per-agent wall-clock cap; 1800 (30 min) is a safe default.
  Agents in a round run in parallel, so wall time is the slowest agent.

**Run it:**
```bash
python3 <skill-dir>/scripts/run_round.py --config /abs/.raw/round-N.config.json
```

**Result** (stdout JSON):
```json
{
  "ok": true,
  "round": 2,
  "results": [
    {"name": "codex", "cli": "codex", "ok": true,
     "session_id": "...", "verdict": "<full answer text>",
     "prompt_chars": 9000, "prompt_hash": "sha256:...",
     "exit_code": 0, "duration_seconds": 240.3, "timed_out": false,
     "cost_usd": null, "tokens": {"input": 9000, "output": 1200, "total": 10200},
     "attempts": [{"ok": true, "duration_seconds": 240.3, "error": null}],
     "error": null}
  ],
  "git_guard": {"available": true, "mutated_tree": false}
}
```

Use `verdict` to write the session file; carry `session_id` into the next
round; record timing/cost plus `prompt_chars`/`prompt_hash` in `log.md`. Use
the prompt telemetry to verify that section-id delta rounds shrink prompts in
A/B comparisons. For cost, log `cost_usd` when present (`claude`, `opencode`)
and log token categories separately when it is null (`codex` and `agy` report
no dollar cost) — do not present `tokens.total` as money.

If `ok` is false, inspect `error`, `attempts`, `ledger_validation_error` when
present, and `.raw/round-N-<agent>.attemptK.*.log`. Always inspect `git_guard`:
if `mutated_tree` is true, stop the brainstorm and tell the user the project
tree changed during the round. The guard uses `git status`, so it does not
detect gitignored files; for high-safety runs, use a disposable worktree or
copy.

## Notes and edge cases

- **A brainstorm needs a lead and at least one judge.** With no judge there is
  nothing to stress-test the answer.
- **An agent fails mid-brainstorm.** Show the error and `.raw/` log. You can
  retry just that agent with a single-agent config carrying its `session_id`.
  If a judge cannot be recovered, you can finish with the remaining judges; if
  the lead cannot be recovered, the brainstorm cannot continue — report that.
- **A judge raises no objections in round 2.** Genuine quick agreement is fine,
  but verify the round-2 critique actually engaged the answer. If it was a thin
  rubber-stamp, run one more judge turn asking for a real review.
- **The lead caves under pressure.** Watch for the lead conceding points
  without evidence just to end the argument — that ships a worse answer. If you
  see it, the next lead prompt should tell it to only concede what the evidence
  actually forces.
- **Resuming an interrupted brainstorm.** `state.json` holds the round number,
  every role, and every session id, so you can pick up where it stopped.
- **Cost.** Each round is real CLI usage. Judge turns run every judge; lead
  turns run one model. Mention this if the user is cost-sensitive, and offer to
  set judges to a cheaper model.
- **Token accounting.** Claude, Codex, opencode, and Antigravity usage schemas
  differ. Treat Codex cache fields as provisional until measured against a real
  `turn.completed.usage` sample; do not claim exact dollar cost for Codex or
  Antigravity (`agy` reports `input`/`output` including thinking/`cache_read`
  tokens with no dollar cost). opencode reports a per-step dollar cost and token
  counts (input/output/reasoning/cache), summed by the runner across steps.
- **Prompt caching.** Do not claim precise per-block cache attribution. Repeated
  static prompt text increases observed context and may create cache-write
  tokens, but treat the effect as a measured hypothesis using `prompt_chars`,
  `prompt_hash`, and raw usage.
