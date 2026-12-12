# Contributing

Follow the current user-authorized task scope.

## Reconcile documentation before delivery

Update affected usage in its owning guide. Consult [ADRs](docs/decisions/README.md)
when changing a durable architectural choice: state ownership, component
responsibilities, cross-component contracts or a costly-to-reverse dependency.
Routine fixes, test/CI maintenance and reinstalls normally need no ADR or
"no ADR change" declaration. A diff touching an ADR-related component alone is
not a trigger. When a significant decision changes, explain its rationale and
trade-offs using the existing project format; do not turn each PR into a record.
The Agent makes this judgment; runtime and hooks do not infer decisions.

## Keep failure coverage, not a fixed test inventory

No particular test method is indispensable. Retain a check only while a current
consumer needs its protected behavior, or as an explicitly historical check.
For a retained scenario, identify the concrete failure, its input and observable
result, the closest overlapping test, and the cheaper alternative. Prefer the
alternative when it preserves that failure detection. A passing result or a
large count is not a reason to retain a test.

Use direct functions for input/rule matrices. Keep representative CLI, installer
and hook tests where argument forwarding, exit status, disk effects or process
lifecycle are the risk; a function-only test cannot observe those boundaries.
Do not mock the behavior being claimed. Shared helper setup is useful; combining
method names without reducing setup/execution does not itself make tests cheaper.
Source checks may guard a fixed package contract but cannot prove execution.

When changing a guard or replacing a weak test, break the relevant behavior in
an isolated copy and check that the intended assertion fails, rather than an
import/setup error. Production bypass switches are not a testing requirement.

## Run and scope regressions

Use Python 3.11+ in an isolated environment, with Git and Bash on PATH.
The suites need no third-party packages.

```bash
python3 scripts/run_regression_tests.py active
python3 scripts/run_regression_tests.py <suite>
```

`active` runs every active suite in parallel (each in its own process to avoid
Python module-name collisions); pass one suite name below for local work. A root
test module has one owner; a new unclassified module fails explicitly. Empty or
entirely skipped selected suites, failed imports and failed assertions fail.
Partial skips remain visible and do not establish platform coverage.

| Suite | Reason to keep this boundary | Thinner execution / limits |
|---|---|---|
| `bash-guard` | Stateless PreToolUse engine (`claude_guard`) and launchers (`claude-bash-guard`, `acp-bash-guard`) must enforce project rules and emit runtime-specific refusal wire formats | In-process rule tests plus subprocess wire tests against temporary fixture checkouts |
| `claude-adapter` | Settings edits, skill links and the managed rule file touch the user's Claude profile and must keep foreign settings and entries | Temporary profiles with fixture install roots; no Claude CLI writes |
| `ci-watch` | GitHub PR check polling must distinguish pass (0), failure (1), and absent checks (2) | Deterministic stubbed `gh` responses in temporary directories |
| `installation` | Direct checkout install-root symlink, legacy `~/.local/share/agent-tools` cleanup, launcher and `claude_guard` symlinks, 20-skill linking, and plain-directory backup affect user state | Isolated temporary HOME profiles running `scripts/install.sh` and `scripts/install_skills.py` |
| `worktrees` | Git worktree operations must respect paths, ownership, unsupported flags and existing state | Temporary Git repositories on component/installer changes |

No green CI run establishes coverage of product behavior for which no test exists.

## CI and historical checks

`agent-tools-regression` checks whitespace (`git diff --check`) and runs all
active suites on PRs, main pushes and manual dispatch. The `main` ruleset
requires its `regression` status check; renaming the job requires changing the
ruleset in the same step. CI repeats regression tests; it is not another
independent test population. Independent review evaluates requirements,
implementation and gaps, not another numerical suite.

The `repository` alias runs every top-level test module in one pass.

Native Windows deployment, writing quality and live service behavior need their own real-scene checks.
They must not be claimed from these deterministic suites.

## Shared writing contract

`shared/writing/reader-facing-contract.md` is the single source of the shared writing contract.
