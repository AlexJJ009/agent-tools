# Agent Tools

WSL-local toolkit for user-level `pstack-*` and learning/writing skills,
managed git worktrees, CI watching, and the stateless PreToolUse Bash guard
(`claude_guard`). [System guides](docs/README.md) describe current interfaces;
[architecture decisions](docs/decisions/README.md) explain adopted boundaries.

## Setup

From the repository checkout on WSL, install for the current Unix user:

```bash
./scripts/install.sh
./scripts/install.sh --check
```

Include `--claude-code existing` (or `latest`) to also write the Claude Code
context view and rules link:

```bash
./scripts/install.sh --claude-code existing
./scripts/install.sh --claude-code existing --check
```

`install.sh` installs Agent Tools only: the software copy under
`~/.local/lib/agent-tools`, the four launchers in `~/.local/bin/`
(`agent-wt`, `ci-watch`, `claude-bash-guard`, `acp-bash-guard`), the
`~/.local/lib/claude_guard` compatibility symlink, and all 20 shipped skills
into `~/.agents/skills/` (plus `~/.claude/skills/` when `~/.claude` exists or
`--claude-code` is enabled, and `${CODEX_HOME:-~/.codex}/skills/manage-worktrees`
when Codex home exists). Codex and cc-switch machine setup are separate scripts
you run on purpose (`scripts/setup/codex.sh`, `scripts/setup/cc-switch.sh`; each
has `--help`); see [ADR 0015](docs/decisions/0015-split-install-from-machine-setup.md).

Native Win11 Codex App setup uses `scripts/install-win11.ps1` from Windows
PowerShell. Read [installation](docs/INSTALLATION.md) for install/data roots,
backup behavior, and options. Stateful workflow and learning runtimes remain
retired; see [ADR 0012](docs/decisions/0012-retire-workflow-runtime.md).

## Components

| Component | Source and entry points | Guide |
|---|---|---|
| Stateless Bash guard | `claude_guard/`, `bin/claude-bash-guard`, `bin/acp-bash-guard` | [ADR 0012](docs/decisions/0012-retire-workflow-runtime.md) |
| `pstack-*` skills (13) | `skills/pstack-*/` | [Installation](docs/INSTALLATION.md) |
| Learning and writing skills (6) | `skills/{academic-writing,teaching-reconstruction,retrieval-practice,teaching-dag-builder,learning-artifact-compiler,task-routing}/`, `shared/writing/` | [Learning skills](docs/LEARNING_WORKFLOW.md) |
| Managed worktrees | `bin/agent-wt`, `skills/manage-worktrees/` | [Worktrees](docs/GIT_WORKTREE_AND_AGENT_WT_GUIDE.md) |
| CI watcher | `bin/ci-watch` | [ci-watch](docs/CI_WATCH.md) |
| Claude Code adapter | `adapters/claude/`, `scripts/install_claude.py`, `scripts/install_skills.py` | [Claude adapter](docs/CLAUDE_CODE_ADAPTER.md) |
| Workspace launcher | `bin/codex-here` | [Remote control](docs/CODEX_REMOTE_CONTROL.md) |

Software installs under `~/.local/lib/agent-tools`; logs stay under
`~/.local/share/agent-tools`. Reinstallation removes obsolete managed software,
backs up locally modified plain directories to `~/.agent-tools-backups/`, and
keeps unrelated files. [CONTRIBUTING.md](CONTRIBUTING.md) defines repository
checks and [AGENTS.md](AGENTS.md) records project constraints.

Network proxy configurations are maintained in the separate `win11-v2rayn`
and `server-proxy-config` repositories.
