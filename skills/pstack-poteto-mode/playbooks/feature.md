### Feature

**You own the design. Plan, review, verify.** Delegate the implementation and stay in the lead.

1. **Trace the affected subsystem** and read the decision records (ADRs) that govern it. Where the project orders requirements and architecture documents before implementation, write them first.
2. **Run **pstack-architect** for the shape.** It returns the data shape, the module boundaries, and the units of work with a done block each.
3. **Write the throughput checkpoint** as four todo items. A dimension that does not apply keeps its item with `n/a: <reason>` rather than being dropped:
   - **Blocking first steps.** Gates and shared scaffolding that run before any fan-out.
   - **Independent workstreams.** Disjoint files, services, or layers run in parallel, one branch and one job each. Shared writes serialize.
   - **Shared mutable state.** Default to splitting the target (**principle-separate-before-serializing-shared-state**). Central hand-edited registries and version declarations are where parallel branches collide; plan who touches them, or change the design so no branch has to.
   - **Smallest safe decomposition.** If one worker is best, name why.
4. **Delegate the code** per the Models section, with a specific scope: file paths, the named data shape and its organizing structure (per **principle-model-the-domain**: a state machine over scattered booleans, a table or registry over branching, a typed model over repeated shape assumptions), chosen before the worker writes logic, and the done block. A clear spec with fixed deciding tests goes to Sonnet 5.5; a unit that still needs design decisions goes to an Opus 5.5 worker. Port shared-primitive improvements to all consumers and verify each. Commit often.
5. **Verify on the matching surface.** The deciding tests pass where the project runs its tests, and a behavior a user reaches through the product is driven with the verification skill on the real target after deploy. "Inconclusive" or a different surface is not a pass; flag it.
6. **Order the commits** small and in sequence, each built, verified and committed before the next (**principle-sequence-verifiable-units**). Follow-ups go on their own branch on top.
7. **If the design is contested**, have Gemini 4 Neon, a different model family from the author, try to break it. Keep only objections that come with a failing test or a counterexample.
8. Hand back per `worker.md`; landing goes through **Shipping**.

Code-coupled work (one feature, one migration) goes to a single owner with the checkpoint inline. That owner fans out internally after the blocking phase. Parallel jobs at the orchestrator level are for slices that produce independent artifacts (audits, cross-subsystem investigations, competing experiments). Rewrite the checkpoint at phase boundaries.

**Reply:** what you built, what you chose and why, the throughput checkpoint, open decisions. Tables for design alternatives.
