# Agent Tools Installation

Agent Tools is installed locally on WSL for the current Unix user (native Win11
Codex App setup lives in `scripts/install-win11.ps1`). Component guides explain
their own behavior; this guide covers `scripts/install.sh` and the optional
machine setup scripts.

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
   verifies `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, and Agent Core skill
   links, invoking Agent Core's installer only when links are missing and no
   conflicts exist.
6. **Legacy `~/.local/share/agent-tools` cleanup**: Agent Tools no longer uses a
   separate data directory. If `~/.local/share/agent-tools` exists during
   install, an empty directory (or one containing only an empty `logs/`
   subdirectory) is removed, and any non-empty directory is moved to
   `~/.agent-tools-backups/agent-tools-share-<ts>`.

`scripts/install.sh --check` is read-only and exits `1` if the install-root
symlink drifts, any managed launcher / `claude_guard` / skill link or optional
Claude rule file drifts, or `~/.local/share/agent-tools` still exists.

## Optional Machine Setup Scripts

`install.sh` does not modify Codex or cc-switch configuration (see
[ADR 0015](decisions/0015-split-install-from-machine-setup.md)). Run these
explicitly when configuring Codex or cc-switch on WSL:

| Script | Does | Skip with |
|---|---|---|
| `scripts/setup/cc-switch.sh` | updates `cc-switch-cli`, normalizes Codex provider templates, applies the current Codex provider to `config.toml` | `--no-update`, `--no-templates`, `--no-sync` |
| `scripts/setup/codex.sh` | patches Codex `config.toml` defaults and features, scans project configs under `--root`, installs the WSL2 proxy wrapper and `codex-here`, starts remote control | `--no-config`, `--no-project-hooks`, `--no-here`, `--no-remote-control`, `--proxy-wrapper never` |

When using cc-switch, run `cc-switch.sh` before `codex.sh` so the managed Codex
defaults land on top of the synced provider template:

```bash
./scripts/setup/cc-switch.sh
./scripts/setup/codex.sh --root ~/projects --max-depth 3
```

For WSL2 Codex remote control through a Windows v2rayN HTTP proxy, let
`codex.sh` probe common proxy ports or pass `--proxy-url` explicitly (see
[CODEX_WSL2_PROXY.md](CODEX_WSL2_PROXY.md)):

```bash
CODEX_PROXY_PORTS="7897 7890 7891 10809 10808 8080" \
  ./scripts/setup/codex.sh --root ~/projects --proxy-wrapper auto
```

`setup/codex.sh` patches `~/.codex/config.toml` with AutoReview defaults
(`approval_policy`, `sandbox_mode`, `approvals_reviewer`), model and reasoning
defaults, streaming resilience (`stream_idle_timeout_ms = 1800000`,
`stream_max_retries = 20`, `supports_websockets = true`), and `[features]`
(`fast_mode`, `hooks`, `memories = false`, `goals`, `terminal_resize_reflow`,
`remote_control`). Individual values can be overridden with environment
variables (`CODEX_APPROVAL_POLICY`, `CODEX_SANDBOX_MODE`,
`CODEX_APPROVALS_REVIEWER`, `CODEX_MODEL`, `CODEX_MODEL_REASONING_EFFORT`,
`CODEX_SERVICE_TIER`, `CODEX_STREAM_IDLE_TIMEOUT_MS`,
`CODEX_STREAM_MAX_RETRIES`, `CODEX_MODEL_PROVIDER_ID`,
`CODEX_FEATURE_*`). See [CODEX_AUTOREVIEW_DEFAULT.md](CODEX_AUTOREVIEW_DEFAULT.md)
and [CODEX_REMOTE_CONTROL.md](CODEX_REMOTE_CONTROL.md).

## Stateless Bash Guard Registration

`install.sh` installs `~/.local/bin/claude-bash-guard` and
`~/.local/bin/acp-bash-guard` on `PATH`, but leaves global hook registration to
the user:

- **Claude Code**: register `~/.local/bin/claude-bash-guard` as a `PreToolUse`
  `Bash` hook in `~/.claude/settings.json`.
- **Antigravity ACP**: register `~/.local/bin/acp-bash-guard` as a `PreToolUse`
  hook in `~/.gemini/config/hooks.json`.

Both launchers are stateless and project-scoped: they walk up from the event's
`cwd` (following linked git worktrees back to the main checkout) to
`.claude/hooks/bash_guard.py`. Projects without that wrapper are unguarded.

## Native Win11 Codex App

WSL installs never touch `/mnt/c` Windows profiles. From native Windows
PowerShell:

```powershell
scripts\install-win11.ps1
```

This checks that `USERPROFILE`, `CODEX_HOME`, and the CC Switch database belong
to the same native Windows profile, copies `skills\manage-worktrees` and
`bin\agent-wt.ps1`, installs
`C:\AppsExternal\automation\_diagnostics\restart-codex-manual-remote.ps1`, and
disables Codex App remote auto-connect (`-NoCodexManualRemoteConnect` skips the
remote-connect helper).
