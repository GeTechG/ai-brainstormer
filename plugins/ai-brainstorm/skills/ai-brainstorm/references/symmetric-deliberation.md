# Symmetric deliberation (mode `symmetric_deliberation`)

Read this before running an opt-in **`symmetric_deliberation`** brainstorm (open
"where should we take the project" questions where equal positions collide and
the conclusion is derived from the clash, never averaged toward agreement).

**Why symmetry needs special design (and is not the default).** Naive symmetry
degrades into "average toward agreement", which produces a blander answer, not a
truer one. `symmetric_deliberation` avoids this by **decoupling the stop
criterion from agreement**: the deliberation ends when every decision-critical
claim is *resolved with evidence*, not when participants agree. The conclusion
may be `consensus`, `synthesis`, or recorded `dissent` — disagreement is
preserved, never erased.

This mode reuses Phase 0 (setup), Phase 1 (round 1), and Phase 2 (questions)
from `SKILL.md` unchanged — **round 1 is identical**: the same independent-study
prompt for everyone, no roles. Only the state shape, review loop, and finalize
differ. Use the *Symmetric deliberation turn* and *Symmetric final stance*
templates in `references/prompt-templates.md`.

## State & ledger setup

- In `state.json`, set `"mode": "symmetric_deliberation"`, give every agent
  `"role": "participant"`, and keep `last_seen_round` as an agent↔agent matrix
  (each participant sees each other). Default to **two** participants (two
  opposing models); 3+ is a deliberate, more expensive choice (payload grows
  ≈O(N²)).
- Create `deliberation.json` instead of `objections.json`:

```json
{
  "version": 1,
  "options": [],
  "claims": [],
  "positions": []
}
```

## What changes vs the default flow

- **No lead/judge.** Every agent is a `participant`. Each round, run **all**
  participants in parallel (resumed sessions) — there is no cheap one-model lead
  turn. At N=2 this is ~1.7× the calls of asymmetric review; expected.
- **The orchestrator injects counterparts' positions.** Agents still never read
  `brainstorms/`. Round 2 pastes each participant's full round-1 position to the
  others; from round 3 use section-id deltas (same delta discipline as default,
  tracked in the `last_seen_round` matrix). At N=2 each sees exactly one
  counterpart; at N≥3 paste each of the other N-1 under its own labelled block.
- **`deliberation.json` replaces `objections.json`.** After each round, merge the
  participants' emitted ledger blocks into `deliberation.json` by id, preserving
  history across `options`, `claims`, and `positions`.

## Convergence — decoupled from agreement (anti-averaging core)

Stop the loop when **all three** hold; agreement is NOT one of them:

1. Every `decision_critical` claim is `accepted` or `rejected` **with**
   `resolution_evidence`; none left `open`.
2. Every position change carries `change_evidence`; otherwise the entry is
   `suspect_flip: true` and the loop is not converged.
3. (At finalize) every participant emitted a `FINAL STANCE` with a
   `recommended_option` and the claim ids that led there.

Three machine-checkable controls, all derivable from ledger fields, encode the
no-averaging requirement:

- **Stop by claim-resolution, not by agreement** (criterion 1) — removes the
  pressure to capitulate just to finish.
- **Resolution authority on a claim:** a claim with `challenged_by: [X]` may move
  to `accepted` only when **X explicitly drops** its challenge with
  `resolution_evidence`; otherwise it stays `unresolved`. Without this,
  "accepted" degrades back into prose-agreement.
- **`unearned_synthesis` flag:** a new synthesis option is admissible only if it
  cites concrete `accepted` claims from **both** sides (`cross_side_claims`). A
  synthesis with no cross-side claim ids is flagged and cannot become the final
  recommendation. This is "merging ideas is fine; collapsing to the middle for
  agreement is not", encoded.

**Anti-capitulation.** `suspect_flip` is the direct analogue of `suspect_closure`:
a position change with no new evidence (or no dropped challenge) → flag → run one
more symmetric turn, or a fresh audit.

## Finalize (Phase 4 variant)

1. **Fresh audit over the artifact, not `brainstorms/`.** Run a fresh agent
   (`session_id: null`, never in the debate) given the round-1 prompt, then the
   consolidated stance artifact + `deliberation.json`, asked to audit the
   `decision_critical` claims as an outside auditor (mechanics identical to the
   fresh-judge control). This is asymmetry of the *final check* only, not of
   answer-ownership during the debate; the "never read `brainstorms/`" invariant
   holds because the orchestrator pastes the artifact in.
2. Write `final-plan.md`. The result may be `consensus`, `synthesis`, or
   `dissent` (majority/minority + unresolved claims). **Preserve disagreement** —
   an `## Open points` section must state any standing dissent and unresolved
   claims fairly, never average them away.
3. Update `brainstorm.md` and `state.json` (`status: "finalized"`).
