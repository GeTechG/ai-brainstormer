# Work history and repair decisions

Use this contract for every explicit review, including frozen chunks and audit
batches. The respondent owns the records. Never attach them to a judge prompt,
brief, patch, schema or environment. Exclude orchestration files from commits.

## Identity and inputs

The project supplies one opaque, stable, case-sensitive `work.id` per logical
deliverable. A coordinator can mint a UUID once and return it to the caller
for storage with the original acceptance criteria. Recover that key before
resuming or reopening. Never mint a replacement to restart a loop. A directory,
session, model, branch, issue title, merge commit or fingerprint is unsuitable.
Separate unrelated tasks even if both touch the same file. A missing id fails
closed on scoped launches. Fingerprinting and preflight still work.

Add these top-level fields to the normal runner config, including on resume.

```json
{
  "round": 1,
  "max_rounds": 10,
  "work": {
    "id": "delivery-7a41",
    "cycle": "first",
    "after": 0,
    "policy": {"review_at": 10, "block_at": 20}
  }
}
```

- `cycle` names a local budget. Start a new authorized cycle with a unique
  name, round 1 and a fresh full review. Record why in state. Never start a
  new cycle solely to escape a cap. Respect a user stop even when the runner
  could start another cycle. Local rounds advance by one. Copy any stricter
  limit from state. Set `work.policy.max_total` for a hard work-wide budget.
  Reserve the last available round for a fresh full pass. Set positive integer
  limits initially. Further launches can tighten stored limits. Only an explicit
  owner `--work extend` can raise `max_total` or `max_rounds`, preserving all
  history and keeping `review_at` and `block_at` unchanged.
- `after` is the durable total **before** this round. Get it from
  `--work status`. For chunks or specialist batches declare the entire ordered
  `work.parts` list (e.g. `["storage","api"]`) and this config's `work.part`.
  Default is one `main` part. Keep the same cycle, round, after, scope, pin and
  manifest for every part and retry, even after the first part increases the
  total. A new split requires a fresh pass with a `work.repartition` explanation.
  Give each chunk a distinct checkpoint name.
- Use a separate raw directory per task. Store config and private records
  there. `--config "$cfg" --fingerprint` without an old pin obtains the
  current fingerprint. Verify a saved pin on resume. Set
  `expected_fingerprint` for launches and state changes. When the old pin
  fails, inspect drift, regenerate complete inputs, repin and start fresh.
  See [snapshot limitations](runner-and-schema.md#resume-safely).

## Runner operations

Here `runner` points to `ai-brainstorm/scripts/run_round.py`. Only the plain
launch contacts a model. These are individual operations selected by state,
never an automatic sequence.

```sh
python3 "$runner" --config "$cfg" --work status
python3 "$runner" --config "$cfg"
python3 "$runner" --config "$cfg" --work classify --record "$raw/causes.json"
python3 "$runner" --config "$cfg" --work decide --record "$raw/decision.json"
python3 "$runner" --config "$cfg" --work extend --record "$raw/extension.json"
python3 "$runner" --config "$cfg" --work close --record "$raw/closure.json"
```

Check exit status, `ok`, Git guard, all results and `work.action`.
`--work status` also returns private `history`, including current reservation,
completed parts, issues, causes, decisions, extensions and round summaries, plus
`budget_request` when no round is in flight. After a lost
response, consult this first. Never resend a recorded part. Restore the original
slot from `history.current` for a retry. If necessary restart the affected
judge with full input and no session. Use fresh sessions after timeout or lost
context. A busy lock means another process is running. Wait for it to finish
and read status again.

| Event or action | Durable transition | Permitted next step |
|---|---|---|
| First launch | Reserve cycle, round, before-count, manifest and fingerprint | Run one part under the work lock |
| Interruption, timeout, invalid answer, mutation or INCOMPLETE | Keep reservation and prior issues. No new credit | Resolve the specific failure or report the gap. Retry the same slot |
| First complete valid part | Increment total once | `resume` missing parts on the same pin. No edits |
| Drift during an unfinished round | `drift` | Repin and use `--work abandon --record FILE` with `{"reason":"merge moved base"}`. Keep credit and findings, rebuild full coverage |
| Complete round with introduced material issues | `classify` | Map every pending observation, then inspect the returned action before edits |
| Two failed fixes, recurrence after reconsideration, or 10 unfinished rounds | `decide`, architecture request | Pause repairs and launches until a valid decision |
| 20 or more unfinished rounds | `decide`, separate exception | One justified continuation at a time, then reconsider again if still unresolved |
| `continue` | Permission subject to user scope and limits | Verify, rebut or fix, run tests and submit responses |
| Clean resumed check | `FINAL_REQUIRED` | Fresh complete review on the same pin and inputs, even at a decision threshold |
| All full parts clean | `CLEAN` | Reconcile open items and coverage, then close directly without another judge |
| Closure accepted | `CLOSED` | Hand off the verified snapshot and clean up this run |
| Changed snapshot after closure | `reopen_full` | Check the changed scope independently. An unresolved result re-enters the accumulated gates |
| Absolute user budget exhausted | `limit` | Report outstanding work. No override by advisor. Continue only after explicit owner `--work extend` |

Full, incremental verification and independent final rounds each count once.
A fallback full restart within a slot, transport retry or schema repair never
adds another round. Count a partial round once if it produced a complete part.
A valid verdict and successful recording are separate checks. Keep incomplete
coverage and any observations from failed batches locally until verified.
On an unchanged guarded snapshot the journal also carries provisional
material reports from valid judges through retry. Abandoning a partial round
with such reports counts it once and requires classification.
Never automate repeated attempts at an unresolved failure.

## Classify before editing

For each numeric observation key in `work.pending`, compare the concrete
trigger and consequence with all earlier mechanisms, including closed ones.
Use stable wording for the same invariant, component that owns the decision
and way it fails. The runner groups the normalized triple, ignoring case and
extra spaces. Neither a shared file nor a topic establishes common cause.
Keep the original judge, part, round, id, status, claims, citations and
responses in findings.json. A classification record could contain

```json
{
  "1": {"invariant":"Only the owner may overwrite","owner":"metadata writer","mechanism":"parser success substitutes for ownership"},
  "2": {"invariant":"Only the owner may overwrite","owner":"metadata writer","mechanism":"parser success substitutes for ownership"}
}
```

After classification check `work.action`. For a permitted next launch, add
`work.responses` keyed by **each cause hash** in `work.unanswered`.

```json
{
  "<cause hash>": {"action":"fixed","evidence":"Writer requires explicit consent. Foreign-file fixtures pass."}
}
```

Use `fixed` only for an actual attempted repair on a changed snapshot.
A `rebutted` response requires concrete evidence. Neither response closes an
issue. Remove submitted responses on the next new round. Each later
observation of a fixed cause consumes one pending attempt, even after closure
and reopening. Several ids from one check count as one failure. New defects
have separate histories. A related regression restoring the same failure
belongs to that cause. Keep distinct failures separate and cross-reference
related effects in the local notes. Record deferred items and stop if fixes
are unauthorized. Never submit invented responses to unlock the runner.

## Decision and advisor integration

On `decide`, stop **before editing**. Give the project's authorized advisor
the original acceptance criteria, current violations, failed attempts, test
results and counterexamples from the respondent records. Request a design
decision covering the entire mechanism. A narrow suggestion about the newest
format is insufficient. Use the existing project procedure within authorization
and costs. Never silently launch a paid consultation. If no authorized advisor
is available, return `work.request` to the user with the facts above, pending
issues, config path and the `--work decide` and `--work status` commands.
Leave review artifacts intact.

The adapter copies the complete unchanged `work.request` object to
`decision.json` as `ticket`. Use the ticket's `required` list for top-level
nonempty text fields. Copy `ticket.repeated` to `addresses` when nonempty
and cover every listed cause. The main triple must match a repeated cause
or, at a cumulative threshold, a current unanswered cause if present.

| Fields | Required content |
|---|---|
| `acceptance`, `invariant`, `owner`, `mechanism` | Original criteria and the actual decision boundary |
| `attempts`, `counterexamples`, `false_assumption` | Previous changes and what falsified the model |
| `alternative`, `narrowing`, `compatibility` | A substantially different design, smaller scope and its compatibility costs |
| `strategy`, `choice`, `evidence` | `redesign`, `narrow` or `retain`, concrete selection and fresh verifiable evidence |
| `continue_if`, `stop_if`, `tests` | Observable bounds for this trial, regression and acceptance checks |
| `consultation` | Project advisor or user decision reference and reasoning |
| `new_grounds` for `retain` or the same choice again | New falsifiable reason the previous architecture can meet the criteria |
| `authorization` for `exception` | Distinct explicit authority and scope of one further trial |

For example, replace format recognition with an ownership decision at the
writer. Compare with disabling all overwrites, evaluate impact on legacy
updates and require tests for both owned and foreign inputs in each format.
Enforce the recorded conditions yourself. Ask for approval before changing
accepted scope. A decision authorizes an attempt only. It never grants
CLEAN, resolves a finding, overrides report-only mode or lifts a user limit.

## Owner budget extension

Only the owner (user) can extend a review budget. Never self-authorize, reuse
an advisor or earlier authorization, mint a new `work.id` or edit the journal
manually. On `limit` (or an exhausted `max_rounds`), report the open issues,
completed rounds and `work.request` (or `budget_request` from `--work status`),
and wait for explicit owner approval.

With owner approval, copy the current budget ticket (`work.request` on `limit`,
or `budget_request` from `--work status`) to `extension.json` as `ticket`, supply
a higher finite integer `max_total` (when already set, strictly above both the
stored limit and `total`) and/or `max_rounds`, plus distinct `authorization` and
nonempty `reason`:

```json
{
  "ticket": {"work": "...", "kind": "budget", "total": 10, "max_total": 10, "max_rounds": 10, "extensions": 0, "...": "..."},
  "max_total": 15,
  "authorization": "Owner approved +5 rounds on 2027-01-02 after reviewing open findings",
  "reason": "Complete redesign fix, verification and independent final pass"
}
```

Run `--work extend --record "$raw/extension.json"` with a pinned snapshot and no
active unfinished round (`resume`/`drift`). The runner rejects attempts to raise
`review_at` or `block_at`, remove `max_total`, replay a stale ticket or reuse an
authorization across decisions or extensions. All prior rounds, issues, causes,
failure counts and decisions stay intact, and any pending gate (`classify`,
`decide`, `FINAL_REQUIRED`, `reopen_full`) still applies immediately afterward.
Update `work.policy.max_total` and `max_rounds` in later round configs (or omit
them to inherit stored limits), because supplying lower values tightens the
stored budget again.

## Closure and merge queue

On a current independent full CLEAN, check every part's hash and assignment,
tests, rebuttals and required plan coverage. Keep the final config pinned.
Submit a closure record with exactly the still-open observation keys, e.g.

```json
{
  "coverage":"All current chunks and plan checks P1-P3 verified",
  "resolutions":{"1":{"status":"resolved","evidence":"Writer denies foreign data in test_foreign and full pass did not reproduce"}}
}
```

Use `resolved` or `rebutted` with evidence. Omit resolutions only when no
issues remain. Keep unresolved gaps open. Recheck the pin immediately before
handoff. Send the queue the same work id, reviewed revision, scope and
fingerprint. Require `CLOSED` on that exact snapshot, plus project checks.
Never gate handoff on the count. Recheck a changed merge candidate with new
inputs, a new cycle if needed and the same work id. After CLEAN leave
independent pre-existing findings advisory and outside the repair scope.

## Storage, migration and limits of enforcement

One versioned JSON record and lock per hashed id live under
`$(git rev-parse --git-common-dir)/ai-review-work/`. Cleanup removes only
this run's review directory. Keep the private journal for reopening. It
retains counters, slot metadata, hashes, material evidence, responses,
decision text and budget extension records. It omits patches, raw transcripts,
prompts and provider sessions. Redact secrets in evidence. The runner uses POSIX advisory file
locks and atomic replacement. It needs a writable Git common directory and a
filesystem supporting these operations. Linked worktrees share history.
Separate clones do not. Use a single shared coordinator checkout for the
queue or serialize and transfer the private record between trusted workers
before starting work. Never merge competing copies by summing counts.

For old runs, recover the actual logical identity and manually reconcile
completed rounds from state and findings, deduplicating retries and chunks.
Import once into an unused identity via `--work import --record FILE`.
Supply the old limits in config. Example import payload

```json
{
  "source":"verified state and findings for cycles A and B",
  "total":12,
  "issues":[{"round":9,"id":"F3","file":"writer","line":"7","status":"open","evidence":"foreign WAV overwritten","invariant":"Only the owner may overwrite","owner":"metadata writer","mechanism":"parser success substitutes for ownership","failures":2}]
}
```

Include closed issues with status `resolved` or `rebutted`. Give cumulative
failed fixes per cause and optional `last_fix` evidence for a still falsifiable
attempt. A baseline never imports CLEAN or permission. Start with current
full coverage after handling any pause. Preserve ambiguous old files and
report unknown counts. Never assume a legacy local round equals a total.
Unknown journal versions or corruption require recovery from trusted records.
Older scoped configs need the work fields, pin and read-only findings schema.
Use the returned attempt log paths instead of guessing filenames.

The runner verifies structural transitions, counters, required evidence,
normalized reuse, locks, snapshot guards and configured inputs. The caller
owns identity continuity, truthful classification, completeness of coverage,
genuine advisor authority, semantic novelty and compliance before edits.
It cannot prove an arbitrary supplied patch covers the scope, detect a
paraphrased rationale, prevent external edits or sandbox a judge from reading
every local file. Keep private files out of judge inputs and use host access
controls where physical isolation is required.

## Offline 37-round replay

`test_review_work.Work.test_37_rounds` is synthetic. WAV, Ogg and MP3 reports
in rounds 1–3 expose two failed repairs. The third edit is refused until a
decision. PNG in round 4 reopens that decision. Independent defects through
round 9 do not count as recurrences. Full CLEAN at 10 closes immediately.
The changed diff reopens at 11 and an unresolved result requires review.
Round 18 closes again. A new defect at 19 reaches the hard gate at 20.
Each unresolved round 20–36 refuses another launch without a new exception,
fresh evidence and grounds for retaining the design. Round 37 completes on
a current full CLEAN with reconciliation. Without those explicit decisions
the local loop stops at round 3. Separate boundary tests exercise unfinished
and completed work at exactly 10 and 20.
