# Self-check a task set

A user proves a task set's grader works before trusting its scores: the reference answers must score full marks, the empty answers must score zero, and neither may call a paid model.

## Sub-features

- `selfcheck-reference` scores the reference answers at full marks.
- `selfcheck-empty` scores the empty answers at zero, not as errors.
- `selfcheck-no-model` makes no paid model call.
- `selfcheck-compare` matches the last accepted release's reference scores on the same task set.

## How to get to it (user POV)

- Run `gradectl self-check <TASK_SET>`.
- Follow the hint `gradectl submit` prints for a task set that has never been self-checked.

## Driving it with gradectl

Preconditions:

- The baseline preconditions hold.
- The feature map index records `BASELINE_JOB`, the reference job of the last accepted release on `demo-arith@3`.

- **Self-check.** Run `gradectl self-check demo-arith@3 --label verify-$VERIFY_ID --json`. Exit code `0`, and stdout lists two job IDs, `reference` and `empty`. Record both.
- **Reference passes.** Run `gradectl results <REFERENCE_JOB> --json`. Every task has `score: 1.0`, and `errored` is `0`.
- **Empty fails cleanly.** Run `gradectl results <EMPTY_JOB> --json`. Every task has `score: 0.0`, and `errored` is `0`. A task that errored instead of scoring zero is a failure: its grader did not run.
- **No paid model call.** `gradectl status <JOB_ID> --json` shows `model_calls: 0` for both jobs.
- **Matches the last release.** Run `gradectl compare <BASELINE_JOB> <REFERENCE_JOB> --json`. No task's score differs. Any change in the denominator or the effective config is reported, not ignored.

## Gotchas

- An empty job that scores `0` because every task errored looks like a pass in the aggregate. Check `errored`.
- Self-check jobs are ordinary jobs: they appear in `gradectl jobs` and count toward quotas.
- `compare` across different task-set versions reports differences that are not regressions. Compare the same pinned version.
