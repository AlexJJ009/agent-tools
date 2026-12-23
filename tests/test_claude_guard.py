"""Tests for the shared `claude_guard` library and both global entry points on the wire.

Stdlib `unittest` only, self-contained in temporary directories (no dependency on host checkouts
or live `~/.local/bin` installs):

  * In-process tests pin the rule verdicts (parsing, SSH heredocs, `ssh_deadlines`, declarative
    `command_rules`, `worktree_add`, `filesystem_scan`, `test_runner`). Both ALLOW and DENY cases
    are load-bearing.
  * Wire tests spawn `bin/claude-bash-guard`, `bin/acp-bash-guard`, and standalone one-line project
    wrappers directly. Claude Code refuses only on exit 2 with stderr; ACP refuses only with
    `{"decision": "deny"}` on stdout (exit 2 silently allows under ACP).
"""

import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from claude_guard import acp, discover, parse, protocol  # noqa: E402
from claude_guard.rules import command_rules, timeout as timeout_rule  # noqa: E402

CLAUDE_GUARD = str(ROOT / "bin" / "claude-bash-guard")
ACP_GUARD = str(ROOT / "bin" / "acp-bash-guard")
CODEX_GUARD = str(ROOT / "bin" / "codex-bash-guard")

# Representative declarative config covering all shared rules.
CONFIG = {
    "project_match": "/demo-phai",
    "test_runner": {"block": ["pytest", "py.test"], "block_via_ssh": True, "error": "pytest blocked"},
    "timeout": {"foreground_limit": 300, "sleep_limit": 60, "phai_ssh_deadline": 100},
    "worktree_add": {"error": "worktree add blocked"},
    "filesystem_scan": {"roots": {"/", "/home", "/root", "/tmp"}, "max_depth": 4},
}

AREAL_CONFIG = {
    "project_match": "/demo-areal",
    "test_runner": {"block": []},
    "timeout": {
        "foreground_limit": 300,
        "sleep_limit": 60,
        "ssh_deadlines": {"phai-ssh": 100, "areal-ssh": 100, "dj-ssh": 100},
    },
    "filesystem_scan": {"roots": {"/", "/home", "/root", "/tmp"}, "max_depth": 4},
    "command_rules": [
        {
            "target": r"(?<![\w./-])(areal-ssh(?:(?!--on\s+gpu)[^'\"|;&])*--on\s+dev|phai-ssh)\b",
            "scope": "command",
            "pattern": r"(?<![\w./-])(?:\S*/)?(?:pytest|py\.test)\b(?![\w.-])|(?<![\w./-])uv\s+sync\b",
            "error": "heavy build or test on dev machine blocked",
        },
        {
            "target": r"(?<![\w./-])areal-ssh\b",
            "scope": "remote",
            "pattern": r"(?<![\w./-])git\b[^|;&\n]{0,80}?(?<![\w./-])(?:commit|push)\b",
            "error": "remote git commit/push blocked",
        },
    ],
}

PHAI_COMMAND_RULES_CONFIG = {
    "project_match": "/demo-phai",
    "test_runner": {"block": ["pytest", "py.test"], "block_via_ssh": True, "error": "pytest blocked"},
    "timeout": {"foreground_limit": 300, "sleep_limit": 60, "ssh_deadlines": {"phai-ssh": 100}},
    "worktree_add": {"error": "worktree add blocked"},
    "command_rules": [
        {
            "target": r"(?<![\w./-])phai-ssh(?!-(?:cpu|gpu))\b",
            "scope": "command",
            "pattern": r"(?<![\w./-])(?:\S*/)?uv\s+sync\b|(?<![\w./-])(?:\S*/)?fullsuite\.sh\b",
            "error": "dev heavy build blocked",
        },
        {
            "target": r"(?<![\w./-])phai-ssh(?!-(?:cpu|gpu))\b",
            "negate_target": True,
            "scope": "command",
            "pattern": r"(?<![\w./-])uv\s+sync\b[^\n;|&]*(?:--all-extras\b|--extra\s+cuda\b)",
            "error": "local heavy uv sync blocked",
        },
    ],
}


def reasons(command, config=CONFIG, **tool_input):
    """The guard's verdict for a command, as the rules see it."""
    return protocol.problems(dict(tool_input, command=command), config)


def make_project(
    root,
    *,
    name="demo-proj",
    project_match=None,
    config=None,
    body=None,
    worktree=True,
    relative_gitdir=False,
):
    """A self-contained main repo with a wrapper, and optionally a linked worktree pointing at it."""
    main_repo = root / name
    hooks = main_repo / ".claude" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    if body is None:
        cfg = config or {
            "project_match": project_match or f"/{name}",
            "test_runner": {"block": ["pytest"], "error": f"pytest blocked in {name}"},
            "timeout": {"foreground_limit": 300, "sleep_limit": 60, "phai_ssh_deadline": 100},
            "worktree_add": {"error": "worktree add blocked"},
            "filesystem_scan": {"roots": ["/", "/home", "/root", "/tmp"], "max_depth": 4},
        }
        body = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from claude_guard import run_hook\n\n"
            f"CONFIG = {cfg!r}\n\n"
            'if __name__ == "__main__":\n'
            "    raise SystemExit(run_hook(CONFIG))\n"
        )
    (hooks / "bash_guard.py").write_text(body, encoding="utf-8")
    if not worktree:
        return main_repo, None
    gitdir = main_repo / ".git" / "worktrees" / "wt-1"
    gitdir.mkdir(parents=True, exist_ok=True)
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    linked = root / "_worktrees" / name / "wt-1"
    linked.mkdir(parents=True, exist_ok=True)
    target = os.path.relpath(gitdir, linked) if relative_gitdir else str(gitdir)
    (linked / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
    return main_repo, linked


class ShellStringParsing(unittest.TestCase):
    """`-c` hands code to a shell; it hands *data* to anything else."""

    def test_python_dash_c_is_not_read_as_shell_code(self):
        self.assertEqual(reasons('python3 -c "while True: time.sleep(5)"'), [])
        self.assertEqual(reasons("uv run --frozen python3 -c 'while True: time.sleep(300)'"), [])
        self.assertEqual(reasons("python3 -c 'import pytest; print(pytest.__version__)'"), [])

    def test_shell_dash_c_is_still_read_as_shell_code(self):
        for command in (
            "bash -c 'until [ -f x ]; do sleep 5; done'",
            "bash -lc 'until [ -f x ]; do sleep 5; done'",
            "sh -c 'until [ -f x ]; do sleep 5; done'",
            "bash -e -c 'until [ -f x ]; do sleep 5; done'",
            "bash -o pipefail -c 'until [ -f x ]; do sleep 5; done'",
            "bash --norc -c 'until [ -f x ]; do sleep 5; done'",
            "/bin/bash -c 'until [ -f x ]; do sleep 5; done'",
        ):
            with self.subTest(command=command):
                self.assertTrue(reasons(command), "a shell's -c string must still be scanned")

    def test_pytest_inside_a_shell_dash_c_string_is_blocked(self):
        self.assertTrue(reasons("bash -c 'pytest tests/'"))

    def test_shell_dash_c_regex_does_not_backtrack_on_many_flags(self):
        flags = " ".join(f"--flag{i}" for i in range(30))
        self.assertEqual(reasons(f'bash {flags} foo "sleep 300"'), [])

    def test_ssh_option_quotes_do_not_hide_remote_command(self):
        self.assertTrue(reasons('ssh -o "ConnectTimeout=5" host \'pytest tests/\''))
        self.assertEqual(reasons('echo "ssh" "sleep 300"'), [])


class SshHeredocs(unittest.TestCase):
    """A heredoc fed to `ssh` or any `*-ssh*` wrapper's stdin is the remote command, not data."""

    def test_heredoc_piped_to_any_ssh_wrapper_is_remote_code(self):
        for command in (
            "phai-ssh <<'EOF'\npytest tests/\nEOF",
            "areal-ssh --on dev <<'EOF'\npytest\nEOF",
            "areal-ssh --on \"dev\" <<'EOF'\npytest\nEOF",
            "dj-ssh <<'EOF'\npytest tests/\nEOF",
            "my-box-ssh-dev <<'EOF'\npytest tests/\nEOF",
            "ssh host <<'EOF'\npytest tests/\nEOF",
            "phai-ssh-cpu <<'EOF'\npytest tests/\nEOF",
            "phai-ssh 2>&1 <<'EOF'\npytest tests/\nEOF",
            "phai-ssh <<'EOF' | cut -c1-80\npytest tests/\nEOF",
            'ssh -o "A b" host <<\'EOF\'\npytest tests/\nEOF',
            "timeout 60 dj-ssh <<'EOF'\npytest tests/\nEOF",
        ):
            with self.subTest(command=command.splitlines()[0]):
                self.assertTrue(reasons(command), "an ssh heredoc body must be read as a command")

    def test_heredoc_fed_to_another_program_stays_data(self):
        for command in (
            "phai-ssh 'python3 -' <<'EOF'\npytest tests/\nEOF",
            "phai-ssh \"cat > /tmp/f\" <<'EOF'\npytest tests/\nEOF",
            "cat > /tmp/prompt.md <<'EOF'\npytest tests/\nEOF",
            "cat > /tmp/ssh-notes.txt <<'EOF'\npytest tests/\nEOF",
            "cat /tmp/my-ssh <<'EOF'\npytest tests/\nEOF",
            "cat ~/.ssh/config <<'EOF'\npytest tests/\nEOF",
            "ssh-keygen -C 'x' <<'EOF'\npytest tests/\nEOF",
            "python3 - <<'EOF'\npytest tests/\nEOF",
            "ssh dev 'cat > /tmp/w.sh <<EOF\npytest tests/\nEOF\necho ok'",
        ):
            with self.subTest(command=command.splitlines()[0]):
                self.assertEqual(reasons(command), [], "a data heredoc must not be read as a command")

    def test_a_local_shell_heredoc_is_unchanged(self):
        self.assertTrue(reasons("bash -s <<'EOF'\npytest tests/\nEOF"))
        self.assertTrue(reasons("bash -s 2>&1 <<'EOF'\npytest tests/\nEOF"))


class ParameterizedSshDeadlines(unittest.TestCase):
    """`timeout.ssh_deadlines` parameterizes wrapper names while keeping `phai_ssh_deadline` shorthand."""

    MULTI = {
        "timeout": {
            "foreground_limit": 300,
            "sleep_limit": 60,
            "ssh_deadlines": {"phai-ssh": 100, "areal-ssh": 100, "dj-ssh": 100},
        }
    }

    def test_explicit_deadlines_above_budget_are_blocked_for_configured_wrappers(self):
        for command in (
            "phai-ssh --deadline 400 'ls'",
            "phai-ssh-cpu --deadline 400 'ls'",
            "phai-ssh-gpu-2 --deadline 400 'uptime'",
            'phai-ssh -o "ConnectTimeout=5" --deadline 400 \'uptime\'',
            "areal-ssh --deadline 400 'ls'",
            "areal-ssh --on dev --deadline 400 'ls'",
            'areal-ssh --on "dev" --deadline 400 \'uptime\'',
            "areal-ssh --deadline=400 'ls'",
            "dj-ssh --deadline 400 'ls'",
            "dj-ssh-gpu --deadline 400 'ls'",
        ):
            with self.subTest(command=command):
                self.assertTrue(reasons(command, config=self.MULTI))

    def test_deadline_within_budget_is_allowed_and_computes_foreground_need(self):
        self.assertEqual(reasons("areal-ssh --deadline 200 'ls'", config=self.MULTI), [])
        self.assertEqual(timeout_rule.foreground_need("areal-ssh --deadline 200 'ls'", self.MULTI), 200)
        self.assertEqual(timeout_rule.foreground_need("areal-ssh 'ls'", self.MULTI), 100)
        self.assertEqual(timeout_rule.foreground_need("dj-ssh 'ls'", self.MULTI), 100)

    def test_outer_wrapper_bounds_inner_for_loop(self):
        cmd = "areal-ssh 'for i in 1 2 3 4 5; do timeout 80 echo $i; done'"
        self.assertEqual(reasons(cmd, config=self.MULTI), [])
        cmd_multi = "phai-ssh-gpu-2 'for i in 1 2 3 4 5; do timeout 80 echo $i; done'"
        self.assertEqual(reasons(cmd_multi, config=self.MULTI), [])
        self.assertEqual(timeout_rule.foreground_need('areal-ssh --on "dev" --deadline 50 \'ls\'', self.MULTI), 50)

    def test_deadline_flag_inside_quoted_remote_arg_or_echo_is_ignored(self):
        self.assertEqual(reasons("areal-ssh 'echo --deadline 400'", config=self.MULTI), [])
        self.assertEqual(reasons('echo "areal-ssh --deadline 400"', config=self.MULTI), [])

    def test_phai_ssh_deadline_shorthand_still_works(self):
        shorthand = {"timeout": {"foreground_limit": 300, "sleep_limit": 60, "phai_ssh_deadline": 100}}
        self.assertEqual(timeout_rule.foreground_need("phai-ssh 'ls'", shorthand), 100)
        self.assertTrue(reasons("phai-ssh --deadline 400 'ls'", config=shorthand))
        zero = {"timeout": {"foreground_limit": 300, "sleep_limit": 60, "phai_ssh_deadline": 0}}
        self.assertEqual(timeout_rule.foreground_need("phai-ssh 'ls'", zero), 0)
        self.assertTrue(reasons("phai-ssh --deadline 400 'ls'", config=zero))


class DeclarativeCommandRules(unittest.TestCase):
    """`config["command_rules"]` replaces bespoke per-project parser boilerplate."""

    def test_command_scope_with_target_and_negate_target(self):
        # Matching target (AiLab dev controller) blocks uv sync / fullsuite.sh.
        self.assertEqual(
            reasons("phai-ssh 'uv sync'", config=PHAI_COMMAND_RULES_CONFIG),
            ["dev heavy build blocked"],
        )
        self.assertEqual(
            reasons("phai-ssh <<'EOF'\nfullsuite.sh\nEOF", config=PHAI_COMMAND_RULES_CONFIG),
            ["dev heavy build blocked"],
        )
        # Non-matching SSH targets (cpu/gpu) stay allowed for ordinary uv sync.
        self.assertEqual(reasons("phai-ssh-cpu 'uv sync'", config=PHAI_COMMAND_RULES_CONFIG), [])
        self.assertEqual(reasons("phai-ssh-gpu 'uv sync'", config=PHAI_COMMAND_RULES_CONFIG), [])
        # Negated target catches heavy local uv sync on WSL.
        self.assertEqual(
            reasons("uv sync --extra cuda", config=PHAI_COMMAND_RULES_CONFIG),
            ["local heavy uv sync blocked"],
        )
        self.assertEqual(
            reasons("uv sync --all-extras", config=PHAI_COMMAND_RULES_CONFIG),
            ["local heavy uv sync blocked"],
        )
        # Data heredocs mentioning forbidden tokens or target names do not false-positive or spoof target.
        self.assertEqual(
            reasons("cat > doc.md <<'EOF'\npytest tests/\nuv sync --extra cuda\nEOF", config=PHAI_COMMAND_RULES_CONFIG),
            [],
        )
        self.assertEqual(
            reasons("phai-ssh 'cat > /tmp/f' <<'EOF'\nuv sync\nEOF", config=PHAI_COMMAND_RULES_CONFIG),
            [],
        )
        self.assertEqual(
            reasons("cat > doc.md <<'EOF'\nphai-ssh 'ls'\nEOF\nuv sync --extra cuda", config=PHAI_COMMAND_RULES_CONFIG),
            ["local heavy uv sync blocked"],
        )

    def test_remote_scope_blocks_quoted_heredoc_and_remote_shell_bypasses(self):
        for command in (
            "areal-ssh 'git commit -m x'",
            "areal-ssh 'cd /w &&' git commit -m x",
            "areal-ssh git 'commit' -m 'x'",
            "areal-ssh git com'm'it -m x",
            "areal-ssh --on dev \"cd /w && git commit -m 'fix'\"",
            'areal-ssh --on dev "cd /w && git commit -m \\"fix\\""',
            "areal-ssh --on gpu 'git -C /w push origin main'",
            "git status && areal-ssh 'git commit -m x'",
            "areal-ssh 'ls' && areal-ssh 'git push'",
            "areal-ssh <<'EOF'\ngit commit -m x\nEOF",
            "areal-ssh --on dev <<EOF\ngit push origin main\nEOF",
            "areal-ssh <<-EOF\n\tgit commit -m x\nEOF",
            "areal-ssh 2>&1 <<'EOF' | tail -n 20\ngit commit -m x\nEOF",
            "areal-ssh 'bash -s' <<'EOF'\ngit push origin main\nEOF",
            "areal-ssh --on dev \"bash -euo pipefail -s\" <<'EOF'\ncd /w && git commit -m x\nEOF",
            "areal-ssh 'sh' <<'EOF'\ngit commit -m x\nEOF",
            "areal-ssh --on dev git commit -m 'fix bug'",
            "areal-ssh <<< 'git push origin main'",
            "areal-ssh 'bash -s' <<< 'git push origin main'",
            "areal-ssh \"bash -s <<'EOF'\ngit push origin main\nEOF\"",
            "bash -c \"areal-ssh 'git commit -m x'\"",
        ):
            with self.subTest(command=command.splitlines()[0]):
                found = reasons(command, config=AREAL_CONFIG)
                self.assertIn("remote git commit/push blocked", found, f"expected block for: {command}")

    def test_remote_scope_allows_local_push_and_data_heredocs(self):
        for command in (
            "git push ailab feat && areal-ssh 'git fetch ailab && git merge --ff-only ailab/feat'",
            "git commit -m 'fix' && areal-ssh 'git status'",
            "areal-ssh 'git status' && git push ailab main",
            "areal-ssh 'cat > /tmp/notes.md' <<'EOF'\ngit push origin main\nEOF",
            "areal-ssh 'python3 -' <<'EOF'\nprint('git commit')\nEOF",
            "areal-ssh \"cat > /tmp/notes.md <<'EOF'\ngit push origin main\nEOF\"",
            "areal-ssh 'echo \"git commit\"'",
            "areal-ssh 'echo \"git commit -m x\"'",
            "areal-ssh <<'EOF'\n# git commit -m x\ngit status\nEOF",
            "cat > doc.md <<'EOF'\nareal-ssh 'git commit -m x'\nEOF",
            "echo \"areal-ssh 'git commit -m x'\"",
            "echo areal-ssh 'git push'",
            "grep areal-ssh 'git commit' README.md",
            "phai-ssh 'git commit -m x'",
            "areal-ssh 'git commit -m x'  # guard:allow user asked",
        ):
            with self.subTest(command=command.splitlines()[0]):
                self.assertEqual(reasons(command, config=AREAL_CONFIG), [], f"unexpected block for: {command}")

    def test_quoted_ssh_option_values_match_target_without_leaking_remote_payload(self):
        # Quoted `--on "dev"` must match dev-target rules in both command and remote scope.
        self.assertIn(
            "heavy build or test on dev machine blocked",
            reasons('areal-ssh --on "dev" \'pytest\'', config=AREAL_CONFIG),
        )
        self.assertIn(
            "heavy build or test on dev machine blocked",
            reasons("areal-ssh --on 'dev' 'pytest'", config=AREAL_CONFIG),
        )
        # Quoted `--on "gpu"` must stay allowed, and remote payload mentioning `--on dev` must not spoof target.
        self.assertEqual(reasons('areal-ssh --on "gpu" \'pytest\'', config=AREAL_CONFIG), [])
        self.assertEqual(reasons("areal-ssh 'echo --on dev && pytest'", config=AREAL_CONFIG), [])
        # Also verify scope="remote" with target requiring `--on dev` or `--on=dev`.
        remote_dev_cfg = {
            "test_runner": {"block": []},
            "command_rules": [{
                "target": r"(?<![\w./-])areal-ssh\b[^'\"|;&]*--on(?:=|\s+)dev\b",
                "scope": "remote",
                "pattern": r"\bpytest\b",
                "error": "dev remote pytest blocked",
            }],
        }
        self.assertEqual(reasons('areal-ssh --on "dev" \'pytest\'', config=remote_dev_cfg), ["dev remote pytest blocked"])
        self.assertEqual(reasons('areal-ssh --on="dev" \'pytest\'', config=remote_dev_cfg), ["dev remote pytest blocked"])
        self.assertEqual(reasons("areal-ssh 'echo --on dev && pytest'", config=remote_dev_cfg), [])

    def test_command_rules_apply_in_background_and_reject_invalid_scope(self):
        self.assertIn(
            "remote git commit/push blocked",
            reasons("areal-ssh 'git commit -m x'", config=AREAL_CONFIG, run_in_background=True),
        )
        self.assertIn(
            "heavy build or test on dev machine blocked",
            reasons("areal-ssh --on dev 'pytest tests/'", config=AREAL_CONFIG, run_in_background=True),
        )
        # GPU target stays allowed for pytest.
        self.assertEqual(reasons("areal-ssh --on gpu 'pytest tests/'", config=AREAL_CONFIG), [])
        # Data heredoc mentioning pytest stays allowed.
        self.assertEqual(reasons("cat > doc.md <<'EOF'\npytest\nEOF", config=AREAL_CONFIG), [])
        bad = {"command_rules": [{"scope": "bogus", "pattern": "foo", "error": "x"}]}
        with self.assertRaisesRegex(ValueError, "invalid command_rules scope"):
            command_rules.check("foo", bad)

    def test_remote_scope_reads_redirected_local_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "push.sh"
            script.write_text("git push origin main\n", encoding="utf-8")
            self.assertIn(
                "remote git commit/push blocked",
                reasons(f"areal-ssh 'bash -s' < {script}", config=AREAL_CONFIG),
            )
            self.assertIn(
                "remote git commit/push blocked",
                reasons(f"areal-ssh < {script}", config=AREAL_CONFIG),
            )


class ForegroundWaits(unittest.TestCase):
    """The timeout rule reads what the shell runs, not every word that appears in the command."""

    def test_a_quoted_command_line_is_not_a_foreground_wait(self):
        self.assertEqual(reasons('pgrep -af "sleep 100000"'), [])
        self.assertEqual(reasons('pkill -f "until out=$(phai-ssh"'), [])
        self.assertEqual(reasons('grep -E "while.*sleep" foo.txt'), [])
        self.assertEqual(reasons('echo "until true; do sleep 5; done"'), [])

    def test_a_comment_is_not_a_foreground_wait(self):
        self.assertEqual(reasons("ls  # until it settles, sleep 300 between checks"), [])
        self.assertEqual(reasons("git status\n# while x; do sleep 60; done"), [])

    def test_real_waits_are_still_blocked(self):
        for command in (
            "until [ -f /tmp/x ]; do sleep 5; done",
            "while true; do sleep 10; done",
            "sleep 120",
            "sleep 300",
            'phai-ssh "until [ -f x ]; do sleep 5; done"',
        ):
            with self.subTest(command=command):
                self.assertTrue(reasons(command), "a real foreground wait must stay blocked")

    def test_a_short_sleep_is_allowed(self):
        self.assertEqual(reasons("sleep 5"), [])

    def test_background_waives_the_foreground_rules_but_not_the_hard_ones(self):
        self.assertEqual(reasons("sleep 300", run_in_background=True), [])
        self.assertTrue(reasons("pytest tests/", run_in_background=True))
        self.assertTrue(reasons("git worktree add ../wt br", run_in_background=True))


class CommentsAndQuotes(unittest.TestCase):
    """Comments and quoted arguments have to be resolved in one pass; either order alone is wrong."""

    SCRIPT = (
        "cat > /tmp/run.sh <<'EOF'\n"
        "# ARK_API_KEY comes from the caller's environment only.\n"
        "sleep 60\n"
        "pytest tests/\n"
        "git worktree add ../wt br\n"
        "EOF\n"
        "bash /tmp/run.sh 'arg'\n"
    )

    def test_an_apostrophe_in_a_comment_cannot_hide_the_code_below_it(self):
        scanned = parse.strip_comments(parse.without_data_strings(parse.executable_text(self.SCRIPT)))
        for token in ("sleep 60", "pytest", "worktree add"):
            with self.subTest(token=token):
                self.assertIn(token, scanned)

    def test_every_rule_still_sees_its_own_token(self):
        from claude_guard.rules import test_runner, worktree_add

        self.assertTrue(test_runner.check(self.SCRIPT, CONFIG))
        self.assertTrue(worktree_add.check(self.SCRIPT, CONFIG))
        self.assertTrue(timeout_rule.check(parse.executable_text(self.SCRIPT), CONFIG))
        self.assertTrue(reasons(self.SCRIPT))

    def test_a_hash_inside_an_argument_is_not_a_comment(self):
        kept = parse.strip_comments(parse.without_data_strings("phai-ssh 'grep -c \" #x\" f; sleep 300'"))
        self.assertIn("sleep 300", kept)
        self.assertTrue(reasons("phai-ssh 'grep -c \" #x\" f; sleep 300'"))

    def test_a_real_comment_is_still_dropped(self):
        self.assertEqual(parse.strip_comments("echo hi  # until ready, sleep 300").strip(), "echo hi")

    def test_a_hash_in_a_nested_quote_cannot_hide_a_remote_test_run(self):
        command = (
            'ssh phai-lgx-dev "cd /w && sed -i \'s/^    validate_roots(s)$/    pass  # red check/\' f.py; '
            'uv run --frozen pytest -q tests/ops/test_x.py"'
        )
        self.assertTrue(any("pytest" in r for r in reasons(command)), reasons(command))

    def test_a_comment_inside_a_kept_command_string_is_scanned(self):
        self.assertTrue(reasons("phai-ssh 'ls  # run pytest later'"))
        self.assertEqual(reasons("ls  # run pytest later"), [])


class ExpandVars(unittest.TestCase):
    def test_a_path_is_not_a_regex_template(self):
        for command in (r"P=/root/pha\ ; echo $P", r"P=/tmp/a\g; echo $P", r"P=/tmp/a\1b; echo $P"):
            with self.subTest(command=command):
                self.assertIn("/tmp/a" if "/tmp" in command else "/root/pha", parse.expand_vars(command))

    def test_a_backslash_path_does_not_crash_the_guard(self):
        self.assertEqual(reasons(r"P=/root/pha\ ; echo $P"), [])


class Discovery(unittest.TestCase):
    """`discover` is the single source both entry points use to find the wrapper that owns a path."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_finds_the_wrapper_in_the_checkout_and_in_subdirectories(self):
        main_repo, _ = make_project(self.root)
        wrapper = main_repo / ".claude" / "hooks" / "bash_guard.py"
        nested = main_repo / "src" / "pkg"
        nested.mkdir(parents=True)
        self.assertEqual(discover.find_wrapper(str(main_repo)), str(wrapper))
        self.assertEqual(discover.find_wrapper(str(nested)), str(wrapper))

    def test_follows_a_linked_worktree_back_to_the_main_checkout(self):
        for relative in (False, True):
            with self.subTest(relative_gitdir=relative):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                main_repo, linked = make_project(Path(tmp.name), relative_gitdir=relative)
                gitdir_val = (linked / ".git").read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
                self.assertEqual(not os.path.isabs(gitdir_val), relative)
                wrapper = str(main_repo / ".claude" / "hooks" / "bash_guard.py")
                nested = linked / "src" / "pkg"
                nested.mkdir(parents=True)
                self.assertEqual(discover.find_wrapper(str(linked)), wrapper)
                self.assertEqual(discover.find_wrapper(str(nested)), wrapper)

    def test_a_malformed_dot_git_does_not_stop_the_walk(self):
        main_repo, _ = make_project(self.root)
        wrapper = str(main_repo / ".claude" / "hooks" / "bash_guard.py")
        bad = main_repo / "sub" / "bad"
        bad.mkdir(parents=True)
        for content in (
            "not a gitdir file\n",
            "gitdir:\n",
            "gitdir: /nonexistent/x\n",
            "gitdir: bad\x00path\n",
        ):
            with self.subTest(content=content):
                (bad / ".git").write_text(content, encoding="utf-8")
                self.assertIsNone(discover._worktree_main_root(str(bad)))
                self.assertEqual(discover.find_wrapper(str(bad)), wrapper)

    def test_a_path_outside_every_project_has_no_wrapper(self):
        unmanaged = self.root / "unmanaged"
        unmanaged.mkdir()
        self.assertIsNone(discover.find_wrapper(str(unmanaged)))
        self.assertIsNone(discover.find_wrapper(""))
        self.assertIsNone(discover.find_wrapper(None))
        self.assertIsNone(discover.find_wrapper("bad\x00path"))

    def test_the_module_name_is_stable_across_calls(self):
        main_repo, _ = make_project(self.root, worktree=False)
        wrapper = str(main_repo / ".claude" / "hooks" / "bash_guard.py")
        self.assertEqual(
            discover.load_wrapper(wrapper).__name__, discover.load_wrapper(wrapper).__name__
        )


def run_claude(cwd, command, *, guard=CLAUDE_GUARD, tool="Bash", env=None, raw=None, **tool_input):
    """Spawn a Claude Code hook entry point; returns (exit code, stdout, stderr)."""
    event = {"tool_name": tool, "cwd": cwd, "tool_input": dict(tool_input, command=command)}
    environ = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    environ.update(env or {})
    argv = [guard] if isinstance(guard, str) else list(guard)
    done = subprocess.run(
        argv,
        input=raw if raw is not None else json.dumps(event),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=environ,
    )
    return done.returncode, done.stdout.strip(), done.stderr.strip()


class ClaudeCodeWire(unittest.TestCase):
    """Claude Code refuses only on exit 2 with the reasons on stderr."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.phai, self.phai_wt = make_project(self.root, name="demo-phai", config=PHAI_COMMAND_RULES_CONFIG)
        self.areal, _ = make_project(self.root, name="demo-areal", config=AREAL_CONFIG, worktree=False)

    def test_an_ordinary_command_is_allowed_silently(self):
        code, out, err = run_claude(str(self.phai), "git status")
        self.assertEqual((code, out, err), (0, "", ""))

    def test_a_refused_command_exits_2_with_reasons_on_stderr(self):
        code, _out, err = run_claude(str(self.phai), "pytest tests/")
        self.assertEqual(code, 2)
        self.assertIn("pytest blocked", err)
        self.assertIn(protocol.FOOTER, err)

    def test_each_project_keeps_its_own_rules(self):
        self.assertEqual(run_claude(str(self.phai), "uv run pytest tests/test_x.py")[0], 2)
        self.assertEqual(run_claude(str(self.areal), "uv run pytest tests/test_x.py")[0], 0)
        self.assertEqual(run_claude(str(self.areal), "areal-ssh 'git commit -m x'")[0], 2)
        self.assertEqual(
            run_claude(str(self.areal), "git push ailab main && areal-ssh 'git merge --ff-only ailab/main'")[0],
            0,
        )

    def test_a_directory_outside_every_project_is_untouched(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.assertEqual(run_claude(str(outside), "find / -name x")[0], 0)

    def test_the_cwd_decides_the_project_not_claude_project_dir(self):
        code, _, err = run_claude(str(self.phai), "pytest tests/", env={"CLAUDE_PROJECT_DIR": str(self.areal)})
        self.assertEqual(code, 2, err)

    def test_a_linked_worktree_is_guarded_by_its_main_checkout(self):
        nested = self.phai_wt / "src" / "pkg"
        nested.mkdir(parents=True)
        self.assertEqual(run_claude(str(self.phai_wt), "pytest tests/")[0], 2)
        self.assertEqual(run_claude(str(nested), "pytest tests/")[0], 2)
        self.assertEqual(run_claude(str(self.phai_wt), "echo hi && ls -l")[0], 0)

    def test_a_malformed_dot_git_still_reaches_the_ancestor_guard(self):
        bad = self.phai / "sub" / "bad"
        bad.mkdir(parents=True)
        (bad / ".git").write_text("gitdir: /nonexistent/x\n", encoding="utf-8")
        self.assertEqual(run_claude(str(bad), "pytest tests/")[0], 2)
        self.assertEqual(run_claude(str(bad), "echo ok")[0], 0)

    def test_the_tool_timeout_is_raised_to_cover_the_commands_own_limit(self):
        code, out, _ = run_claude(str(self.phai), "timeout 200 echo hi")
        self.assertEqual(code, 0)
        updated = json.loads(out)["hookSpecificOutput"]["updatedInput"]
        self.assertEqual(updated["timeout"], 210000)

    def test_a_broken_wrapper_refuses_instead_of_disappearing(self):
        broken, _ = make_project(
            self.root, name="broken-proj", body="raise RuntimeError('wrapper is broken')\n", worktree=False
        )
        code, _, err = run_claude(str(broken), "echo hi")
        self.assertEqual(code, 2)
        self.assertIn("guard raised an exception", err)

    def test_only_bash_calls_and_well_formed_events_are_inspected(self):
        self.assertEqual(run_claude(str(self.phai), "pytest tests/", tool="Write")[0], 0)
        self.assertEqual(run_claude(str(self.phai), "x", raw="not json at all"), (0, "", ""))

    def test_one_line_and_pure_config_and_legacy_wrappers_all_work(self):
        # 1. Pure CONFIG-only wrapper (no `problems()`, no `main()`).
        pure, _ = make_project(
            self.root,
            name="pure-cfg",
            body=(
                'CONFIG = {\n'
                '    "project_match": "/pure-cfg",\n'
                '    "command_rules": [{"pattern": r"\\bdanger\\b", "error": "danger blocked"}],\n'
                '}\n'
            ),
            worktree=False,
        )
        code, _, err = run_claude(str(pure), "danger")
        self.assertEqual(code, 2)
        self.assertIn("danger blocked", err)
        self.assertEqual(run_claude(str(pure), "echo ok")[0], 0)

        # 2. Wrapper that imports `problems` from `claude_guard` must not trip `evaluate_module`.
        imported, _ = make_project(
            self.root,
            name="imported-problems",
            body=(
                "import sys\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from claude_guard import problems, run_hook\n"
                'CONFIG = {"project_match": "/imported-problems", "test_runner": {"block": ["pytest"]}}\n'
                'if __name__ == "__main__":\n'
                "    raise SystemExit(run_hook(CONFIG))\n"
            ),
            worktree=False,
        )
        self.assertEqual(run_claude(str(imported), "pytest tests/")[0], 2)
        self.assertEqual(run_claude(str(imported), "echo ok")[0], 0)
        # Running the one-line wrapper directly as a script works too.
        wrapper_path = str(imported / ".claude/hooks/bash_guard.py")
        self.assertEqual(run_claude(str(imported), "pytest tests/", guard=[sys.executable, wrapper_path])[0], 2)
        self.assertEqual(run_claude(str(imported), "echo ok", guard=[sys.executable, wrapper_path])[0], 0)

        # 3. Legacy wrapper with custom module-level `problems(tool_input)` (used by both global launchers).
        legacy, _ = make_project(
            self.root,
            name="legacy-proj",
            body=(
                "import sys\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from claude_guard import protocol\n"
                'CONFIG = {"project_match": "/legacy-proj"}\n'
                "def problems(tool_input):\n"
                '    cmd = tool_input.get("command") or ""\n'
                '    extra = ["legacy custom block"] if "forbidden" in cmd and protocol.ALLOW_MARKER not in cmd else []\n'
                "    return extra + protocol.problems(tool_input, CONFIG)\n"
            ),
            worktree=False,
        )
        code, _, err = run_claude(str(legacy), "forbidden")
        self.assertEqual(code, 2)
        self.assertIn("legacy custom block", err)
        self.assertEqual(run_claude(str(legacy), "forbidden  # guard:allow ok")[0], 0)
        # run_hook takes only `config` (no `extra_problems` trap that global launchers would skip).
        self.assertEqual(list(inspect.signature(protocol.run_hook).parameters), ["config"])


def run_acp(cwd, command, *, tool="run_command", args=None):
    """Spawn the real ACP entry point; returns (exit code, decision or 'allow')."""
    call_args = dict(args or {}, CommandLine=command)
    event = {
        "hookEventName": "PreToolUse",
        "cwd": cwd,
        "workspacePaths": [cwd],
        "toolCall": {"id": "t", "name": tool, "args": call_args},
    }
    done = subprocess.run(
        [ACP_GUARD], input=json.dumps(event), capture_output=True, text=True, timeout=30, check=False
    )
    out = done.stdout.strip()
    return done.returncode, (json.loads(out).get("decision") if out else "allow")


class AcpWire(unittest.TestCase):
    """ACP refuses only with `{"decision": "deny"}` on stdout; exit 2 there silently allows."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.phai, self.phai_wt = make_project(
            self.root, name="demo-phai", config=PHAI_COMMAND_RULES_CONFIG, relative_gitdir=True
        )

    def test_a_refusal_is_a_deny_object_on_stdout_with_exit_0(self):
        self.assertEqual(run_acp(str(self.phai), "pytest tests/"), (0, "deny"))

    def test_an_ordinary_command_writes_nothing(self):
        self.assertEqual(run_acp(str(self.phai), "git status"), (0, "allow"))

    def test_a_linked_worktree_is_guarded_by_its_main_checkout(self):
        nested = self.phai_wt / "src"
        nested.mkdir(parents=True)
        self.assertEqual(run_acp(str(self.phai_wt), "pytest tests/"), (0, "deny"))
        self.assertEqual(run_acp(str(nested), "pytest tests/"), (0, "deny"))
        self.assertEqual(run_acp(str(self.phai_wt), "echo hi"), (0, "allow"))

    def test_an_explicitly_detached_call_waives_the_foreground_rules(self):
        self.assertEqual(
            run_acp(str(self.phai), "phai-ssh --deadline 900 'ls'", args={"WaitMsBeforeAsync": "500"}),
            (0, "allow"),
        )
        self.assertEqual(run_acp(str(self.phai), "sleep 300", args={"IsDaemon": "true"}), (0, "allow"))

    def test_the_runtime_default_wait_stays_foreground(self):
        self.assertEqual(
            run_acp(str(self.phai), "phai-ssh --deadline 900 'ls'", args={"WaitMsBeforeAsync": "10000"}),
            (0, "deny"),
        )
        self.assertEqual(run_acp(str(self.phai), "sleep 300", args={"IsDaemon": "false"}), (0, "deny"))
        self.assertEqual(run_acp(str(self.phai), "sleep 300"), (0, "deny"))

    def test_a_detached_call_is_still_refused_by_the_hard_rules(self):
        for command in ("pytest tests/", "git worktree add ../wt br", "phai-ssh 'uv sync'"):
            with self.subTest(command=command):
                self.assertEqual(run_acp(str(self.phai), command, args={"WaitMsBeforeAsync": "500"}), (0, "deny"))
                self.assertEqual(run_acp(str(self.phai), command, args={"IsDaemon": "true"}), (0, "deny"))

    def test_a_broken_wrapper_refuses_instead_of_disappearing(self):
        cases = (
            ("import_error", "raise RuntimeError('wrapper is broken')\n"),
            (
                "problems_error",
                'CONFIG = {"project_match": "/demo-proj"}\n'
                "def problems(_tool_input):\n"
                "    raise RuntimeError('wrapper is broken')\n",
            ),
        )
        for kind, body in cases:
            with self.subTest(kind=kind):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                main_repo, _ = make_project(Path(tmp.name), body=body, worktree=False)
                event = {
                    "hookEventName": "PreToolUse",
                    "cwd": str(main_repo),
                    "workspacePaths": [str(main_repo)],
                    "toolCall": {"id": "t", "name": "run_command", "args": {"CommandLine": "echo hi"}},
                }
                done = subprocess.run(
                    [ACP_GUARD],
                    input=json.dumps(event),
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                payload = json.loads(done.stdout)
                self.assertEqual(payload.get("decision"), "deny")
                reason = payload.get("reason", "")
                self.assertIn("guard raised an exception", reason)
                self.assertIn("Traceback", reason)
                self.assertIn("RuntimeError: wrapper is broken", reason)


class BackgroundMapping(unittest.TestCase):
    """`acp.to_tool_input` is the only place ACP's async signals become `run_in_background`."""

    def test_explicit_background_signals(self):
        for args, want in (
            ({"IsDaemon": True}, True),
            ({"IsDaemon": "true"}, True),
            ({"IsDaemon": "TRUE"}, True),
            ({"WaitMsBeforeAsync": "500"}, True),
            ({"WaitMsBeforeAsync": 500}, True),
            ({"WaitMsBeforeAsync": 250.0}, True),
            ({"WaitMsBeforeAsync": "0"}, True),
            ({"WaitMsBeforeAsync": "501"}, False),
            ({"WaitMsBeforeAsync": "5000"}, False),
            ({"WaitMsBeforeAsync": "10000"}, False),
            ({"IsDaemon": "false"}, False),
            ({"WaitMsBeforeAsync": "abc"}, False),
            ({"WaitMsBeforeAsync": None}, False),
            ({"WaitMsBeforeAsync": True}, False),
            ({"WaitMsBeforeAsync": "-5"}, False),
            ({}, False),
        ):
            with self.subTest(args=args):
                event = {"toolCall": {"args": dict(args, CommandLine="ls")}}
                self.assertEqual(acp.to_tool_input(event)["run_in_background"], want)


class RuleRegressionGuards(unittest.TestCase):
    """The checks these fixes exist for, read straight off the rule module."""

    def test_the_timeout_rule_scans_only_what_the_shell_runs(self):
        text = parse.executable_text('pgrep -af "sleep 100000"')
        self.assertEqual(timeout_rule.check(text, CONFIG), [])
        text = parse.executable_text("until [ -f x ]; do sleep 5; done")
        self.assertTrue(timeout_rule.check(text, CONFIG))

    def test_the_tool_timeout_ceiling_still_applies(self):
        self.assertTrue(reasons("echo hi", timeout=400000))


class CodexBashGuardAndSessionContext(unittest.TestCase):
    """Wire tests for `bin/codex-bash-guard` (PreToolUse Bash guard + SessionStart AGENTS.local.md)."""

    def _run(self, event, *extra_args):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return subprocess.run(
            [CODEX_GUARD, *extra_args],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=env,
        )

    def test_codex_waiter_background_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = make_project(Path(tmp), worktree=True)
            for extra, expected in (
                ({}, 2), ({"yield_time_ms": 501}, 2), ({"yield_time_ms": 500}, 0),
                ({"run_in_background": True}, 0), ({"yield_time_ms": 1, "run_in_background": False}, 2),
            ):
                result = self._run({"cwd": str(repo), "tool_name": "exec_command",
                                    "tool_input": {"cmd": ["phai-wait", "job", "log"], **extra}})
                self.assertEqual(result.returncode, expected, (extra, result.stderr))
                self.assertEqual(result.stdout, "")

    def test_pretooluse_enforces_project_rules_from_checkout_and_worktree_without_updated_input(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        main_repo, worktree = make_project(Path(tmp.name), worktree=True)

        for cwd in (main_repo, worktree):
            with self.subTest(cwd=cwd.name):
                blocked = self._run(
                    {"hook_event_name": "PreToolUse", "cwd": str(cwd), "tool_name": "Bash", "tool_input": {"command": "pytest tests/"}}
                )
                self.assertEqual(blocked.returncode, 2)
                self.assertIn("pytest blocked", blocked.stderr)

                # Codex argv-list / exec_command shape is normalized identically.
                blocked_argv = self._run(
                    {
                        "hook_event_name": "PreToolUse",
                        "cwd": str(cwd),
                        "tool_name": "exec_command",
                        "tool_input": {"cmd": ["git", "worktree", "add", "../wt", "feat"]},
                    }
                )
                self.assertEqual(blocked_argv.returncode, 2)
                self.assertIn("worktree add blocked", blocked_argv.stderr)

                # Allowed long-deadline command must NOT emit Claude Code's `updatedInput` JSON on stdout.
                allowed_long = self._run(
                    {
                        "hook_event_name": "PreToolUse",
                        "cwd": str(cwd),
                        "tool_name": "Bash",
                        "tool_input": {"command": "phai-ssh --deadline 180 'echo hi'"},
                    }
                )
                self.assertEqual(allowed_long.returncode, 0, allowed_long.stderr)
                self.assertEqual(allowed_long.stdout.strip(), "")

        # Outside every guarded checkout stays allowed.
        outside = Path(tmp.name) / "unmanaged"
        outside.mkdir()
        res = self._run(
            {"hook_event_name": "PreToolUse", "cwd": str(outside), "tool_name": "Bash", "tool_input": {"command": "pytest tests/"}}
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.strip(), "")

    def test_session_start_injects_agents_local_md_from_main_and_worktree(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        main_repo, worktree = make_project(Path(tmp.name), worktree=True)
        local_md = main_repo / "AGENTS.local.md"
        local_md.write_text("# Demo Local Facts\n- tool: demo-ssh\n", encoding="utf-8")

        for cwd in (main_repo, worktree):
            with self.subTest(cwd=cwd.name):
                res = self._run(
                    {"hook_event_name": "SessionStart", "cwd": str(cwd), "source": "startup"},
                    "--session-start",
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = json.loads(res.stdout)
                out = payload["hookSpecificOutput"]
                self.assertEqual(out["hookEventName"], "SessionStart")
                self.assertIn("# Demo Local Facts", out["additionalContext"])
                self.assertIn("demo-ssh", out["additionalContext"])
                self.assertIn("bash_guard.py", out["additionalContext"])

        outside = Path(tmp.name) / "plain"
        outside.mkdir()
        empty = self._run(
            {"hook_event_name": "SessionStart", "cwd": str(outside), "source": "startup"},
            "--session-start",
        )
        self.assertEqual(empty.returncode, 0)
        self.assertEqual(empty.stdout.strip(), "")


class ArgvPolicy(unittest.TestCase):
    config = {
        "raw_ssh": {"hosts": ["phai-*", "example.net", "10.0.0.2"], "error": "raw"},
        "systemd_run": {"block_wait": True, "error": "blocking"},
    }

    def test_waiter_limits(self):
        for cmd, expected in (
            ("phai-wait --on cpu job x", 14400),
            ("areal-wait --every 1 job x --max 60", 14400),
            ("env A=x /bin/phai-wait --on cpu --stall 2 --fail-on '--max 2' --max '60' job x", 60),
            ('bash -lc "phai-wait --max=290 job x"', 290),
            ('phai-wait --max="60" job x && phai-wait --max 291 job x', 291),
            ("phai-wait --max 30 job x --max 999", 30),
            ("echo phai-wait job x # phai-wait", 0),
            ("cat <<'EOF'\nphai-wait job x\nEOF", 0),
            ("bash -s <<'EOF'\nphai-wait job x\nEOF", 14400),
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(timeout_rule.foreground_need(cmd, {}), expected)
                self.assertEqual(bool(reasons(cmd)), expected > 290)
                self.assertFalse(reasons(cmd, run_in_background=True))
        self.assertFalse(reasons("phai-wait job x", {"timeout": {"wait_deadlines": 0}}))
        self.assertTrue(reasons("other-wait job x", {"timeout": {"wait_deadlines": {"other-wait": 500}}}))

    def test_proxy_jump_hosts(self):
        for cmd in (
            "ssh -J phai-ailab example.org",
            "ssh -vJother,user@phai-ailab:22 example.org",
            "scp -J user@[10.0.0.2]:22 local example.org:file",
            "scp -o ProxyJump=phai-ailab example.org:file .",
            "ssh -oproxyjump=other,USER@EXAMPLE.NET:2222 example.org",
            'ssh -o "ProxyJump phai-ailab" example.org',
            "ssh -J other phai-ailab",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(reasons(cmd, self.config, run_in_background=True), ["raw"])
        for cmd in (
            "ssh -J other example.org", "scp -o ProxyJump=other local example.org:file",
            "ssh -o User=phai-ailab example.org", "ssh example.org echo -J phai-ailab",
        ):
            self.assertFalse(reasons(cmd, self.config), cmd)

    def test_hard_rules(self):
        for cmd, message in (
            ('scp "lgx@phai-labs-cpu:/a b" .', "raw"),
            ('scp -rP 22 file "user@[10.0.0.2]:dir with spaces"', "raw"),
            ("ssh -vo 'BatchMode=yes' -p22 -- user@EXAMPLE.NET", "raw"),
            ("sudo -u ssh ssh phai-x", "raw"),
            ("sudo -u bob /usr/bin/ssh -i 'a key' [phai-a]", "raw"),
            ("bash -c 'ssh phai-x true'", "raw"),
            ("phai-ssh-cpu 'bash -s' <<'EOF'\nsystemd-run -GP x\nEOF", "blocking"),
            ("""phai-ssh-cpu 'systemd-run "--wait" x'""", "blocking"),
            ("systemd-run --unit name --property A=B -Gt x", "blocking"),
            ("systemd-run -u name --pipe x", "blocking"),
            ("systemd-run --pty x", "blocking"),
            ("systemd-run -P x", "blocking"),
            ("systemd-run -t x", "blocking"),
        ):
            for bg in (True, False):
                with self.subTest(cmd=cmd, bg=bg):
                    self.assertEqual(reasons(cmd, self.config, run_in_background=bg), [message])

    def test_data_and_unrelated_commands(self):
        for cmd in (
            "ssh -i phai-x other echo phai-x", "scp -P 22 phai-x local", "scp ./phai-x:file .",
            "git clone ssh://phai-x/repo", "git push phai-x branch", "git fetch phai-x",
            "ssh-add phai-x", "ssh-keygen -F phai-x", "echo ssh phai-x", "# ssh phai-x",
            "cat <<'EOF'\nssh phai-x\nEOF", "phai-ssh 'cat > foo' <<'EOF'\nsystemd-run --wait x\nEOF",
            "systemd-run --collect echo --wait", "systemd-run -- --pipe", "systemd-run -pType=test echo -t",
            "phai-ssh-cpu 'systemd-run --collect --unit=x echo -P'", "echo systemd-run --wait",
        ):
            self.assertFalse(reasons(cmd, self.config), cmd)


if __name__ == "__main__":
    unittest.main()
