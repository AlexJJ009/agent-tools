# gradectl verification map

> Example of the shape only. `gradectl` is fictional. A real map takes every command and expected output from a real run on the real target.

This directory is the maintained source for verifying the user-facing behavior of gradectl, a CLI that submits grading jobs to a shared grading service and reads back their scores. Read the index before driving, then use the matching feature file as the recipe.

## Baseline preconditions

- `gradectl --version` prints the client version under test.
- `gradectl doctor --json` exits `0` and reports `server.release` equal to the release under test, `auth` as `ok`, and every worker pool as `healthy`.
- The task set `demo-arith@3` (a pinned version) exists on the server with 5 tasks, a `reference` answer set and an `empty` answer set.
- `VERIFY_ID` is set to a fresh value for this run. Every job this run submits carries `--label verify-$VERIFY_ID`.
- `BASELINE_JOB` is the reference job of the last accepted release on `demo-arith@3`: job `j-20261102-0417`. Update it when a release is accepted.
- Evidence goes to `$ARTIFACTS/verify-gradectl/$VERIFY_ID/`.
- Never cancel, retry or read a job this run did not submit.

## Driving conventions

- Start every recipe from the baseline state unless its preconditions say otherwise.
- Use `--json` for every assertion. The human-readable output is for people and changes without notice.
- Treat every command as literal. Keep quoted names, versions and flags unchanged.
- Wait with `gradectl wait <JOB_ID> --timeout 600`, never a fixed sleep.
- Record each job ID as it is printed. Read-back and cleanup use these IDs.

## Proof and skip reporting

- CLI proof includes the command, stdout, stderr and exit code, saved under the evidence directory.
- A submitted job is proven by a read-only second view, `gradectl results <JOB_ID> --json` after the job ends, not by the submit output.
- A score is reported with its denominator, its count of errored or skipped tasks, and the job's effective config.
- Record the feature ID and entry point used with every artifact.
- Report an unreachable path with the attempted command and the unmet precondition.
- Do not report a skipped entry point as verified through a different path.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses exactly four H2 sections in this order.

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with <harness>` starts with `Preconditions:` and uses labeled bullets that pair each user action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

Keep implementation details out of the map. Name only user paths, stable handles, required state, commands, and observable proof.

## Features

- [Submit a job and read its scores](./submit-job.md) covers submission, waiting, read-back, cancellation, and rejection of an unknown task set.
- [Self-check a task set](./self-check.md) covers the reference and empty answer sets and the comparison with the last accepted release.
