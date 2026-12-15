---
name: pstack-architect
description: "Design-stage decomposition for a large or cross-module change: trace every system it touches, sketch two shapes, pick one, and split it into ordered units of work, each with an owner model and an executable done block. Use for /pstack-architect, 'architect this', 'design this', or non-trivial work where jumping to code would lock in the wrong shape."
---

# Architect

Before writing code, trace every system the change touches, then sketch two different shapes for it (types, signatures, module boundaries) and pick the one where each piece of state has one owner, each task has one way to do it, and callers need to know least. Redesign instead of patching if workarounds repeat.

## Steps

1. **Trace.** Read the code on every path the change touches, the decision records (ADRs) that govern it, and the open backlog items in that area. Route a large read to a worker and keep its summary (**principle-guard-the-context-window**).
2. **Sketch two shapes.** For each: the data shape (**principle-foundational-thinking**, **principle-model-the-domain**), the module boundaries, the public signatures, and where each fact is declared. Check both against the project's change principles in its `AGENTS.md`; a shape that needs a special case for one machine, site or path fails that check unless the project's rules allow it.
3. **Draft pick, cross-family review, and finalization.** Pick the winning shape with reasons (one owner per piece of state, one supported way per task, the least callers must know) and write down what would make you switch to the other shape. Send the initial draft to a fresh `codex/gpt-6.3-astra` (`high`) Draft reviewer to try to break it; keep only objections backed by a concrete defect, probe output, or counterexample (or build prototypes per **principle-exhaust-the-design-space** when an experiment settles a contested fork). Finalize the design with the user where trade-offs touch scope or contracts. If the decision outlives this change, the orchestrator writes it as an ADR before implementation.
   Design red flags to check both shapes against (split ownership, two ways to do one task and shallow modules are already covered above):
   - **Information leakage:** a module exposes internals (fields, intermediate state, implementation types) that callers depend on, so internal changes break callers.
   - **Temporal decomposition:** the design is organized by when things happen (init → process → cleanup) instead of by what they are, which scatters one concept across phases.
   - **Pass-through methods:** a method that only forwards to another method, adding no logic, validation or transformation. Each one is a layer the reader must trace through.
   - **Importable internals:** a module's internal helpers are importable by other modules because they are not marked private or sit in a public path. Other modules import them, creating hidden coupling.
4. **Split into units.** Each unit ends in a state you can check (**principle-sequence-verifiable-units**). For each unit write:
   - the files and the behavior at each boundary;
   - the done block: the commands and the observable result that decide it, with the deciding tests named before work starts;
   - the owner per the Models table in **pstack-poteto-mode**: `codex/gpt-6.3-astra` (`high`) for coding and test implementation, Mechanical worker (`gemini-4-hydrogen` / `gemini-4-neon` or `claude-sonnet-5-5`) for read-only sweeps or fixed command verification;
   - what it depends on.
5. **Order the units.** Mark which run serially (shared scaffolding, a subtraction before a reshape, the failing test before the fix) and which run in parallel (disjoint files, one branch and one job each). Two parallel units that must edit the same file, registry or version declaration are not parallel: serialize them, or change the shape so they no longer share it (**principle-separate-before-serializing-shared-state**).
6. **Stay in the loop.** As units come back, check each against the chosen shape. A unit that had to work around the shape is a signal to revisit step 3, not to patch on.

**Reply:** the two shapes and why one won, the unit list with owners, done blocks and order, and the open questions only the user can settle.
