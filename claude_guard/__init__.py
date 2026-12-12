r"""Reusable PreToolUse Bash guard for Claude Code sessions: keep the session responsive.

A project's `.claude/hooks/bash_guard.py` is a wrapper that calls `run_hook(CONFIG)` with its own config; the
rules live here. Rules are off unless the config asks for them, so a new project starts from the wrapper,
names the checkout in `project_match`, and keeps the sections it wants:

    CONFIG = {
        "project_match": "/my-repo",          # substring of CLAUDE_PROJECT_DIR or the event's cwd
        "test_runner": {"block": ["pytest"], "block_via_ssh": True, "error": "..."},
        "filesystem_scan": {"roots": {"/", "/home"}, "max_depth": 4},
        "timeout": {"foreground_limit": 300, "sleep_limit": 60, "ssh_deadlines": {"phai-ssh": 100}},
        "worktree_add": {"error": "..."},     # or `True` for the default error; absent key disables it
        "command_rules": [                    # declarative project rules (scope: "command" | "remote")
            {"target": r"areal-ssh\b", "scope": "remote", "pattern": r"git\s+(?:commit|push)\b", "error": "..."},
        ],
    }

The rules below are the ones extracted from the phai-relay guard, with the rationale that produced them:

    Foreground commands are blocked (exit 2, reason on stderr) when they:
      1. sleep 60 s or longer (polling): use a background waiter and the completion notification;
      2. poll in an until/while loop with sleep;
      3. set a tool timeout above 300000 ms, or can run longer than 290 s by their own limits (inner `timeout`,
         `phai-ssh --deadline`, a `for` retry loop of iterations x `timeout`);
      4. scan a whole filesystem (find/grep -r/rg/du/tree/ls -R on /, /data_storage, /root, /home, /mnt, ...),
         also through `cd <root>` or `VAR=<root>`; find/du limited to depth <= 4 are allowed.
      5. run pytest in WSL or on the ailab dev machine, in the foreground or the background: WSL is not a test
         machine, and the dev machine (6 cores, 14 GiB) cannot survive a full suite either (user, 2026-11-16; a
         direct pytest on the dev machine pushed load to 130 and blocked SSH for an hour).
         Tests run only through Rjob (`phai-wait suite`). pytest inside a phai-ssh command is also blocked.
      6. run a bare `git worktree add`, in the foreground or the background, where `worktree_add` is configured:
         it skips the project's own claim and `agent-wt doctor` step. `git worktree list`/`remove`/`prune` and a
         mention inside `echo`/a comment are not runs.
    The guard acts only in phai-relay checkouts (the main one and _worktrees/phai-relay);
    it is registered once in ~/.claude/settings.json so every checkout gets it.
    Rules 1-4 are allowed with run_in_background. Only text the shell runs is checked: a heredoc body fed to a
    shell (`bash -s <<EOF`) or written and then run in the same command is foreground work, and a local script
    piped into a shell (`phai-ssh 'bash -s' < f.sh`) is read; a heredoc that only carries data
    (`cat > prompt.md <<'EOF'`) and words inside arguments (`echo "... timeout N ..."`) are not commands.
    A command that passes but whose own limits exceed the tool timeout (default 120 s) gets the tool timeout
    raised to that limit + 10 s through `updatedInput`, so the tool does not silently move it to the background.
    Escape hatch for an explicit user request: add `# guard:allow <reason>` to the command.

Two global entry points apply these rules, and both find the project the same way -- by walking up from
the event's cwd to the nearest wrapper (`discover`), so one registration serves every checkout:
`~/.local/bin/claude-bash-guard` (Claude Code, `protocol.run_global_hook`) and
`~/.local/bin/acp-bash-guard` (Antigravity ACP, `acp.run_hook`). A project with no wrapper is unguarded.
Running a wrapper directly with `run_hook(CONFIG)` still works unchanged.

Module map: `parse` (what the shell actually runs), `rules/` (one module per rule category),
`protocol` (stdin event, exit codes, `updatedInput`), `discover` (which wrapper owns a directory),
`acp` (the ACP dialect, which blocks only with JSON on stdout).
"""

from .protocol import problems, raise_timeout, run_global_hook, run_hook

__all__ = ["run_hook", "run_global_hook", "problems", "raise_timeout"]
