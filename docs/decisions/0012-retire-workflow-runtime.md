# Retire stateful workflow runtimes; keep stateless Bash guard and user-level skills

Date: 2026-12-11 (updated from 2026-10-25)

Status: Accepted

## Context and Problem Statement

Earlier iterations of Agent Tools maintained stateful task, work-report, and learning runtimes backed by per-event Claude/Codex hooks (`agent_workflow`, `learning_workflow`, `shared/materials.py`, and `~/.local/share/agent-tools/tasks.sqlite3`) alongside cross-server/fleet deployment machinery (`codex_target_guard.py`, `codex_fleet_guard.py`, `setup/host.sh`, `bootstrap_autodl_ai_tools.sh`, `pack.sh`) and project-local Codex eval skills (`build-eval`, `hillclimb`).

Usage showed two distinct outcomes:

1. Stateful workflow and learning runtimes added per-turn latency and unmaintained state without matching how work is actually run. Planning, orchestration, and verification moved to lightweight, user-level `pstack-*` skills.
2. Agent Tools is now used exclusively as a **WSL-local** toolkit rather than deployed to remote Aliyun/OVH/AutoDL servers, while projects on WSL share a real need for a **stateless** PreToolUse command safety guard (`claude_guard`) that blocks runaway local/dev-box load, polling loops, whole-filesystem scans, bare `git worktree add`, and project-specific command hazards across both Claude Code and Antigravity ACP.

## Decision Outcome

Stateful workflow/learning runtimes remain retired, and cross-server/fleet/eval machinery is removed:

- No stateful task database, material ledger, work-report timer, or learning-routing hooks exist in Agent Tools.
- Cross-server/fleet target guards (`codex_target_guard.py`, `codex_fleet_guard.py`), `pack.sh`, `setup/host.sh`, `bootstrap_autodl_ai_tools.sh`, the SHA-256 `manage-worktrees` baseline installer, and legacy `.agents/skills/{build-eval,hillclimb}` are removed.

Agent Tools ships and maintains the following WSL-local components:

- **Stateless PreToolUse Bash guard (`claude_guard/`)** with global launchers `bin/claude-bash-guard` (Claude Code) and `bin/acp-bash-guard` (Antigravity ACP), plus a compatibility symlink `~/.local/lib/claude_guard -> ~/.local/lib/agent-tools/claude_guard`. The launchers carry no state and no project list: they walk up from the event's `cwd` (following linked git worktrees) to the checkout's `.claude/hooks/bash_guard.py` and evaluate declarative `CONFIG` rules (`test_runner`, `filesystem_scan`, `timeout.ssh_deadlines`, `worktree_add`, `command_rules`).
- **20 user-level skills (`skills/`)**: the 13 `pstack-*` engineering/orchestration skills, `manage-worktrees`, and the 6 plain learning/writing skills (`academic-writing`, `teaching-reconstruction`, `retrieval-practice`, `teaching-dag-builder`, `learning-artifact-compiler`, `task-routing`). All 20 are linked by `scripts/install_skills.py` into `~/.agents/skills/` and (when `~/.claude` exists or `--claude` is passed) `~/.claude/skills/`, with `manage-worktrees` also linked into `${CODEX_HOME:-~/.codex}/skills/` when Codex home exists.
- **Launchers and adapters**: `bin/agent-wt`, `bin/ci-watch`, `bin/codex-here`, `shared/writing/reader-facing-contract.md`, `adapters/claude/`, and WSL setup helpers (`scripts/setup/codex.sh`, `scripts/setup/cc-switch.sh`).

### Consequences

- Every Bash guard invocation is stateless and scoped strictly to projects that ship `.claude/hooks/bash_guard.py`; projects without a wrapper are untouched.
- Registering `claude-bash-guard` in `~/.claude/settings.json` and `acp-bash-guard` in `~/.gemini/config/hooks.json` stays an explicit user/harness choice; `adapters/claude/install.py` continues to manage context, skill links, and `autoMemoryEnabled = false` without mutating user hooks.
- Reinstalling `scripts/install.sh` is idempotent on WSL: byte-identical plain skill directories are replaced with symlinks to the install root, while locally modified plain directories or pre-existing `~/.local/lib/claude_guard` copies are backed up under `~/.agent-tools-backups/`.
- Learning sessions keep no persisted route state across sessions; the user restates context when resuming.
