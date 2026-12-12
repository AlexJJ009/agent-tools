#!/usr/bin/env python3
"""Run component regression suites: all active suites, or one named suite."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
# One test file belongs to one automatic group. The repository alias is retained
# for a deliberate full top-level run; it is not also run by `active`.
ROOT_GROUPS = {
    'bash-guard': ('test_claude_guard.py', 'test_acp_guard.py'),
    'claude-adapter': ('test_install_claude.py',),
    'ci-watch': ('test_ci_watch.py',),
    'installation': ('test_install_*',),
}
SUITES = {
    'repository': 'tests',
    **{name: 'tests' for name in ROOT_GROUPS},
    'worktrees': 'skills/manage-worktrees/tests',
}
ACTIVE = tuple(name for name in SUITES if name != 'repository')
SHARDED_SUITES = {'worktrees': 4}


def root_group(filename):
    for name, patterns in ROOT_GROUPS.items():
        if any(fnmatch.fnmatchcase(filename, pattern) for pattern in patterns):
            return name
    raise ValueError(f'Unclassified top-level test module: {filename}')


class ExecutionResult(unittest.TextTestResult):
    # unittest counts skipped subtests separately from testsRun.
    executed_success = False

    def addSuccess(self, test):
        self.executed_success = True
        super().addSuccess(test)

    def addSubTest(self, test, subtest, err):
        if err is None:
            self.executed_success = True
        super().addSubTest(test, subtest, err)


def _flatten_tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten_tests(item)
        else:
            yield item


def _parse_shard(spec):
    if not spec:
        return None
    parts = spec.split('/')
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError(f'Invalid shard spec {spec!r}; expected INDEX/TOTAL (e.g. 0/4)')
    index, total = int(parts[0]), int(parts[1])
    if total < 1 or not (0 <= index < total):
        raise ValueError(f'Shard index out of range: {spec!r}')
    return index, total


def run_directory(directory, stream=None, group=None, shard=None):
    """Import errors, assertions, and empty/all-skipped discovery fail the command."""
    stream = stream or sys.stderr
    loader = unittest.TestLoader()
    if group:
        files = [p for p in sorted(directory.glob('test_*.py')) if root_group(p.name) == group]
        suite = unittest.TestSuite(loader.discover(str(directory), pattern=p.name) for p in files)
    else:
        suite = loader.discover(str(directory))
    if shard is not None:
        index, total = shard
        tests = sorted(_flatten_tests(suite), key=lambda t: t.id())
        suite = unittest.TestSuite(t for i, t in enumerate(tests) if i % total == index)
    if not suite.countTestCases():
        print(f'No tests discovered: {directory} ({group or "all"})', file=stream)
        return 1
    result = unittest.TextTestRunner(stream=stream, verbosity=2, resultclass=ExecutionResult).run(suite)
    if result.wasSuccessful() and not result.executed_success:
        print('All discovered tests were skipped; no behavior was checked.', file=stream)
        return 1
    return 0 if result.wasSuccessful() else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suite', choices=('active', *SUITES), default='active', nargs='?')
    parser.add_argument('--list', action='store_true', help='Print the active suites without executing')
    parser.add_argument('--shard', help='Run deterministic slice INDEX/TOTAL of a single suite (0-based)')
    args = parser.parse_args()
    if args.list and args.suite != 'active':
        parser.error('--list applies only to active')
    if args.shard and args.suite == 'active':
        parser.error('--shard applies to a single suite, not active')
    if args.suite == 'active':
        selected = ACTIVE
        if args.list:
            print(' '.join(selected))
            return 0
        print('Selected component suites: ' + ', '.join(selected), flush=True)
        jobs = []
        for name in selected:
            shards = SHARDED_SUITES.get(name, 1)
            if shards > 1:
                for index in range(shards):
                    jobs.append([sys.executable, __file__, name, '--shard', f'{index}/{shards}'])
            else:
                jobs.append([sys.executable, __file__, name])
        workers = min(len(jobs), max(1, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(
                lambda cmd: subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True),
                jobs,
            ))
        for res in results:
            if res.stdout:
                sys.stdout.write(res.stdout)
                sys.stdout.flush()
            if res.stderr:
                sys.stderr.write(res.stderr)
                sys.stderr.flush()
        return int(any(res.returncode for res in results))
    sys.path.insert(0, str(ROOT))
    shard = _parse_shard(args.shard) if args.shard else None
    return run_directory(ROOT / SUITES[args.suite], group=args.suite if args.suite in ROOT_GROUPS else None, shard=shard)


if __name__ == '__main__':
    raise SystemExit(main())
