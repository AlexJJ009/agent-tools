"""Keep foreground Bash calls short: no long sleeps, no polling loops, no self-imposed limit past the budget.

A foreground call the session waits on is dead time, and one that outlives the tool timeout is silently moved
to the background, where its output is lost. Long work belongs in a background job whose completion notifies
the session. The same limits are used twice: to refuse a command that allows itself more than the budget, and
to raise the tool timeout for one that stays inside it (see `protocol.raise_timeout`).

Config (`config["timeout"]`):
  foreground_limit   - seconds a foreground command may allow itself, overhead included
  sleep_limit        - a foreground `sleep` at or above this is refused
  ssh_deadlines      - mapping of SSH wrapper command prefixes to implicit default deadline seconds
                       (e.g. `{"phai-ssh": 100, "areal-ssh": 100, "dj-ssh": 100}`); each matches
                       `<name>(?:-[a-z0-9]+)*\b` with optional `--deadline N` (0 disables implicit limit
                       while explicit `--deadline N` is still checked)
  wait_deadlines     - exact waiter basenames and default seconds (0 disables waiter checks)
  phai_ssh_deadline  - shorthand for `ssh_deadlines={"phai-ssh": N}` (default 100 when neither is set)
"""

import re

from .command_rules import invocations
from ..parse import executable_text, seconds, strip_comments, without_data_strings

DEFAULT_FOREGROUND_LIMIT = 300  # seconds
DEFAULT_SLEEP_LIMIT = 60
DEFAULT_PHAI_SSH_DEADLINE = 100  # ~/.local/bin/phai-ssh default total deadline
TOOL_DEFAULT = 120  # Bash tool timeout when none is given; longer foreground commands are moved to the background
MARGIN = 10  # ssh handshake and process overhead on top of the inner limit

# `timeout N` counts only in command position: line start, after a control operator, an opening quote or
# substitution (`phai-ssh 'timeout 60 cmd'`), a keyword, or a wrapper such as `nice -n 19` / `VAR=x`.
TIMEOUT = re.compile(
    r"(?:^|[;&|(`'\"\n]|\$\(|\b(?:then|do|else|exec|sudo|setsid|nohup|time|env|nice(?:\s+-n\s*-?\d+)?)\s)"
    r"[ \t]*(?:[A-Za-z_]\w*=\S*\s+)*timeout\s+(?:-\S+\s+(?:\S+\s+)?)*?(\d+(?:\.\d+)?)([smhd]?)\b",
    re.M,
)
_SLEEP = re.compile(r"\bsleep\s+(\d+(?:\.\d+)?)([smhd]?)\b")
_LOOP = re.compile(r"\b(until|while)\b")
_FOR_LOOP = re.compile(r"\bfor\s+\w+\s+in\s+([^;\n]*?)\s*;\s*do\b(.*?)\bdone\b", re.S)
_WRAPPER_CACHE = {}
_OUTER_CACHE = {}


def _wrapper_patterns(name):
    if name not in _WRAPPER_CACHE:
        escaped = re.escape(name)
        prefix = r"(?<![\w.-])" + escaped + r"(?:-[a-z0-9]+)*\b(?![\w.-])"
        explicit = re.compile(prefix + r"[^|;&\n]*?\s+--deadline(?:\s+|=)(\d+(?:\.\d+)?)([smhd]?)\b")
        bare = re.compile(prefix + r"(?![^|;&\n]*\s+--deadline(?:\s+|=)\d)")
        _WRAPPER_CACHE[name] = (explicit, bare)
    return _WRAPPER_CACHE[name]


def _outer_limit_pattern(names):
    key = tuple(sorted(names))
    if key not in _OUTER_CACHE:
        parts = [r"timeout\s+\d"]
        for name in key:
            parts.append(re.escape(name) + r"(?:-[a-z0-9]+)*\b(?![\w.-])")
        _OUTER_CACHE[key] = re.compile(r"\s*(?:" + "|".join(parts) + r")")
    return _OUTER_CACHE[key]


def _ssh_deadlines(options):
    if "ssh_deadlines" in options and options["ssh_deadlines"] is not None:
        deadlines = {str(name): secs for name, secs in options["ssh_deadlines"].items()}
        if "phai_ssh_deadline" in options and "phai-ssh" not in deadlines:
            deadlines["phai-ssh"] = options["phai_ssh_deadline"]
        return deadlines
    default = options.get("phai_ssh_deadline", DEFAULT_PHAI_SSH_DEADLINE)
    return {"phai-ssh": default} if default is not None else {}


def _options(config):
    options = config.get("timeout") or {}
    return (
        options.get("foreground_limit", DEFAULT_FOREGROUND_LIMIT),
        options.get("sleep_limit", DEFAULT_SLEEP_LIMIT),
        _ssh_deadlines(options),
    )


def _wait_limit(args, default):
    limit = default
    arguments = iter(args)
    for token in arguments:
        flag, equals, value = token.partition("=")
        if flag not in {"--on", "--every", "--max", "--stall", "--fail-on"}:
            break  # kind and its opaque arguments
        if not equals:
            value = next(arguments, "")
        if flag == "--max":
            limit = float(value) if re.fullmatch(r"[0-9]+", value) else default
    return limit


def foreground_need(command, config):
    """Longest run the command allows itself: inner `timeout`s, ssh wrapper deadlines, `for` retry loops."""
    _, _, ssh_deadlines = _options(config)
    exec_cmd = executable_text(command)
    scanned = without_data_strings(exec_cmd, keep_ssh=True)
    outer = without_data_strings(exec_cmd, keep_ssh=False)
    limits = TIMEOUT.findall(scanned)
    for name, default_secs in ssh_deadlines.items():
        explicit_re, bare_re = _wrapper_patterns(name)
        limits += explicit_re.findall(outer)
        if default_secs and bare_re.search(outer):
            limits.append((str(default_secs), ""))
    need = max((seconds(v, u) for v, u in limits), default=0)
    waiters = (config.get("timeout") or {}).get("wait_deadlines", {"phai-wait": 14400, "areal-wait": 14400}) or {}
    if waiters:
        for name, args in invocations(exec_cmd):
            if name in waiters:
                need = max(need, _wait_limit(args, waiters[name]))
    if _outer_limit_pattern(ssh_deadlines.keys() | waiters.keys()).match(outer):  # an outer limit bounds any loop inside
        return need
    for items, body in _FOR_LOOP.findall(scanned):
        count = re.search(r"\$\(seq\s+(?:\d+\s+)?(\d+)\)", items)
        count = int(count.group(1)) if count else len(items.split())
        inner = TIMEOUT.findall(body)
        need = max(need, count * max((seconds(v, u) for v, u in inner), default=0))
    return need


def check(text, config, tool_input=None):
    """Blocking reasons, in the order they are reported. Takes text already expanded by `executable_text`."""
    foreground_limit, sleep_limit, _ = _options(config)
    tool_input = tool_input or {}
    found = []
    # Only what the shell runs counts as a wait, the same text `test_runner` and `worktree_add` scan.
    # Verified false positives this removes: `pgrep -af "sleep 100000"` and `grep -E "while.*sleep" f`
    # name a command line instead of running one, and `# until … sleep …` is a comment.
    scanned = strip_comments(without_data_strings(text, keep_ssh=True))
    for value, unit in _SLEEP.findall(scanned):
        if seconds(value, unit) >= sleep_limit:
            found.append(
                f"foreground `sleep {value}{unit}`: wait with a background job and its completion notification"
            )
            break
    if _LOOP.search(scanned) and re.search(r"\bsleep\b", scanned):
        found.append("foreground until/while polling loop: run the waiter with run_in_background")
    need = foreground_need(text, config) + MARGIN
    if need > foreground_limit:
        found.append(
            f"foreground command can run {need - MARGIN:g}s (inner timeout, ssh/wait deadline or retry loop) > "
            f"{foreground_limit - MARGIN}s: lower it or run_in_background"
        )
    if (tool_input.get("timeout") or 0) > foreground_limit * 1000:
        found.append(
            f"tool timeout {tool_input['timeout']} ms > {foreground_limit * 1000}: "
            "use run_in_background for long work"
        )
    return found
