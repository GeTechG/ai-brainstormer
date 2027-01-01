# Trace implementation against a plan

Use only the plan and version identified for this task. The respondent may
read that specific `brainstorms/<slug>/final-plan.md`. Respect later user
decisions and phased delivery. If the plan is missing or ambiguous, report
the gap, continue independent review and ask only if the answer affects
scope. For a proposal, compare separately as advisory feedback and omit it
from judge prompts and closure criteria. Approval of a plan alone does not
authorize edits.

1. Extract only applicable commitments and acceptance checks. Keep section
   ids or assign stable ids such as `P1`. Record the plan path, content hash
   and approved sections in `scope`. Recheck them on resume and before
   cleanup. Exclude draft alternatives, open decisions and deferred phases.
2. For standard incremental review include only relevant requirements in
   `brief_file`. For specialists include them with the scope in the turn body.
   Keep private discussion, source paths under
   `brainstorms/` and your own assessment out of the prompt.

```text
<requirements>
{IDS_AND_ACCEPTANCE_CHECKS}
</requirements>
For each assigned id, trace observable behavior and tests. In summary map
each id to implemented, missing, deviates or unverified with file and line
or the search performed. Identify material behavior added outside the plan.
Check for equivalent implementations. Report a concrete broken requirement
as a finding with its id and the nearest affected integration point.
```

3. Independently check the mapping against the actual reviewed revision.
   For all blind passes do this yourself **after** the blind review. Keep
   requirements and your trace out of the judge's prompt. If limited to the
   diff, mark missing context unverified. A silent judge proves nothing
   about a requirement it never saw.
4. Keep a compact trace in `state.json` and report it to the user. Include
   test results or gaps and material extras with their rationale if known.
   For absence cite the expected integration point and search scope. Do not
   invent a changed line or treat every extra as a defect. Keep plan ids
   distinct from finding ids and link related findings.

For authorized fixes, apply the [shared fix and regression checks](../SKILL.md#fix-the-cause)
to plan gaps too. Compare earlier checks in `state.plan_trace` and related
findings locally, including gaps only the respondent observed.

A behavior that predates the diff stays `pre_existing: true` in a diff
finding. Track the missing approved change separately in `state.plan_trace`
even if no judge reports a regression. For example, an existing formatter
may still reject zero despite an approved requirement to accept it.

A material unmet approved requirement or unverified required coverage blocks
overall clean even if the diff judges return `CLEAN`. Recheck after changes
and record the closing evidence per id. For a respondent-only gap require
a direct acceptance check or explicit scope change as well as current clean
reviews. Preserve report-only scope and flag decisions that need approval.
