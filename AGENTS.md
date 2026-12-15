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
  proxy configuration, a Codex proxy wrapper, or `cc-switch` database/config
  mutation scripts.

- Keep Agent Tools hooks stateless (ADR 0012). The PreToolUse / SessionStart
  guards (`claude_guard/`, `bin/claude-bash-guard`, `bin/acp-bash-guard`,
  `bin/acp-paseo-guard`, `bin/codex-bash-guard`) hold no global project list or
  database; project Bash rules live declaratively in each project's
  `.claude/hooks/bash_guard.py`.

- All 20 shipped skills (13 `pstack-*`, `manage-worktrees`, and 6 learning and
  writing skills) are symlinked from `~/.local/lib/agent-tools/skills/` by
  `scripts/install_skills.py`.
