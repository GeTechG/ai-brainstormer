# Lite mode (quick pre-commit review)

Read this when the user asks for a **quick / lightweight / pre-commit** check.
The judge prompts for this mode are the *Judge lite — round 1* and *Judge lite
— re-review* templates in `references/review-prompts.md`.

Lite mode is the fast path: you are about to commit and want a different model
to review your change first, with the least possible ceremony and token spend.
It keeps the **core invariants** of the full review — the judge is a
*different*, *read-only* model that reads the *live* tree itself and keeps *one
resumed session* across rounds — but strips everything built for auditability.

**Lite does not find fewer problems than the full review.** It judges the same
dimensions and reports the same findings at the same severities — it highlights
everything the full flow would. What it trades away is *ceremony*, not
detection: no on-disk record, no JSON ledger, no PR/branch scope. Do not
undersell it to the user as a shallower check; it is the full review's eye with
the full review's paperwork removed.

## What it drops (vs. the full flow), and why it is cheaper

- **No `reviews/<slug>/` record.** No `review.md`, `state.json`, `scope.md`,
  `findings.json`, per-round logs, or `review-summary.md`. You track the few
  open findings in your own working context and summarize in chat. The *only*
  thing on disk is the mechanically-required prompt file + `.raw/` logs the
  runner always writes (gitignored runtime output).
- **No JSON findings ledger.** The judge returns a short prose list, not a
  schema-validated block — so there is no ledger to merge, no ledger-retry
  round, and far fewer output tokens. (Keep the lite prompt free of the
  headings/keys in "Findings ledger schema" so the shared runner's ledger
  validator stays off.)
- **Scope is always the uncommitted change** (`git diff HEAD` + untracked). No
  scope negotiation, no PR/branch mode — if the user wants a branch/PR review or
  a real audit, use the full flow instead.
- **Tight defaults:** one judge, stop threshold `blocker + important`,
  **`max_rounds = 2`** (often just one fix pass). It still reviews the **full
  dimension set** (the same ten as the full flow) — leading with correctness —
  so nothing the full review would catch slips through; it just reports them in
  the compact format below.

## Extra token savings to apply

- **Use a cheap/fast judge model (cross-model only).** Set `model` in the config
  to a small model: for a `claude` judge, `"model": "claude-haiku-4-5-20251001"`;
  for `codex`, pass a faster model via `model`; for an `agy` judge, a fast model
  like `gemini-3.8-flash-medium`. When `codex` or `agy` is selected, its
  default model (`model: null`) is fine too — neither reports dollar cost, just
  tokens. Leave `effort` unset (the CLI default, e.g. codex `medium`, reviews
  best); only lower it if the user explicitly wants the cheapest possible pass
  and accepts a weaker review. **Exception — same-family fallback:** if no other
  provider is available and you fall back to your own model family, do **not**
  downgrade to a cheap/fast model — pick the **smartest / most capable model
  (and high reasoning effort) available** in that CLI (see
  `references/runner-and-schema.md`) to compensate for weaker diversity.
- **Skip the paid claude probe only for a non-`claude` judge:**
  `run_round.py --check --no-probe-claude`. Keep the normal probe when `claude`
  is the judge, or skip preflight if a judge round already ran this session.
- **Keep the prompt minimal** — the lite templates in
  `references/review-prompts.md` ("Judge lite — round 1" / "Judge lite —
  re-review") are deliberately short; do not pad them with the full dimension
  catalogue.
- **Loop only on `blocker`/`important`.** Nits are listed once and not chased.

## Lite flow

0. **Clean stale logs.** Before starting, wipe the throwaway log dir from any
   previous lite run — `rm -rf reviews/.lite` — so this run starts fresh and old
   prompts/output do not pile up. (It is gitignored runtime output; safe to
   delete.)
1. **Confirm in one line** what is under review (uncommitted changes) and the
   judge. Use the other model family by default (`codex` from Claude Code,
   `claude` from Codex, `codex` or `claude` from opencode or Antigravity; never
   pick `opencode` as a judge); if it is unavailable, try another supported
   cross-model CLI (`codex`, `claude`, or `agy`). If **no other provider is
   available**, fall back to a fresh session of your own model family using the
   **smartest available model** (not a cheap/fast tier) and disclose the weaker
   diversity.
   If `git diff HEAD` is empty *and* there are no untracked files, say so and
   stop.
2. **Read your own diff** (`git diff HEAD`, `git status`) — briefly; you still
   need enough understanding to fix or rebut.
3. **Judge round 1.** Build the prompt from the *Judge lite — round 1* template,
   write it to a `.raw/` prompt file, and run one agent via `run_round.py` with
   `raw_dir` = `reviews/.lite/.raw` (a single fixed throwaway dir — no
   per-review slug). `session_id: null`. Read back `verdict` and the returned
   `session_id`; check `git_guard.mutated_tree`.
4. **Apply fixes.** For each `blocker`/`important` finding: confirm at the cited
   `file:line`, then fix it minimally in the working tree, or rebut it with
   evidence. Note nits but do not chase them. No per-finding files — track them
   in chat.
5. **Round 2 (re-review), only if you fixed/rebutted anything.** Resume the
   judge's session with the *Judge lite — re-review* template (short). If it
   returns `CLEAN`, stop. If `blocker`/`important` remain and `max_rounds` is
   reached, stop and report what is still open — let the user decide whether to
   commit anyway.
6. **Report in chat** (no deliverable file): one or two lines — outcome
   (clean / clean-with-nits / open items left), what the judge caught and what
   you changed, and any nits worth a follow-up. Then the user commits.
7. **Clean up the logs.** Once the review finishes successfully (judge returned
   `CLEAN`, or you have reported the remaining open items), remove the throwaway
   log dir — `rm -rf reviews/.lite` — so nothing is left behind before the
   commit.

The config and `run_round.py` call are identical to the full flow (one judge
agent with `read_only: true`, resume by `session_id`), just with the lite
prompt, **no `output_schema`**, the shared `reviews/.lite/.raw` dir, and
`max_rounds = 2`.
