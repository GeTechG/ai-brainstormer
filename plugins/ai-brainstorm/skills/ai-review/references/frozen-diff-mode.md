# Frozen diff review

Use the shared [review loop](../SKILL.md) with one judge. Keep the original
scope, commands and judge settings. Record `mode: "frozen-diff"` alongside
`scope` in state. Start a fresh session for each chunk in each round.

Follow [work history](work-history.md) including the pin, stable id,
part manifest and classification before edits. Keep private responses
in `work.responses` in runner config only. Fresh sessions never receive
those records. Finish all parts on one pin before acting on findings.

## Freeze and review

1. Save the exact scoped diff to `.raw/round-N.diff`. For uncommitted or
   path scopes append a diff for each in-scope untracked source file
   (`git diff --no-index -- /dev/null "$file"`, exit 1 means differences).
   Exclude runtime files and secrets. Include any separate fix diffs.
   Check against the file inventory. Flag missing or binary-only coverage.
   Split oversized diffs by related files with distinct chunk names.
2. Set the agent's `frozen_diff_file` to the absolute artifact path.
   Omit `prompt_file` and `prefix_file`. The runner puts the stable
   [instructions](review-prompts.md) before the verbatim UTF-8 diff.
   Run one config per chunk with one agent. Always `session_id: null`,
   `required_ids: []`, `read_only: true` and the findings `output_schema`.
   Never pass previous findings, respondent reasoning, history or focus.
   The judge may inspect surrounding code but reviews the frozen artifact.
3. Check each result and the guard. In the merged record namespace local
   ids by round and chunk. Fresh sessions can reuse `F1` for unrelated
   findings. As respondent, compare failure mechanisms across chunks and
   rounds using `findings.json`. Locations are evidence and can change.
   Link related reports while retaining their citations and apply the
   [shared fix and regression checks](../SKILL.md#fix-the-cause) locally.

## Closure across fresh sessions

Verify fixes or rebuttals locally and record the evidence. Never feed that
history to the judge. Regenerate the artifact after edits. Close a
previous issue only after verification and a complete subsequent round
that does not reproduce it. If it recurs despite a rebuttal, report the
dispute with evidence and avoid looping over an unchanged diff.

Clean requires `CLEAN` on every chunk in the same round, with no unresolved
material issues or coverage gaps. Apply the shared cap and cleanup rules.
