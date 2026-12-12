# Claude Code adapter (WSL)

The Claude adapter exposes the shipped Agent Tools skills and shared writing
contract through Claude's native context and skill locations. Skill prose and
Agent Core prose remain shared sources; the adapter only creates views. Native
Windows installation is not covered by this Unix adapter.

## Install

Run as the current Unix user on WSL, without sudo. Agent Core should be
available at `~/agent-core`, or select it with `--agent-core-home`. The adapter
links from the software install root, so run `scripts/install.sh` first:

```sh
./scripts/install.sh --claude-code existing   # or: latest
./scripts/install.sh --claude-code existing --check
```

`never` is the default for `--claude-code`; `--no-claude-code` skips this
adapter without removing existing state. `latest` also installs/updates the
official native CLI. Once the install root is populated, the adapter can also
run directly:

```sh
python3 scripts/install_claude.py             # link skills, write context, disable auto-memory
python3 scripts/install_claude.py --install-cli
python3 scripts/install_claude.py --check
python3 scripts/install_claude.py --remove
```

No credentials, permission modes, hooks, Codex settings, or CC Switch settings
are modified.

## What it writes

| Claude entry | Source |
|---|---|
| `~/.claude/CLAUDE.md` | Linked to Agent Core only if missing; existing user `CLAUDE.md` is untouched |
| `~/.claude/rules/agent-tools.md` | Symlink to generated view `~/.local/lib/agent-tools/claude/context.md` |
| `~/.claude/skills/<name>` | Symlinks to `~/.local/lib/agent-tools/skills/<name>` for all 20 shipped skills (13 `pstack-*`, `manage-worktrees`, and 6 learning/writing skills) |
| `~/.claude/settings.json` | Sets `autoMemoryEnabled = false`; preserves all existing keys and hooks |

The context view imports Agent Core through native `@` syntax when
`~/.claude/CLAUDE.md` does not directly point at Agent Core, and links the
shared writing contract at
`~/.local/lib/agent-tools/shared/writing/reader-facing-contract.md`.

Unrelated Claude skills, agents, plugins, and project configs are preserved. If
a managed skill path in `~/.claude/skills/` is an existing plain directory,
`scripts/install_skills.py` replaces it with a symlink when byte-identical to
the shipped copy, or moves it to `~/.agent-tools-backups/<name>-<ts>` first when
locally modified. A foreign symlink pointing outside owned roots is preserved
and reported as drift by `--check`.

`--remove` unlinks the managed skills and rule and deletes the generated
`context.md`. It leaves `settings.json` and `~/.claude/CLAUDE.md` unchanged.

## Hooks boundary

This adapter writes no hooks into `~/.claude/settings.json` and preserves any
hooks already configured there (see [ADR 0012](decisions/0012-retire-workflow-runtime.md)).
The stateless PreToolUse Bash guard launcher (`~/.local/bin/claude-bash-guard`)
is installed separately by `scripts/install.sh` for opt-in registration in
`~/.claude/settings.json`.

## Verification

```sh
python3 scripts/run_regression_tests.py claude-adapter
claude doctor
```

Temporary-profile unit tests verify disk state and idempotence; native session
loading still requires checking an actual Claude Code session.

Official references: [memory and imports](https://code.claude.com/docs/en/memory),
[skills](https://code.claude.com/docs/en/skills), and
[CLI installation](https://code.claude.com/docs/en/setup).
