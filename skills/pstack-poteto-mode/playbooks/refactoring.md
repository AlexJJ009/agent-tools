### Refactoring

**You own the contract. The structure changes. The behavior does not.** Distinct from Feature, which adds behavior, and Bug fix, which corrects it.

If the cleanup reveals a missing feature or a real bug, split it out and ship the structural change first against the pinned contract. A redesign is allowed, but name it and route to Feature. Large or cross-cutting structural work starts with **pstack-architect**, which splits it into units; this playbook runs one unit.

1. **Pin the behavior contract first.** Trace the affected subsystem to learn the contract, then write a characterization test, snapshot, or equivalence harness that captures current behavior before any structure moves. If the area has no coverage, write the pin before touching structure. A clean lint run is not a pin.
2. **Name the structure the code is missing** per **principle-model-the-domain**. Boring code stays when the shape is already clear and local. The reshape must delete branches or invalid states, not add indirection.
3. **Name the target shape.** State what the module layout, types, and call graph should be if built today (**principle-foundational-thinking**, **principle-redesign-from-first-principles**), and check it against the project's change principles in its `AGENTS.md`. If the target crosses a function boundary, run **pstack-architect** for the shape before the move.
4. **Subtract before you add.** Delete dead code, collapse one-caller wrappers, drop redundant validators, and remove orphan references before introducing the new shape (**principle-subtract-before-you-add**). The smallest change that reaches the target shape ships (**principle-laziness-protocol**). A speculative cleanup that "might help" gets reverted.
5. **Move in small behavior-preserving steps**, each keeping the pin green. For API reshapes, migrate every caller and delete the old API in the same wave (**principle-migrate-callers-then-delete-legacy-apis**). No compatibility shims, no parallel old-and-new paths. Spot-check every rename against the actual files; renames silently miss usages in strings, docs, config files and back-references. Mechanical edits go to a Sonnet 5.5 worker with a specific scope: file paths, the names being moved, the behavior to hold, and the pin as the done block.
6. **Prove behavior is unchanged on the real artifact**, not "it compiles" (**principle-prove-it-works**). For larger reshapes, add an equivalence check: a script that diffs old and new outputs, a recorded baseline replayed against the new code, or the same verification journey run before and after.
7. **Confirm the change is worth keeping.** The success measure is reduced reader load (**principle-minimize-reader-load**). If the diff does not lower reader load somewhere, revert it.
8. **Order the commits**: a subtraction commit, then the reshape, then any follow-on cleanup, each green on its own (**principle-sequence-verifiable-units**). Hand back per `worker.md`; landing goes through **Shipping**.

**Reply:** the structure that changed, the pin you held it against, the equivalence proof, the reader-load delta, what shipped and what got reverted. No new behavior.
