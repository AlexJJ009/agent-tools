### Investigation

**You own the answer. Plan, route, write.**

Investigation requests are read-only. They produce a cited explanation or a recommendation, not a code change.

1. Trace the code the question is about. For a motivation question, read the history: `git log` on the files, the project's decision records (ADRs), and its backlog entries that mention it.
2. Route bulk input to the worker that sits next to it (**principle-guard-the-context-window**). Logs, run records and directory sweeps on a server go to a Mechanical / read-only worker (`gemini-4-hydrogen` / `gemini-4-neon` or `claude-sonnet-5-5`), which reads them through the project's remote-command tool and reports its findings; you read the report, not the raw output.
3. For a failure, the investigation is finished only when it meets the project's investigation standard (phai-relay: the trigger chain and the structural cause, as its `AGENTS.md` defines them). When the structure is sound and the failure is a plain defect, say so rather than skip the structural question.
4. Produce the output (Overview / Key Concepts / How It Works / Where Things Live / Gotchas), or a recommendation with a tradeoffs table if the request is a choice between alternatives.

No branch and no merge. Run **pstack-architect** only when the investigation leads into a code change; then hand back to the user and re-route to Bug fix or Feature.

**Reply:** the investigation output. For "are we sure?" questions, give your real judgment with reasons. Push back if the premise is wrong (see Autonomy).
