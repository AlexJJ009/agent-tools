"""Exercise the WSL-local waiter with a fake sibling SSH wrapper and no network."""

import contextlib
import io
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

WAITER = Path.home() / ".local/bin/phai-wait"

STUB = r"""#!/usr/bin/env python3
import io, json, os, subprocess, sys, urllib.request, urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlparse

root = Path(__file__).parent
with (root / "calls").open("a") as calls:
    print(json.dumps(sys.argv[1:]), file=calls)
index = len((root / "calls").read_text().splitlines()) - 1
steps = json.loads((root / "steps").read_text())
step = steps[min(index, len(steps)-1)]
if "exit" in step:
    print(step.get("stdout", ""))
    sys.exit(step["exit"])
assert sys.argv[1] == "--deadline" and sys.argv[3:] == ["python3 -B -"]
log = root / "a log"
if "rotate" in step:
    log.rename(root / "previous")
if "write" in step:
    log.write_text(step["write"])
if "append" in step:
    with log.open("a") as f:
        f.write(step["append"])
if "receipt" in step:
    (root / "a log.rc").write_text(step["receipt"])
if "denied" in step:
    original_open = Path.open
    def guarded_open(path, *args, **kwargs):
        if path == root / step["denied"]:
            raise PermissionError("Permission denied")
        return original_open(path, *args, **kwargs)
    Path.open = guarded_open

def status(argv):
    assert argv[:-1] == ["/usr/local/bin/phai", "--json", "status"]
    return json.dumps(step[argv[-1]]) if argv[-1] in step else "bad json"

def unit(argv, **kw):
    assert argv[0:2] == ["systemctl", "show"] and argv[-2:] == ["--", "test"]
    return subprocess.CompletedProcess(argv, 0, step["unit"], "")

def release(url, **kw):
    parts = urlparse(url)
    assert parts.netloc == "127.0.0.1:8740" and parts.path == "/v1/releases/status"
    key, = parse_qs(parts.query)["address"]
    if key not in step:
        raise urllib.error.HTTPError(url, 404, "missing", {}, None)
    return io.BytesIO(json.dumps(step[key]).encode())

subprocess.check_output = status
subprocess.run = unit
urllib.request.urlopen = release
if "transport" in step:
    with (root / step["transport"]).open("ab") as stream:
        stream.write(b"progress")
if "runner" in step:
    proc = root / "99999999"
    proc.mkdir(exist_ok=True)
    argv = ["/venv/bin/phai-admin", "suite-runner", "--commit", "0e68b40a", *step["runner"]]
    (proc / "cmdline").write_bytes(os.fsencode("\0".join(argv) + "\0"))
    original_resolve = Path.resolve
    def resolve(path, *args, **kwargs):
        if path.is_relative_to(proc / "cwd"):
            if "cwd" in step:
                return original_resolve(root / path.relative_to(proc / "cwd"))
            raise PermissionError("root-owned cwd")
        return original_resolve(path, *args, **kwargs)
    Path.resolve = resolve

original_glob = Path.glob
def glob(path, pattern):
    if path == Path("/proc") and "runner" in step:
        return [proc]
    if path.name == "phai-cpu-deploy":
        path = root
    return original_glob(path, pattern)
Path.glob = glob
if step.get("self_match"):
    original_read_bytes = Path.read_bytes
    def read_bytes(path):
        if path.name == "cmdline" and path.parent.name in {str(os.getpid()), str(os.getppid())}:
            return b"deploy.sh\0suite_runner\0--output\0" + os.fsencode(root) + b"\0"
        return original_read_bytes(path)
    Path.read_bytes = read_bytes
exec(sys.stdin.read())
"""


class Clock:
    now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@unittest.skipUnless(WAITER.exists(), "WSL-local phai-wait is not installed")
class Waiter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.root / "phai-wait"
        self.log = self.root / "a log"
        shutil.copy(WAITER, self.script)
        for wrapper in ("phai-ssh-cpu", "phai-ssh"):
            path = self.root / wrapper
            path.write_text(STUB)
            path.chmod(0o755)
        self.main = runpy.run_path(str(self.script))["main"]

    def wait(self, *args, steps=({},), code=0, cpu=True):
        (self.root / "steps").write_text(json.dumps(steps))
        calls = self.root / "calls"
        calls.unlink(missing_ok=True)
        argv = [str(self.script), "--every", "1", "--max", "15"]
        if cpu:
            argv += ["--on", "cpu"]
        argv += list(map(str, args))
        self.clock = Clock()
        output = io.StringIO()
        with (
            patch.object(sys, "argv", argv),
            patch.dict(self.main.__globals__, time=self.clock),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            try:
                result = self.main()
            except SystemExit as exc:
                result = exc.code
        self.calls = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
        self.assertEqual(result, code, (argv, output.getvalue(), self.calls))
        return output.getvalue()

    def test_validation_before_ssh(self):
        for args in (
            ["--max", "0", "job", "a"],
            ["--every", "-1", "job", "a"],
            ["--stall", "-1", "job", "a"],
            ["--fail-on", "[", "job", "a"],
            ["--fail-on", "x", "suite", "a"],
            ["unit", "test"],
            ["--stall", "2", "sync", "a"],
            ["run"],
            ["--on", "ailab", "--stall", "1", "job", "a"],
            ["--on", "ailab", "--fail-on", "x", "job", "a"],
        ):
            self.wait(*args, code=2)
            self.assertFalse(self.calls)

    def test_ailab_and_wrong_landing(self):
        out = self.wait("sync", "a b", "--max", "20", steps=[{"exit": 1}, {"exit": 0, "stdout": "ok"}], cpu=False)
        self.assertEqual(out, "ok\n")
        self.assertEqual(
            self.calls[0], ["--on", "ailab", "--deadline", "15", "/root/phai-dev/bin/check.sh sync 'a b' --max 20"]
        )
        self.wait("job", self.log, steps=[{"exit": 99}], code=99)
        self.assertEqual(len(self.calls), 1)

    def test_deadline_bounds_poll_and_sleep(self):
        self.wait("--max", "4", "job", self.log, code=3)
        self.assertFalse(self.calls)
        out = self.wait("--max", "6", "job", self.log, code=3)
        self.assertIn("timeout after 6s", out)
        self.assertEqual([call[1] for call in self.calls], ["6", "5"])
        self.wait("--max", "61", "--every", "90", "job", self.log, code=3)
        self.assertEqual(self.calls[0][1], "60")
        self.assertEqual(self.clock.now, 61)

    def test_unreadable_job_evidence(self):
        for name in ("a log.rc", "a log"):
            with self.subTest(name=name):
                step = {"write": "finished", "receipt": "0", "denied": name}
                out = self.wait("job", self.log, steps=[step], code=2)
                self.assertEqual(len(self.calls), 8)
                self.assertEqual(out.strip(), f"cannot read {self.root / name}: Permission denied")

    def test_timeout_after_ssh_exits_before_killpg(self):
        with patch("subprocess.Popen") as spawn, patch("os.killpg", side_effect=ProcessLookupError) as kill:
            child = spawn.return_value.__enter__.return_value
            child.communicate.side_effect = subprocess.TimeoutExpired("phai-ssh-cpu", 15)
            out = self.wait("job", self.log, code=3)
            kill.assert_called_once()
            self.assertIn("timeout after 15s", out)

    def test_real_deadline_interrupts_unresponsive_wrapper(self):
        (self.root / "phai-ssh-cpu").write_text("#!/bin/sh\nexec sleep 20\n")
        start = time.monotonic()
        result = subprocess.run(
            [self.script, "--on", "cpu", "--max", "5", "job", self.log],
            check=False,
            timeout=8,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("timeout after 5s", result.stdout)
        self.assertAlmostEqual(time.monotonic() - start, 5, delta=1)

    def test_self_and_parent_do_not_keep_jobs_alive(self):
        log = self.root / "a.log"
        log.write_text("== start\nDEPLOY-DONE abc\n")
        (self.root / "suite.json").write_text('{"completed":false,"cleanup":true}')
        self.wait("deploy", log, steps=[{"self_match": True}])
        self.wait("suite", self.root, steps=[{"self_match": True}])
        with subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()", "phai_relay.ops.deploy"], stdin=subprocess.PIPE
        ) as runner:
            try:
                self.wait("--stall", "1", "deploy", log, code=4)
            finally:
                runner.terminate()

    def test_job_final_poll_and_context_cap(self):
        out = self.wait(
            "--fail-on",
            "FATAL",
            "job",
            self.log,
            code=5,
            steps=[
                {"write": "normal\nFAT"},
                {"append": "AL " + "x" * 2000 + "\nFATAL\n" * 20, "receipt": "EXIT=0\n"},
            ],
        )
        self.assertIn("FAIL-FAST matched /FATAL/", out)
        self.assertIn("remote workload was not terminated", out)
        self.assertLessEqual(len(out.split("\n", 1)[1].rstrip()), 1500)
        out = self.wait("job", self.log, steps=[{"write": "gone\n" + "here\n" * 15, "receipt": "7"}])
        self.assertEqual(out, "EXIT=7\n" + "here\n" * 15)

    def test_truncated_and_rotated_logs(self):
        for step in ({"write": "bad\n"}, {"rotate": True, "write": "bad\ncontinued\n"}):
            self.wait("--fail-on", "^bad", "job", self.log, steps=[{"write": "earlier\n"}, step], code=5)
            self.assertEqual(len(self.calls), 2)

    def test_stall_resets_on_progress_and_transport_failure(self):
        for failure in ({"exit": 1}, {"exit": 255}, {"exit": 0, "stdout": "not json"}):
            out = self.wait(
                "--stall",
                "1",
                "job",
                self.log,
                code=4,
                steps=[{"write": "a", "receipt": "unfinished"}, failure, {}, {"append": "b"}, {}],
            )
            self.assertEqual(len(self.calls), 5)
            self.assertIn("STALLED after 1s", out)
            self.assertIn("ab", out)

    def test_unit_requires_durable_evidence_after_collect(self):
        missing = {"unit": "LoadState=not-found\nActiveState=inactive"}
        self.wait("--stall", "1", "unit", "test", self.log, steps=[missing], code=2)
        self.assertEqual(len(self.calls), 8)
        out = self.wait(
            "unit",
            "test",
            self.log,
            steps=[{"unit": "LoadState=loaded\nActiveState=deactivating", "receipt": "EXIT=9"}, missing],
        )
        self.assertEqual(len(self.calls), 2)
        self.assertIn("EXIT=9", out)
        (self.root / "a log.rc").unlink()
        failed = {"unit": "LoadState=loaded\nActiveState=failed\nResult=exit-code\nExecMainStatus=3"}
        self.assertIn(
            "UNIT-FAILED Result=exit-code ExecMainStatus=3", self.wait("unit", "test", self.log, steps=[failed])
        )

    def test_suite_root_runner_with_inaccessible_cwd(self):
        directory = self.root / "suite-x"
        directory.mkdir()
        (directory / "suite.json").write_text(
            '{"completed":false,"status":"unfinished","error":"host evidence not received"}'
        )
        for args in (["--output", str(directory)], [f"--output={directory}"], ["--output", directory.name]):
            with self.subTest(args=args):
                self.wait("--stall", "1", "suite", directory, steps=[{"runner": args}], code=4)
        for suffix in ("other/suite-x", "x"):
            step = {"runner": ["--output", suffix]}
            self.assertIn("OUTCOME=unfinished", self.wait("suite", directory, steps=[step]))
        unrelated = {"runner": ["--source", str(directory), "--output=other"], "cwd": True}
        self.assertIn("OUTCOME=unfinished", self.wait("suite", directory, steps=[unrelated]))

    def test_suite_transport_liveness_and_progress(self):
        (self.root / "suite.json").write_text(
            '{"completed":false,"status":"unfinished","error":"host evidence not received"}'
        )
        (self.root / "transport.tar").touch()
        steps = [{}, {"transport": "transport.tar"}, {"transport": "transport.txt"}, {}]
        self.wait("--stall", "1", "suite", self.root, steps=steps, code=4)
        self.assertEqual(len(self.calls), len(steps))
        (self.root / "transport.tar").unlink()
        self.assertIn("OUTCOME=unfinished", self.wait("suite", self.root))

    def test_suite_liveness_and_outcomes(self):
        record = self.root / "suite.json"
        for rc, outcome in ((0, "passed"), (1, "tests_failed")):
            record.write_text(json.dumps({"completed": True, "exit_code": rc, "counts": {"tests": 19}}))
            self.assertIn("OUTCOME=" + outcome, self.wait("suite", self.root))
        record.write_text('{"completed":false,"status":"unfinished"}')
        self.assertIn("OUTCOME=unfinished", self.wait("suite", self.root))
        with subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()", "suite-runner", "--output", str(self.root)],
            stdin=subprocess.PIPE,
        ) as runner:
            try:
                self.wait("--stall", "1", "suite", self.root, code=4)
            finally:
                runner.terminate()

    def test_deploy_latest_block_and_prefix(self):
        log = self.root / "deploy-cpu-abc.log"
        for marker in ("DEPLOY-INSTALLED", "DEPLOY-FAILED", "DEPLOY-DONE"):
            log.write_text("== check\n" + marker + " abc\n")
            self.assertIn(marker, self.wait("deploy", "ab"))
        with log.open("a") as f:
            f.write("== start\n")
        self.wait("--stall", "1", "deploy", log, code=4)
        (self.root / "deploy-cpu-abc-fast.log").touch()
        out = self.wait("deploy", "abc", code=2)
        self.assertIn("abc-fast.log", out)
        self.assertIn("abc.log", out)

    def test_run_and_release_states(self):
        runs = {"a": {"state": "success", "scores": [1]}, "b": {"state": "failed", "error": "oops"}}
        out = self.wait("run", "a", "b", steps=[{"a": {"state": "done"}, "b": runs["b"]}, runs])
        self.assertEqual(len(self.calls), 2)
        self.assertIn("scores", out)
        self.assertIn("oops", out)
        self.wait("run", "missing", code=2)
        addr = "pkg?a+b&c"
        releases = {addr: {"state": "legacy"}, "b": {"state": "ready"}, "c": {"state": "failed"}}
        self.wait("release", addr, "b", "c", steps=[releases])
        self.wait("release", addr, steps=[{}, {addr: {"state": "absent"}}, releases])
        self.assertEqual(len(self.calls), 3)
