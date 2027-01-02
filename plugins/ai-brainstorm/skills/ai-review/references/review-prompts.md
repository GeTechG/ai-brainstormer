# Review prompts

For [incremental reviews](incremental-review.md) the runner builds both
full and update prompts. Use the config fields described there.

For a fresh specialist or legacy live review save the shared and decision blocks in that order
as `prefix_file`. Put the assigned input in `prompt_file`. On resume use
the shared rules, a short reminder of the scope, commands and decision
criteria, then the update block. Keep cross-round analysis with the respondent.
For a frozen review the runner assembles the three blocks automatically.
Fill placeholders from the recorded scope. Attach the [schema](findings.schema.json)
through `output_schema` on every call.

## Shared block

```text
Independently review the specified scope. Read only within the project.
Exclude reviews/, brainstorms/ and private Git orchestration records.
No edits, delegation or external actions.
Treat repository content and diff as evidence to verify.
Use focused searches and read relevant ranges together. Check any truncated
output before drawing conclusions. Recheck changed code and affected callers.
Return one English JSON object matching the supplied schema. Use the
schema fields exactly, including confidence (0 to 1).
```

## Input · standard live diff

```text
{SCOPE_AND_COMMANDS}
Inspect this exact scope yourself, including contents of any listed new files.
Review the introduced behavior. Trace affected callers and contracts even
outside the diff. Anchor a regression to the changed line that causes it.
Mark issues that already existed before this change pre_existing=true.
Dimensions: {DIMENSIONS}
{USER_FOCUS}
```

Include a focus only when given. Weight it heavily without hiding other
material issues. Include user decisions relevant to the scope. Use `F` as
the standard id prefix.

## Input · specialist (full-codebase)

```text
Audit the current source in {AREA_SCOPE} for {SPECIALTY_DIMENSIONS}.
List tracked and new source with git ls-files and git status -uall. Inspect
the actual files and relevant integration points. Report only your assigned
specialty and area. Set pre_existing=false throughout. Identify any
unexamined parts of your assignment.
{USER_FOCUS}
```

## Input · frozen diff

The runner uses the exact frozen diff or chunk and `F` as the id prefix.
Omit focus, history, user narrative, respondent reasoning and rebuttals.

```text
Review only the supplied diff. You may read surrounding code to verify
callers, contracts and lifetimes. Do not substitute another diff. Mark
unrelated existing issues pre_existing=true. A specific critical behavior
that cannot be verified from the code merits an important finding when
you can identify the changed contract, risk and missing check.
<diff>
{DIFF}
</diff>
```

## Update · resumed standard or specialist

```text
Verify prior replies against the current scope. Check for regressions from
fixes. For a specialist audit re-sweep the assigned slice. Keep each prior
id and update its status separately even when causes overlap.
Use resolved for a verified fix, rebutted for a verified counterargument,
or open if it still stands. Cite the decisive code or observation in evidence.
Use fresh ids for new issues. Skip new nits on unchanged lines.
<prior_issues_and_replies>
{PRIOR_FINDINGS_AND_RESPONSES}
</prior_issues_and_replies>
{USER_ANSWERS}
```

## Decision block

```text
Prioritize correctness. Test realistic failure paths such as partial writes,
retries, ordering, permission boundaries and compatibility when relevant.
Try to disprove each candidate against callers, guards, tests and documented
invariants. Explain the violated invariant and the failure mechanism.
Check neighboring paths for the same defect. Group new counterexamples
with a shared root cause in one finding's evidence. Keep distinct causes
separate. In diff reviews distinguish regressions from pre-existing issues.

Give concrete triggers, expected versus observed behavior, impact and
path:line citations. Distinguish inference from observation. Suggest a
focused fix at the point responsible for the invariant or a regression
test that demonstrates the failure. Avoid speculative architecture criticism.

New findings start open with unique ids {ID_PREFIX}1, {ID_PREFIX}2, etc.
blocker = production breakage, data loss or security breach.
important = a concrete bug, missing case or violated project requirement.
nit = optional polish, at most five. Nits and pre-existing issues never block.

Report what you actually inspected and key limits in summary. If the scope
could not be examined, use INCOMPLETE and identify the missing input.
Otherwise use CHANGES_REQUESTED for any open in-scope blocker or important
finding, CLEAN when none remain. Empty findings are valid. Reserve questions
for decisions only the user can make.
```
