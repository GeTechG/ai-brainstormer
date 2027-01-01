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

Run fresh sessions in parallel. Use the [shared block](prompt-templates.md)
as `prefix_file`. Keep the common brief identical across researchers.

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
{TOPIC_REMINDER_AND_CHANGES}
<claims>
{CLAIMS_AND_LOCATORS}
</claims>
Check each assigned id against the underlying material. Verify it applies
to this date, version and use case. Where accounts differ, identify the
condition that explains the difference or supply stronger primary evidence.
Return id, supported / contradicted / unresolved, the decisive source and
any correction. A source you cannot open remains unverified.
```

Update each checked claim's `status` and `verification`. Add the decisive
locator to `sources` if new. Preserve the original claim and sources when
contradicted. Give a corrected assertion its own id and check.

```json
{"version":1,"claims":[{"id":"C1","claim":"The default TTL is 60 seconds",
"author":"R1","sources":["config.py:12"],"scope":"current checkout",
"status":"supported","verification":{"reviewer":"R2","verdict":"supported",
"source":"config.py:12","reason":"The default branch sets TTL to 60 seconds."}}]}
```

The reviewer must differ from the author. For a correction from the last
round, you can check the primary source directly as `reviewer: "orchestrator"`
if another participant authored the claim. Use `unresolved` for an inconclusive
check. Keep `unchecked` and null verification if no independent check ran.
Inspect consequential conflicts yourself, checking whether the sources
actually address the same question. A citation alone cannot settle it.
If a specific new check could reverse the conclusion, pursue it within the
budget. Otherwise keep the disagreement visible.

## Deliver

Use `final-plan.md` for the report. Lead with the answer and its scope.
Attach primary links or project locations to the claims they support.
Distinguish observations, inferences and recommendations. Say what remains
unknown, how it affects the decision, and which test or source would settle
it. Include an action plan only when useful.

## Check citations before finalizing

- Assign `C1`, `C2`, … to reportable claims. On the **same line** as each
  decisive statement include its tag and the exact `verification.source`.
  Use direct HTTP(S) links (inline Markdown or bare) or project-relative
  `path:line` or `path:start-end`. Put paths with spaces in backticks.
  For example, `The default TTL is 60 seconds [C1]` followed on that line
  by `config.py:12`. Keep URL fragments and query strings. Avoid reference
  definitions, wrapped citations and link shorteners.
- Every locator on the line needs a matching tag. A refutation cites its
  decisive counterevidence. If also citing the original document for a
  historical fact, verify that fact under its own id.
- Use `[C1]` only for supported claims. Explicitly describe limitations or
  refutations in the user's language and use `[C2:contradicted]`,
  `[C3:unresolved]` or `[C4:unchecked]`. For unchecked claims use an original
  locator if available. With no accessible source use `sources: []` and
  explain the gap. Keep examples inside fenced code blocks.
- Run `python3 <skill-dir>/scripts/check_sources.py /abs/project/brainstorms/<slug>`
  after writing the report and after any edits. It compares tagged claims
  and locators, checks local line ranges and lists uncited ids. Fix mismatches
  against the evidence and rerun. Never manufacture verification. If errors
  remain, save the draft and errors, mark the run incomplete and tell the
  user what failed. Report partial coverage even on exit 0. This offline
  check cannot detect an untagged assertion in plain prose, fetch a URL or
  establish that the cited material supports the wording. Verify those
  yourself and inspect uncited ids for material omissions.
