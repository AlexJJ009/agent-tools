"""Declarative project-specific command rules (`config["command_rules"]`).

Projects often need a couple of narrow rules beyond the shared test-runner / timeout / filesystem-scan
checks (for example: no heavy `uv sync` on a shared dev box, or no `git commit`/`git push` inside an
SSH call). Expressing them as data in `CONFIG["command_rules"]` removes custom regex boilerplate and
guarantees every rule shares the same comment/heredoc/quoting hygiene.

Each entry in `config["command_rules"]` is a dict:
  target         - optional regex matched against the outer command surface (data strings & data heredocs
                   stripped, remote command payloads blanked, SSH option values unquoted so `--on "dev"`
                   matches `--on\\s+dev`)
  negate_target  - optional bool (default False); invert the `target` match
  scope          - "command" (default) or "remote"
                   * "command": match `pattern` against full executable command text (`keep_ssh=True`,
                     including executable heredocs, comments stripped)
                   * "remote":  match `pattern` ONLY against remote command payload(s) delivered to the
                     matching SSH invocation — positional remote args (after local quote removal), stdin
                     heredocs fed to the SSH wrapper or a remote shell (`areal-ssh <<'EOF'`,
                     `areal-ssh 'bash -s' <<'EOF'`), here-strings, and redirected scripts
  pattern        - regex that triggers refusal when matched
  error          - blocking reason reported to the model
"""

from typing import NamedTuple
import re
import shlex

from ..parse import (
    HEREDOC,
    SHELL,
    SSH,
    SSH_VALUE_FLAGS,
    _REDIRECT,
    _owning_segment,
    command_index,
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


class _Word(NamedTuple):
    raw: str
    text: str
    blanked: str
    is_sentinel: bool = False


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
    pos = command_index(kept)
    if pos == len(kept):
        return False, False
    base = kept[pos].rsplit("/", 1)[-1]
    if not SSH.fullmatch(base):
        return False, False
    idx = pos + 1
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
            elif ch in ";|()\n`":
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


def _tokenize_words(segment):
    """Tokenize a shell segment into whitespace-delimited words with local quote removal (`text`)
    and quote-blanked (`blanked`) forms. Contiguous fragments like `com'm'it` or `--on="dev"` stay
    assembled as a single shell word."""
    words = []
    i, n = 0, len(segment)
    while i < n:
        while i < n and segment[i] in " \t":
            i += 1
        if i >= n:
            break
        if segment[i] == "\x00":
            m = _SENTINEL.match(segment, i)
            if m:
                words.append(_Word(m.group(0), m.group(0), "", is_sentinel=True))
                i = m.end()
                continue
        raw_parts, text_parts, blank_parts = [], [], []
        while i < n and segment[i] not in " \t\x00":
            ch = segment[i]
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
                    raw_parts.append(raw)
                    text_parts.append(_unescape_double_quoted(inner) if ch == '"' else inner)
                    blank_parts.append(ch * 2)
                    i = j + 1
                    continue
                raw_parts.append(ch)
                text_parts.append(ch)
                blank_parts.append(ch)
                i += 1
            elif ch == "\\" and i + 1 < n:
                raw_parts.append(segment[i:i + 2])
                text_parts.append(segment[i + 1])
                blank_parts.append(segment[i:i + 2])
                i += 2
            else:
                raw_parts.append(ch)
                text_parts.append(ch)
                blank_parts.append(ch)
                i += 1
        if raw_parts:
            words.append(_Word("".join(raw_parts), "".join(text_parts), "".join(blank_parts)))
    return words


def _analyze_segment(segment):
    """Parse one segment into command identity, option-preserving surface, and SSH remote payloads."""
    words = _tokenize_words(segment)
    sentinels = []
    stdin_files = []
    here_strings = []
    non_redir = []  # (word_idx, _Word)
    skip_stdin = False
    skip_herestr = False
    skip_other_redir = False

    for idx, word in enumerate(words):
        if word.is_sentinel:
            sentinels.append(word.raw)
            continue
        if skip_stdin:
            stdin_files.append(word.text)
            skip_stdin = False
            continue
        if skip_herestr:
            here_strings.append(word.text)
            skip_herestr = False
            continue
        if skip_other_redir:
            skip_other_redir = False
            continue
        if word.raw == "<":
            skip_stdin = True
            continue
        if word.raw == "<<<":
            skip_herestr = True
            continue
        if word.raw.startswith("<") and len(word.raw) > 1 and not word.raw.startswith("<<"):
            stdin_files.append(word.text[1:])
            continue
        if _REDIRECT.fullmatch(word.raw):
            if word.raw[-1] in "<>":
                skip_other_redir = True
            continue
        non_redir.append((idx, word))

    tokens = [w.text for _, w in non_redir]
    cmd_pos = command_index(tokens)
    cmd = tokens[cmd_pos] if cmd_pos < len(tokens) else ""
    base = cmd.rsplit("/", 1)[-1] if cmd else ""
    is_ssh = bool(base and SSH.fullmatch(base))
    is_bare_ssh = base == "ssh"

    if not is_ssh:
        surface = " ".join(w.blanked for w in words if not w.is_sentinel)
        return {
            "words": words,
            "non_redir": non_redir,
            "cmd": cmd,
            "args": tokens[cmd_pos + 1:],
            "is_ssh": False,
            "surface": surface,
            "remote_cmd": "",
            "sentinels": sentinels,
            "stdin_files": stdin_files,
            "here_strings": here_strings,
        }

    option_indices = set()
    remote_positional = []
    expect_opt_val = False
    options_done = False

    for idx, word in non_redir[cmd_pos + 1:]:
        if expect_opt_val:
            option_indices.add(idx)
            expect_opt_val = False
            continue
        if not options_done:
            if word.raw == "--":
                option_indices.add(idx)
                options_done = True
                continue
            if word.text in SSH_VALUE_FLAGS:
                option_indices.add(idx)
                expect_opt_val = True
                continue
            if word.text.startswith("-"):
                option_indices.add(idx)
                continue
        options_done = True
        remote_positional.append((idx, word))

    # Bare `ssh` takes a destination host token before the remote command.
    if is_bare_ssh and remote_positional:
        host_idx, _ = remote_positional[0]
        option_indices.add(host_idx)
        remote_positional = remote_positional[1:]

    # Option tokens expose their unquoted value on `surface` (so `--on "dev"` matches `--on\s+dev`),
    # while remote positional tokens stay blanked so remote commands cannot spoof outer options.
    surface = " ".join(
        word.text if idx in option_indices else word.blanked
        for idx, word in enumerate(words)
        if not word.is_sentinel
    )
    # Local shell strips one quote layer per argv token and SSH joins remote argv with spaces.
    remote_cmd = " ".join(word.text for _, word in remote_positional)
    return {
        "words": words,
        "non_redir": non_redir,
        "cmd": cmd,
        "args": tokens[cmd_pos + 1:],
        "is_ssh": True,
        "surface": surface,
        "remote_cmd": remote_cmd,
        "sentinels": sentinels,
        "stdin_files": stdin_files,
        "here_strings": here_strings,
    }


def _shell_c_embedded(info):
    """If this segment runs a local shell `-c '...'`, return its quoted code strings."""
    cmd = info["cmd"]
    if not cmd or not SHELL.fullmatch(cmd.rsplit("/", 1)[-1]):
        return []
    embedded = []
    take_next = False
    for word in info["args"]:
        if take_next:
            embedded.append(word)
            break
        elif _SHELL_C_FLAG.match(word):
            take_next = True
    return embedded


def _outer_surface(command, _depth=0):
    """Outer command surface with data heredocs dropped, SSH option values unquoted, and remote
    command payloads blanked."""
    ssh_heredocs = {}
    prepared = _prepare_for_remote(command, ssh_heredocs)
    surfaces = []
    for segment in _split_segments(prepared):
        info = _analyze_segment(segment)
        surfaces.append(info["surface"])
        if _depth < _MAX_EMBEDDED_DEPTH:
            for inner in _shell_c_embedded(info):
                nested = _outer_surface(inner, _depth=_depth + 1)
                if nested:
                    surfaces.append(nested)
    return "\n".join(surfaces)


def _extract_segment_remote_payloads(info, target_re, ssh_heredocs, *, negate=False):
    """Return remote payload strings delivered to a matching SSH segment, or `[]` if not matched."""
    if not info["is_ssh"]:
        return []
    surface = info["surface"]
    if negate:
        if target_re.search(surface):
            return []
    elif not target_re.search(surface):
        return []

    payloads = [ssh_heredocs[s] for s in info["sentinels"] if s in ssh_heredocs]
    remote_cmd = info["remote_cmd"]
    if remote_cmd:
        payloads.append(remote_cmd)

    # Local script or here-string fed to `ssh` or `ssh 'bash -s'`.
    if not remote_cmd or SHELL.search(remote_cmd):
        payloads.extend(info["here_strings"])
        for path in info["stdin_files"]:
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
        info = _analyze_segment(segment)
        payloads.extend(_extract_segment_remote_payloads(info, target_re, ssh_heredocs, negate=negate))
        if _depth < _MAX_EMBEDDED_DEPTH:
            for inner in _shell_c_embedded(info):
                payloads.extend(remote_payloads(inner, target_re, negate=negate, _depth=_depth + 1))
    return payloads


def invocations(command, _depth=0):
    """Executable basenames and unquoted arguments, including shell and SSH payloads."""
    heredocs = {}
    prepared = _prepare_for_remote(command.replace("\\\n", ""), heredocs)
    for segment in _split_segments(prepared):
        info = _analyze_segment(segment)
        cmd = info["cmd"]
        if not cmd:
            continue
        yield cmd.rsplit("/", 1)[-1], info["args"]
        if _depth >= _MAX_EMBEDDED_DEPTH:
            continue
        nested = _shell_c_embedded(info)
        nested.extend(_extract_segment_remote_payloads(info, SSH, heredocs))
        for inner in nested:
            yield from invocations(inner, _depth + 1)


def check(command, config):
    """Blocking reasons from `config["command_rules"]`, in declared order."""
    rules = config.get("command_rules") or ()
    if not rules:
        return []
    exec_cmd = executable_text(command)
    full = strip_comments(without_data_strings(exec_cmd, keep_ssh=True))
    outer = None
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
                if outer is None:
                    outer = _outer_surface(command)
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
