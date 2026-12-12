"""The Antigravity ACP PreToolUse contract, served by the same rules as the Claude Code guard.

Why this file exists, and why it cannot share `protocol.py`:

  Claude Code    blocks with exit 2 and the reasons on stderr.
  ACP runtime    blocks ONLY with a JSON object on stdout; exit 2, a crash and a silent exit 0 all let the
                 command run, with no error anywhere (verified against agy 1.5.16, 2026-11-23). Pointing a
                 Claude-shaped guard at ACP therefore produces a guard that runs, reports nothing and blocks
                 nothing -- the failure mode this module exists to avoid.

Where the configuration lives:

  ACP loads hooks only from `~/.gemini/config/hooks.json`; `<workspace>/.agents/hooks.json` never fires
  (also true of `agy -p`, so it is agy's folder-trust gate rather than an ACP limitation). One global
  registration therefore has to serve every project, and the per-project scope stays in the project: this
  module walks up from the event's `cwd` to the nearest `.claude/hooks/bash_guard.py` (following a linked
  git worktree's `.git` pointer back to its main checkout when needed) and runs that checkout's own guard.
  A project that has no wrapper is not guarded, exactly as under Claude Code.

Response policy:

  Refused  -> {"decision": "deny", "reason": ...} on stdout.
  Allowed  -> nothing on stdout, exit 0. Deliberately NOT {"decision": "allow"}: that value auto-approves the
              tool call and would disable Antigravity's own permission prompts for every command the guard
              happens not to refuse. Staying silent leaves the normal permission flow untouched.
  Error    -> deny, with the traceback as the reason. A guard whose own bug fails open is indistinguishable
              from no guard at all, and under ACP nothing would report that it broke.
"""

import json
import signal
import sys
import traceback

from . import discover
from .discover import WRAPPER, _worktree_main_root, find_wrapper, load_wrapper

READ_TIMEOUT = 8  # seconds; a hook that hangs on stdin would hang the session
SHELL_TOOL = "run_command"
HEADER = "Blocked by the shared agent guard (keep the session responsive):"
FOOTER = "Explicit user request only: add `# guard:allow <reason>` to the command."
# ACP's own async threshold. Observed in this machine's agy transcripts: `WaitMsBeforeAsync` always
# arrives as a digit *string* ('10000' x10910, '5000' x3477, '500' x286, ...) and `IsDaemon` as
# 'true'/'false', never as a JSON number or bool -- hence the string handling below.
BACKGROUND_WAIT_MS = 500

# Re-exported so anything importing these from `acp` keeps working; `discover` is the single source.
__all__ = ["WRAPPER", "_worktree_main_root", "find_wrapper", "load_wrapper", "run_hook"]


def read_event():
    """The ACP hook event, or None when stdin carries nothing usable."""
    signal.alarm(READ_TIMEOUT)
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError, ValueError):
        return None
    finally:
        signal.alarm(0)
    return data if isinstance(data, dict) else None


def _background(args):
    """True when the caller explicitly detached the command, ACP's equivalent of `run_in_background`.

    Two signals, both explicit: `IsDaemon` says the call is a daemon, and a `WaitMsBeforeAsync` at or
    below `BACKGROUND_WAIT_MS` says the runtime stops waiting almost immediately, which is the caller
    saying it does not want the output. A larger wait is the runtime's default and means the opposite, so
    it stays foreground. Anything unparseable is foreground: the stricter reading.
    """
    daemon = args.get("IsDaemon")
    if daemon is True or (isinstance(daemon, str) and daemon.strip().lower() == "true"):
        return True
    wait = args.get("WaitMsBeforeAsync")
    if isinstance(wait, bool) or wait is None:  # `bool` is an `int`, and True is not 1 ms
        return False
    if isinstance(wait, str):
        try:
            wait = float(wait.strip())
        except ValueError:
            return False
    if not isinstance(wait, (int, float)):
        return False
    return 0 <= wait <= BACKGROUND_WAIT_MS


def to_tool_input(event):
    """The ACP tool call as the Claude-shaped `tool_input` the shared rules expect.

    `CommandLine` is the shell text. `run_in_background` is recovered from the two explicit signals above,
    so a detached call is waived from the foreground-only rules (`timeout`, `polling_loop`,
    `filesystem_scan`) exactly as under Claude Code, while the hard rules (`pytest`, `worktree_add`,
    `dev_machine_build`, `remote_commit`) still refuse it -- for those the load or the process violation
    is the problem, not the waiting. ACP has no per-call tool timeout, so the `timeout` key stays absent
    and that part of the timeout rule simply does not fire.
    """
    args = ((event.get("toolCall") or {}).get("args")) or {}
    return {"command": args.get("CommandLine") or "", "run_in_background": _background(args)}


def event_cwd(event):
    """The directory the agent runs its commands in; `workspacePaths` is the fallback ACP also provides."""
    cwd = event.get("cwd")
    if cwd:
        return cwd
    paths = event.get("workspacePaths") or []
    return paths[0] if paths else ""


def problems(event):
    """Every reason this call is refused, in report order; empty means it proceeds."""
    from . import protocol

    start = event_cwd(event)
    wrapper = discover.find_wrapper(start)
    if wrapper is None:
        return []
    module = discover.load_wrapper(wrapper)
    config = getattr(module, "CONFIG", None)
    if not config:
        return []
    tool_input = to_tool_input(event)
    # `in_project` re-checks the checkout's own `project_match`, so a wrapper found by walking up still
    # declines paths it does not claim (a sibling repo nested under a guarded directory, for example).
    # The scope test has to use the path the wrapper was found from, not CLAUDE_PROJECT_DIR: that variable
    # is unset under agy, and when it is set it may name a different checkout than this call's cwd.
    if not protocol.in_project({"cwd": start}, config, prefer_cwd=True):
        return []
    return protocol.evaluate_module(module, tool_input, config)


def deny(reasons):
    """Refuse the call. The reason is one string: ACP shows it to the user and hands it back to the model."""
    body = "\n".join([HEADER] + [f"- {item}" for item in reasons] + [FOOTER])
    print(json.dumps({"decision": "deny", "reason": body}))
    return 0


def run_hook():
    """Entry point for the global `~/.gemini/config/hooks.json` registration."""
    try:
        event = read_event()
        if event is None:
            return 0
        if event.get("hookEventName") not in (None, "PreToolUse"):
            return 0
        if ((event.get("toolCall") or {}).get("name")) != SHELL_TOOL:
            return 0
        found = problems(event)
    except Exception:  # noqa: BLE001 - a broken guard must block, not disappear
        return deny([f"guard raised an exception, refusing the call until it is fixed:\n{traceback.format_exc()}"])
    if not found:
        return 0
    return deny(found)
