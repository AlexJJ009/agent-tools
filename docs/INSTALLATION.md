# Agent Tools Installation

Agent Tools is installed locally on WSL for the current Unix user (WSL installs
never touch `/mnt/c` Windows profiles). Component guides explain their own
behavior; this guide covers `scripts/install.sh` and the optional `cc-switch`
setup script.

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

## Optional Machine Setup (`scripts/setup/cc-switch.sh`)

`install.sh` does not modify `cc-switch` or Codex configuration (see
[ADR 0015](decisions/0015-split-install-from-machine-setup.md)). Run
`scripts/setup/cc-switch.sh` explicitly when configuring `cc-switch` on WSL:

```bash
./scripts/setup/cc-switch.sh
./scripts/setup/cc-switch.sh --help
```

By default, `scripts/setup/cc-switch.sh` runs three steps in order:

1. **Update `cc-switch-cli`** (skip with `--no-update`): downloads and runs the
   latest `cc-switch-cli` GitHub release installer. Proxy probing for the
   release download defaults to `--update-proxy auto` (probe candidate ports
   from `--proxy-ports` / `CODEX_PROXY_PORTS`, or use `--proxy-url` /
   `CODEX_PROXY_URL`, falling back to a direct download; use `always` or
   `never` to require or disable the proxy).
2. **Normalize Codex provider templates** (skip with `--no-templates`): opens
   `${CC_SWITCH_DB_PATH:-~/.cc-switch/cc-switch.db}` and updates every
   `providers` row where `app_type = 'codex'` to set top-level defaults
   (`service_tier`, `model_context_window`, `model_auto_compact_token_limit`,
   `model_auto_compact_token_limit_scope`), keep `supports_websockets = true` on
   all `[model_providers.*]` tables, and ensure `requires_openai_auth = true`
   (removing `env_key`) on the target provider table (`custom` by default,
   override via `CODEX_MODEL_PROVIDER_ID`).
3. **Sync the active Codex provider to `~/.codex/config.toml`** (skip with
   `--no-sync` or `SYNC_CC_SWITCH_CODEX_CURRENT=0`): reads the active provider
   via `cc-switch provider current -a codex`, runs
   `cc-switch provider switch -a codex <id>`, and re-applies provider
   auth/WebSocket normalization to `${CODEX_HOME:-~/.codex}/config.toml`.

| Flag | Effect |
|---|---|
| `--no-update` | Skip downloading/updating `cc-switch-cli`. |
| `--no-templates` | Skip normalizing `~/.cc-switch/cc-switch.db` Codex provider templates. |
| `--no-sync` | Skip syncing the current `cc-switch` Codex provider to `~/.codex/config.toml`. |
| `--update-proxy MODE` | Release download proxy mode: `auto` (default), `always`, or `never`. |
| `--proxy-url URL` | Explicit proxy URL for the release download. |
| `--proxy-ports LIST` | Space-separated local proxy ports to probe (default `"7897 7890 7891 10809 10808 8080"`). |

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
