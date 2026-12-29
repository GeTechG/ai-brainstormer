# Judge configuration and results

Use the shared [CLI and runner reference](../../ai-brainstorm/references/runner.md).
Only `codex`, `claude` and `agy` are review judges. Preflight each selected
CLI. A missing provider, failed login or unavailable quota can warrant a
different provider. A malformed review needs diagnosis.

Leave `model` and `effort` null for cross-family judges unless requested.
When no other family is available choose the strongest available reasoning
model at high effort, respecting overrides. For Claude use `opus` unless a stronger
reasoning tier is confirmed available. For Codex
use the available flagship (null if configured), for Antigravity consult
`agy models`. Report same-family use and any uncertainty about model choice.
A separate CLI alone does not establish model diversity.

## Config

Use absolute paths. One standard judge, one agent per specialist, or two
fresh agents per frozen diff. Start each with `session_id: null` and
`required_ids: []`. This example resumes a standard judge.

```json
{
  "project_dir":"/abs/project",
  "raw_dir":"/abs/project/reviews/fix-redirect/.raw",
  "timeout_seconds":1800,
  "round":2,
  "agents":[
    {"name":"codex","cli":"codex","model":null,"effort":null,
     "session_id":"<saved-id>","read_only":true,"required_ids":["F1"],
     "output_schema":"<skill-dir>/references/findings.schema.json",
     "prompt_file":"/abs/project/reviews/fix-redirect/.raw/round-2-codex.prompt.md"}
  ]
}
```

## Read the verdict

The CLI receives [findings.schema.json](findings.schema.json) through
`--output-schema` (Codex) or `--json-schema` (Claude, agy). The runner checks
the schema, unique and required ids, nonempty citations and agreement between
verdict and blocking findings. It can retry a malformed answer once.
Use `results[].structured` after a successful call.

- `CLEAN` means no open in-scope blocker or important issue in this result.
  Check it against the merged record and coverage in `summary`.
- `CHANGES_REQUESTED` requires at least one such finding. Inspect the code
  even for high `confidence`. Treat low confidence as a reason to verify.
- `INCOMPLETE` means missing coverage. Keep prior issues open, identify
  the blocker and retry only the missing work when feasible.

In `state.json` append to `rounds` one entry per result with round number,
agent name, verdict, duration, cost or tokens and any coverage gap.
In `findings.json` keep the latest fields for each id, plus a `history`
array with each round's status, evidence and respondent action. Send only
the relevant prior entries when resuming. Keep local history fields out of
the schema-constrained response.

For partial, failed or interrupted rounds preserve the records. The runner
cannot verify citations, establish the truth of a rebuttal or detect a judge
quietly downgrading an issue across rounds. Those checks belong to you.
