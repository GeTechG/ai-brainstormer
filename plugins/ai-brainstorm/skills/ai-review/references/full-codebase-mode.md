# Whole-codebase audit

Use the shared [review loop](../SKILL.md) with these changes.

## Split the search

Inventory the live source, including new files. Assign each specialty and
area combination to one judge. Combine related areas on a small project. Split a
large assignment by module only when needed for meaningful coverage. Tell
the user the expected calls (assigned specialists × areas × rounds for a
full matrix). Respect the user's limits.

| Specialty | Example prefix | Scope |
|---|---|---|
| Correctness | COR- | Logic, failure paths and concurrency |
| Security | SEC- | Trust boundaries, permissions and sensitive data |
| Design | DES- | Integration, conventions and reuse |
| Performance | PERF- | Demonstrable bottlenecks or resource leaks |
| Tests and operations | TST- | Tests, documentation, migrations and deployment |

Set `scope.mode` to `full-codebase`. Replace the single judge in state with
`specialists`. Every assignment needs a unique name **and** prefix, including
when the same specialty covers different areas. Empty `areas` means all source.

```json
{"specialists":[
  {"name":"logic","id_prefix":"COR-","cli":"codex","areas":[],"session_id":null},
  {"name":"tests","id_prefix":"TST-","cli":"codex","areas":[],"session_id":null}
]}
```

## Run and merge

Declare every batch in [work.parts](work-history.md) and give each
config its own part. A resumed clean batch needs an independent fresh
full round of all assignments before closure. Classify shared mechanisms
and check the work action before fixes.

- Use the specialist input in [review prompts](review-prompts.md) with the
  assigned directories and dimensions. Every finding requires
  `pre_existing: false`. All material problems count, regardless of age.
- Run a batch of specialists together (roughly six at most). Finish every
  batch on the same revision before editing. Check each result and guard.
  Persist sessions and findings by name and id. As respondent, link shared
  failure mechanisms across specialists, areas and rounds. Preserve each
  original id and its closure requirements.
- Verify findings and apply authorized fixes sequentially using the
  [shared fix and regression checks](../SKILL.md#fix-the-cause). Resume each
  specialist on its slice with its own prior ids. Re-sweep for regressions
  and missed issues. Wait for every assignment before declaring clean.
- Name actual coverage, skipped areas and unverified findings in the final
  summary. Apply shared cleanup only when coverage and closure are complete.
