# Joint research

Use when the deliverable is an evidence-backed answer, comparison or survey.
Use the shared setup with `mode: "joint_research"`, `role: "researcher"`,
`ledger: null` for every call and a two-round default. Write the source
scope into the brief. Respect local-only requests. For external research
use public sources via available read-only tools, without sending private
code or identifiers. A CLI may lack web access. Give it local evidence to
check or have the orchestrator verify external sources directly.

## 1. Divide the question

Assign complementary questions with a common comparison basis (date,
version, population, units). For a single contested claim, assign independent
replications instead. For example, when deciding whether to replace a cache,
one researcher measures the actual requirements from the repo and another
checks version-specific guarantees in upstream documentation.

Run fresh sessions in parallel. Prepend the [shared block](prompt-templates.md).

```text
{BRIEF}
Your part is {SUBQUESTION}. Investigate independently. Stop when further
search is unlikely to change the answer to that question. For each decisive
claim give a direct source and locator (URL + section or path + lines),
applicable date/version, what you observed and what you infer. Look for a
counterexample. Identify missing access or unresolved evidence explicitly.
```

Merge the results in `evidence.json`. Assign stable claim ids. Keep the
original source behind reprints. Two models citing one document provide
one underlying source. Record provenance, for example:

```json
{"version":1,"claims":[{"id":"C1","claim":"The default TTL is 60 seconds",
"author":"R1","sources":["config.py:12"],"scope":"current checkout",
"status":"unchecked","verification":null}]}
```

## 2. Verify the conclusions

For each claim that could change the recommendation, give another researcher
the claim and source locators under neutral ids, without votes, author names
or confidence scores. Resume the verifier's own session. Skip this pass
if no decisive claim needs checking or the user requested a single pass.

```text
{BRIEF}
<claims>
{CLAIMS_AND_LOCATORS}
</claims>
Check each assigned id against the underlying material. Verify it applies
to this date, version and use case. Where accounts differ, identify the
condition that explains the difference or supply stronger primary evidence.
Return id, supported / contradicted / unresolved, the decisive source and
any correction. A source you cannot open remains unverified.
```

Record reviewer, verdict, source and reason per id. Independently inspect
the evidence for consequential conflicts, checking whether the sources
actually address the same question. A citation alone cannot settle it.
If a specific new check could reverse the conclusion, pursue it within the
budget. Otherwise keep the disagreement visible.

## Deliver

Use `final-plan.md` for the report. Lead with the answer and its scope.
Attach primary links or project locations to the claims they support.
Distinguish observations, inferences and recommendations. Say what remains
unknown, how it affects the decision, and which test or source would settle
it. Include an action plan only when useful. Record partial coverage and
the stop reason as in the shared workflow.
