"""Rule modules. Each exports `check(...) -> list[str]`: the reasons to refuse the call, empty to allow it.

A project turns a rule off by leaving its key out of the config (or emptying `block` / `roots`).
"""

from . import argv_rules, command_rules, filesystem_scan, test_runner, timeout, worktree_add

__all__ = ["argv_rules", "command_rules", "filesystem_scan", "test_runner", "timeout", "worktree_add"]
