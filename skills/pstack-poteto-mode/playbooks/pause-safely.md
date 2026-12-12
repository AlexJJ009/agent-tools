### Pause safely

**You own a clean stop. Leave a checkpoint a cold-start agent can resume from.** This runs only when asked. On "keep going", "going to bed, keep going", or "don't stop", do not pause.

1. **Stop at a safe boundary.** Finish the current atomic step or back out of it. Start nothing new. Cancel the delegates and subagents you started (`mcp__paseo__cancel_agent` for a Paseo agent). A server job that is already running (a test run, a deploy) is left to finish; record its waiter command so the next session can pick up its result.
2. **Take no irreversible action to pause.** No merge, no deploy, no push of the main branch.
3. **Make the work durable.** Commit uncommitted edits as one clear `wip:` commit on the current work branch and push the branch, so nothing is lost if the machine goes away. If the tree is broken, say so in the commit body in one line. Never commit to the main branch, and respect the project's rules about trees that a running job is reading.
4. **Write the resume note** to the work's artifact directory as the project defines it (`RESUME.md`), not the repository and not `/tmp`. Capture the goal, what you were doing, progress and what is verified (with record paths), current state, running jobs and their waiters, next steps, key files, and gotchas. If a `decisions.tsv` trail exists, point at it instead of duplicating it.

**Reply:** where you are in the loop, what is on disk and what was only in your head (paths, no diff dumps), the commits you made and whether the tree is clean, running jobs, and the first action on resume. This is a pause, not a final report.
