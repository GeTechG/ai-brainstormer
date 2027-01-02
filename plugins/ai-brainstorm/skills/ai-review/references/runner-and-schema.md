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

Use absolute paths. Include `scope`, `expected_fingerprint` and
[work history fields](work-history.md) in every review launch. For default
diff reviews use the [incremental configs](incremental-review.md) and their
closure rules. The runner
accepts one judge per diff or chunk. Only `scope.mode: "full-codebase"`
allows multiple specialists. Start each with `session_id: null` and
`required_ids: []`. This legacy example resumes a live judge. Add any required `work.responses`.

```json
{
  "project_dir":"/abs/project",
  "raw_dir":"/abs/project/reviews/fix-redirect/.raw",
  "scope":{"mode":"uncommitted","base":null,"branch":null,"paths":[],
    "diff_cmd":"git diff HEAD","new_files_cmd":"git ls-files --others --exclude-standard"},
  "timeout_seconds":1800,
  "round":2,
  "work":{"id":"delivery-7a41","cycle":"first","after":1},
  "expected_fingerprint":"sha256:...",
  "agents":[
    {"name":"codex","cli":"codex","model":null,"effort":null,
     "session_id":"<saved-id>","read_only":true,"required_ids":["F1"],
     "output_schema":"<skill-dir>/references/findings.schema.json",
     "prompt_file":"/abs/project/reviews/fix-redirect/.raw/round-2-codex.prompt.md"}
  ]
}
```

## Resume safely

Keep the whole `scope` object stable across judges, chunks and retries.
Use Git refs or null for `base`, `branch` and `commit`. The runner resolves
them on each check. The fingerprint covers project, scope, resolved commits,
HEAD, index and dirty files, subject to the [Git limits](../../ai-brainstorm/references/runner.md).
Only this run's `.raw/` and bookkeeping (`state.json` and `findings.json`
under `reviews/<slug>/`) are excluded across calls. The latter two still
participate in mutation detection during a call when visible to Git.

1. Before freezing a diff or resuming, and again before cleanup, run
   `python3 <skill-dir>/../ai-brainstorm/scripts/run_round.py --config <config> --fingerprint`.
   This reads the snapshot without starting agents. On resume or cleanup
   put the **saved** fingerprint in top-level `expected_fingerprint` first.
2. Use the first snapshot's value as `expected_fingerprint` on every call
   for that snapshot, including retries and later batches. A mismatch or
   unavailable snapshot fails before launch. Reuse completed work only if
   scope, assignment, model settings, prompt, schema and frozen inputs still
   match. Save those inputs or their hashes in `.raw/`. A format repair's
   `prompt_hash` describes the repair. Use `attempts[0].prompt_hash` for
   the original assembled text, including any prefix or frozen artifact.
3. On drift or missing prior fingerprint retain history and outstanding ids,
   invalidate prior coverage and recheck the full current scope in fresh
   sessions. Rebuild frozen inputs. After **intentional fixes**, take
   a new fingerprint without the old pin. Pin it before launching. Use
   the saved checkpoint for incremental updates and prior ids for resumed
   specialists. Never combine clean results across snapshots.

## Read the verdict

The CLI receives [findings.schema.json](findings.schema.json) through
`--output-schema` (Codex) or `--json-schema` (Claude, agy). The runner checks
the schema, unique and required ids, nonempty citations and agreement between
verdict and blocking findings. It can retry a malformed answer once.
Use `results[].structured` after a successful call. In incremental mode
the top-level `diff_review.status` determines whether a full check is still
required. A clean update alone cannot clear a review.

- `CLEAN` means no open in-scope blocker or important issue in this result.
  Check it against the merged record and coverage in `summary`.
- `CHANGES_REQUESTED` requires at least one such finding. Inspect the code
  even for high `confidence`. Treat low confidence as a reason to verify.
- `INCOMPLETE` means missing coverage. Keep prior issues open, identify
  the blocker and retry only the missing work when feasible.

In `state.json` append to `rounds` one entry per result with round number,
agent name, verdict, duration, per-attempt cost, tokens and
`cache_read_fraction` when available, and any coverage gap.
In `findings.json` keep the latest fields for each id, plus a `history`
array with each round's status, evidence and respondent action. Preserve
links to related rounds and ids in the response notes so a resumed
respondent can recognize the same failure mechanism after a fix. Send only
the relevant prior issues and replies to a resumed standard or specialist
judge. Keep local history fields out of the schema-constrained response
and all prior records out of frozen prompts.

For partial, failed or interrupted rounds preserve the records. The runner
cannot verify citations, establish the truth of a rebuttal or detect a judge
quietly downgrading an issue across rounds. Those checks belong to you.
