# Submit a job and read its scores

A user submits a grading job for a pinned task set, waits for it to finish, reads back per-task and aggregate scores, and can cancel a job that is still queued.

## Sub-features

- `submit-wait` submits a job and waits for a terminal state.
- `submit-results` reads per-task scores and the aggregate with its denominator.
- `submit-cancel` cancels a queued job and leaves no worker attached.
- `submit-unknown-set` rejects an unknown task set before anything is queued.

## How to get to it (user POV)

- Run `gradectl submit <TASK_SET> --answers <ANSWER_SET>`, then `gradectl wait <JOB_ID>`.
- Run `gradectl submit ... --wait` to submit and wait in one call.
- Run `gradectl cancel <JOB_ID>` on a queued or running job.

## Driving it with gradectl

Preconditions:

- The baseline preconditions hold.
- `gradectl doctor --json` ran in this session and reported the expected release.

- **Submit.** Run `gradectl submit demo-arith@3 --answers reference --label verify-$VERIFY_ID --json`. Exit code `0`, and stdout has a `job_id` and `state: "queued"`. Record the job ID.
- **Wait.** Run `gradectl wait <JOB_ID> --timeout 600 --json`. Exit code `0`, and `state` is `succeeded`.
- **Read back.** Run `gradectl results <JOB_ID> --json`. `tasks` has 5 entries, each with `score: 1.0`. `aggregate.mean` is `1.0`, `aggregate.denominator` is `5`, and `errored` is `0`.
- **Submit-and-wait entry.** Run `gradectl submit demo-arith@3 --answers reference --label verify-$VERIFY_ID --wait --json`. Exit code `0`, the final state is `succeeded`, and `gradectl results` on the new job ID reads back the same scores as above.
- **Cancel.** Run `gradectl submit demo-arith@3 --answers reference --label verify-$VERIFY_ID --hold --json` so the job stays queued, then `gradectl cancel <JOB_ID> --json`. Exit code `0`, and `gradectl status <JOB_ID> --json` shows `state: "cancelled"` and `worker: null`.
- **Unknown task set.** Run `gradectl submit no-such-set@1 --answers reference --label verify-$VERIFY_ID --json`. Exit code `2`, stderr names `no-such-set@1`, and `gradectl jobs --label verify-$VERIFY_ID --json` lists no job for it.

## Gotchas

- `submit` returning `queued` proves nothing about grading. Always read back with `results`.
- A moving tag (`demo-arith@latest`) can change between two runs of the same journey. Pin the version.
- Errored tasks are excluded from `aggregate.mean`. A mean of `1.0` over a denominator of `3` is a failure for a 5-task set.
- `wait` exits `0` on any terminal state, including `failed`. Assert on `state`, not on the exit code alone.
- Cancel by the recorded job ID only. `gradectl cancel --label` cancels every job with that label, including another run's if labels collide.
