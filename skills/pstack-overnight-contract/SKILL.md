---
name: pstack-overnight-contract
description: "Decide whether a task is ready to run unattended, and write the handoff that lets it: four preconditions that must hold, and a contract with the goal, a checkable finish condition, the permissions granted and an escape hatch. Use for /pstack-overnight-contract, before 'going to bed, keep going', or when the Autonomous run playbook starts."
disable-model-invocation: true
---

# Overnight contract

An agent you trust to verify its own work is an agent you can leave alone with a hard task. What makes that safe is not hope. It is a checkable finish condition, an isolated workspace, and a decision log you audit in the morning. A loop you don't trust just produces unchecked work faster, and the mess compounds with every iteration.

## 1. Check the four preconditions

Make a loop autonomous only after all four hold for this task type. For each, name the evidence; "I think so" is a fail.

1. **Done by hand first.** This task, or one of the same type, has been done once by hand or watched from start to finish, so you know what good looks like. Evidence: the earlier branch, run or thread.
2. **The agent has your tools and signals.** Everything you would use to judge the work is available to the agent without you: the verification skill for the surface it touches, the test runner, the job waiters, the logs, the doctor. Evidence: each command, run once in this session or in the referenced earlier run.
3. **Every stage proves its work and can stop the line.** Each step ends in a check that can fail (tests named before the work, a doctor result, scores against an oracle), and a failed check stops the loop instead of being worked around. Evidence: each check has been seen to fail at least once, on a broken variant or a real past mistake. A check never seen red is not a check.
4. **Repeated failures are in structure.** Records of earlier runs of this task type have been read, and each failure class seen twice became a tool, lint, test or skill (the rule table of **pstack-correct**). Evidence: the rule-table rows or the commits.

If a precondition fails, tell the user which one and what evidence is missing before they leave. The default is to run the loop while they watch. If they choose to run it unattended anyway, record that choice as the first row of the decision log.

## 2. Write the contract

The handoff has four parts. It doesn't need to be long:

```text
goal: migrate every caller to the new parser, on a fresh branch off <base>.
done: <command> lists zero old callers; the named parser tests pass in a test record at the head; the old API is deleted.
permissions: commit and push the work branch without asking. No merge, no deploy, no force-push.
escape hatch: if the predicate has not moved in <N> iterations, stop and write up why.
```

- **Goal.** In the user's words, restated back once.
- **Done.** A predicate every iteration can run: commands and their expected results. A duration is not a finish condition. "Work on this for four hours" gives the agent nothing to check, and the user wakes up to four hours of motion instead of a result.
- **Permissions.** What the run may do without asking, which pre-answers the questions it would otherwise block on. Everything the Autonomy section of **pstack-poteto-mode** reserves (merge, deploy, deleting data, force-push, messages outside the run, unnamed budget) stays reserved overnight unless the contract names it.
- **Escape hatch.** When to stop at a genuine dead end and write up why. It beats a night of creative goal reinterpretation.

The run works on its own branch and worktree, created the way the project creates them, so it cannot collide with anything else open. Server jobs it starts are its own, and it cleans them up by their IDs.

Save the contract in the work's artifact directory, and make it the evidence of the decision log's first row (**pstack-show-me-your-work**).

## 3. Run

The Autonomous run playbook in **pstack-poteto-mode** executes the contract. Each iteration is one change, one check and one log row. A change that didn't help is discarded. A plateau means pivot, not stop, and the finish condition never relaxes to declare victory. The run wakes on job completion with a long heartbeat as a fallback, never by polling.

To stop a run on purpose, use the Pause safely playbook. "Keep going" never triggers a pause.

## 4. The morning audit

The run ends with the audit in **pstack-show-me-your-work**: the log checked against the run's record, a reviewer from another model family, and an Attention section. The user reads that section first, then the rows it points at. They audit decisions; they don't re-read the night.

**Reply (before the run):** each precondition with its evidence or the missing piece, the contract as agreed, and the workspace the run will use.
