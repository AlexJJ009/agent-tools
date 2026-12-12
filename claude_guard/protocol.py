"""The Claude Code PreToolUse contract: read the event from stdin, answer with an exit code.

  0 with no output  - the call proceeds unchanged;
  0 with an `updatedInput` object on stdout - the call proceeds with that input (used to raise the tool timeout
    so a command that stays inside the budget is not silently moved to the background);
  2 with the reasons on stderr - the call is refused and the reasons go back to the model.

The hook is registered once per project in ~/.claude/settings.json and runs for every Bash call of that
session, so it checks `project_match` itself and stays out of the way everywhere else.
"""

import json
import os
import signal
import sys
import traceback

from . import discover
from .rules import command_rules, filesystem_scan, test_runner, timeout, worktree_add
from .parse import executable_text

ALLOW_MARKER = "# guard:allow"
HEADER = "Blocked by .claude/hooks/bash_guard.py (keep the session responsive):"
FOOTER = f"Explicit user request only: add `{ALLOW_MARKER} <reason>` to the command."
READ_TIMEOUT = 8  # seconds; a hook that hangs on stdin would hang the session


def problems(tool_input, config):
    """Every reason this Bash call is refused, in report order; empty means it proceeds."""
    command = tool_input.get("command") or ""
    if ALLOW_MARKER in command:
        return []
    # A test run is refused even in the background: the load is what hurts, not the waiting.
    found = test_runner.check(command, config)
    if found:
        return found
    # A bare `git worktree add` is refused even in the background: it is a process violation, not a load one.
    found = worktree_add.check(command, config)
    if found:
        return found
    # Project-specific declarative command rules (load / safety invariants) apply in foreground and background.
    found = command_rules.check(command, config)
    if found:
        return found
    if tool_input.get("run_in_background"):
        return []
    text = executable_text(command)
    return timeout.check(text, config, tool_input) + filesystem_scan.check(text, config)


def evaluate_module(module, tool_input, config):
    """Run a loaded project wrapper module: custom `problems(tool_input)` if defined, else `CONFIG` rules."""
    local = getattr(module, "problems", None)
    if callable(local) and local is not problems:
        return local(tool_input)
    return problems(tool_input, config)


def raise_timeout(tool_input, config):
    """Raise the tool timeout to cover the command's own limits, so the tool does not move it to the background."""
    command = tool_input.get("command") or ""
    if tool_input.get("run_in_background") or ALLOW_MARKER in command:
        return 0
    need = timeout.foreground_need(command, config) + timeout.MARGIN
    if need * 1000 <= (tool_input.get("timeout") or timeout.TOOL_DEFAULT * 1000):
        return 0
    updated = dict(tool_input, timeout=int(need * 1000))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}))
    return 0


def read_event():
    """The hook event, or None when stdin carries nothing usable."""
    signal.alarm(READ_TIMEOUT)
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError):
        return None
    finally:
        signal.alarm(0)
    return data if isinstance(data, dict) else None


def in_project(event, config, prefer_cwd=False):
    """The guard is registered globally; it acts only in the checkout it was configured for.

    `prefer_cwd` reads the event's cwd first. A wrapper invoked directly by its own project registration
    is right to trust `CLAUDE_PROJECT_DIR` (that is the session's project, and the hook belongs to it),
    but a *global* entry point has already resolved this wrapper by walking up from the event's cwd, and
    `CLAUDE_PROJECT_DIR` can name a different checkout -- a session opened in `Areal` running a command in
    a `phai-relay` worktree would otherwise fall out of scope and be left unguarded.
    """
    match = config.get("project_match")
    if not match:
        return True
    if prefer_cwd:
        checkout = event.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or ""
    else:
        checkout = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or ""
    return match in checkout


def _refuse(reasons):
    """Write a refusal in the Claude Code shape and return its exit code."""
    print(HEADER, file=sys.stderr)
    for item in reasons:
        print(f"- {item}", file=sys.stderr)
    print(FOOTER, file=sys.stderr)
    return 2


def run_hook(config, extra_problems=None):
    """Entry point for a project's `.claude/hooks/bash_guard.py`. Returns the hook's exit code.

    Projects with declarative `CONFIG` only need `if __name__ == "__main__": raise SystemExit(run_hook(CONFIG))`.
    Legacy wrappers with custom checks may pass `extra_problems(tool_input) -> list[str]`.
    """
    event = read_event()
    if event is None:
        return 0
    if event.get("tool_name") != "Bash":
        return 0
    if not in_project(event, config):
        return 0
    tool_input = event.get("tool_input") or {}
    found = problems(tool_input, config)
    if callable(extra_problems) and ALLOW_MARKER not in (tool_input.get("command") or ""):
        found = list(extra_problems(tool_input)) + found
    if not found:
        return raise_timeout(tool_input, config)
    return _refuse(found)


def run_global_hook():
    """Entry point for `~/.local/bin/claude-bash-guard`, registered once for every Claude Code session.

    The counterpart of `acp.run_hook`: one registration serves every project, and the per-project scope
    stays in the project. It holds no rules and no project list -- it walks up from the event's cwd to
    that checkout's own `.claude/hooks/bash_guard.py` and applies the rules that wrapper defines, so a
    project with no wrapper is not guarded. `run_hook(config)` is untouched, so a wrapper registered
    directly (the way they all are today) keeps behaving exactly as before.

    Fail-closed once a wrapper matched, mirroring `acp.py`: a guard whose own bug lets the command run is
    indistinguishable from no guard. Before a wrapper matched there is nothing to fail closed about, so a
    path outside every guarded project stays allowed.
    """
    wrapper = None
    try:
        event = read_event()
        if event is None or event.get("tool_name") != "Bash":
            return 0
        start = event.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or ""
        wrapper = discover.find_wrapper(start)
        if wrapper is None:
            return 0
        module = discover.load_wrapper(wrapper)
        config = getattr(module, "CONFIG", None)
        if not config or not in_project({"cwd": start}, config, prefer_cwd=True):
            return 0
        tool_input = event.get("tool_input") or {}
        found = evaluate_module(module, tool_input, config)
        if not found:
            return raise_timeout(tool_input, config)
    except Exception:  # noqa: BLE001 - a broken guard must block, not disappear
        if wrapper is None:
            return 0
        return _refuse([f"guard raised an exception, refusing the call until it is fixed:\n{traceback.format_exc()}"])
    return _refuse(found)
