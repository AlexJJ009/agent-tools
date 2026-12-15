### Feature

**You own the design. Plan, review, verify.** Delegate the implementation and stay in the lead.

1. **Trace the affected subsystem** and read the decision records (ADRs) that govern it. Where the project orders requirements and architecture documents before implementation, write them first.
2. **Run **pstack-architect** for the shape.** Draft the data shape, module boundaries, and units of work (Step 1), send the draft to `codex/gpt-6.3-astra` (`high`) for cross-family review (Step 2), and finalize with the user where needed (Step 3).
3. **Write the throughput checkpoint** as four todo items. A dimension that does not apply keeps its item with `n/a: <reason>` rather than being dropped:
   - **Blocking first steps.** Gates and shared scaffolding that run before any fan-out.
   - **Independent workstreams.** Disjoint files, services, or layers run in parallel, one branch and one job each. Shared writes serialize.
   - **Shared mutable state.** Default to splitting the target (**principle-separate-before-serializing-shared-state**). Central hand-edited registries and version declarations are where parallel branches collide; plan who touches them, or change the design so no branch has to.
   - **Smallest safe decomposition.** If one worker is best, name why.
4. **Delegate the code** to `codex/gpt-6.3-astra` (`high`) per the Models section (Step 4), with a specific scope: file paths, the named data shape and its organizing structure (per **principle-model-the-domain**: a state machine over scattered booleans, a table or registry over branching, a typed model over repeated shape assumptions), chosen before the worker writes logic, and the done block. Port shared-primitive improvements to all consumers and verify each. Commit often.
5. **Verify on the matching surface.** The deciding tests pass where the project runs its tests, and a behavior a user reaches through the product is driven with the verification skill on the real target after deploy. "Inconclusive" or a different surface is not a pass; flag it.
6. **Order the commits** small and in sequence, each built, verified and committed before the next (**principle-sequence-verifiable-units**). Follow-ups go on their own branch on top.
7. **Run cross-family acceptance and code review (Step 5).** Have a fresh Gemini 4 Neon (or Carbon) reviewer inspect the diff, check test records, and challenge edge cases; keep only objections backed by a failing test, concrete defect, or counterexample.
8. Hand back per `worker.md`; landing goes through **Shipping**.

Code-coupled work (one feature, one migration) goes to a single owner with the checkpoint inline. That owner fans out internally after the blocking phase. Parallel jobs at the orchestrator level are for slices that produce independent artifacts (audits, cross-subsystem investigations, competing experiments). Rewrite the checkpoint at phase boundaries.

**Reply:** what you built, what you chose and why, the throughput checkpoint, open decisions. Tables for design alternatives.
