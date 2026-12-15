"""Find the project guard that owns a directory, and load it.

Both global entry points need this and must agree: `acp.py` (Antigravity, registered once in
`~/.gemini/config/hooks.json`) and `protocol.run_global_hook` (Claude Code, registered once in
`~/.claude/settings.json`). A session's cwd is the only thing either runtime tells us, so the project
scope has to be recovered from the filesystem: walk up to the nearest `.claude/hooks/bash_guard.py`.

Linked worktrees are why this is not a plain upward walk. `phai-relay` ignores `.claude/`, so none of
its 13 worktrees under `projects/Program/_worktrees/phai-relay/<slug>` carries a wrapper, and those
live *outside* the checkout: walking up from one reaches `projects/Program` and then `/` without ever
passing the wrapper. The only route is the worktree's `.git` pointer file, which is why each step of
the walk also tries the main checkout the pointer names.

`AReaL`'s worktrees happen not to need that -- they sit under the workspace root that holds the
wrapper, so the plain walk finds it -- but they do exercise the walk continuing past a `.git` pointer
whose main checkout (`<workspace>/AReaL`) has no wrapper of its own.
"""

import importlib.util
import os
import re

WRAPPER = os.path.join(".claude", "hooks", "bash_guard.py")
LOCAL_INSTRUCTIONS = "AGENTS.local.md"


def _worktree_main_root(path):
    """Main checkout root for a linked git worktree at `path`, or None if `path` is not one.

    Every failure is None rather than an exception: the caller is walking up a path and a malformed or
    unreadable `.git` must not stop it (a crash here would fail-closed on ordinary commands).
    """
    dot_git = os.path.join(path, ".git")
    if not os.path.isfile(dot_git):
        return None
    try:
        with open(dot_git, encoding="utf-8", errors="replace") as handle:
            lines = handle.read(4096).splitlines()
    except OSError:
        return None
    gitdir = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("gitdir:"):
            gitdir = stripped[len("gitdir:"):].strip()
            break
    if not gitdir:
        return None
    try:
        # `os.path.join` keeps an absolute `gitdir:` as-is and resolves a relative one against the
        # worktree, so both spellings git writes are handled by the same line.
        gitdir_path = os.path.realpath(os.path.join(path, gitdir))
        commondir_file = os.path.join(gitdir_path, "commondir")
        if os.path.isfile(commondir_file):
            with open(commondir_file, encoding="utf-8", errors="replace") as handle:
                commondir_raw = handle.read(4096).strip()
            if not commondir_raw:
                return None
            common_git_dir = os.path.realpath(os.path.join(gitdir_path, commondir_raw))
        else:
            common_git_dir = gitdir_path
        if not os.path.isdir(common_git_dir):
            return None
        return os.path.dirname(common_git_dir)
    except (OSError, ValueError):
        return None


def _find_upward(start, relpath):
    """Walk up from `start` (following linked git worktrees back to the main checkout) to find `relpath`."""
    if not start:
        return None
    try:
        path = os.path.realpath(start)
    except (OSError, ValueError):
        return None
    while True:
        candidate = os.path.join(path, relpath)
        if os.path.isfile(candidate):
            return candidate
        main_root = _worktree_main_root(path)
        if main_root:
            main_candidate = os.path.join(main_root, relpath)
            if os.path.isfile(main_candidate):
                return main_candidate
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def find_wrapper(start):
    """The nearest project guard at or above `start`, or None when the path is outside every guarded project."""
    return _find_upward(start, WRAPPER)


def find_local_instructions(start):
    """The nearest `AGENTS.local.md` at or above `start` (or in its linked worktree's main checkout)."""
    return _find_upward(start, LOCAL_INSTRUCTIONS)


def load_wrapper(path):
    """The project's guard module, imported under a name that cannot collide across projects.

    The name is derived from the path rather than `hash()`, which is salted per process and would give the
    same wrapper a different module name on every call.
    """
    name = "project_guard_" + re.sub(r"\W+", "_", path).strip("_")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the project guard at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
