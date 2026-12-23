"""Shell-command parsing shared by the rules.

Only text the shell actually runs should reach a rule, so the rules agree on what counts as a command:
a heredoc body fed to a shell, or written and then run, is code; a heredoc that only carries data and words
inside quoted arguments are not.
"""

import re
import shlex

UNIT = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
QUOTING = {"pkill", "pgrep", "echo", "printf"}  # these only mention a command line

SHELL = re.compile(r"(?<![\w.-])(ba|z|da)?sh\b(?!\.)")
# Bare `ssh` or any `<prefix>-ssh` / `<prefix>-ssh-<target>` wrapper in command position (e.g. `phai-ssh`,
# `phai-ssh-cpu`, `areal-ssh`, `dj-ssh`). Rejects OpenSSH utility names (`ssh-keygen`, `ssh-add`, `ssh-agent`)
# and dot/hyphen-extended filenames (`~/.ssh/config`, `/tmp/ssh-notes.txt`).
SSH = re.compile(r"(?<![\w.-])(?:(?:[a-z0-9]+-)+ssh(?:-[a-z0-9]+)*|ssh)\b(?![\w.-])")
HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_]\w*)\2")
# `-c` introduces shell code only for a real shell: `sh -c`, `bash -lc`, `bash -e -c`,
# `bash -o pipefail -c`, `bash --norc -c`. `python3 -c '...'` and `uv run --frozen python3 -c '...'`
# hand a *Python* string to a non-shell, so the bash rules must not read it: that is the verified false
# positive where a Python string containing `while` + `sleep`, or the words `rjob submit`, was refused.
# Leading-char disjointness (`-{1,2}\w` vs non-`-` option arg) keeps backtracking O(n) on long flag lists.
_SHELL_C = r"(?<![\w.-])(?:ba|z|da)?sh(?:\s+-{1,2}\w[\w-]*(?:=\S+)?(?:\s+[\w.,:/=][\w.,:/=-]*)?)*\s+-\w*c\s*"
# A command string handed to ssh or any `*-ssh*` wrapper, or to a shell's `-c`, is code;
# every other quoted argument is data. Disjoint starting chars keep the loop O(n).
_KEEP_SSH = re.compile(r"(" + SSH.pattern + r"(?:'[^']*'|\"(?:[^\"\\]|\\.)*\"|[^'\"|;&])*|" + _SHELL_C + r")$")
_KEEP_LOCAL = re.compile(r"(" + _SHELL_C + r")$")
_QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")  # the shape `_scan` walks; kept for callers
# `2>&1`, `>`, `>>`, `<`, `2>`, `>/path`, `&>`: a redirection is not the command that reads the heredoc.
_REDIRECT = re.compile(r"(?:\d*|&)(?:>>?|<)(?:&\d+|\S+)?")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_SHELL_KEYWORDS = {"if", "then", "elif", "else", "do", "!"}
_DURATION = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
# Flags whose following token is an option value rather than the remote command string.
SSH_VALUE_FLAGS = {
    "--on", "--deadline", "--host", "-b", "-c", "-D", "-E", "-F", "-I", "-i",
    "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w",
}


def _scan(text, keeper=None):
    """One left-to-right pass that drops `#` comments and, with a `keeper`, blanks quoted arguments.

    Both in one pass because neither can be decided first: a `#` inside a quoted argument is not a
    comment, and an apostrophe inside a comment does not open a quoted argument. Running them as two
    independent passes gets one of the two wrong, and both failures are measured in this machine's
    history:

      comments first  - `phai-ssh 'grep " #x" f; sleep 300'` loses the rest of the line to a `#` that
                        is really inside an argument;
      quotes first    - the comment `# ARK_API_KEY comes from the caller's environment only.` opens a
                        span at `caller's` that runs to the next quote several lines down, blanking a
                        real `sleep 60`, `pytest` or `git worktree add` in a script that does run.
                        (`test_runner` and `worktree_add` have always called it in this order, so this
                        hid commands from the hard rules too, not only from the timeout rule.)

    `keeper` is matched against the text from the start of the line up to the quote: a command string
    handed to ssh/phai-ssh or to a shell's `-c` is code and is kept; every other argument is data.
    """
    out, line_out, i, n = [], [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            out.append(ch)
            line_out.clear()
            i += 1
        elif ch == "#" and (i == 0 or text[i - 1] in " \t\n"):
            end = text.find("\n", i)
            i = n if end < 0 else end  # the newline itself is appended on the next turn
        elif ch in "'\"":
            # Quoted arguments are paired across lines, as the `_QUOTED` regex did. Pairing per line
            # instead is more faithful to shell structure, but it stops blanking multi-line string
            # literals, and a Python docstring (`"""… without pytest (WSL blocks pytest)."""`) written
            # into a file is then read as a command: measured at ~44 new false positives against 2
            # recovered true positives, so this stays as it was (residual cost: an unbalanced quote in
            # unquoted prose can pair with a later quote on a lower line).
            j = i + 1
            if ch == "'":
                while j < n and text[j] != "'":
                    j += 1
            else:
                while j < n and text[j] != '"':
                    j += 2 if text[j] == "\\" else 1
            if j >= n:
                # No closing quote, so this is not an argument: ordinary text, keep scanning. Bailing
                # out here instead stopped comments being dropped for the rest of the command, and
                # prose in a Python comment (`# find controller image identities`) was then read as a
                # `find` command.
                out.append(ch)
                line_out.append(ch)
                i += 1
                continue
            span = text[i:j + 1]
            before = "".join(line_out)
            if keeper is not None and not keeper.search(before):
                span = ch * 2
            out.append(span)
            line_out.append(span)
            i = j + 1
        else:
            out.append(ch)
            line_out.append(ch)
            i += 1
    return "".join(out)


def without_data_strings(text, keep_ssh=True):
    """Blank quoted arguments except a command string handed to ssh/phai-ssh or a shell's `-c`.

    Also drops `#` comments, because the two cannot be separated safely -- see `_scan`. Callers that
    still wrap this in `strip_comments` are correct and unaffected; stripping twice is a no-op.

    `keep_ssh=False` treats a remote command string as data too, so a rule can ignore what runs over ssh.
    """
    return _scan(text, keeper=_KEEP_SSH if keep_ssh else _KEEP_LOCAL)


def _owning_segment(text):
    """The part of `text` after its last unquoted command separator, plus the quote left open (if any)."""
    quote, start, prev = "", 0, ""
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch in ";|(`":
            start = i + 1
        elif ch == "&" and prev not in "<>" and text[i + 1:i + 2] != ">":
            # `&&` and a trailing `&` separate commands; the `&` of `2>&1`, `>&2` and `&>f` does not.
            start = i + 1
        prev = ch
    return text[start:], quote


def command_word(words):
    """The invoked command token after leading shell keywords, VAR=val assignments, and prefix wrappers."""
    index = command_index(words)
    return words[index] if index < len(words) else ""


def command_index(words):
    """Use the token position, since a wrapper option value can equal the executable."""
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        if w in _SHELL_KEYWORDS or _ASSIGNMENT.match(w):
            i += 1
            continue
        base = w.rsplit("/", 1)[-1]
        if base in {"exec", "nohup", "setsid", "time", "command"}:
            i += 1
            while i < n and words[i].startswith("-"):
                i += 1
            continue
        if base == "env":
            i += 1
            while i < n:
                if words[i] in {"-u", "-C", "-S"}:
                    i += 2
                elif words[i].startswith("-") or _ASSIGNMENT.match(words[i]):
                    i += 1
                else:
                    break
            continue
        if base == "sudo":
            i += 1
            while i < n:
                if words[i] in {"-u", "-g", "-C", "-h", "-p", "-T"}:
                    i += 2
                elif words[i].startswith("-"):
                    i += 1
                else:
                    break
            continue
        if base == "nice":
            i += 1
            while i < n:
                if words[i] == "-n":
                    i += 2
                elif words[i].startswith("-"):
                    i += 1
                else:
                    break
            continue
        if base == "timeout":
            i += 1
            while i < n:
                if words[i] in {"-k", "-s", "--kill-after", "--signal"}:
                    i += 2
                elif words[i].startswith("-"):
                    i += 1
                else:
                    break
            if i < n and _DURATION.match(words[i]):
                i += 1
            continue
        return i
    return n


def reads_stdin_from_ssh(prefix):
    """True when the command immediately before a `<<` is `ssh` or any `*-ssh*` wrapper taking the body as
    its remote command, so `phai-ssh <<'EOF'`, `areal-ssh <<'EOF'`, `dj-ssh <<'EOF'` are all read as code.

    `prefix` is the text from the start of the heredoc's line up to the `<<`. Three conditions, each
    ruling out a shape measured in this machine's own history where the body is *data*:

      - the prefix leaves no quote open. An unclosed quote means the heredoc opened inside the quoted
        remote command (`phai-ssh "python3 - <<'PY'`, `ssh host 'cat > f.sh <<EOF'`), whose consumer is
        that program, not ssh;
      - the segment owning the heredoc invokes `ssh` or a `*-ssh*` wrapper in command position;
      - its last word is not a quoted remote command (`phai-ssh 'python3 -' <<'EOF'`,
        `phai-ssh 'cat > f' <<'EOF'`), where the body is that program's input. A quoted option value
        (`areal-ssh --on "dev" <<'EOF'`) is still not a remote command.
    """
    segment, unclosed = _owning_segment(prefix)
    if unclosed or not SSH.search(segment):
        return False
    try:
        words = shlex.split(segment, posix=False)
    except ValueError:
        return False
    kept, skip = [], False
    for word in words:
        if skip:
            skip = False
            continue
        if _REDIRECT.fullmatch(word):
            skip = word[-1] in "<>"  # a bare `>` / `>>` / `<` is followed by its target
            continue
        kept.append(word)
    cmd = command_word(kept)
    if not cmd or not SSH.fullmatch(cmd.rsplit("/", 1)[-1]):
        return False
    if kept[-1][0] in "'\"":
        return len(kept) >= 2 and kept[-2] in SSH_VALUE_FLAGS
    return True


def executable_text(command):
    """The command as the shell runs it: heredoc bodies fed to a non-shell (`cat > file`, `python3 -c`) are
    data unless the command later runs the file it wrote; local scripts piped into a shell (`bash -s < f`) are
    read in. Unquoted delimiters still expand `$(...)`, so those substitutions stay."""
    out, pos = [], 0
    for m in HEREDOC.finditer(command):
        if m.start() < pos:
            continue
        line_start = command.rfind("\n", 0, m.start()) + 1
        line_end = command.find("\n", m.end())
        if line_end < 0:
            break
        end = re.compile(r"^" + (r"\t*" if m.group(1) else "") + re.escape(m.group(3)) + r"[ \t]*$", re.M)
        close = end.search(command, line_end + 1)
        if not close:
            break
        head, body = command[line_start:line_end], command[line_end + 1:close.start()]
        written = re.search(r">\s*(\S+)", head)
        # Additive on purpose: the ssh term only ever turns a body from data into code, so nothing that
        # is scanned today can stop being scanned.
        runs_it = (
            bool(SHELL.search(head))
            or reads_stdin_from_ssh(command[line_start:m.start()])
            or (written is not None and written.group(1).strip("'\"") in command[close.end():])
        )
        out.append(command[pos:line_end + 1])
        if runs_it:
            out.append(body)
        elif not m.group(2):
            out.append("\n".join(re.findall(r"\$\([^)]*\)|`[^`]*`", body)))
        pos = close.start()
    out.append(command[pos:])
    text = "".join(out)
    # Only a shell reading its commands from stdin (`bash -s`, `sh <`) runs the redirected file.
    stdin_shell = r"(?<![\w.-])(?:ba|z|da)?sh(?:\s+-\w*s\b[^<\n;&|]*|['\"\s]*)<\s*([^\s;&|<>]+)"
    for path in re.findall(stdin_shell, text):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text += "\n" + f.read(1_000_000)
        except OSError:
            pass
    return text


def seconds(value, unit):
    return float(value) * UNIT.get(unit, 1)


def root_token(token):
    token = token.strip("'\"()\\;")
    return token.rstrip("/*") or "/" if token.startswith("/") else None


def expand_vars(command):
    """Substitute simple `NAME=/abs/path` assignments so `L=/data_storage; cd $L` is still seen."""
    values = dict(re.findall(r"(?:^|[\s;'\"(])([A-Za-z_]\w*)=(/[^\s;'\"|&)]*)", command))
    for name in sorted(values, key=len, reverse=True):
        # A function replacement, because a path is not a template: `P=/tmp/a\1b` or a trailing `\`
        # would otherwise be read as a group reference or a dangling escape and raise `re.error`
        # (verified: `expand_vars('P=/root/pha\\ ; echo $P')` -> "bad escape (end of pattern)").
        command = re.sub(r"\$\{?" + name + r"\b\}?", lambda _m, value=values[name]: value, command)
    return command


def strip_comments(text):
    """Drop `#` comments, including prose inside a heredoc body, but not a `#` inside an argument."""
    return _scan(text)
