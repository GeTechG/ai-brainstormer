# Runner config, CLI options, findings schema, and edge cases

Read this when setting up `run_round.py` configs, overriding judge models or
effort, reading the findings schema, or handling edge cases.

## Per-CLI models, effort, read-only enforcement, and auth

| CLI (`cli` field) | Model flag & examples | Effort flag & levels | Read-only mechanism | Auth fix if `--check` fails |
|---|---|---|---|---|
| `claude` | `--model <m>`: `opus`, `sonnet`, `haiku`, `claude-haiku-4-5-20251001` | `--effort <e>`: `low\|medium\|high\|xhigh\|max` | `--disallowedTools Write,Edit,MultiEdit,NotebookEdit` (`Bash` stays enabled) | Normal Claude Code login (tiny paid probe; `--no-probe-claude` skips it for non-claude judges) |
| `codex` | `-m <m>`: `gpt-5-codex` | `-c model_reasoning_effort=<e>`: `minimal\|low\|medium\|high` | `read_only: true` forces `sandbox_mode="read-only"` + `approval_policy="never"` (overrides `~/.codex/config.toml`) | `codex login` |
| `agy` (Antigravity; alias `antigravity`) | `--model <m>`: `gemini-4-neon-high`, `gemini-3.8-flash-medium` (`agy models`) | `--effort <e>`: `low\|medium\|high\|xhigh\|max` | Session-only `--settings` denying `write_file(*)` while allowing `read_file(*)`, `command(*)`, `mcp(*)` | Antigravity login (checked free via `agy models`) |

Supported judge CLIs in `ai-review` are `claude`, `codex`, and `agy`. Do
**not** pick `opencode` as a judge even if `run_round.py --check` reports it
installed (the shared runner still probes it for `ai-brainstorm`).

**Model & effort policy:**
- `judge.model: null` (default) uses that CLI's own default model. If the user
  names a model ("review with codex on gpt-5-codex", "judge with haiku"), set
  `judge.model` verbatim.
- **Do not set `effort` unless the user explicitly asked** — when unset the
  judge runs at the CLI's own default (e.g. `codex` at `medium`), usually the
  best-balanced choice; lowering it can weaken the review.
- **Exception — same-family fallback (when no other provider is available):**
  if every other supported cross-model CLI (`codex`, `claude`, `agy`) is
  missing, unauthenticated, or unavailable, you may run the review in a fresh,
  clean session of your **own model family**, and you MUST select the **smartest
  / most capable model (and high reasoning effort) available** in that CLI —
  never a small/fast/cheap tier — unless the user explicitly specifies
  otherwise:
  - **`claude`**: `"model": "opus"`, `"effort": "high"` (or `"max"` if supported
    by the CLI/account).
  - **`codex`**: the strongest flagship reasoning/coding model available (or
    `"model": null` when the CLI default is already the flagship model) with
    `"effort": "high"`.
  - **`agy`**: inspect `agy models` and pick the strongest flagship reasoning
    model available (e.g. top-tier `neon`/`pro` reasoning tier such as
    `gemini-4-neon-xhigh` or `gemini-4-neon-high`, not `flash`/`lite`), with
    `"effort": "high"` (or `"xhigh"`/`"max"` if supported).
  Always tell the user that same-family fallback is active and that cross-model
  diversity is weaker.

## Calling `run_round.py`

The review reuses the `ai-brainstorm` runner unchanged — it runs the judge
read-only, with a timeout, resumes its session, guards the tree, and returns
structured JSON.

**Config** — write it to `.raw/round-N.config.json`:
```json
{
  "project_dir": "/absolute/path/to/project",
  "raw_dir": "/absolute/path/to/reviews/<slug>/.raw",
  "timeout_seconds": 1800,
  "round": 1,
  "agents": [
    {"name": "codex", "cli": "codex", "model": null, "effort": null,
     "session_id": null, "read_only": true,
     "output_schema": "<skill-dir>/references/findings.schema.json",
     "prompt_file": "/abs/.raw/round-1-judge.prompt.md"}
  ]
}
```
- Exactly **one agent** in standard diff mode; **N specialist judges** in
  full-codebase mode (run in parallel, each resumed by its own `session_id`);
  **two reviewers** in dual diff-only mode (`session_id: null` every round,
  never resumed).
- `session_id`: `null` for round 1 (fresh session); the saved id thereafter
  (except dual diff-only mode, which keeps `null` always).
- `read_only`: **always `true` for every judge, in every mode**.
  `git_guard` stays as the after-the-fact backstop.
- `output_schema`: absolute path of `references/findings.schema.json` for
  **every** judge. Enforced by CLI
  (`claude --json-schema`, `codex --output-schema`, `agy --json-schema`);
  runner validates, retries once in-session on mismatch,
  and returns the parsed object as `structured`.

**Run it:**
```bash
python3 <skill-dir>/../ai-brainstorm/scripts/run_round.py --config /abs/.raw/round-N.config.json
```

**Result** (stdout JSON): same shape as `ai-brainstorm`, plus `structured` — the
schema-validated findings object. Carry
`session_id` into the next round; log `duration_seconds`, `cost_usd` (`claude`)
/ `tokens` (`codex`, `agy`). Always inspect
`git_guard.mutated_tree`. If `ok` is false, inspect `error`, `attempts`, and
`.raw/round-N-judge.attemptK.*.log`. If `error` is "answer does not match
output_schema", the runner's in-session retry also failed — re-run the round
once; if it fails again, stop and report.

## Findings ledger schema

`references/findings.schema.json` is the contract; the judge answers with one
object (enforced by the CLI, returned by the runner as `structured`):

```json
{
  "summary": "Terse ship/no-ship assessment and the headline issues.",
  "findings": [
    {
      "id": "F1",
      "severity": "blocker|important|nit",
      "dimension": "correctness|edge-cases|security|conventions|simplicity|tests|architecture|performance|prod-readiness|docs",
      "file": "src/auth.ts",
      "line": "42 or 40-48",
      "claim": "What is wrong, specifically.",
      "evidence": "Why it is a problem — concrete, checkable; inferences marked.",
      "fix_suggestion": "What to do about it.",
      "confidence": 0.8,
      "pre_existing": false,
      "status": "open|resolved|rebutted|acknowledged"
    }
  ],
  "verdict": "CHANGES_REQUESTED|CLEAN",
  "questions": ["Decision only the user can make, if any."]
}
```

Add per finding in `findings.json` when you act on it:
`"response": {"action": "fixed|rebutted|deferred", "evidence": "...", "note": "..."}`.

`confidence` orders your work (fix high-confidence findings first) and flags
what to double-check: a low-confidence blocker still gets investigated, but it
is the first candidate for an evidence-based rebuttal. Relay non-empty
`questions` to the user.

`verdict: "CLEAN"` with no open blocker/important finding is the stop signal —
but verify the latest round actually engaged the change; a thin rubber-stamp on
round 1 is not a real review (run another judge round demanding genuine
scrutiny).

## Notes and edge cases

- **No changes to review.** If the scope's diff is empty (`git diff HEAD` +
  untracked for uncommitted; `git diff <base>...HEAD` for a branch), say so and
  stop. For a branch, an empty diff usually means a wrong base.
- **Judge CLI unavailable.** First try another supported cross-model CLI
  (`claude`, `codex`, `agy` — never `opencode`). If no other provider is
  available, fall back to a fresh, clean session of your own model family using
  the **smartest / most capable model (and high reasoning effort) available** in
  that CLI (see "Same-family fallback" above), and disclose the weaker model
  diversity to the user.
- **The judge mutates the tree.** If `git_guard.mutated_tree` is true, stop and
  report — the read-only guarantee was violated.
- **The judge rubber-stamps.** A round-1 "looks fine, CLEAN" with no findings on
  a non-trivial change is suspect — run one more judge round demanding real,
  evidence-cited scrutiny across the dimensions before accepting it.
- **You start caving.** Do not "fix" a finding you believe is wrong just to end
  the loop. Rebut on evidence; convergence does not require agreement, it
  requires the *judge* to stop re-raising the point.
- **Resuming an interrupted review.** `state.json` holds the round, the judge's
  session id, scope, and threshold; `findings.json` holds the open findings —
  pick up where it stopped.
- **Cost.** Each judge round is real CLI usage; mention it if the user is
  cost-sensitive, and offer a cheaper/faster judge model. Full-codebase spends
  roughly N_specialists × N_areas × rounds CLI runs; dual diff-only costs ~2×
  per round with no resume discount — quote those multipliers up front, and
  report verdict divergence immediately.
- **Reviewing vs committing.** This skill reviews a *dirty* working tree on
  purpose. Do not commit on the user's behalf unless the scope is a branch or
  the user asked.
- **Cleanup policy — auto-clean when closed.** When a review finishes cleanly
  (all `blocker`/`important` findings are closed — `resolved` or judge-accepted
  `rebutted`), deliver the summary in chat and delete `reviews/<slug>/` (plus
  `reviews/` if now empty), unless the user explicitly asked to keep the review
  files. When open `blocker`/`important` findings remain (e.g. `max_rounds`
  reached, error, or interrupted), **keep `reviews/<slug>/`** (`state.json`,
  `findings.json`, `.raw/`) so the review can be inspected or resumed later.
