"""Declarative project-specific command rules (`config["command_rules"]`).

Projects often need a couple of narrow rules beyond the shared test-runner / timeout / filesystem-scan
checks (for example: no heavy `uv sync` on a shared dev box, or no `git commit`/`git push` inside an
SSH call). Expressing them as data in `CONFIG["command_rules"]` removes custom regex boilerplate and
guarantees every rule shares the same comment/heredoc/quoting hygiene.

Each entry in `config["command_rules"]` is a dict:
  target         - optional regex matched against the outer command surface (data strings & data heredocs
                   stripped, `keep_ssh=False`)
  negate_target  - optional bool (default False); invert the `target` match
  scope          - "command" (default) or "remote"
                   * "command": match `pattern` against full executable command text (`keep_ssh=True`,
                     including executable heredocs, comments stripped)
                   * "remote":  match `pattern` ONLY against remote command payload(s) delivered to the
                     matching SSH invocation — quoted remote args, unquoted remote args, and stdin
                     heredocs fed to the SSH wrapper or a remote shell (`areal-ssh <<'EOF'`,
                     `areal-ssh 'bash -s' <<'EOF'`)
  pattern        - regex that triggers refusal when matched
  error          - blocking reason reported to the model
"""

import re
import shlex

from ..parse import (
    HEREDOC,
    SHELL,
    SSH,
    SSH_VALUE_FLAGS,
    _REDIRECT,
    _owning_segment,
    command_word,
    executable_text,
    reads_stdin_from_ssh,
    strip_comments,
    without_data_strings,
)

DEFAULT_ERROR = "blocked by project command rule"
_REGEX_CACHE = {}
_SENTINEL = re.compile(r"\x00HD(\d+)\x00")
_SHELL_C_FLAG = re.compile(r"^-[a-zA-Z]*c$")
_MAX_EMBEDDED_DEPTH = 3


def _compile(pattern):
    if isinstance(pattern, re.Pattern):
        return pattern
    if pattern not in _REGEX_CACHE:
        _REGEX_CACHE[pattern] = re.compile(pattern)
    return _REGEX_CACHE[pattern]


def _unescape_double_quoted(text):
    """Decode bash double-quote escapes (`\\\"`, `\\\\`, `\\$`, `` \\` ``) so nested quotes parse cleanly."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`':
            out.append(text[i + 1])
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _unquote_word(word):
    if len(word) >= 2 and word[0] == "'" and word[-1] == "'":
        return word[1:-1]
    if len(word) >= 2 and word[0] == '"' and word[-1] == '"':
        return _unescape_double_quoted(word[1:-1])
    return word


def _find_top_level_heredocs(line, open_quote):
    """Locate unquoted `<<` heredoc operators on `line`, updating multi-line `open_quote` state."""
    found = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if open_quote == "'":
            if ch == "'":
                open_quote = ""
            i += 1
        elif open_quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == '"':
                open_quote = ""
                i += 1
            else:
                i += 1
        else:
            if ch == "#" and (i == 0 or line[i - 1] in " \t"):
                break
            if ch in "'\"":
                open_quote = ch
                i += 1
            elif ch == "\\" and i + 1 < n:
                i += 2
            elif ch == "<" and line[i:i + 2] == "<<" and line[i:i + 3] != "<<<":
                m = HEREDOC.match(line, i)
                if m:
                    found.append((m.start(), m.end(), bool(m.group(1)), m.group(2), m.group(3)))
                    i = m.end()
                    continue
                i += 2
            else:
                i += 1
    return found, open_quote


def _segment_ssh_info(segment):
    """Return `(is_ssh, runs_remote_shell)` for the command segment before a `<<` heredoc."""
    try:
        words = shlex.split(segment, posix=False)
    except ValueError:
        return False, False
    kept, skip = [], False
    for word in words:
        if skip:
            skip = False
            continue
        if _REDIRECT.fullmatch(word):
            skip = word[-1] in "<>"
            continue
        kept.append(word)
    cmd = command_word(kept)
    if not cmd:
        return False, False
    base = cmd.rsplit("/", 1)[-1]
    if not SSH.fullmatch(base):
        return False, False
    idx = kept.index(cmd) + 1
    skip_next = False
    positional = []
    for tok in kept[idx:]:
        if skip_next:
            skip_next = False
            continue
        if tok == "--":
            continue
        if tok in SSH_VALUE_FLAGS:
            skip_next = True
            continue
        if tok.startswith("-") and not positional:
            continue
        positional.append(tok)
    if base == "ssh" and positional:
        positional = positional[1:]  # skip destination host
    remote_text = " ".join(_unquote_word(tok) for tok in positional)
    return True, bool(remote_text and SHELL.search(remote_text))


def _prepare_for_remote(command, ssh_heredocs):
    """Strip data heredocs, expand local executable heredocs, and bind SSH heredocs to sentinel tokens."""
    lines = command.split("\n")
    out_lines = []
    open_quote = ""
    idx, total = 0, len(lines)
    while idx < total:
        line = lines[idx]
        heredocs, open_quote = _find_top_level_heredocs(line, open_quote)
        if not heredocs:
            out_lines.append(line)
            idx += 1
            continue
        rewritten = line
        offset = 0
        body_idx = idx + 1
        extra_local = []
        for start, end, strip_tabs, qmark, delim in heredocs:
            close_idx = None
            for scan in range(body_idx, total):
                candidate = lines[scan].lstrip("\t") if strip_tabs else lines[scan]
                if candidate.rstrip(" \t") == delim:
                    close_idx = scan
                    break
            if close_idx is None:
                continue
            body = "\n".join(lines[body_idx:close_idx])
            body_idx = close_idx + 1
            prefix = line[:start]
            seg_prefix, _ = _owning_segment(prefix)
            is_ssh, runs_shell = _segment_ssh_info(seg_prefix)
            if reads_stdin_from_ssh(prefix) or runs_shell:
                sentinel = f"\x00HD{len(ssh_heredocs)}\x00"
                ssh_heredocs[sentinel] = body
                replacement = f" {sentinel} "
            elif is_ssh:
                replacement = " "  # remote command is a non-shell (cat/python3); body is data
            else:
                replacement = " "
                written = re.search(r">\s*(\S+)", line)
                rest_after = "\n".join(lines[body_idx:])
                runs_local = bool(SHELL.search(line)) or (
                    written is not None and written.group(1).strip("'\"") in rest_after
                )
                if runs_local:
                    extra_local.append(_prepare_for_remote(body, ssh_heredocs))
                elif not qmark:
                    subs = "\n".join(re.findall(r"\$\([^)]*\)|`[^`]*`", body))
                    if subs:
                        extra_local.append(subs)
            rewritten = rewritten[:start + offset] + replacement + rewritten[end + offset:]
            offset += len(replacement) - (end - start)
        out_lines.append(rewritten)
        out_lines.extend(extra_local)
        idx = body_idx
    return "\n".join(out_lines)


def _split_segments(text):
    """Split shell text into unquoted command segments, ignoring `#` comments and quoted operators."""
    segments, buf = [], []
    quote, i, n = "", 0, len(text)
    while i < n:
        ch = text[i]
        if quote == "'":
            buf.append(ch)
            if ch == "'":
                quote = ""
            i += 1
        elif quote == '"':
            if ch == "\\" and i + 1 < n:
                buf.append(text[i:i + 2])
                i += 2
            else:
                buf.append(ch)
                if ch == '"':
                    quote = ""
                i += 1
        else:
            if ch == "#" and (i == 0 or text[i - 1] in " \t\n"):
                end = text.find("\n", i)
                i = n if end < 0 else end
                continue
            if ch in "'\"":
                quote = ch
                buf.append(ch)
                i += 1
            elif ch == "\\" and i + 1 < n:
                buf.append(text[i:i + 2])
                i += 2
            elif ch == "$" and text[i:i + 2] == "$(":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 2
            elif ch in ";|\n`":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 1
            elif ch == "&":
                prev = text[i - 1] if i > 0 else ""
                nxt = text[i + 1] if i + 1 < n else ""
                if prev in "<>" or nxt == ">":
                    buf.append(ch)
                    i += 1
                else:
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf.clear()
                    i += 2 if nxt == "&" else 1
            else:
                buf.append(ch)
                i += 1
    seg = "".join(buf).strip()
    if seg:
        segments.append(seg)
    return segments


def _tokenize_segment(segment):
    """Tokenize one command segment and produce an index-aligned surface with quoted spans blanked."""
    tokens = []
    surface_parts = []
    surf_pos = 0
    i, n = 0, len(segment)
    while i < n:
        ch = segment[i]
        if ch in " \t":
            surface_parts.append(ch)
            surf_pos += 1
            i += 1
            continue
        if ch == "\x00":
            m = _SENTINEL.match(segment, i)
            if m:
                tokens.append(("sentinel", m.group(0), m.group(0), surf_pos, surf_pos + 1))
                surface_parts.append(" ")
                surf_pos += 1
                i = m.end()
                continue
        if ch in "'\"":
            j = i + 1
            if ch == "'":
                while j < n and segment[j] != "'":
                    j += 1
            else:
                while j < n and segment[j] != '"':
                    j += 2 if segment[j] == "\\" else 1
            if j < n:
                raw = segment[i:j + 1]
                inner = segment[i + 1:j]
                text = _unescape_double_quoted(inner) if ch == '"' else inner
                kind = "single" if ch == "'" else "double"
                tokens.append((kind, raw, text, surf_pos, surf_pos + 2))
                surface_parts.append(ch * 2)
                surf_pos += 2
                i = j + 1
                continue
        # Unquoted word (stopping at whitespace, sentinel, or opening quote unless attached mid-word)
        j = i
        while j < n and segment[j] not in " \t\x00":
            if segment[j] == "\\" and j + 1 < n:
                j += 2
            elif segment[j] in "'\"":
                break
            else:
                j += 1
        if j == i:
            surface_parts.append(segment[i])
            surf_pos += 1
            i += 1
            continue
        word = segment[i:j]
        tokens.append(("word", word, word, surf_pos, surf_pos + len(word)))
        surface_parts.append(word)
        surf_pos += len(word)
        i = j
    return "".join(surface_parts), tokens


def _shell_c_embedded(tokens):
    """If this segment runs a local shell `-c '...'`, return its quoted code strings."""
    words = [tok[1] for tok in tokens if tok[0] == "word"]
    cmd = command_word(words)
    if not cmd or not SHELL.fullmatch(cmd.rsplit("/", 1)[-1]):
        return []
    embedded = []
    take_next = False
    for kind, raw, text, _, _ in tokens:
        if take_next:
            if kind in ("single", "double"):
                embedded.append(text)
            take_next = False
        elif kind == "word" and _SHELL_C_FLAG.match(raw):
            take_next = True
    return embedded


def _extract_segment_remote_payloads(segment, target_re, ssh_heredocs, *, negate=False):
    """Return remote payload strings delivered to a matching SSH segment, or `[]` if not matched."""
    surface, tokens = _tokenize_segment(segment)
    if negate:
        if target_re.search(surface):
            return []
        match = SSH.search(surface)
        if not match:
            return []
    else:
        match = target_re.search(surface)
        if not match:
            return []

    words = [tok[1] for tok in tokens if tok[0] == "word"]
    cmd = command_word(words)
    is_bare_ssh = bool(cmd and cmd.rsplit("/", 1)[-1] == "ssh")

    # Start parsing SSH options/args right after the command word (fallback: match.end()).
    start_idx = 0
    if cmd:
        for idx, tok in enumerate(tokens):
            if tok[0] == "word" and tok[1] == cmd:
                start_idx = idx + 1
                break
    else:
        for idx, tok in enumerate(tokens):
            if tok[3] >= match.end():
                start_idx = idx
                break

    payloads = []
    stdin_files = []
    here_strings = []
    positional = []
    skip_redir = False
    take_here_string = False
    skip_opt_val = False
    options_done = False

    # Collect heredoc sentinels and stdin redirections anywhere in the segment (bash allows them before cmd).
    for idx, (kind, raw, text, _, _) in enumerate(tokens):
        if kind == "sentinel":
            if raw in ssh_heredocs:
                payloads.append(ssh_heredocs[raw])
            continue
        if idx < start_idx:
            if skip_redir:
                stdin_files.append(text)
                skip_redir = False
            elif take_here_string:
                here_strings.append(text)
                take_here_string = False
            elif kind == "word" and raw == "<":
                skip_redir = True
            elif kind == "word" and raw == "<<<":
                take_here_string = True
            elif kind == "word" and raw.startswith("<") and len(raw) > 1 and not raw.startswith("<<"):
                stdin_files.append(raw[1:])
            continue
        if skip_redir:
            stdin_files.append(text)
            skip_redir = False
            continue
        if take_here_string:
            here_strings.append(text)
            take_here_string = False
            continue
        if kind == "word" and raw == "<":
            skip_redir = True
            continue
        if kind == "word" and raw == "<<<":
            take_here_string = True
            continue
        if kind == "word" and raw.startswith("<") and len(raw) > 1 and not raw.startswith("<<"):
            stdin_files.append(raw[1:])
            continue
        if kind == "word" and _REDIRECT.fullmatch(raw):
            if raw[-1] in "<>":
                skip_opt_val = True
            continue
        if skip_opt_val:
            skip_opt_val = False
            continue
        if not options_done and kind == "word":
            if raw == "--":
                options_done = True
                continue
            if raw in SSH_VALUE_FLAGS:
                skip_opt_val = True
                continue
            if raw.startswith("-") and not positional:
                continue
        options_done = True
        positional.append((kind, raw, text))

    # Bare `ssh` takes a destination host token before the remote command.
    if is_bare_ssh and positional and positional[0][0] == "word":
        positional = positional[1:]

    remote_cmd_text = ""
    if positional:
        if positional[0][0] in ("single", "double"):
            remote_cmd_text = " ".join(tok[2] for tok in positional if tok[0] in ("single", "double"))
        else:
            remote_cmd_text = " ".join(tok[1] for tok in positional)
        if remote_cmd_text:
            payloads.append(remote_cmd_text)

    # Local script or here-string fed to `ssh` or `ssh 'bash -s'`.
    if not remote_cmd_text or SHELL.search(remote_cmd_text):
        payloads.extend(here_strings)
        for path in stdin_files:
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    payloads.append(handle.read(1_000_000))
            except OSError:
                pass

    return payloads


def remote_payloads(command, target_re, *, negate=False, _depth=0):
    """All remote command payloads delivered to SSH invocations matching `target_re`."""
    ssh_heredocs = {}
    prepared = _prepare_for_remote(command, ssh_heredocs)
    payloads = []
    for segment in _split_segments(prepared):
        payloads.extend(_extract_segment_remote_payloads(segment, target_re, ssh_heredocs, negate=negate))
        if _depth < _MAX_EMBEDDED_DEPTH:
            _, tokens = _tokenize_segment(segment)
            for inner in _shell_c_embedded(tokens):
                payloads.extend(remote_payloads(inner, target_re, negate=negate, _depth=_depth + 1))
    return payloads


def check(command, config):
    """Blocking reasons from `config["command_rules"]`, in declared order."""
    rules = config.get("command_rules") or ()
    if not rules:
        return []
    exec_cmd = executable_text(command)
    full = strip_comments(without_data_strings(exec_cmd, keep_ssh=True))
    outer = strip_comments(without_data_strings(exec_cmd, keep_ssh=False))
    found = []
    for rule in rules:
        scope = rule.get("scope", "command")
        if scope not in ("command", "remote"):
            raise ValueError(f"invalid command_rules scope: {scope!r} (expected 'command' or 'remote')")
        pattern = rule.get("pattern")
        if not pattern:
            continue
        pattern_re = _compile(pattern)
        target = rule.get("target")
        negate = bool(rule.get("negate_target", False))
        error = rule.get("error") or DEFAULT_ERROR
        if scope == "command":
            if target is not None:
                matched = bool(_compile(target).search(outer))
                if negate:
                    matched = not matched
                if not matched:
                    continue
            if pattern_re.search(full):
                found.append(error)
        else:
            target_re = _compile(target) if target is not None else SSH
            for payload in remote_payloads(command, target_re, negate=negate):
                sanitized = strip_comments(without_data_strings(executable_text(payload), keep_ssh=True))
                if pattern_re.search(sanitized):
                    found.append(error)
                    break
    return found
