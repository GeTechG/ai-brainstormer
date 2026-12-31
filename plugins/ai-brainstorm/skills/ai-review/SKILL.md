---
name: ai-review
description: >-
  Cross-model code review of uncommitted changes, paths, commits, branches
  and PRs. Use for independent review, review and fix loops, whole-repository
  audits, checking implementation against an approved plan, reviewing
  a frozen diff, or configuring the opt-in
  stop-review gate. For design debates or joint research use ai-brainstorm.
---

# AI Review

You are the respondent. A headless judge independently inspects the code.
Verify its findings, fix or rebut them and obtain a new verdict. Respect a
request for report-only review throughout, including in alternate modes.
Use English for agent exchanges and records, the user's language for chat.
Only the respondent can edit the project.

## Route first

- **Gate configuration or status** → [stop gate](references/stop-gate.md).
  No review run is needed to change the setting.
- **Whole-project audit** → [specialists](references/full-codebase-mode.md).
  All source is in scope. Each specialist owns a slice.
- **Critical contracts, migrations, security-sensitive or vendored patches,
  clean-context or diff-only requests** → [frozen diff](references/frozen-diff-mode.md).
  Use one fresh judge per chunk per round.
- **Standard diff** → one judge in a fresh session, resumed on later rounds.

Never send the same diff or chunk to multiple judges, even in separate
configs. Switch providers only if the selected judge is unavailable.
Use the shared rules below for every review. Apply the selected mode's
overrides for inputs, sessions and closure.

## Establish scope

State the scope briefly. Check it yourself before starting. Save the commands
and resolved refs in `state.json`. Distinguish command failure, an empty
scope and lost access. On a confirmed empty diff skip the judge and report
any requested plan coverage that could not be demonstrated.
Exclude `reviews/` and `brainstorms/` orchestration records from review.

| Scope | What the judge must inspect |
|---|---|
| Uncommitted (default) | `git diff HEAD` plus `git ls-files --others --exclude-standard`. Read new files individually. Before the first commit inspect staged and unstaged contents directly. |
| Paths | Restrict both commands to the specified paths with `--` and quoted path arguments. |
| Branch or PR | Identify the actual base and head. Review `git diff <base>...<branch>` from their merge base. For a GitHub PR use `gh pr checkout <number>` on a safe checkout. Preserve local work. |
| Single commit | Inspect `git show <sha>`. A historical diff is immutable. If fixing, include the separate fix diff against that revision on subsequent rounds, isolated from unrelated changes. |

If the user requests comparison to a plan or the task has a known approved
plan, [trace its requirements](references/plan-trace.md) alongside the review.
Keep the frozen-diff judge blind. Never infer approval from a saved brainstorm.

## Setup

1. Choose a different family when available. Claude host → Codex, Codex →
   Claude, opencode or Antigravity → Codex or Claude. Try the remaining
   available families among `codex`, `claude` and `agy` before falling back
   to the strongest available same-family model with high effort in a fresh
   session. Disclose this fallback. Never use opencode as a review judge.
   Respect explicit choices. See [runner and schema](references/runner-and-schema.md).
2. Preflight the selected CLI(s) with
   `python3 <skill-dir>/../ai-brainstorm/scripts/run_round.py --check --cli <cli>`.
   Inform the user of additional parallel costs before a whole-project audit.
3. Create a new `reviews/<unique-slug>/.raw/`. Never reuse an unrelated
   directory. Initialize `findings.json` as `{"version":1,"findings":[]}`
   and write `state.json`. Resume interrupted reviews from the existing
   scope, sessions, pending ids, round and threshold only after the
   [snapshot check](references/runner-and-schema.md#resume-safely). Defaults follow.

```json
{
  "slug":"fix-redirect","scope_summary":"Uncommitted redirect changes",
  "scope":{"mode":"uncommitted","base":null,"branch":null,"paths":[],
    "diff_cmd":"git diff HEAD","new_files_cmd":"git ls-files --others --exclude-standard"},
  "status":"round-1","round":1,"max_rounds":4,"stop_threshold":"important",
  "focus":null,
  "dimensions":["correctness","edge-cases","security","conventions","simplicity",
                "tests","architecture","performance","prod-readiness","docs"],
  "judge":{"name":"codex","cli":"codex","model":null,"effort":null,"session_id":null}
}
```

## Review loop

1. Build the [judge prompt](references/review-prompts.md) for this turn. Use
   the recorded scope every time. Standard judges read the current tree.
   In live reviews pass the user's focus and constraints without your preferred
   conclusion. Only resumed standard and specialist judges receive their
   prior outstanding ids, responses and answers.
2. Write `.raw/round-N-<name>.prompt.md` and `.raw/round-N.config.json`.
   Copy `scope` into each config. Pin `expected_fingerprint` when continuing
   on the same snapshot. Each judge requires `read_only: true` and the
   absolute `output_schema`.
   Set `required_ids` to the judge's outstanding ids on resumed rounds.
   Run `python3 <skill-dir>/../ai-brainstorm/scripts/run_round.py --config /abs/.raw/round-N.config.json`.
3. Check `git_guard` and success per result before accepting verdicts.
   Stop on mutation or a missing snapshot. Save `git_guard.fingerprint`
   with each result in state, along with each `session_id`
   (except frozen diff), round, usage, `model` and `model_source`. Keep these model
   fields with the round result and retain the original launch settings for
   resume. Read the judge's verdict from `structured`. A failed call,
   `INCOMPLETE`, or missing coverage cannot clear the review. Recover the
   specific missing input or stop with the gap recorded. A concrete clean
   review needs no extra round just to produce criticism.
4. Merge findings by stable id, keeping prior evidence and responses.
   A diff issue blocks only if introduced and `blocker` or `important`.
   Nits and `pre_existing: true` are advisory. Check severity changes and
   reclassification against the code. Acknowledgement, silence or your own
   reply cannot close a material finding. Require judge-confirmed `resolved`
   or `rebutted` with specific evidence. Frozen diffs have separate closure rules.
5. For each open material issue, trace the cited path, trigger, consequence
   and existing safeguards. Rebut incorrect findings with concrete evidence.
   For confirmed issues [identify the cause](#fix-the-cause) and apply
   authorized fixes.
   Record `response` with `action` (`fixed`, `rebutted` or `deferred`),
   `evidence` and `note`. Relay blocking judge questions only if the answer
   cannot be established locally. Do not edit or commit on a report-only
   request.
6. Working-tree fixes stay uncommitted. In branch scope use fix commits on
   the reviewed branch when authorized so the diff includes them. Otherwise
   include the separate working-tree fix diff explicitly. Never stage
   unrelated files or push. Repeat on the updated scope while a specific
   check can change the result. Respect `max_rounds` (default 4). At the cap
   distinguish unverified fixes from judge-confirmed resolutions.

## Fix the cause

Before editing, identify the invariant (what must always hold), how the
code violates it and which component should enforce it. Compare the failure
mechanism with earlier findings and fixes in `findings.json`, including
closed issues. In the existing response note, briefly link related rounds
and ids by mechanism even when the id, file or symptom changed. Keep each
finding's status and evidence separate. Do this locally, without another
judge call.

If the mechanism recurs or a previous fix caused a related regression,
reassess the implementation model before patching or requesting another
review. Which assumption failed? Trace the decisions and state transitions
across the reported and neighboring paths. Check whether each path can
bypass the owner or make a conflicting decision.

Fix minimally with the smallest coherent change that removes the failure
mechanism. A direct correction is enough for a simple defect. A localized
refactor is appropriate when it removes duplicated decisions, contradictory
states or scattered special cases. Avoid layering flags or guards for
individual examples and leave unrelated code alone.

Run relevant tests for every fix. For recurrences and related regressions,
require tests that assert the same invariant for the reported scenario,
earlier examples and representative neighboring cases. Add or extend tests
as needed and run them before requesting another review. Consider
deterministic event permutations, controlled clocks, failure injection or
property-based tests where applicable. Record results in the existing
response evidence.
If required coverage is unavailable, report the gap and keep it open.

## Finish and cleanup

Report scope and outcome, confirmed findings and fixes with test results,
accepted rebuttals, open issues, coverage gaps, fallback and round count.
Name the CLI and model for each judge that returned a verdict. Include them
wherever you record that `ai-review` ran, including any project notes,
commit messages or PR descriptions you are already writing. If the judge or
model changed, identify which rounds each covered. Use the runner's
[model attribution rules](../ai-brainstorm/references/runner.md#round-result).
Post progress between rounds. Report-only means no project edits. Give the
report in chat unless the user requests a file. Write any requested report
outside the temporary directory after the final snapshot check.

Recheck the fingerprint before declaring clean. Require a successful current
`CLEAN` from every required judge on the same snapshot and no open material
finding or unresolved coverage gap, including any required plan checks.
Only then remove this run's `reviews/<slug>/` and the empty parent, unless
asked to retain it. Preserve unrelated files. On interruption, error, missing
checks or open material findings, keep the directory with the stop reason and
tell the user where to resume.
