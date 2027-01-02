# Shared runner

Run from the target project with Python 3. Paths in the config are absolute.

```bash
python3 <skill-dir>/scripts/run_round.py --check --cli claude --cli codex
python3 <skill-dir>/scripts/run_round.py --config /abs/project/brainstorms/topic/.raw/round-2.config.json
```

Repeat `--cli` for actual participants. Omitting it checks all four. A failure
for an unused CLI is irrelevant. Checks do not run inference unless you add
`--probe-claude` (paid connectivity test). A configured login does not prove
quota, model access or tool permissions.

| CLI | Model and effort | Login check / recovery | Tool restrictions |
|---|---|---|---|
| claude | `--model` alias or id, `--effort` | `claude auth status --json` / `claude auth login` | `dontAsk`, editing and agent tools disabled |
| codex | `-m`, `model_reasoning_effort` | `codex login status` / `codex login` | inherits config unless `read_only: true` forces read-only sandbox and no approvals |
| opencode | `provider/model` with `#variant` on v2 (explicit model needed for effort), `--variant` on v1 | `opencode auth list` / `opencode auth login` or provider env | `plan` agent |
| agy (antigravity) | `--model` from `agy models`, `--effort` | `agy models` / `agy login` | session denies `write_file(*)`, commands and MCP available |

Use configured defaults (`null`) unless the user specifies overrides or the
review fallback applies. Supported names and effort levels depend on the CLI,
model and account. Check the installed CLI before overriding them. Shell and
MCP access can still change state. Use an isolated checkout for sensitive work.

## Round config

```json
{
  "project_dir": "/abs/project",
  "raw_dir": "/abs/project/brainstorms/topic/.raw",
  "timeout_seconds": 1800,
  "round": 2,
  "agents": [
    {"name":"codex","cli":"codex","model":null,"effort":null,
     "session_id":"<id from round 1>","ledger":"objections","required_ids":[],
     "prefix_file":"/abs/project/brainstorms/topic/.raw/shared.md",
     "prompt_file":"/abs/project/brainstorms/topic/.raw/round-2-codex.prompt.md"}
  ]
}
```

Only list active agents. Each needs a unique path-free name. Agents run in
parallel, timeout per attempt. Set `ledger` explicitly to `null` for prose,
or `objections`, `responses`, `deliberation` or `stance` for a fenced JSON
record. Omission retains legacy prompt detection. `output_schema` overrides
ledger detection for structured answers. `required_ids` lists outstanding ids
that must be returned in objections, responses or ai-review findings.
Use a single JSON record per answer. A duplicate key, competing answers or
multiple JSON ledgers require format repair. Use labelled language fences
for non-JSON code samples. The default [incremental review](../../ai-review/references/incremental-review.md)
uses top-level `diff_review` in place of prompt files. Scoped reviews require
a pinned fingerprint, [work identity and budget](../../ai-review/references/work-history.md),
a read-only judge and the findings schema. For review snapshots see
[resume safely](../../ai-review/references/runner-and-schema.md#resume-safely).

### Reuse context

The runner joins optional `prefix_file`, two newlines and `prompt_file` before
hashing and sending the text. Use stable, shared instructions first. Keep
private material in the appropriate participant's own turn. Resumed agents
need only the reminder, new evidence, required ids and current task when
they already have the brief. Restore the full permitted context if uncertain.
The provider controls cache hits. Every call still asks for a new answer.

For large searches, Codex accepts an optional positive integer
`tool_output_token_limit` per agent. Keep the same value across rounds.
Omit it to inherit local settings. Inspect omitted ranges with narrower
queries whenever a tool result is truncated.

## Round result

Stdout JSON contains `ok`, `round`, `git_guard` and a **list** `results`.
Match agents by the `name` field, for example in Python:

```python
by_name = {result["name"]: result for result in output["results"]}
```

Record `cli`, `model` and `model_source` with each round result. The source
determines how to describe the model.

- `reported` means the CLI identified the model in its output or session
  metadata. Use the model identifier as reported (e.g. `Codex (gpt-5.4)`).
- `configured` means only the requested selector is available. Label it as
  configured (e.g. `Claude (configured: opus)`).
- `unknown` or missing metadata means the run did not establish the exact
  model. Write `model unknown` beside the CLI name. For a judge or participant
  that produced no usable result, state that separately.

The fields describe the final attempt. `attempts` preserves the attribution
for each retry. These fields are separate from the launch configuration.

Read `verdict` for brainstorms and `structured` for schema-based review.
Record `duration_seconds`, `prompt_chars`, `prompt_hash`, `cost_usd`, `tokens`
and `cache_read_fraction` when available. Sum only `attempts` for all calls,
including repairs. The top-level fields repeat the last attempt. Mark totals
partial if any attempt lacks usage. To compare calls, divide summed
`cache_read` by summed input including reads and writes.

- `tokens.total` sums `input`, `cache_read`, `cache_creation` and `output`.
  `cache_read_fraction` is the share of all input read from cache, or null
  without an input count. These counters do not determine dollar cost.
- Codex raw `usage` contains thread totals. The runner subtracts the last
  pre-launch total in that thread's local rollout, or the preceding call's
  counters on format repair. Missing or inconsistent baselines yield null
  `tokens`. Cached inputs and reasoning outputs count once each.

- `git_guard.mutated_tree` compares HEAD, Git status including staged object
  ids, and contents of dirty and untracked files before/after each round.
  It cannot see ignored files, changes inside already dirty submodules or
  changes reverted during a round. It excludes the runner's raw directory.
  A change fails the round. Inspect listed paths without reverting user edits.
  `available: false` means there was no successful comparison.
- Check `ok` per agent. Inspect `error`, `attempts`, `ledger_validation_error`
  and `attempts[].log_files` locally. Each invocation and attempt has unique paths. Avoid exposing raw logs.
  The runner retries a transient failure once and can request one format
  repair. A resumed repair references the preceding answer in place.
  Exhausted quota requires recovery or fallback. Partial text from a timeout
  is diagnostic only.
- Retry only affected agents after resolving the cause. Resume with the
  returned `session_id`. If lost, restart with the full brief and permitted
  history. A missing lead prevents a reviewed plan. Disclose lost coverage.
