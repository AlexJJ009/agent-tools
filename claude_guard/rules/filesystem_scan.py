"""Block a command that walks a whole filesystem root.

`find /`, `grep -r … /data_storage`, `du -sh /mnt` and friends take minutes and return nothing the session
needs; the exact path almost always exists. A root is also reached through `cd <root>` or `VAR=<root>`, so the
segments are followed, including the command string quoted for ssh. `find`/`du` bounded to a shallow depth are
fast enough to allow.

Config (`config["filesystem_scan"]`):
  roots     - absolute paths whose full walk is refused
  max_depth - a bounded `-maxdepth`/`-d` at or below this is allowed
"""

import re
import shlex

from ..parse import QUOTING, expand_vars, root_token, strip_comments

DEFAULT_MAX_DEPTH = 4
HERE = {".", "./", "*", "./*", ".[!.]*"}
SCANNERS = {"find", "grep", "egrep", "rg", "du", "tree", "ls"}
SEARCHERS = {"grep", "egrep", "rg"}
_RECURSIVE = re.compile(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive")
_LS_RECURSIVE = re.compile(r"-[a-zA-Z]*R[a-zA-Z]*")
# `pkill -f '…'` / `echo '…'` only name a command line; their quoted argument is not a path to walk.
_QUOTING_ARG = re.compile(r"\b(pkill|pgrep|echo|printf)((?:\s+-\S+)*)\s+(\"[^\"]*\"|'[^']*')")
_SEGMENT = re.compile(r"[;|&\n]|\$\(|`")


def operands(name, args):
    """Non-option arguments; for grep/rg the first one is the pattern unless -e/-f gave it."""
    rest, skip, pattern_given = [], False, False
    for a in args:
        if skip:
            skip = False
            continue
        if a in {"-e", "-f", "--regexp", "--file", "-g", "--glob", "-t", "--type", "--include", "--exclude"}:
            skip, pattern_given = True, pattern_given or a in {"-e", "-f", "--regexp", "--file"}
            continue
        if a.startswith("-"):
            continue
        rest.append(a)
    if name in SEARCHERS and not pattern_given:
        rest = rest[1:]
    return rest


def scan(command, roots, max_depth=DEFAULT_MAX_DEPTH, depth=0):
    """Return the scanning command if any segment walks a filesystem root (also via `cd <root>`)."""
    cwd = None
    command = strip_comments(command)
    command = _QUOTING_ARG.sub(r"\1\2", command)
    for segment in _SEGMENT.split(expand_vars(command)):
        try:
            words = shlex.split(segment)
        except ValueError:  # unbalanced quotes, e.g. the start of `ssh host '...`
            words = segment.split()
        if words and words[0].strip("'\"(") in QUOTING:
            continue
        for inner in (w for w in words if depth < 3 and re.search(r"\s", w.strip())):  # the command quoted for ssh
            hit = scan(inner, roots, max_depth, depth + 1)
            if hit:
                return hit
        words = [w.strip("'\"()\\") for w in words]
        if "cd" in words[:-1]:
            cwd = root_token(words[words.index("cd") + 1])
            continue
        for i, word in enumerate(words):
            name = word.rsplit("/", 1)[-1]
            if name not in SCANNERS:
                continue
            args = words[i + 1:]
            candidates = operands(name, args) if name in SEARCHERS else args
            found = [a for a in candidates if root_token(a) in roots]
            if cwd in roots:
                paths = operands(name, args)
                if any(p in HERE for p in paths) or (not paths and name in SEARCHERS | {"du", "find"}):
                    found.append(cwd)
            if not found:
                break
            if found == [cwd]:  # only the working directory is scanned
                recursive = name in {"rg", "du", "find", "tree"} or any(_RECURSIVE.fullmatch(a) for a in args)
                bounded = re.search(r"-maxdepth\s+(\d+)|\bdu\b.*\s-[a-zA-Z]*d\s*(\d+)", segment)
                if recursive and not (bounded and int(bounded.group(1) or bounded.group(2)) <= max_depth):
                    return f"cd {cwd}; {name} ..."
                break
            if name == "find":
                limit = re.search(r"-maxdepth\s+(\d+)", segment)
                paths = []
                for a in args:
                    if a.startswith("-") or a in {"!", "("}:
                        break
                    paths.append(a)
                if any(root_token(p) in roots for p in paths) and not (limit and int(limit.group(1)) <= max_depth):
                    return f"find {' '.join(paths)}"
            elif name in {"grep", "egrep"}:
                if any(_RECURSIVE.fullmatch(a) for a in args):
                    return f"grep -r ... {found[0]}"
            elif name == "ls":
                if any(_LS_RECURSIVE.fullmatch(a) for a in args):
                    return f"ls -R {found[0]}"
            else:
                return f"{name} {found[0]}"
            break
    return None


def check(text, config):
    """The blocking reason, or an empty list. Takes text already expanded by `parse.executable_text`."""
    options = config.get("filesystem_scan") or {}
    roots = options.get("roots")
    if not roots:
        return []
    hit = scan(text, roots, options.get("max_depth", DEFAULT_MAX_DEPTH))
    if hit:
        return [f"whole-filesystem scan `{hit}`: use the exact path, or run_in_background if a scan is really needed"]
    return []
