# Incremental diff review

One judge reviews one artifact per round. Keep a separate stable agent name
and checkpoint for each chunk. Never resume a chunk with another chunk's
history. Explicit requests for a clean session on every turn use
[frozen-only review](frozen-diff-mode.md). Whole-project audits and the
automatic stop gate have separate procedures.

Follow [work history](work-history.md) for all launches and retries.
Keep the work id on a fallback. A retry of an unfinished part retains
the original round and before-count. A new accepted round uses the
returned total as `work.after`. Declare all chunks before the first call.

## Prepare each version

1. Record the original `scope` and resolved refs as in
   [resume safely](runner-and-schema.md#resume-safely). Run the fingerprint
   check before freezing. Use that value as `expected_fingerprint` in the
   actual call. After intentional edits take a new fingerprint. On unexpected
   drift inspect the changes, regenerate the artifact and start fresh.
2. Save the **entire** current scoped Git patch locally as
   `.raw/round-N.diff` (use a chunk suffix when needed). Use ordinary Git
   patch headers, UTF-8, no color, external diff or text conversion.
   Include new files, deletions, mode changes and in-scope fixes. For
   untracked source use `git diff --no-index -- /dev/null "$file"` from the
   root (exit 1 for differences). Never include secrets or orchestration
   records. Check the inventory yourself. Record gaps for binary or missing
   coverage. A fingerprint protects the checkout, it cannot prove an
   arbitrary patch covers the intended scope.
3. For a branch record `base` and `branch` so the runner can use the merge
   base. For a path review against a specific commit set `scope.base` to
   that commit. Otherwise working tree patches use HEAD. Keep the scope
   stable. When the base or scope changes start a fresh full review.
4. Save the config under `.raw/`. Use the shared runner as usual.
   The top-level `diff_review` replaces agent prompt paths. The optional
   `brief_file` holds only stable user constraints, focus, dimensions and
   relevant approved checks for standard reviews. Omit it for blind reviews.
   Never include prior findings or respondent arguments there.

## Initial round

```json
{
  "project_dir": "/abs/project",
  "raw_dir": "/abs/project/reviews/example/.raw",
  "scope": {"mode":"uncommitted","paths":[]},
  "expected_fingerprint": "sha256:...",
  "round": 1,
  "work":{"id":"delivery-7a41","cycle":"first","after":0},
  "diff_review": {"phase":"initial","file":"/abs/project/reviews/example/.raw/round-1.diff"},
  "agents": [{
    "name":"judge","cli":"codex","model":null,"effort":null,
    "read_only":true,"session_id":null,
    "output_schema":"<skill-dir>/references/findings.schema.json"
  }]
}
```

The runner sends the complete artifact in a fresh session. Record
`results[0].session_id` and the top-level `diff_review` object together.
A clean initial full review already provides independent coverage.

## After fixes or rebuttals

Classify material findings and honor the returned action before edits.
Batch related fixes and run the relevant checks. Supply `work.responses`
by cause in addition to the session replies by finding id. Update the round number,
fingerprint, agent session id and `diff_review` in the config. Preserve any
standard brief. List exact repository-relative paths of intentional edits
including both sides of renames. Supply one concise response per outstanding
in-scope blocker or important id. The runner takes required ids from its
last validated result. A rebuttal without edits uses an empty path list.

```json
{
  "phase":"update",
  "file":"/abs/project/reviews/example/.raw/round-2.diff",
  "checkpoint":"sha256:...",
  "fix_paths":["src/job.py","tests/test_job.py"],
  "replies":{"F1":"Guarded Job.finish and verified duplicate completion with test_finish_twice."}
}
```

The checkpoint identifies the last reviewed patch, judge and tree in
`.raw/diff-review-<name>.json`. Keep that file private. The runner applies
both versions to a common base in a temporary Git index and compares their
trees. The judge receives only the resulting changes and replies. With
no edits it receives just the verification request and replies.
Record `full_bytes` and `sent_bytes` as patch sizes, separate from token use.

A missing or incompatible checkpoint, undeclared file changes, rewritten
history, unsupported patch or oversized delta causes a fresh full
`restart`. Check the reported `fallback`. Treat it as a new independent
review with a new id namespace. The runner discards the old session id and
replies for that call. A stale fingerprint stops before launch. If the CLI
cannot resume or the judge reports lost context, rebuild the full artifact
and run `initial` after confirming the current snapshot.

## Independent final round

Check `ok` and the Git guard. Use **`diff_review.status`** for closure.
A judge's `structured.verdict` describes only what that call inspected.

- `CHANGES_REQUESTED` means verify findings, fix or rebut, then use the
  returned checkpoint. Without a checkpoint start a new full review.
- `INCOMPLETE` or a failed call leaves prior issues open. Recover the
  missing input before starting a fresh full pass.
- `FINAL_REQUIRED` means the update passed. Keep the exact artifact,
  stable brief if any and fingerprint. Increment the round, set
  `phase: "final"`, clear `session_id` and remove `checkpoint`, `fix_paths`,
  `required_ids`, `replies` and submitted `work.responses`. Run the full review in a fresh session.
  Never send history to this judge. Compare the returned artifact hash.
- Only a successful full `CLEAN` can clear a chunk. Reconcile all previous
  issues against the code, tests and fresh result by failure mechanism.
  Preserve separate local ids across fresh sessions. A new finding in
  the final review starts another fix cycle if budget permits.

Reserve the last available round for a fresh full review, even if that
means skipping an intermediate update. After changes, all chunks need
independent full coverage of the same final snapshot. If the cap or a
user limit prevents verification, retain the review and report the gap.
