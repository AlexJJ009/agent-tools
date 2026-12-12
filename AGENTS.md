# Project Constraints

Use `docs/README.md` for current system docs and decisions.

- `agent-tools` is a **WSL-local** toolkit (plus the native Win11 helper
  `scripts/install-win11.ps1`). Do not reintroduce remote server bootstraps,
  portable tarballs (`pack.sh`), cross-server fleet/target guards, or host
  `fail2ban` scripts.

- Automatic Codex and Claude Code memory is disabled by the user's decision.
  Do not enable it during installation or provider switching. Maintain project
  rules in project instructions/docs and unfinished work in task state, rather
  than generating a separate memory library.

- Machine proxy configuration belongs to `win11-v2rayn` and
  `server-proxy-config` (ADR 0011). Do not reintroduce the retired Win11 relay,
  reverse SSH dependency or BWG/OVH selector stack into Agent Tools. The WSL2
  Codex proxy wrapper remains maintained here.

- Stateful workflow, work-report, and learning runtimes remain retired
  (ADR 0012). Keep no task database or stateful session hooks. The stateless
  PreToolUse Bash guard (`claude_guard/`, `bin/claude-bash-guard`,
  `bin/acp-bash-guard`) is maintained here; project rules live declaratively in
  each project's `.claude/hooks/bash_guard.py`, not inside global launchers.

- All 20 shipped skills (13 `pstack-*`, `manage-worktrees`, and 6 learning and
  writing skills) are linked from `~/.local/lib/agent-tools/skills/` by
  `scripts/install_skills.py`. Do not add per-skill copy/SHA-baseline
  installers.

- The Codex proxy wrapper is a WSL2-only workaround for this machine topology:
  WSL2 Codex reaches the Windows v2rayN HTTP proxy while the default TUN/fake-IP
  path is unstable. Do not hard-code `127.0.0.1:7897` as a universal default;
  probe the current host's proxy port first, or set `CODEX_PROXY_URL` /
  `CODEX_PROXY_PORTS` explicitly. See `docs/CODEX_WSL2_PROXY.md`.

- Codex default config should include `stream_idle_timeout_ms = 1800000` and
  `stream_max_retries = 20` to tolerate long compression pauses and transient
  streaming disconnects. It should also use the `custom` model provider with
  `supports_websockets = true`, `requires_openai_auth = true`, and
  `base_url = "https://chatgpt.com/backend-api/codex"`. All generated Codex and
  cc-switch provider configurations must keep WebSocket transport enabled.
  These stream/provider defaults are independent of the approval reviewer; do
  not overwrite an existing `approvals_reviewer` value unless the user
  explicitly asks for approval-mode changes. See
  `docs/CODEX_AUTOREVIEW_DEFAULT.md`.

- Native Win11 Codex App installs use the local custom bearer-token mode, not
  the Linux/WSL `auth.OPENAI_API_KEY` provider mode and not the official
  subscription backend. Keep history in the stable `custom` bucket. Win11
  `CODEX_HOME`, `USERPROFILE`, and the CC Switch DB must resolve to the same
  native Windows profile; `scripts/install-win11.ps1` verifies this before
  writing. WSL installs must never copy skills or mutate Codex config under
  `/mnt/c`.
