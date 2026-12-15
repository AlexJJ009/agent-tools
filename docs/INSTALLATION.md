# Agent Tools Installation

Agent Tools is installed locally on WSL for the current Unix user (WSL installs
never touch `/mnt/c` Windows profiles). Component guides explain their own
behavior; this guide covers `scripts/install.sh`.

## Install on WSL

From the repository checkout:

```bash
./scripts/install.sh
./scripts/install.sh --check
```

To also install and verify `~/.claude/rules/agent-tools.md` and Claude skill links:

```bash
./scripts/install.sh --claude-code existing
./scripts/install.sh --claude-code existing --check
```

### What `scripts/install.sh` manages

1. **Install root symlink**: symlinks `~/.local/lib/agent-tools` (override with
   `--install-dir` or `AGENT_TOOLS_INSTALL_ROOT`; must be an absolute path)
   directly to the repository checkout. Any pre-existing plain directory at the
   install root is moved to `~/.agent-tools-backups/agent-tools-<ts>` before
   linking. Installing never copies files or writes inside the checkout.
2. **Launchers on `PATH` (`~/.local/bin/`)**:
   - `agent-wt` -> `~/.local/lib/agent-tools/bin/agent-wt` (skipped by `--no-agent-wt`)
   - `ci-watch` -> `~/.local/lib/agent-tools/bin/ci-watch` (skipped by `--no-agent-wt`)
   - `claude-bash-guard` -> `~/.local/lib/agent-tools/bin/claude-bash-guard`
   - `acp-bash-guard` -> `~/.local/lib/agent-tools/bin/acp-bash-guard`
   - `acp-paseo-guard` -> `~/.local/lib/agent-tools/bin/acp-paseo-guard`
   - `codex-bash-guard` -> `~/.local/lib/agent-tools/bin/codex-bash-guard`
   A managed PATH block for `~/.local/bin` is added to `~/.profile` and existing
   `~/.bashrc` / `~/.zshrc` files.
3. **Legacy `claude_guard` import path**:
   - `~/.local/lib/claude_guard` -> `~/.local/lib/agent-tools/claude_guard`
   so existing project wrappers that `sys.path.insert(0, os.path.expanduser("~/.local/lib"))`
   resolve directly to the linked engine. Any pre-existing plain directory or
   file at a managed launcher or `~/.local/lib/claude_guard` is backed up to
   `~/.agent-tools-backups/<name>-<ts>` before linking.
4. **User-level skills (20 total)** via `scripts/install_skills.py` (skipped by
   `--no-learning-skills`):
   - All 20 shipped skills (13 `pstack-*`, `manage-worktrees`, and 6 learning
     and writing skills) are linked into `~/.agents/skills/<name>`.
   - When `~/.claude` exists (or `--claude-code` / `--claude` is passed), all 20
     skills are also linked into `~/.claude/skills/<name>`.
   - When `${CODEX_HOME:-~/.codex}` exists, `manage-worktrees` is also linked
     into `${CODEX_HOME:-~/.codex}/skills/manage-worktrees`.
   - Existing symlinks owned by Agent Tools (including `~/.agents/skills/* -> ~/.claude/skills/*`)
     are repointed to the install root.
   - Existing plain directories at a managed skill path are replaced with a
     symlink if their regular files match the shipped skill byte-for-byte;
     locally modified directories are moved to `~/.agent-tools-backups/<name>-<ts>`
     first, then replaced with the symlink. Foreign symlinks pointing outside
     owned roots are preserved.
5. **Agent Core check** (skipped by `--no-agent-core`): if
   `~/agent-core/scripts/install.sh` exists (override via `AGENT_CORE_HOME`),
   verifies `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` links, invoking
   Agent Core's installer only when links are missing and no conflicts exist.
6. **Legacy `~/.local/share/agent-tools` cleanup**: Agent Tools no longer uses a
   separate data directory. If `~/.local/share/agent-tools` exists during
   install, an empty directory (or one containing only an empty `logs/`
   subdirectory) is removed, and any non-empty directory is moved to
   `~/.agent-tools-backups/agent-tools-share-<ts>`.

`scripts/install.sh --check` is read-only and exits `1` if the install-root
symlink drifts, any managed launcher / `claude_guard` / skill link or optional
Claude rule file drifts, or `~/.local/share/agent-tools` still exists.

`scripts/install.sh` does not modify `cc-switch` or Codex provider
configuration; `cc-switch` 5.13+ manages its own updates, backups, and common
config snippets natively via `cc-switch update` and `cc-switch config` (see
[ADR 0012](decisions/0012-retire-workflow-runtime.md) and
[ADR 0015](decisions/0015-split-install-from-machine-setup.md)).

## Stateless Guard Registration

`install.sh` installs `~/.local/bin/claude-bash-guard`,
`~/.local/bin/acp-bash-guard`, `~/.local/bin/acp-paseo-guard`, and
`~/.local/bin/codex-bash-guard` on `PATH`, but leaves global hook registration
to the user:

- **Claude Code**: register `~/.local/bin/claude-bash-guard` as a `PreToolUse`
  `Bash` hook in `~/.claude/settings.json`.
- **Antigravity ACP**: register `~/.local/bin/acp-bash-guard` (`run_command`)
  and `~/.local/bin/acp-paseo-guard` (`mcp_paseo_(create_agent|update_agent|create_schedule|update_schedule)|swarm|run_command`;
  pass `--block-claude` in a separate toggleable entry to retire all Claude
  dispatches) as `PreToolUse` hooks in `~/.gemini/config/hooks.json`.
- **Codex CLI**: register `~/.local/bin/codex-bash-guard` (`PreToolUse`,
  `matcher: "Bash"`) and `~/.local/bin/codex-bash-guard --session-start`
  (`SessionStart`, `matcher: "startup|resume"`) in `~/.codex/hooks.json`, then
  approve them once in Codex via `/hooks`.

The Bash launchers walk up from the event's `cwd` (following linked git
worktrees back to the main checkout) to `.claude/hooks/bash_guard.py`; projects
without that wrapper are unguarded for shell responsiveness rules.
`codex-bash-guard --session-start` walks the same path for `AGENTS.local.md` so
Codex sessions receive the machine-local project instructions alongside
`AGENTS.md`. `acp-paseo-guard` enforces Gemini-orchestrated Paseo model and
reasoning-effort rules across all directories.
