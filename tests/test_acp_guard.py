"""Wire-format tests for the ACP adapter (`bin/acp-bash-guard`).

Asserts what goes over the wire in Antigravity ACP's dialect: exit 0 with `{"decision": "deny"}` on
stdout refuses; exit 0 with empty stdout allows (never `{"decision": "allow"}`, which would bypass
ACP's own permission prompts). Fully self-contained in temporary fixture checkouts so CI and local
runs behave identically.
"""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = str(ROOT / "bin" / "acp-bash-guard")

AREAL_WRAPPER_CONFIG = {
    "project_match": "/demo-areal",
    "test_runner": {"block": []},
    "filesystem_scan": {"roots": ["/", "/home", "/root", "/tmp"], "max_depth": 4},
    "timeout": {
        "foreground_limit": 300,
        "sleep_limit": 60,
        "ssh_deadlines": {"phai-ssh": 100, "areal-ssh": 100, "dj-ssh": 100},
    },
    "command_rules": [
        {
            "target": r"(?<![\w./-])(areal-ssh(?:(?!--on\s+gpu)[^'\"|;&])*--on\s+dev|phai-ssh)\b",
            "scope": "command",
            "pattern": r"(?<![\w./-])(?:\S*/)?(?:pytest|py\.test)\b(?![\w.-])|(?<![\w./-])uv\s+sync\b",
            "error": "dev machine load blocked",
        },
        {
            "target": r"(?<![\w./-])areal-ssh\b",
            "scope": "remote",
            "pattern": r"(?<![\w./-])git\b[^|;&\n]{0,80}?(?<![\w./-])(?:commit|push)\b",
            "error": "remote git commit/push blocked",
        },
    ],
}

PHAI_WRAPPER_CONFIG = {
    "project_match": "/demo-phai",
    "test_runner": {"block": ["pytest", "py.test"], "block_via_ssh": True, "error": "pytest blocked"},
    "filesystem_scan": {"roots": ["/", "/home", "/root", "/tmp"], "max_depth": 4},
    "timeout": {"foreground_limit": 300, "sleep_limit": 60, "ssh_deadlines": {"phai-ssh": 100}},
    "worktree_add": {"error": "worktree add blocked"},
}

AREAL_REFUSED = [
    'areal-ssh --on dev "pytest tests/"',
    'areal-ssh "cd $D/Areal && git commit -m x"',
    "areal-ssh <<'EOF'\ngit commit -m x\nEOF",
    "areal-ssh 'bash -s' <<'EOF'\ngit push origin main\nEOF",
    "areal-ssh --deadline 400 'ls'",
    "sleep 300",
    'find / -name "*.pt"',
]
AREAL_ALLOWED = [
    "echo hi && ls -l",
    "sleep 300  # guard:allow user asked",
    "uv run pytest tests/test_x.py",
    "git push ailab main && areal-ssh 'git fetch ailab && git merge --ff-only ailab/main'",
    "cat > doc.md <<'EOF'\npytest tests/\nEOF",
    "find . -maxdepth 2 -name x",
]


def write_wrapper(repo: Path, config: dict) -> Path:
    hooks = repo / ".claude" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    # Declarative CONFIG-only wrapper (zero custom parser code or main() boilerplate).
    (hooks / "bash_guard.py").write_text(f"CONFIG = {config!r}\n", encoding="utf-8")
    return repo


def verdict(cwd, command, tool="run_command"):
    """What the guard actually writes on stdout, reduced to 'deny' or 'allow'."""
    event = {
        "hookEventName": "PreToolUse",
        "cwd": str(cwd),
        "workspacePaths": [str(cwd)],
        "toolCall": {"id": "t", "name": tool, "args": {"CommandLine": command}},
    }
    done = subprocess.run(
        [GUARD], input=json.dumps(event), capture_output=True, text=True, timeout=30, check=False
    )
    assert done.returncode == 0, f"the guard must not exit non-zero: {done.stderr}"
    out = done.stdout.strip()
    return json.loads(out).get("decision") if out else "allow"


class FixtureCheckouts(unittest.TestCase):
    """Per-project declarative wrappers judged through the global ACP registration."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.areal = write_wrapper(self.root / "demo-areal", AREAL_WRAPPER_CONFIG)
        self.phai = write_wrapper(self.root / "demo-phai", PHAI_WRAPPER_CONFIG)
        self.outside = self.root / "unmanaged"
        self.outside.mkdir()

    def test_the_wrappers_own_refusals_reach_the_wire_as_deny(self):
        for command in AREAL_REFUSED:
            with self.subTest(command=command.splitlines()[0]):
                self.assertEqual(verdict(self.areal, command), "deny")

    def test_ordinary_commands_and_the_escape_hatch_are_not_denied(self):
        for command in AREAL_ALLOWED:
            with self.subTest(command=command.splitlines()[0]):
                self.assertEqual(verdict(self.areal, command), "allow")

    def test_each_project_keeps_its_own_rules(self):
        """One global registration, per-project scope: the same command differs by checkout."""
        self.assertEqual(verdict(self.phai, "pytest tests/"), "deny")
        self.assertEqual(verdict(self.areal, "uv run pytest tests/test_x.py"), "allow")

    def test_a_directory_outside_every_guarded_project_is_untouched(self):
        self.assertEqual(verdict(self.outside, "find / -name x"), "allow")


class EventShapes(unittest.TestCase):
    """ACP hands the hook arbitrary tool calls; only the shell tool is ours to judge."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.areal = write_wrapper(self.root / "demo-areal", AREAL_WRAPPER_CONFIG)

    def test_only_the_shell_tool_is_inspected(self):
        self.assertEqual(verdict(self.areal, "find / -name x", tool="write_file"), "allow")

    def test_a_malformed_event_does_not_crash_the_session(self):
        done = subprocess.run(
            [GUARD], input="not json at all", capture_output=True, text=True, timeout=30, check=False
        )
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
