"""Block a test runner started from a Bash call, locally or over ssh.

The machine a session runs on is rarely the machine tests belong on: a full suite there starves the session
(on the phai-relay dev machine a direct pytest pushed load to 130 and blocked SSH for an hour). Segments that
only mention the runner's name (`grep pytest`, `echo`, `git log`) are not runs and stay allowed.

Config (`config["test_runner"]`):
  block         - runner names to block (default: pytest, py.test)
  block_via_ssh - also read the command string handed to ssh/phai-ssh (default: True)
  error         - the blocking reason reported to the model
"""

import re

from ..parse import QUOTING, executable_text, strip_comments, without_data_strings

DEFAULT_BLOCK = ("pytest", "py.test")
DEFAULT_ERROR = "test runner blocked: this machine is not a test machine"
# A segment led by one of these reads or prints a command line instead of running one.
NOT_RUNNERS = {"grep", "egrep", "rg", "cat", "git", "less", "head", "tail", "sed", "awk", "ls", "find", "wc"}

_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=\S*")
_SEGMENT = re.compile(r"[;|&\n]|\$\(|`")
_cache = {}


def runner_pattern(names):
    """`pytest`, `./.venv/bin/pytest`, `py.test` — but not `mypytest` or `pytest-cov`."""
    key = tuple(names)
    if key not in _cache:
        alternatives = "|".join(re.escape(n) for n in key)
        _cache[key] = re.compile(r"(?<![\w./-])(?:\S*/)?(?:" + alternatives + r")\b(?![\w.-])")
    return _cache[key]


def runs_tests(command, options):
    """True when a segment of the command actually starts one of the blocked runners."""
    names = options.get("block", DEFAULT_BLOCK)
    if not names:
        return False
    pattern = runner_pattern(names)
    text = without_data_strings(executable_text(command), keep_ssh=options.get("block_via_ssh", True))
    text = strip_comments(text)
    for segment in _SEGMENT.split(text):
        words = segment.split()
        while words and _ASSIGNMENT.fullmatch(words[0]):
            words = words[1:]
        if not words or words[0].rsplit("/", 1)[-1] in NOT_RUNNERS | QUOTING:
            continue
        if pattern.search(" ".join(words)):
            return True
    return False


def check(command, config):
    """The blocking reason, or an empty list. Takes the raw command: it expands heredocs itself."""
    options = config.get("test_runner") or {}
    if runs_tests(command, options):
        return [options.get("error", DEFAULT_ERROR)]
    return []
