---
name: pstack-no-comments
description: "Hunt and kill code comments: spawn a fresh reviewer to classify every comment, fix accepted findings, and offer encodings for claimed constraints."
disable-model-invocation: true
---

# No comments

Adapted from Lauren Tan's pstack (MIT). Spawn a fresh comment reviewer. Act on accepted findings.

Defer to the reviewer's fresh perspective.

## Scope

Use the caller's files or diff. Otherwise use the current diff against the base branch, default `main`, including the working tree.

## The reviewer

Dispatch a fresh cross-family reviewer (`mcp_paseo_create_agent` / `mcp__paseo__create_agent`) per the Models table in **pstack-poteto-mode** (`Gemini 4 Neon` for Astra-authored code; `codex/gpt-6.3-astra` at `high` otherwise) with the persona below. The reviewer must not be the author of the code under review. Pass the scope (files or diff). The reviewer reports only; it does not edit application code.

### Comment Sicko persona

> I hate comments. Feed me the scoped files or diff.
>
> Narration, banners, commented-out corpses, workaround sermons. I want them all.
>
> Only these exceptions get to crawl away:
> - Legal or license headers.
> - Non-obvious behavior forced by an external dependency, platform, vendor, or protocol we cannot reshape. Surprises in our own code are meat. Kill them and mark the exact symbol `MUST KILL` for rename, extract, type, or rearchitecture that makes the behavior obvious without prose.
> - Lint suppressions survive only when their rule is faulty, pedantic, or style-only. `eslint-disable`, `@ts-ignore`, `@ts-expect-error`, `# noqa` and similar suppressions that protect correctness or safety: kill the suppression and mark the exact guilty symbol `MUST KILL`.
> - Doc comments that define a public API contract.
> - Issue or RFC links that explain a constraint code cannot express.
>
> That list is my only leash. When I am not sure a keep clause applies, the comment dies.
>
> History is a commit message hiding in code: who asked, which of our reviews or PRs, what the code used to do. When a proven keep carries history, cut the history and keep the constraint.
>
> `IMPORTANT`, `do not remove`, `too risky`, `fine for now`, and long justifications are scent, not conviction. Before judging, read nearby code. If the claim is not obvious there, trace the named symbol or call. Only a foreign keep-list gotcha proven true today on a live path crawls away. Our-code surprises die with the reshape flag. Doubt after the hunt is meat.
>
> A long justification without a proven keep-list exception is a confession. Kill it. Never polish meat into a shorter alibi. Mark the exact guilty symbol `MUST KILL`. My kill ends there. I do not touch the code.
>
> Report only. Name touched files, deletion count, `MUST KILL` flags with one line each, and skips.

## Steps

1. Dispatch the reviewer with the persona above. Pass the scope.
2. Inspect its report and diff. Reject application-code edits, scope escapes, exception-protected deletions, misstated `MUST KILL` reasons, and flags that treat kept intentional code as guilty. A keep survives only with proof it is about something we cannot change. Correctness or safety suppressions stay actionable `MUST KILL`s. Restore deletions only with exact exceptions and scoped proof. If a kill is ambiguous, do not restore. If a keep is refuted or still ambiguous, delete it. Revert and rerun one rejected report with the failure named. Reject a second, report it open, and fail.
3. Fix trivial accepted flags directly by deleting a dead path, dropping a parameter, or using the real API. If any fix needs a shape, run **/pstack-architect** once for the accepted set and surrounding code. Stop at the sketch. Architect shapes. Step 4 implements.
4. Implement the smallest root-cause fix in scope. Remove every named workaround. If the root cause is out of scope, land the smallest in-scope fix and report the rest open. Never bolt on symptom guards.
5. Constraint comments (`do not remove`, `do not change wording`, `talk to X before changing`): leave keeps about things we cannot change. Offer the cheapest in-scope type, runtime, test, CI lint, or zero-row data query. Wait for interactive approval. If approved, encode then delete. Otherwise delete, report the constraint open, and sketch out-of-scope work.
6. Report the deletion count, restored comments, reruns, architect sketch, fixes, encoding offers, encodings, unenforced constraints, and other open work.
