---
name: pstack-prd
description: "Write a standardized, implementation-ready technical PRD for multi-PR engineering work: empirical baseline facts, explicit goals and cut over-design, parallel/serial PR waves with model assignments and executable done blocks, and real multi-environment + break-on-purpose acceptance verification. Use for /pstack-prd or when authoring an architecture/refactor technical PRD."
disable-model-invocation: true
---

# Technical PRD Standard

Produce a concise, execution-ready technical PRD that an operator can approve once and dispatch directly into parallel implementation waves and real-target acceptance.

A PRD missing any mandatory section below is incomplete.

## Core rules

1. **Empirical facts before prose.** Every claim about current code, timings, lint counts, live hosts, or open debt must come from a command run or file read in this session. Prototype any technical choice an experiment can settle (profiling, commit replay, symlink/hook behavior) and commit to the winning option with numbers; leave only genuine product or preference choices for the user.
2. **Subtract before adding.** Name every tempting abstraction, lint rule, or rewrite explicitly cut as over-design under Non-Goals.
3. **Maximize parallelism by default.** Split work into disjoint file sets on isolated branches/worktrees so independent PRs run concurrently in the earliest wave. Serialize only where a downstream PR depends on an upstream contract, CLI name, or shared registry.
4. **Assign the right role model per PR.** Follow the project's `pstack-poteto-mode` Models table (`codex/gpt-6.3-astra` at `high` for implementation PRs after Gemini draft + Astra draft review + Gemini/human finalization, Mechanical worker for read-only sweeps or fixed command execution, orchestrator-only for reader-facing docs/skills, fresh Gemini 4 Neon cross-family reviewer before merge).
5. **Real acceptance, not proxies.** Every PR carries an executable **Done Block** (commands + observable pass criteria + break-on-purpose negative check), and the whole PRD carries a real-environment acceptance matrix covering local speed budgets, full suite, live deployment targets, and simulated developer mistakes proving the new gates actually fire.

## Mandatory PRD structure

Write the PRD in the user's language (in Markdown, saved as a reviewable artifact when multi-PR) with these exact sections:

### 1. Header
- Status, date, base commit SHA (and live deploy commit / dev-root SHA where relevant), links to raw audit or prototype reports.

### 2. Baseline & Empirical Facts
- Compact table of measured facts (runtimes, counts, live targets, existing unmerged worktrees/PRs that overlap) and the concrete constraint each fact imposes on the design.

### 3. Goals & Non-Goals
- **Goals**: numbered, measurable outcomes (include hard latency or quality budgets where applicable, e.g., local static checks < 3s).
- **Non-Goals (explicitly cut over-design)**: every rejected framework, rule family, or scope creep item and one-line rationale.

### 4. PR Breakdown, Model Assignment & Execution Waves
- **Execution topology diagram** (`mermaid` `flowchart LR`) showing parallel waves and serial dependencies.
- **Per-PR specification** (one subsection per PR):
  - Wave & dependencies
  - Owner model + reasoning effort + why
  - Branch / worktree name
  - Exact files touched and boundary behavior
  - **Done Block**: exact commands, observable exit codes / timings / test IDs, and at least one break-on-purpose check proving every new or modified gate can fail.

### 5. End-to-End Real Acceptance Matrix
Every PRD must verify all four layers where applicable (explicitly mark `n/a: <reason>` if a layer does not exist for the project):
1. **Local static / speed gate**: real cold-run command and hard wall-clock budget (e.g. WSL < 3s).
2. **Full test suite & live multi-site deployment**: full suite command + real deploy + health/doctor checks on every active target site.
3. **Behavioral / break-on-purpose drills**: 3–5 concrete simulated everyday developer mistakes run on a scratch branch to prove the new lints, hooks, selectors, or tests catch them early and accurately.
4. **Hygiene / invariant check**: clean working tree (`git status --porcelain --untracked-files=all`), zero secret/literal leaks, zero duplicate context loading.

### 6. Risks, Rollback & Open User Decisions
- Concrete operational risks and rollback steps.
- Only genuine preference/product decisions that experiments could not settle, each with a concrete reversible recommendation. Once confirmed, lock them in and move to execution.
