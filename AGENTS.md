# Project Constraints

Use `docs/README.md` for current system docs and decisions.

- `agent-tools` is a **WSL-local** toolkit. Keep installation scoped to the
  local user profile: `~/.local/lib/agent-tools` symlinks directly to the git
  checkout, launchers and `~/.local/lib/claude_guard` link through it, and
  `adapters/claude/install.py` writes `~/.claude/rules/agent-tools.md` directly
  without mutating the checkout. WSL installs must never copy skills or mutate
  Codex config under `/mnt/c`.

- Automatic Codex and Claude Code memory is disabled by the user's decision.
  Do not enable it during installation or provider switching. Maintain project
  rules in project instructions/docs and unfinished work in task state, rather
  than generating a separate memory library.

- Machine proxy configuration belongs to `win11-v2rayn` and
  `server-proxy-config` (ADR 0011). This repository does not maintain machine
  proxy configuration or a Codex proxy wrapper; `scripts/setup/cc-switch.sh`
  only probes candidate proxy ports (or uses `CODEX_PROXY_URL` /
  `CODEX_PROXY_PORTS`) when downloading `cc-switch-cli` releases.

- Keep Agent Tools hooks stateless (ADR 0012). The PreToolUse Bash guard
  (`claude_guard/`, `bin/claude-bash-guard`, `bin/acp-bash-guard`) holds no
  global project list or database; project rules live declaratively in each
  project's `.claude/hooks/bash_guard.py`.

- All 20 shipped skills (13 `pstack-*`, `manage-worktrees`, and 6 learning and
  writing skills) are symlinked from `~/.local/lib/agent-tools/skills/` by
  `scripts/install_skills.py`.

- Optional `cc-switch` setup (`scripts/setup/cc-switch.sh`) preserves
  `supports_websockets = true` across `[model_providers.*]` tables and
  `requires_openai_auth = true` (removing `env_key`) on the target provider
  (`custom` by default) when normalizing `~/.cc-switch/cc-switch.db` Codex
  provider templates and syncing the active provider to
  `${CODEX_HOME:-~/.codex}/config.toml`.
