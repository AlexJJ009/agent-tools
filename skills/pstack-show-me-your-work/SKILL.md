---
name: pstack-show-me-your-work
description: "Keep a reviewable decision trail for long-running or unattended work: an append-only TSV log with one row per decision (what, why, evidence, result), audited against the transcript and reviewed by a model from another vendor before hand-back. Use for /pstack-show-me-your-work, autonomous or multi-phase runs, or work a human reviews after stepping away."
disable-model-invocation: true
---

# Show me your work

Keep one canonical log.

## The format

A single TSV file, one row per decision. Cells stay single-line. Evidence is a pointer, not prose.

Start a clean log from `references/decision-log-template.tsv` (the header row). Columns:

- **ts.** ISO 8601 timestamp.
- **phase.** The phase or workstream.
- **decision.** What was chosen or done, one line.
- **why.** The reason in plain words. If a principle drove it, say it plainly, not as a jargon tag.
- **evidence.** A pointer that proves it: commit SHA, branch, `file:line`, a test record or receipt path, a Run or job ID. Never a paragraph.
- **result.** The outcome or predicate state: `tests green`, `reverted`, `scores match`, `INCONCLUSIVE`, `open`.

An example, plain-spoken so a reviewer reads it at a glance:

```
ts	phase	decision	why	evidence	result
2026-11-17T01:02:00Z	frame	counted the callers of the old parser first, 41 in 12 files	wanted the size before starting a long run	commit 3a9f1c2	found 2 callers in generated code to handle separately
2026-11-17T01:40:00Z	harness	recorded the parser output for every fixture before changing anything	so old and new output can be diffed	scripts/snapshot.py, artifacts/baseline/	saved 120 baseline outputs
2026-11-17T03:15:00Z	migrate	moved the config loader to the new parser	smallest unit that removes old callers	commit 7c21e0a, suite record fullsuite-7c21e0a.json	diff empty, suite green
2026-11-17T04:30:00Z	migrate	threw out a worker's batch because its suite record was missing	checked the record instead of trusting its report	branch reset to 7c21e0a	reverted, added the record path to the done block
```

## Logging a row

Write each entry the way you'd tell a teammate what you did: plain words, concrete actions, no abstract jargon.

Use the helper: `/home/alex_mercer/.agents/skills/pstack-show-me-your-work/scripts/log.sh <logfile> <phase> <decision> <why> <evidence> <result>`. It stamps `ts`, writes the header on first use, strips stray tabs and newlines, and prefixes any cell starting with `=`, `+`, `-` or `@` with a single quote. A bare `printf` appending a row works too, but mind those same bytes if cells come from generated or user-supplied text.

Log decision points and checkpoints, not every action: a fork chosen, a unit completed with its verification result, a pivot or revert with its trigger, a blocker surfaced, a gate fixed. For loop runs, one row per iteration. Skip the trivial and self-evident.

A run is one agent conversation, including its later turns and any summary of it. A pickup, a replacement agent, or a new thread starts a new run. When a run adds to a log that already has rows, its first row has phase `start`, and so does its first row after another run's `start` row. So a run that comes back to a log in a later turn first reads the log's last rows to see whether another run wrote since. A `start` row names the `ts` range of the rows before it that this run did not write, and its evidence names this run (its Paseo agent id or session id). Use phase `start` for nothing else.

## Where it lives

The log is a working artifact. Keep it at `decisions.tsv` in the work's artifact directory as the project defines it, out of the repository. Commit it only when the work is ambitious enough that a reviewer needs the trail to trust the result, and the project's rules allow it.

## Rules

- Append-only. A wrong call gets a new row that supersedes it. Never edit or delete history.
- Prefer evidence produced by committed scripts and by the tools' own records over hand-made one-offs (`principles/principle-encode-lessons-in-structure` in **pstack-poteto-mode**).

## Audit the log against the transcript

At the end of the run, before handing back, check that the log told the truth. Read this run's own record: for a Paseo worker, its timeline (`paseo logs <id>`); for Codex, this workspace's session rollout under `${CODEX_HOME:-~/.codex}/sessions/` or `archived_sessions/`; for Gemini / Antigravity, this conversation's `transcript.jsonl`; for Claude Code, the session transcript under `~/.claude/projects/<workspace-slug>/` (this workspace's folder only, never a glob across projects). Walk this run's rows against what actually happened. Each stretch of them begins at one of this run's `start` rows, or at the first row if this run created the log, and ends at the next `start` row of another run.

- Check that every row maps to a real decision or action.
- Check that each row's evidence resolves and shows what the row claims.
- A fork, pivot, or abandoned approach that shaped the work but isn't logged is a gap. Add it.

Correct the log, not the story. The audit never edits or removes a row, even an invented one. When a row records neither a real decision nor a real action, or its claim or evidence is wrong, add a row that supersedes it with what actually happened and a pointer that resolves. This audit does not check rows outside this run's stretches. If this run's own work shows one of them is wrong, supersede it like any wrong call.

## Cross-model review of the trail

Before handing back, have a model from another vendor than the one that did the work read the trail and the run's record: a fresh Gemini 4 Neon worker when `codex/gpt-6.3-astra` did the work, or `codex/gpt-6.3-astra` (`high`) when Gemini (or Claude) did. Self-review is not a substitute. The reviewer flags what the user should pay attention to; it does not redo the work.

- Decisions logged with weak or absent evidence.
- Verification steps skipped, or claimed without proof in the record.
- Choices that look risky in hindsight (premature, scope-creeping, papering over a symptom).
- Gaps the user would otherwise miss on a casual skim.

The reviewer's flags are input. The orchestrator writes the reply. Every reply for a run that produced a trail ends with an "Attention" section. Lead with the reviewer's model on its own line (`reviewed by <model>`), then list each flag, pointing at specific rows or moments. "No flags" is a valid value; the model line is not optional.

## Reviewing the trail

Read top to bottom, follow the evidence pointers, spot-check. `column -s$'\t' -t decisions.tsv` renders it in a terminal.

## Composing this skill

Other skills route their audit trail here instead of inventing one. Reference it by name and let it own the format. Don't restate the columns.
