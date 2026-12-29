# Dual diff-only review

Use the shared [review loop](../SKILL.md) with two independent fresh judges
per round. Quote the cost up front (two calls per diff chunk per round).
Default to Codex and Claude, with agy as an alternative. With only one
available family use two separate fresh sessions at the strongest available
settings and disclose reduced diversity.

Keep the original scope and commands. Record `mode: "dual-diff"` in state
alongside `scope`. Replace the single judge with:

```json
{"reviewers":[
  {"name":"reviewer-A","id_prefix":"A-","cli":"codex","model":null,"effort":null},
  {"name":"reviewer-B","id_prefix":"B-","cli":"claude","model":null,"effort":null}
]}
```

## Freeze and review

1. Save the exact scoped diff to `.raw/round-N.diff`. For uncommitted or
   path scopes append a diff for each in-scope untracked source file
   (`git diff --no-index -- /dev/null "$file"`, exit 1 means differences).
   Exclude runtime files and secrets. Include any separate fix diffs.
   Check against the file inventory. Flag missing or binary-only coverage.
   Split oversized diffs by related files with distinct chunk names.
2. Use the [dual input](review-prompts.md) for both. Run one config per
   chunk with two agents. Always `session_id: null`, `required_ids: []`.
   Do not pass history, reviewer identities, author reasoning or focus.
   Reviewers may inspect surrounding code but judge the frozen artifact.
3. Check both results and the guard. In the merged record namespace local
   ids by round and chunk. Fresh reviewers can reuse `A-1` for unrelated
   findings. Match recurring issues by failure mechanism and location.
   Link duplicates while retaining both citations.
4. Report conflicting verdicts or interpretations immediately. Investigate
   disagreements against the code. A single demonstrated failure is enough
   to act. Agreement alone establishes neither severity nor correctness.

## Closure across fresh sessions

Verify fixes or rebuttals locally and record the evidence. Never feed that
history to the fresh pair. Regenerate the artifact after edits. Close a
previous issue only after verification and a complete subsequent pair
that does not reproduce it. If it recurs despite a rebuttal, report the
dispute with evidence and avoid looping over an unchanged diff.

Clean requires both judges to return `CLEAN` on every chunk in the same
round, with no unresolved material issues, divergence or coverage gaps.
Report shared and unique findings and any remaining disagreement. Apply
the shared cap and cleanup rules.
