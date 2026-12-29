# Symmetric deliberation

Use the shared setup, round mechanics, delivery and [prompts](prompt-templates.md).
Set `mode: "symmetric_deliberation"` and use two `participant` agents by
default. More peers increase the amount of exchanged text quadratically.
Budget for closing stances and a fresh audit. Initialize `deliberation.json`
with `{"version":1,"options":[],"claims":[],"positions":[]}`.

1. After any shared [round 0](../SKILL.md#optional-round-0), run the same
   independent study for each peer (`ledger: null`). Assign
   neutral labels P1, P2, … in state. Map the initial positions to option ids
   without inventing disagreement. Identify the claims that decide between
   them. Withhold model names from other peers.
2. Resume all peers in parallel. Each receives the other positions, the same
   ledger snapshot and its own label. Use the symmetric deliberation turn
   with `ledger: "deliberation"`. Merge by id and retain history. Reconcile
   duplicate claims and options before sending the next snapshot.
3. Check the record across turns. A missing challenge stays live until its
   author withdraws it with evidence. Conflicting resolutions stay unresolved.
   Flag a changed option lacking new evidence as `suspect_flip`. A proposed
   synthesis without accepted `cross_side_claims` from at least two original
   sides is `unearned_synthesis` and cannot win. The runner validates the
   per-turn format. You verify actual ids, attribution and evidence.
4. Stop debate when decision-critical claims have evidence-backed accepted or
   rejected outcomes and no suspect changes remain, or at the debate cap.
   Empty records, missing peers and the cap cannot establish convergence.
   Ask each peer for a **final stance** with `ledger: "stance"`. Verify its
   references against the merged record.
5. Give a fresh session the initial study. For an implementation plan use
   the [builder check](prompt-templates.md#builder-check) on a standalone
   draft as its first task instead. Only then resume it with the full stances
   and ledger for an independent audit (`ledger: null` for both calls). Ask which
   conclusions are unsupported or ignore unresolved claims. Carry audit
   failures into open points. Respect the user's overall call limit and name
   any skipped checks.
6. Report consensus, evidence-backed synthesis or dissent, including minority
   reasoning and unresolved claims. Use the shared deliverable.
