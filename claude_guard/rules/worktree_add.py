"""Block a bare `git worktree add`, which skips the project's own setup (claim, `agent-wt doctor`,
artifact-root creation) that the dedicated creation tools run around it.

Only an actual `git worktree add` invocation is blocked: `git worktree list` / `remove` / `prune`, and a mention
inside `echo`/`grep`/a comment, are not runs — `without_data_strings` blanks a quoted argument unless it is a
command string handed to ssh/`sh -c`, so `echo "git worktree add"` is not seen as a command.

Config (`config["worktree_add"]`):
  True or a dict - enables the rule (off when the key is absent, matching the other rules)
  error          - (dict form) the blocking reason reported to the model
"""

import re

from ..parse import QUOTING, executable_text, strip_comments, without_data_strings

DEFAULT_ERROR = (
    "bare `git worktree add` blocked: use `bin/new-worktree.sh <branch> <base> <task-id>` (dev root) "
    "or `agent-wt create <branch> --base <ref> --task <id>`"
)

_SEGMENT = re.compile(r"[;|&\n]|\$\(|`")
_ADD = re.compile(r"(?<![\w./-])git\s+worktree\s+add\b")


def runs_worktree_add(command):
    """True when a segment of the command actually runs `git worktree add`."""
    text = without_data_strings(executable_text(command))
    text = strip_comments(text)
    for segment in _SEGMENT.split(text):
        words = segment.split()
        if not words or words[0].strip("'\"(") in QUOTING:
            continue
        if _ADD.search(segment):
            return True
    return False


def check(command, config):
    """The blocking reason, or an empty list. Takes the raw command: it expands heredocs itself."""
    options = config.get("worktree_add")
    if not options:
        return []
    error = options.get("error", DEFAULT_ERROR) if isinstance(options, dict) else DEFAULT_ERROR
    if runs_worktree_add(command):
        return [error]
    return []
