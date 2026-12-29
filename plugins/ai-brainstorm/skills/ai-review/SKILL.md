---
name: ai-review
description: >-
  Cross-model adversarial code review for Claude Code, Codex, opencode, or
  Antigravity. A read-only judge from the other model family reviews changes in
  a clean CLI session; the live respondent fixes or rebuts findings round by
  round until no important issues remain. Use for independent review, audit,
  sign-off, pull requests, branches, uncommitted changes, or requests such as
  "have another model review this diff". Supports full review with an auditable
  findings ledger; lite mode for a fast, low-token pre-commit pass;
  full-codebase mode with parallel judge specialists; and dual diff-only mode
  with two fresh independent reviewers for critical schemas, migrations, APIs,
  wire formats, vendored patches, or security-sensitive changes. Trigger lite
  mode for quick/lightweight review, full-codebase mode for whole-project
  audits, and dual mode for two-reviewer, frozen-diff, or clean-context
  requests. Also toggles an opt-in stop-review gate (a judge reviews every turn
  that changed code before the agent may stop) on requests like "turn on the
  review gate".
---

# AI Review

You are the **respondent** in a cross-model code review. Unlike `ai-brainstorm`
(where you stay a neutral orchestrator and every agent is headless and
read-only), here **you are a participant**: you own the code under review, you
**fix** it, and you drive the loop. A **judge** — a separate CLI session of a
*different model* — adversarially reviews your uncommitted changes, returns
findings, and you fix or rebut them, round after round, until the judge reports
the change is clean.

```
   you (RESPONDENT) — live session that launched the skill
        │  own the change · fix or rebut findings · drive the loop · WRITE code
        │
   run_round.py — launches the judge, read-only, resumes its session
        │
   JUDGE — fresh clean session of a DIFFERENT model
        │  reviews the live `git diff` · emits a findings ledger · read-only
        └────────►  "here is what is wrong, by file:line, with evidence"
```

Why a different model judges: a second model from another family catches what
your own model's blind spots miss. The judge starts cold (clean session, no
memory of your reasoning) so it reviews the *code*, not your rationalizations.

**Modes.**
- **Full review (default, below):** writes `reviews/<slug>/`, supports
  uncommitted / PR-branch / commit / paths scope, uses a schema-enforced JSON
  findings ledger for auditable, resumable sign-off.
- **Lite mode (`references/lite-mode.md`):** quick pre-commit polish — zero
  curated files, prose findings list, uncommitted changes only, cheap judge,
  `max_rounds = 2`. Same rigor and dimensions, zero paperwork.
- **Full-codebase mode (`references/full-codebase-mode.md`):** audits the
  entire repo (nothing pre-existing) via parallel cross-model judge specialists.
- **Dual diff-only mode (`references/dual-diff-mode.md`):** for critical
  slices (schemas, migrations, API/wire contracts, fork patches, security) —
  two independent fresh reviewers see only the frozen diff (never resumed), and
  verdict divergence is itself a finding.
- **Stop-review gate (`references/stop-gate.md`):** opt-in per-repo hook that
  reviews every turn with code edits before stopping.

## Roles

- **Respondent** = **you**, the live agent running this skill. You may have the
  full prior context of how the change was made, or none — either way you must
  **investigate the change yourself** before defending it, exactly as the judge
  will. You are the only one who writes to the project.
- **Judge** = a headless CLI of a **different model** (`codex`, `claude`, or
  `agy` — **never pick `opencode` as a judge**, even if `run_round.py --check`
  reports it installed). Detect which host is running this skill: if you are
  Claude, the default judge is **`codex`**; if you are Codex, the default judge
  is **`claude`**; if you are opencode or Antigravity, the default judge is
  **`codex`** (or `claude`). If the preferred judge is unavailable, try another
  supported cross-model CLI first (`codex`, `claude`, or `agy`). If **no other
  provider is available** (missing, unauthenticated, or failing), fall back to a
  fresh, clean session of **your own model family** using the **smartest / most
  capable model (and high reasoning effort) available** in that CLI (see
  `references/runner-and-schema.md`), and disclose to the user that same-family
  fallback is being used (weaker model diversity).
  The judge is **read-only** (`codex` by its OS sandbox, forced to `read-only`
  by the agent's `read_only: true` whatever `~/.codex/config.toml` says;
  `claude` with editing tools disabled; `agy` via session-only `--settings`
  denying `write_file(*)`) and reviews the real working tree.

## Invariants — do not break these

1. **Only you write to the project.** The judge is read-only and never edits,
   creates, or deletes files. `run_round.py`'s git-guard verifies the tree was
   not mutated *during a judge round*; between rounds, you (the respondent) are
   the one who changes files, and that is expected.
2. **The judge reviews the live repo, not a snapshot.** Each round the judge
   re-runs the scope's diff command itself in the project dir (`git diff HEAD`
   for uncommitted changes, `git diff <base>...HEAD` for a PR/branch), so it
   always sees your latest fixes — working-tree edits *or* new fix commits. You
   never paste the diff — you tell it the scope; it reads the code.
3. **The judge keeps one session for the whole review.** Round 1 is a fresh
   session; later rounds *resume* it (`session_id`), so the judge remembers the
   findings it already raised and can tell what you actually resolved.
4. **Findings are evidence-gated.** Every finding must cite `file:line` and a
   concrete reason. A finding without checkable evidence is dropped, not fixed.
5. **You may rebut, not only fix.** When a finding is wrong, you rebut it with
   evidence rather than damaging the code to silence the judge. Convergence
   requires the *judge* to accept your rebuttal — you do not get to close a
   finding unilaterally.

## What is reviewed (scope)

Confirm the scope in one sentence before starting. Three shapes:

- **Uncommitted changes (default):** `git status` + `git diff HEAD`, **including
  new untracked files**. Fixes are working-tree edits.
- **PR / branch:** everything the branch *introduces* vs its base — use the
  **three-dot merge-base diff** `git diff <base>...<branch>` (e.g.
  `git diff main...HEAD`), **not** two-dot, so a base that moved ahead does not
  add noise. The base defaults to the repo's main branch; ask if unclear. For a
  GitHub PR, check it out first (`gh pr checkout <number>`), then review
  `git diff <base>...HEAD`. **Fixes are new commits on the branch** (see Phase 3),
  so the judge's `base...HEAD` diff picks them up each round.
- **Explicit paths or a single commit:** `git diff HEAD -- <paths>`, or
  `git show <sha>` for one commit.
- **Whole codebase (full-codebase mode):** not a diff at all — the entire
  existing source tree is under review, and there is no introduced-vs-pre-existing
  split (every real problem is in scope and blocks). This shape fans the review
  out across cross-model judge *specialists*; see "Full-codebase mode" for the
  full procedure, the scope command, and its `state.json` shape.

In every shape the judge raises findings on the *introduced* lines; anything
pre-existing it notices is marked `pre_existing: true` and does **not** block. The
exact scope (mode, base, branch/paths) is recorded in `state.json` so re-review
rounds and resume use the identical diff command. (**Dual diff-only mode**
reuses these same diff shapes — it changes the *delivery*, freezing the diff and
pasting it into two clean-context reviewers' prompts; see "Dual diff-only mode".)

## Review dimensions

The judge reviews comprehensively but **adapts** the applicable dimensions to the
project type. Default to **correctness**; do not let it drown the review in style
nits.

**Core (always on):**
1. **Correctness / logic** — bugs, off-by-one, null/undefined handling, wrong
   conditionals, dead paths, "does it do what it claims".
2. **Edge cases & error handling** — unhandled exceptions, silent failures,
   swallowed errors; concurrency/races for concurrent code.
3. **Security** — injection, hardcoded secrets, unsafe deserialization/crypto,
   missing input validation, data/PII exposure.
4. **Project-convention adherence** — existing patterns, structure, naming, and
   any rules in `CLAUDE.md`/`AGENTS.md`.
5. **Simplicity / reuse** — duplication, over-engineering, reinventing existing
   utilities.
6. **Tests** — new branches covered, tests assert real behavior, they pass.

**Also on by default (this configuration):**
7. **Architecture / design** — coupling, separation of concerns, integration
   with existing systems.
8. **Performance / efficiency** — bottlenecks, O(n²), leaks — *only* when it is a
   real problem, not speculative.
9. **Production readiness** — migrations, backward compatibility, rollback safety.
10. **Documentation / comments** — completeness; comments left stale by the change.

The exact dimension set is recorded in `state.json` (`dimensions`) so a run is
reproducible; the user may trim it at setup.

## Severity and the stop threshold

Three tiers, and the judge must **not** inflate them:

- 🔴 **blocker** — would break production or is a security hole.
- 🟡 **important** — a real bug, missing case, or convention violation worth fixing.
- ⚪ **nit** — style/preference; reported, capped (~5, then "+N similar"), **never
  blocks**.

**Stop threshold (this configuration): `blocker + important`.** The loop ends when
no `open` finding of severity `blocker` or `important` remains — every one is
either `resolved` (you fixed it) or `rebutted` *and accepted by the judge*. Nits
may remain open without blocking. After round 1, the judge must **not** raise new
nits on unchanged code (re-review suppression). A hard cap (`max_rounds`, default
4) bounds a review that will not converge.

## Review directory layout

```
reviews/<slug>/
├── review.md            # human-readable overview: scope, status, summary
├── state.json           # machine state: round, judge agent + session id, threshold, dimensions
├── scope.md             # the exact change under review (given to the judge each round)
├── findings.json        # the findings ledger across rounds — SOURCE OF TRUTH for convergence
├── rounds/
│   ├── round-1.judge.md       # judge's findings verbatim
│   ├── round-1.respondent.md  # your fixes/rebuttals log for that round
│   └── round-2.judge.md       # judge re-review verbatim
├── .raw/                # run_round.py raw output + prompts (debug; script-written)
└── review-summary.md    # ← THE DELIVERABLE
```

**Language policy.** All communication between you and the judge is in
**English** — every prompt you send and every findings list, ledger, and
question the judge returns. The `rounds/` and `.raw/` files therefore hold
English. Only your *direct* interaction with the user follows the user's
language: relay the judge's questions in the user's language, and write the
user-facing curated files — `review.md`, `review-summary.md`, and the chat
summaries — in the user's language. You are the translation boundary; translate
user answers into English before feeding them into the next judge prompt. This
directory is runtime output (gitignored), but **persists** — it holds the
deliverable plus the logs and resume state, and the skill **never auto-deletes a
full review**. It stays on disk until the *user* removes it. (Only **lite mode**
auto-cleans its own throwaway `reviews/.lite` dir; see "Lite mode".)

## The turn structure

| round | who runs   | what happens                                            |
|-------|------------|---------------------------------------------------------|
| 1     | judge      | fresh session reviews the scope → findings ledger       |
| —     | respondent | you fix / rebut each finding, log it, update the tree   |
| 2     | judge      | *resumed* session re-reviews the live tree → updated ledger |
| —     | respondent | fix / rebut what remains                                |
| 3     | judge      | …                                                       |

The loop ends when the ledger has no `open` blocker/important finding, or at
`max_rounds`.

## Workflow

Tell the user what is happening between phases — a judge round takes minutes.

### Phase 0 — Setup

1. **Settle the scope.** Pick the shape (see "What is reviewed"): uncommitted
   changes (default), a PR/branch (resolve the base — default the repo's main
   branch — and `gh pr checkout` first for a GitHub PR), or explicit paths / a
   commit. Confirm it in one sentence. If the chosen scope is *empty* (no diff),
   say so and stop.
2. **Pick the judge.** Choose from the supported judge CLIs (`codex`, `claude`,
   `agy` — **never use `opencode` as a judge**, even if `run_round.py --check`
   shows it installed). Pick the other model family by default: `codex` when
   hosted by Claude Code, `claude` when hosted by Codex, `codex` (or `claude`)
   when hosted by opencode or Antigravity. If the preferred judge is
   unavailable, try another supported cross-model CLI first (`codex`, `claude`,
   or `agy`). If **no other provider is available**, fall back to a fresh, clean
   session of **your own model family** using the **smartest / most capable
   model (and high reasoning effort) available** in that CLI, and disclose the
   weaker model diversity to the user.
   For cross-model judges, leave `judge.model: null` and `judge.effort: null`
   unless the user explicitly asks to override them. In **same-family
   fallback**, explicitly select the smartest available model and high reasoning
   effort (unless the user overrides them) — see `references/runner-and-schema.md`
   for per-CLI model names, strongest-model picks, effort levels, and read-only
   enforcement.
3. **Confirm dimensions and threshold** only if the user wants to deviate from the
   defaults above. If the user named a **focus** ("focus on the retry logic",
   "check auth"), record it in `state.json` (`focus`) — it fills `{USER_FOCUS}`
   in the round-1 prompt (the judge weighs it heavily but still reports other
   material issues). Dual diff-only mode ignores it (clean context).
4. **Preflight the judge CLI:**
   ```bash
   python3 <skill-dir>/../ai-brainstorm/scripts/run_round.py --check
   ```
   (Shared with `ai-brainstorm`; pass `--no-probe-claude` when the judge is not
   `claude` to skip the tiny paid Claude probe.) If the preferred cross-model
   CLI is missing or unauthenticated, try another available cross-model
   supported CLI (`codex`, `claude`, `agy`); if **no other provider is
   available**, fall back to a fresh same-family session with the smartest
   available model (disclosing the fallback and mentioning how to fix the
   missing cross-model CLI; see `references/runner-and-schema.md`). Stop only if
   no supported judge CLI is usable at all.
5. **Create the review.** Invent a short kebab-case `slug`. Create
   `reviews/<slug>/` with `rounds/` and `.raw/` subdirs. Write `scope.md` (the
   exact change description handed to the judge), `state.json`, an empty
   `findings.json`, and seed `review.md`.

`state.json` shape:
```json
{
  "slug": "fix-auth-redirect",
  "scope_summary": "one-line summary of what is under review",
  "scope": {"mode": "uncommitted", "base": null, "branch": null, "paths": [],
            "diff_cmd": "git diff HEAD"},
  "status": "round-1",
  "round": 1,
  "max_rounds": 4,
  "stop_threshold": "important",
  "focus": null,
  "dimensions": ["correctness","edge-cases","security","conventions","simplicity",
                 "tests","architecture","performance","prod-readiness","docs"],
  "judge": {"name": "codex", "cli": "codex", "model": null, "effort": null, "session_id": null}
}
```

This example assumes Claude Code is the respondent. When Codex, opencode, or
Antigravity is the respondent, set the judge to a different family:
`judge.name`/`judge.cli` = `"claude"` (e.g. from Codex) or `"codex"`/`"claude"`
(from opencode or Antigravity).

`findings.json` starts as:
```json
{ "version": 1, "findings": [] }
```

### Phase 1 — Investigate your own change first

Before the judge runs, **read the scope's diff yourself** (`scope.diff_cmd`, e.g.
`git diff HEAD` or `git diff <base>...HEAD`, plus `git status`). You must
understand the change well enough to fix and to rebut — whether or not you
authored it in this session. This is what lets you push back on a wrong finding
instead of blindly "fixing" it.

### Phase 2 — Judge round

1. Build the judge prompt from `references/review-prompts.md`:
   - **Round 1:** the *Judge round 1* template — full scope, dimensions, severity
     rules, the adversarial stance, and the JSON output contract.
   - **Round ≥ 2:** the *Judge re-review* template — short. "You reviewed this
     change before; I have addressed your findings. Re-run the scope's diff and
     re-review the **current** change; update the ledger: mark what is now
     resolved, keep what still stands, and consider my rebuttals." Do not
     re-explain the rules; the resumed session remembers them.
   Write the prompt to `.raw/round-N-judge.prompt.md`.
2. Write the round config (see "Calling run_round.py"): **one agent** (the judge),
   `session_id: null` for round 1, the saved id thereafter. Run it.
3. Persist: write the judge's answer (`structured`, pretty-printed) to `rounds/round-N.judge.md`
   (header: round, duration, cost/tokens); save the returned `session_id` into
   `state.json`; append to `review.md`.
4. **Update `findings.json`.** Merge the runner's `structured.findings` by `id`,
   preserving history. A finding the judge confirms is resolved gets
   `status: "resolved"` with `resolved_by` naming the concrete change. A finding
   the judge accepts your rebuttal on gets `status: "rebutted"`. New issues get
   fresh ids and `status: "open"`.
5. **Inspect `git_guard`.** If `mutated_tree` is true, the judge wrote to the tree
   despite being read-only — stop and tell the user.

### Phase 3 — Respondent round (you fix or rebut)

For every `open` finding at or above the stop threshold (`blocker`, `important`;
nits are optional):

1. **Investigate** the cited `file:line` to confirm the finding is real.
2. Decide and act:
   - **Real** → **fix it.** Make the change, keep it minimal and in the project's
     style. Note what you changed. **In PR/branch scope, commit the fixes** (one
     or more fix commits on the branch) so the judge's `<base>...HEAD` diff
     reflects them next round; in uncommitted scope they are just working-tree
     edits. Do not commit unless the scope is a branch, or the user asked.
   - **Wrong** → **rebut it** with concrete evidence (file/line/command output)
     showing why it does not hold. Do **not** mangle the code to appease a bad
     finding — an unearned "fix" ships worse code.
   - **Genuine judgment call or needs a fact only the user has** → per this
     configuration, you rebut on evidence where you can; for a true judgment call,
     surface it to the user (see below) and record their decision as authoritative.
3. Write your per-finding actions to `rounds/round-N.respondent.md` and update
   each finding's response fields in `findings.json` (`response.action` =
   `fixed | rebutted | deferred`, with evidence).
4. If a finding needs a user decision, ask the user now (use `AskUserQuestion` for
   crisp choices), record it, and treat the answer as authoritative in the next
   judge prompt.

Then go back to **Phase 2** with the judge's resumed session.

### Phase 4 — Convergence and finalize

**Convergence** (check the ledger, not the prose): every finding of severity
`blocker`/`important` is `resolved`, or `rebutted` *and* the judge did not
re-raise it in its latest round. A judge that simply goes quiet is not
convergence — if open ids were neither re-raised nor acknowledged, run one more
judge round asking it to explicitly resolve or hold each open id. If a rebuttal
and a finding circle with no new evidence, that point is either decidable with
more evidence (tell the relevant side to go get it) or a judgment call (ask the
user). At `max_rounds`, stop and document anything still standing.

Then write **`review-summary.md`** — the deliverable, in the user's language:

```
# Cross-model review: <scope>

## Outcome
Clean / clean-with-open-nits / stopped at round cap — one line.

## What the judge caught and what changed
One line per resolved blocker/important finding: the issue and the fix.

## Rebuttals the judge accepted
Findings you pushed back on, with the evidence that settled them.

## Open points   (only if any blocker/important remained, or nits left open)
Each stated fairly, with your recommendation.

## Rounds
One line per round: what the judge raised, what you did.
```

Update `review.md` (status: finalized) and `state.json` (`status: "finalized"`).
Present the outcome to the user in chat and point to `review-summary.md`.

## Calling `run_round.py` and findings schema

Write `.raw/round-N.config.json` with `read_only: true` on **every** judge and
`output_schema: "<skill-dir>/references/findings.schema.json"` (except lite
mode), then run:

```bash
python3 <skill-dir>/../ai-brainstorm/scripts/run_round.py --config /abs/.raw/round-N.config.json
```

Read `structured` (the schema-validated `{summary, findings, verdict, questions}`
object — never parse judge prose outside lite mode), carry `session_id` into
re-reviews, log `duration_seconds` and `cost_usd` (`claude`) /
`tokens` (`codex`, `agy`), and always check `git_guard.mutated_tree`. Add
`"response": {"action": "fixed|rebutted|deferred", "evidence": "...", "note": "..."}`
per finding in `findings.json`.

**Read `references/runner-and-schema.md`** for the full config JSON, findings
schema example, per-CLI model/effort/auth table, and edge-case rules (cleanup
policy: never auto-delete full `reviews/<slug>/` dirs; never commit unless
branch scope or user asked).

## Alternate modes & stop-review gate

- **Lite mode (quick pre-commit review):** zero curated files, prose findings
  list (no `output_schema`), uncommitted changes only, cheap judge,
  `max_rounds = 2`, throwaway `reviews/.lite` cleaned on exit. **Read
  `references/lite-mode.md` before running this mode.** Templates: *Judge lite*
  in `references/review-prompts.md`.
- **Full-codebase mode (whole-project audit):** reviews the entire source tree
  (nothing pre-existing) by fanning out parallel cross-model judge specialists
  and re-sweeping each round. **Read `references/full-codebase-mode.md` before
  running this mode.** Templates: *Judge specialist* in
  `references/review-prompts.md`.
- **Dual diff-only mode (critical slices):** freezes the diff and sends it to
  two independent fresh reviewers (default `codex` + `claude`, never resumed);
  verdict divergence is reported immediately as a signal. **Read
  `references/dual-diff-mode.md` before running this mode.** Template: *Judge
  diff-only* in `references/review-prompts.md`.
- **Stop-review gate (Claude Code, Codex, opencode, Antigravity):** opt-in
  per-repo gate (`stop_gate.py --enable|--disable|--status`, optional
  `--cli auto|codex|claude|agy`) that reviews uncommitted changes
  before every turn ends. **Read `references/stop-gate.md` before toggling or
  configuring the gate.**
