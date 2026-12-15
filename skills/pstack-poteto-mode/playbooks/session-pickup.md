### Session pickup

**You own the resume point. Read the prior trail, don't redo it.**

1. **Locate the prior trail.** In order: a resume note or `decisions.tsv` in the work's artifact directory; the work branch on `origin` and its commits; a Paseo agent's timeline (`mcp_paseo_get_agent_activity` / `mcp__paseo__get_agent_activity`, or `paseo logs <id>`); a Codex session rollout under `${CODEX_HOME:-~/.codex}/sessions/` or `archived_sessions/` matching this workspace's `cwd`; a Gemini / Antigravity `transcript.jsonl` for this conversation; a Claude Code transcript under `~/.claude/projects/<workspace-slug>/`, this workspace's folder only. Read the last messages and the decision points first. Parse a long transcript in a subagent and keep only the reduced timeline here (**principle-guard-the-context-window**).
2. **Reconstruct the operational state.** The branch and worktree, what already landed (`git log`, `git diff` against the base), test records and deploy receipts for those commits, the open todos, the decisions made. The prior trail is authoritative input. Resist the urge to re-derive it.
3. **Diff done against pending.** Compare what shipped against what was planned, name the resume point, and do not re-run the prior repro or redo completed work. A "let me verify from scratch" pass treats an authoritative trail as untrustworthy.
4. **Route the remaining work** to the matching playbook and pick the verdict: continue the execution, ship a finished recommendation, ratify or override a prior conclusion, or write a postmortem of a failed run. The pickup ends here; the routed playbook owns the rest.
5. **Verify the inherited claims** against the original goal on the real artifact (**principle-prove-it-works**). A passing prior self-report is not proof; a test record, a receipt or a Run ID is.

**Reply:** where the prior agent stopped, what you inherited and what you redid (ideally nothing), the resume point, and the outcome.
