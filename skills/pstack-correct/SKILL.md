---
name: pstack-correct
description: "Prevent recurring mistakes in a repo: when the operator points out a repeat mistake, asks to prevent a class of bug from recurring, or audits rework chains, fix it at the highest level that works (architecture -> types -> lint/gate -> test -> docs last) and prove the check fails on a real past mistake. Use for /pstack-correct or recurring-mistake fixes, not routine one-off bugs."
---

# Correct

The operator keeps correcting agents in this repo for the same mistakes. Change the repo so the next agent can't make them.

Assume every contributor is an agent that sees only the files it opened, copies the nearest example, and takes the shortest path that passes the checks. Design the repo so a change that looks right from one file is right for the whole repo.

## Find the mistake classes

Read the evidence first: recent commits and their fix-on-fix chains (`git log`, commit messages that name the commit they repair), reverts, review findings, the project's backlog, the project's agent instruction files, and code comments that explain workarounds. A rework audit, if one exists, is the best starting point. Group the mistakes into classes. A class counts once it has happened twice.

For each class, record the stage that caught it (the agent's own check, review, the test suite, deploy acceptance, real use, the user). A class caught late costs more and ranks higher.

## Fix each class at the highest level that works

1. **Eliminate it with architecture.** Give each piece of state one owner and each task one supported way. Hide internals so the wrong import fails. Replace hand-synced lists with one source of truth, and derive the rest. Delete old ways and dead code an agent would copy.
2. **Enforce it with types so the bad state can't be written.** If bad code still passes, add a lint or gate whose error names the file, type, or function to use instead. If the pattern is already common, fail only when a change adds more.
3. **Test the behavior.** Fix or delete any test that still passes when the behavior it checks breaks, or that fails when only the internals change. Tests take their inputs from the real declarations (schema, config) and from an environment they declare, not one they inherit from the caller.
4. **Write docs or agent rules last, only for judgment calls.** Nothing fails when an agent skips them.

## Watch the cost of the fix itself

A new gate is a change with a blast radius. It turns red on every branch that predates it, so land it when few branches are open and say so to the threads that own them. A gate backed by one central, hand-edited registry becomes a merge-conflict surface for every branch that touches the area it guards; prefer a declaration that lives next to the code it describes, or data derived by a tool, over a list every branch edits.

## Fix and prove

Fix the most frequent classes now, one commit each. Prove each new check fails on a real past mistake: reintroduce the mistake, watch the check go red, restore. Run the same command the agent runs and the gate runs, so they cannot disagree. Exceptions go on the offending line with a reason, an expiry date, and a human's approval.

## Keep the rule table

Keep a table in the project's agent instruction file that pairs each rule with what enforces it. When the operator corrects you, fix the mistake and add the rule. If the rule was already there and nothing enforces it, that's a repeat, so fix it at the highest level in the same change. Drop a rule once its mistake can't happen.

**Reply:** each class with its evidence (commits, stage caught), the level you picked, why a higher level didn't work, and the proof that each new check fails on the past mistake.
