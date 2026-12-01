import importlib.util
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "agent_wt.py"
SPEC = importlib.util.spec_from_file_location("agent_wt", SCRIPT)
assert SPEC and SPEC.loader
agent_wt = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = agent_wt
SPEC.loader.exec_module(agent_wt)


def run(argv, cwd, env=None, check=True):
    completed = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and completed.returncode != 0:
        raise AssertionError(
            f"command failed: {argv}\nstdout={completed.stdout}\nstderr={completed.stderr}"
        )
    return completed


class AgentWtTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.repo = self.base / "code" / "demo"
        self.repo.mkdir(parents=True)
        run(["git", "init", "-b", "main"], self.repo)
        run(["git", "config", "user.name", "Test User"], self.repo)
        run(["git", "config", "user.email", "test@example.invalid"], self.repo)
        (self.repo / "README.md").write_text("demo\n", encoding="utf-8")
        run(["git", "add", "README.md"], self.repo)
        run(["git", "commit", "-m", "initial"], self.repo)
        self.env = os.environ.copy()
        self.env["AGENT_WT_STATE_HOME"] = str(self.base / "state")
        # Direct calls and CLI subprocesses must share the same isolated registry.
        state_env = mock.patch.dict(os.environ, {"AGENT_WT_STATE_HOME": self.env["AGENT_WT_STATE_HOME"]})
        state_env.start()
        self.addCleanup(state_env.stop)

    def cli(self, *args, cwd=None, check=True):
        completed = run(
            [sys.executable, str(SCRIPT), "-C", str(cwd or self.repo), *args],
            cwd or self.repo,
            env=self.env,
            check=check,
        )
        if "--json" in args and completed.stdout:
            return completed, json.loads(completed.stdout)
        return completed, None

    def assert_contract(self, payload, command):
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["command"], command)

    def test_parse_worktrees_accepts_legacy_newline_porcelain(self):
        raw = (
            "worktree /srv/code\n"
            "HEAD 0123456789abcdef\n"
            "branch refs/heads/main\n"
            "\n"
            "worktree /srv/review tree\n"
            "HEAD fedcba9876543210\n"
            "detached\n"
        )
        self.assertEqual(
            agent_wt.parse_worktrees(raw),
            [
                {
                    "path": "/srv/code",
                    "head": "0123456789abcdef",
                    "branch_ref": "refs/heads/main",
                    "branch": "main",
                },
                {
                    "path": "/srv/review tree",
                    "head": "fedcba9876543210",
                    "detached": True,
                },
            ],
        )

    def test_list_worktrees_falls_back_when_git_lacks_z(self):
        legacy = "worktree /srv/code\nHEAD abcdef\nbranch refs/heads/main\n\n"
        unsupported = SimpleNamespace(returncode=129, stdout="", stderr="unknown switch `z'")
        supported = SimpleNamespace(returncode=0, stdout=legacy, stderr="")
        with mock.patch.object(agent_wt, "git", side_effect=[unsupported, supported]) as git_mock:
            records = agent_wt.list_worktrees(Path("/srv/code"))
        self.assertEqual(records[0]["branch"], "main")
        self.assertEqual(git_mock.call_count, 2)

    def test_decide_defaults_to_branch_for_clean_single_task(self):
        _completed, payload = self.cli("decide", "--json")
        self.assert_contract(payload, "decide")
        self.assertEqual(payload["recommendation"], "branch")

    def test_decide_uses_worktree_for_dirty_or_parallel_context(self):
        (self.repo / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        _completed, payload = self.cli("decide", "--json")
        self.assertEqual(payload["recommendation"], "worktree")
        self.assertIn("uncommitted", " ".join(payload["reasons"]))

        (self.repo / "scratch.txt").unlink()
        _completed, payload = self.cli("decide", "--parallel", "--json")
        self.assertEqual(payload["recommendation"], "worktree")

    def test_decide_returns_unsupported_guidance_without_mutation_for_permission_boundary(self):
        before = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        _completed, payload = self.cli("decide", "--untrusted-users", "--json")
        after = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        self.assertEqual(payload["recommendation"], "unsupported")
        self.assertIn("v1 does not create", payload["guidance"])
        self.assertEqual(after, before)

    def test_inspect_detects_root_lockfiles_and_setup(self):
        (self.repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
        (self.repo / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
        _completed, payload = self.cli("inspect", "--json")
        self.assertIn("pnpm", payload["project"]["detected"])
        self.assertEqual(payload["project"]["setup"][0]["argv"][:2], ["pnpm", "install"])
        self.assertIsNotNone(payload["project"]["lock_hash"])

    def test_create_dry_run_uses_external_same_parent_layout(self):
        completed, payload = self.cli(
            "create", "codex/feature-one", "--dry-run", "--min-free-gib", "0", "--json"
        )
        self.assertEqual(completed.returncode, 0)
        self.assert_contract(payload, "create")
        target = Path(payload["worktree_path"])
        self.assertEqual(target, (self.repo.parent / "_worktrees" / "demo" / "codex-feature-one").resolve())
        self.assertFalse(target.exists())
        self.assertFalse(agent_wt.is_within(target, self.repo))

    def test_create_from_linked_worktree_anchors_layout_on_main_checkout(self):
        _completed, first = self.cli("create", "codex/first", "--min-free-gib", "0", "--json")
        linked = Path(first["worktree_path"])
        _completed, payload = self.cli(
            "create", "codex/second", "--dry-run", "--min-free-gib", "0", "--json", cwd=linked
        )
        self.assertEqual(Path(payload["worktree_path"]),
                         (self.repo.parent / "_worktrees" / "demo" / "codex-second").resolve())
        self.assertEqual(Path(payload["artifact_root"]),
                         (self.repo.parent / "_artifacts" / "demo" / "codex-second").resolve())

    def test_path_policy_precedence_is_cli_repository_user_then_sibling(self):
        user_policy = self.base / "user-policy.json"
        user_root = self.base / "user-root"
        user_policy.write_text(json.dumps({"worktree_root": str(user_root)}), encoding="utf-8")
        self.env["AGENT_WT_CONFIG"] = str(user_policy)

        _completed, payload = self.cli(
            "create", "codex/user-policy", "--dry-run", "--min-free-gib", "0", "--json"
        )
        self.assertEqual(payload["path_policy_source"], "user_or_machine")
        self.assertEqual(Path(payload["workspace_root"]), user_root.resolve())

        repo_root = self.base / "repo-root"
        (self.repo / ".agent-wt.json").write_text(
            json.dumps({"worktree_root": str(repo_root)}), encoding="utf-8"
        )
        _completed, payload = self.cli(
            "create", "codex/repo-policy", "--dry-run", "--min-free-gib", "0", "--json"
        )
        self.assertEqual(payload["path_policy_source"], "repository")
        self.assertEqual(Path(payload["workspace_root"]), repo_root.resolve())

        cli_root = self.base / "cli-root"
        _completed, payload = self.cli(
            "create", "codex/cli-policy", "--root", str(cli_root),
            "--dry-run", "--min-free-gib", "0", "--json"
        )
        self.assertEqual(payload["path_policy_source"], "cli")
        self.assertEqual(Path(payload["workspace_root"]), cli_root.resolve())

    def test_create_registers_worktree_and_artifact_root(self):
        completed, payload = self.cli(
            "create", "codex/feature-two", "--task", "T-42", "--min-free-gib", "0", "--json"
        )
        self.assertEqual(completed.returncode, 0)
        target = Path(payload["worktree_path"])
        self.assertTrue(target.is_dir())
        self.assertTrue(Path(payload["artifact_root"]).is_dir())
        self.assertTrue(Path(payload["registry_path"]).is_file())

        branch = run(["git", "branch", "--show-current"], target).stdout.strip()
        self.assertEqual(branch, "codex/feature-two")
        _completed, listing = self.cli("list", "--all", "--json")
        self.assertEqual(listing["worktrees"][0]["task"], "T-42")

        doctor_completed, doctor = self.cli("doctor", str(target), "--min-free-gib", "0", "--json")
        self.assertEqual(doctor_completed.returncode, 0)
        self.assertEqual(doctor["status"], "healthy")
        self.assertTrue(doctor["repo"]["linked_worktree"])

    def test_create_registry_lock_failure_precedes_git_mutation(self):
        before = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        parser = agent_wt.build_parser()
        args = parser.parse_args([
            "-C", str(self.repo), "create", "codex/lock-failure",
            "--min-free-gib", "0", "--json",
        ])
        with mock.patch.object(
            agent_wt,
            "registry_lock",
            side_effect=agent_wt.AgentWtError("synthetic lock failure", "registry_lock_timeout"),
        ):
            with self.assertRaises(agent_wt.AgentWtError) as raised:
                agent_wt.cmd_create(args)
        after = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        self.assertEqual(raised.exception.code, "registry_lock_timeout")
        self.assertEqual(after, before)
        self.assertFalse((self.repo.parent / "_worktrees" / "demo" / "codex-lock-failure").exists())

    def test_create_artifact_collision_precedes_git_mutation(self):
        artifact = self.repo.parent / "_artifacts" / "demo" / "codex-artifact-collision"
        artifact.parent.mkdir(parents=True)
        artifact.write_text("not a directory\n", encoding="utf-8")
        before = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        completed, payload = self.cli(
            "create", "codex/artifact-collision", "--min-free-gib", "0", "--json", check=False
        )
        after = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(payload["error_code"], "artifact_path_collision")
        self.assertEqual(after, before)
        self.assertFalse((self.repo.parent / "_worktrees" / "demo" / "codex-artifact-collision").exists())

    def test_create_journals_target_before_git_failure(self):
        parser = agent_wt.build_parser()
        args = parser.parse_args([
            "-C", str(self.repo), "create", "codex/git-failure",
            "--min-free-gib", "0", "--json",
        ])
        original_git = agent_wt.git

        def fail_worktree_add(cwd, *git_args, **kwargs):
            if git_args[:2] == ("worktree", "add"):
                raise agent_wt.AgentWtError("synthetic Git failure", "command_failed")
            return original_git(cwd, *git_args, **kwargs)

        with mock.patch.object(agent_wt, "git", side_effect=fail_worktree_add):
            with self.assertRaises(agent_wt.AgentWtError):
                agent_wt.cmd_create(args)
        registry = agent_wt.load_registry()
        self.assertEqual(registry["worktrees"][0]["state"], "creating")
        self.assertEqual(registry["worktrees"][0]["branch"], "codex/git-failure")

    def test_create_refuses_target_inside_repository(self):
        completed, payload = self.cli(
            "create",
            "codex/unsafe",
            "--root",
            str(self.repo / ".worktrees"),
            "--min-free-gib",
            "0",
            "--json",
            check=False,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(payload["error_code"], "target_inside_repository")

    def test_create_reports_actionable_base_and_target_collision_codes(self):
        completed, payload = self.cli(
            "create", "codex/missing-base", "--base", "does-not-exist", "--json", check=False
        )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(payload["error_code"], "base_not_found")

        target_root = self.base / "chosen"
        target = target_root / "demo" / "codex-target-exists"
        target.mkdir(parents=True)
        completed, payload = self.cli(
            "create", "codex/target-exists", "--root", str(target_root), "--json", check=False
        )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(payload["error_code"], "target_exists")

    def test_existing_branch_must_equal_exact_requested_base(self):
        run(["git", "branch", "codex/existing"], self.repo)
        (self.repo / "second").write_text("second\n", encoding="utf-8")
        run(["git", "add", "second"], self.repo)
        run(["git", "commit", "-m", "second"], self.repo)
        completed, payload = self.cli(
            "create", "codex/existing", "--base", "HEAD", "--json", check=False
        )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(payload["error_code"], "branch_base_mismatch")

    def test_create_plans_but_does_not_run_setup_by_default(self):
        (self.repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
        (self.repo / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
        run(["git", "add", "package.json", "package-lock.json"], self.repo)
        run(["git", "commit", "-m", "add node project"], self.repo)
        _completed, payload = self.cli(
            "create", "codex/node", "--min-free-gib", "0", "--json"
        )
        self.assertEqual(payload["setup_results"][0]["status"], "planned")
        self.assertFalse((Path(payload["worktree_path"]) / "node_modules").exists())

    def test_adapter_guidance_separates_shared_cache_and_writable_state(self):
        (self.repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
        (self.repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        (self.repo / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        _completed, payload = self.cli(
            "create", "codex/adapters", "--dry-run", "--min-free-gib", "0", "--json"
        )
        by_name = {item["adapter"]: item for item in payload["adapter_guidance"]}
        self.assertIn("node_modules", by_name["node"]["isolated"])
        self.assertIn(".venv", by_name["uv"]["isolated"])
        self.assertIn("Compose", by_name["docker"]["isolated"])
        self.assertIn("checkpoints", by_name["ml_artifacts"]["isolated"])
        for key in ("NPM_CONFIG_CACHE", "PNPM_STORE_DIR", "PIP_CACHE_DIR", "UV_CACHE_DIR",
                    "CONDA_PKGS_DIRS", "GOMODCACHE", "GOCACHE", "CARGO_HOME", "HF_HOME",
                    "COMPOSE_PROJECT_NAME", "AGENT_WT_ARTIFACT_ROOT"):
            self.assertIn(key, payload["environment"])

    def test_doctor_warns_about_large_source_tree_artifact(self):
        artifact = self.repo / "wandb"
        artifact.mkdir()
        (artifact / "run.bin").write_bytes(b"x" * (2 * 1024 * 1024))
        completed, payload = self.cli(
            "doctor", "--artifact-warning-mib", "1", "--min-free-gib", "0", "--json", check=False
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(payload["status"], "warning")
        self.assertIn("wandb", " ".join(payload["warnings"]))

    def test_doctor_reports_bounded_lower_bound_scan(self):
        dependency = self.repo / "node_modules" / "pkg"
        dependency.mkdir(parents=True)
        (dependency / "value.bin").write_bytes(b"x" * 1024)
        completed, payload = self.cli(
            "doctor", "--scan-files", "1", "--scan-seconds", "60",
            "--min-free-gib", "0", "--json", check=False
        )
        self.assertEqual(completed.returncode, 1)
        self.assertTrue(payload["scan"]["truncated"])
        self.assertIn("lower bounds", payload["scan"]["size_semantics"])
        self.assertIn("lower bounds", " ".join(payload["warnings"]))

    @unittest.skipIf(os.name == "nt", "ordinary Win11 users cannot create directory symlinks")
    def test_doctor_warns_for_symlinked_conda_environment(self):
        environment = self.base / "shared-env"
        (environment / "conda-meta").mkdir(parents=True)
        (self.repo / "training-env").symlink_to(environment, target_is_directory=True)
        completed, payload = self.cli(
            "doctor", "--min-free-gib", "0", "--json", check=False
        )
        self.assertEqual(completed.returncode, 1)
        self.assertIn("Conda environment", " ".join(payload["warnings"]))

    # -- lifecycle helpers ---------------------------------------------------

    def make_worktree(self, branch, *extra):
        _completed, payload = self.cli("create", branch, "--min-free-gib", "0", *extra, "--json")
        return Path(payload["worktree_path"]), Path(payload["artifact_root"])

    def commit_in(self, worktree, name):
        (worktree / name).write_text(name + "\n", encoding="utf-8")
        run(["git", "add", name], worktree)
        run(["git", "commit", "-m", name], worktree)

    def branch_exists(self, branch):
        return run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                   self.repo, check=False).returncode == 0

    def registry_paths(self):
        return {Path(item["worktree_path"]).resolve() for item in agent_wt.load_registry()["worktrees"]}

    def snapshot(self):
        files = {}
        for path in self.base.rglob("*"):
            rel = path.relative_to(self.base)
            if ".git" in rel.parts or path.name == "registry.lock":
                continue
            files[str(rel)] = path.read_bytes() if path.is_file() else None
        refs = run(["git", "for-each-ref", "--format=%(refname) %(objectname)"], self.repo).stdout
        worktrees = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        return files, refs, worktrees

    @property
    def artifacts(self):
        return self.repo.parent / "_artifacts" / "demo"

    # -- artifact-dir ----------------------------------------------------------

    def test_artifact_dir_from_nested_subdir_reads_persisted_worktree_config(self):
        custom = self.base / "custom" / "_worktrees"
        worktree, artifact = self.make_worktree("codex/nested", "--root", str(custom))
        self.assertEqual(artifact, (self.base / "custom" / "_artifacts" / "demo" / "codex-nested").resolve())
        # Without the registry, only the per-worktree config can name the custom root.
        agent_wt.save_registry({"version": 1, "worktrees": []})
        nested = worktree / "a" / "b" / "c"
        nested.mkdir(parents=True)
        completed, _ = self.cli("artifact-dir", cwd=nested)
        self.assertEqual(completed.stdout, f"{artifact}\n")
        _completed, payload = self.cli("artifact-dir", "--path", str(nested), "--json")
        self.assertEqual(Path(payload["artifact_root"]), artifact)
        self.assertEqual(payload["artifact_root_source"], "worktree_config")

    def test_artifact_dir_derives_root_for_worktree_created_before_persistence(self):
        legacy = self.repo.parent / "_worktrees" / "demo" / "feat-legacy"
        run(["git", "worktree", "add", "-b", "feat/legacy", str(legacy)], self.repo)
        nested = legacy / "x" / "y" / "z"
        nested.mkdir(parents=True)
        _completed, payload = self.cli("artifact-dir", "--json", cwd=nested)
        self.assertEqual(Path(payload["artifact_root"]), (self.artifacts / "feat-legacy").resolve())
        self.assertEqual(payload["artifact_root_source"], "derived")
        self.assertNotIn("_worktrees", Path(payload["artifact_root"]).parts)

    def test_artifact_dir_rejects_recorded_root_inside_worktrees(self):
        worktree, artifact = self.make_worktree("codex/miscounted")
        stray = self.repo.parent / "_worktrees" / "_artifacts" / "demo" / "codex-miscounted"
        agent_wt.persist_artifact_root(worktree, stray)
        _completed, payload = self.cli("artifact-dir", "--json", cwd=worktree)
        self.assertEqual(Path(payload["artifact_root"]), artifact)
        self.assertEqual(payload["artifact_root_source"], "registry")
        self.assertEqual(payload["rejected_candidates"][0]["source"], "worktree_config")

    # -- remove ----------------------------------------------------------------

    def test_remove_deletes_worktree_branch_artifacts_and_registry_row(self):
        for target in ("codex/done", "codex-done", "path"):
            with self.subTest(target=target):
                worktree, artifact = self.make_worktree("codex/done")
                (artifact / "eval.log").write_text("scratch\n", encoding="utf-8")
                argv = str(worktree) if target == "path" else target
                completed, payload = self.cli("remove", argv, "--json")
                self.assertEqual(completed.returncode, 0, completed.stdout)
                self.assertEqual(payload["status"], "removed")
                self.assertFalse(worktree.exists())
                self.assertFalse(self.branch_exists("codex/done"))
                self.assertFalse(artifact.exists())
                self.assertTrue(self.artifacts.is_dir())
                self.assertNotIn(worktree, self.registry_paths())
                self.assertEqual(payload["registry_rows_removed"], 1)

    def test_remove_completes_when_invoked_from_the_target_worktree(self):
        cases = {
            "-C target": lambda wt: ([sys.executable, str(SCRIPT), "-C", str(wt)], self.repo, []),
            "cwd inside, --force": lambda wt: ([sys.executable, str(SCRIPT), "-C", str(wt / "sub")],
                                               wt / "sub", ["--force"]),
        }
        for name, invocation in cases.items():
            with self.subTest(case=name):
                worktree, artifact = self.make_worktree("codex/self-removal")
                (worktree / "sub").mkdir()
                prefix, cwd, extra = invocation(worktree)
                completed = run([*prefix, "remove", "codex/self-removal", *extra, "--json"],
                                cwd, env=self.env, check=False)
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertFalse(worktree.exists())
                self.assertFalse(self.branch_exists("codex/self-removal"))
                self.assertFalse(artifact.exists())
                self.assertNotIn(worktree, self.registry_paths())

    def test_remove_refuses_each_guard_and_touches_nothing(self):
        cases = {
            "dirty": "dirty_worktree",
            "unmerged": "unmerged_commits",
            "backlog-foo.md": "unarchived_artifacts",
            "ADR-draft.md": "unarchived_artifacts",
            "fix.patch": "unarchived_artifacts",
            "caller": "caller_cwd",
        }
        if Path("/proc/self/cwd").exists():
            cases["process"] = "process_cwd"
        for name, kind in cases.items():
            with self.subTest(case=name):
                branch = f"codex/guard-{agent_wt.slugify(name.lower())}"
                worktree, artifact = self.make_worktree(branch)
                sub = worktree / "sub" / "dir"
                sub.mkdir(parents=True)  # empty directories keep `git status` clean
                cwd = self.repo
                sleeper = None
                if name == "dirty":
                    (worktree / "scratch.txt").write_text("dirty\n", encoding="utf-8")
                elif name == "unmerged":
                    self.commit_in(worktree, "unmerged.txt")
                elif name == "caller":
                    cwd = sub
                elif name == "process":
                    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=sub)
                    self.addCleanup(sleeper.wait)
                    self.addCleanup(sleeper.kill)
                else:
                    (artifact / "notes").mkdir()
                    (artifact / "notes" / name).write_text("record\n", encoding="utf-8")
                before = self.snapshot()
                completed, payload = self.cli("remove", branch, "--json", cwd=cwd, check=False)
                self.assertEqual(completed.returncode, 2, completed.stdout)
                self.assertEqual(payload["status"], "blocked")
                self.assertIn(kind, {item["kind"] for item in payload["guards"]["blockers"]})
                self.assertEqual(self.snapshot(), before)
                if sleeper is not None:
                    sleeper.kill()
                    sleeper.wait()

    def test_remove_keep_artifacts_and_force_override_guards(self):
        worktree, artifact = self.make_worktree("codex/keep")
        (artifact / "backlog-foo.md").write_text("open item\n", encoding="utf-8")
        completed, payload = self.cli("remove", "codex/keep", "--keep-artifacts", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertFalse(worktree.exists())
        self.assertTrue((artifact / "backlog-foo.md").is_file())
        self.assertNotIn(worktree, self.registry_paths())

        worktree, artifact = self.make_worktree("codex/forced")
        (artifact / "fix.patch").write_text("diff\n", encoding="utf-8")
        self.commit_in(worktree, "unmerged.txt")
        (worktree / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        completed, payload = self.cli("remove", "codex/forced", "--force", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual({item["kind"] for item in payload["guards"]["blockers"]},
                         {"dirty_worktree", "unmerged_commits", "unarchived_artifacts"})
        self.assertFalse(worktree.exists())
        self.assertFalse(self.branch_exists("codex/forced"))
        self.assertFalse(artifact.exists())

    def test_remove_refuses_primary_checkout(self):
        for target in ("main", str(self.repo)):
            with self.subTest(target=target):
                completed, payload = self.cli("remove", target, "--force", "--json", check=False)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(payload["error_code"], "primary_checkout")
        self.assertTrue((self.repo / "README.md").is_file())

    def test_remove_never_deletes_an_artifact_root_outside_artifacts(self):
        worktree, _artifact = self.make_worktree("codex/escape")
        victim = self.base / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep\n", encoding="utf-8")
        agent_wt.persist_artifact_root(worktree, victim)
        registry = agent_wt.load_registry()
        for row in registry["worktrees"]:
            row["artifact_root"] = str(victim)
        agent_wt.save_registry(registry)
        completed, _payload = self.cli("remove", "codex/escape", "--force", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertTrue((victim / "keep.txt").is_file())

    # -- prune -----------------------------------------------------------------

    def build_prune_fixture(self):
        live, live_artifact = self.make_worktree("codex/live")
        stale, stale_artifact = self.make_worktree("codex/stale")
        (stale_artifact / "eval.log").write_text("x\n", encoding="utf-8")
        run(["git", "worktree", "remove", str(stale)], self.repo)
        noted, noted_artifact = self.make_worktree("codex/noted")
        (noted_artifact / "backlog-open.md").write_text("open\n", encoding="utf-8")
        run(["git", "worktree", "remove", str(noted)], self.repo)
        run(["git", "branch", "codex/merged"], self.repo)
        run(["git", "switch", "-q", "-c", "codex/unmerged"], self.repo)
        self.commit_in(self.repo, "unmerged.txt")
        run(["git", "switch", "-q", "main"], self.repo)
        for name in ("codex-merged", "codex-unmerged", "gpfs-readonly-audit", "main", "_investigations"):
            (self.artifacts / name).mkdir(parents=True, exist_ok=True)
        return {"live": live, "live_artifact": live_artifact, "stale": stale,
                "stale_artifact": stale_artifact, "noted": noted, "noted_artifact": noted_artifact}

    def test_prune_dry_run_reports_without_deleting(self):
        fx = self.build_prune_fixture()
        before = self.snapshot()
        completed, payload = self.cli("prune", "--json")
        self.assertEqual(completed.returncode, 0)
        self.assertFalse(payload["applied"])
        self.assertEqual({Path(row["worktree_path"]) for row in payload["stale_registry_entries"]}, {fx["stale"]})
        self.assertEqual({Path(row["worktree_path"]) for row in payload["retained_registry_entries"]}, {fx["noted"]})
        self.assertEqual({Path(item["path"]).name for item in payload["orphaned_artifacts"]},
                         {"codex-stale", "codex-merged"})
        self.assertEqual({Path(item["path"]).name for item in payload["blocked_artifacts"]}, {"codex-noted"})
        self.assertEqual({Path(item["path"]).name for item in payload["untracked_artifacts"]},
                         {"codex-unmerged", "gpfs-readonly-audit"})
        self.assertEqual(self.snapshot(), before)

    def test_prune_apply_removes_only_stale_rows_and_orphaned_merged_dirs(self):
        fx = self.build_prune_fixture()
        completed, payload = self.cli("prune", "--apply", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertTrue(payload["applied"])
        self.assertFalse(fx["stale_artifact"].exists())
        self.assertFalse((self.artifacts / "codex-merged").exists())
        for kept in ("codex-live", "codex-noted", "codex-unmerged", "gpfs-readonly-audit", "main", "_investigations"):
            self.assertTrue((self.artifacts / kept).is_dir(), kept)
        self.assertTrue((fx["noted_artifact"] / "backlog-open.md").is_file())
        self.assertTrue(fx["live"].is_dir())
        self.assertEqual(self.registry_paths(), {fx["live"], fx["noted"]})

    # -- doctor ----------------------------------------------------------------

    def test_doctor_fails_on_stray_artifacts_inside_worktrees(self):
        _worktree, _artifact = self.make_worktree("codex/healthy")
        completed, payload = self.cli("doctor", "--min-free-gib", "0", "--json", check=False)
        self.assertEqual(completed.returncode, 0, payload["errors"] + payload["warnings"])
        for stray in (self.repo.parent / "_worktrees" / "_artifacts" / "dummy",
                      self.repo.parent / "_worktrees" / "demo" / "_artifacts" / "dummy"):
            with self.subTest(stray=stray):
                stray.mkdir(parents=True)
                completed, payload = self.cli("doctor", "--min-free-gib", "0", "--json", check=False)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(payload["nested_artifact_dirs"], [str(stray.parent)])
                self.assertIn("agent-wt artifact-dir", " ".join(payload["errors"]))
                stray.parent.rename(self.base / f"moved-{len(stray.parts)}")

    def test_doctor_flags_stale_registry_until_prune_apply(self):
        worktree, _artifact = self.make_worktree("codex/gone")
        run(["git", "worktree", "remove", str(worktree)], self.repo)
        completed, payload = self.cli("doctor", "--min-free-gib", "0", "--json", check=False)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(payload["stale_registry_entries"], [str(worktree)])
        self.assertIn("agent-wt prune --apply", " ".join(payload["warnings"]))
        self.cli("prune", "--apply", "--json")
        completed, payload = self.cli("doctor", "--min-free-gib", "0", "--json", check=False)
        self.assertEqual(completed.returncode, 0, payload["warnings"])

    # -- review blockers (B1-B6) and polish ------------------------------------

    def parsed(self, *argv):
        args = agent_wt.build_parser().parse_args(["-C", str(self.repo), *argv])
        args.cwd = args.cwd.resolve()
        return args

    def test_b1_bare_word_never_selects_the_worktree_containing_it(self):
        wt_a, _ = self.make_worktree("codex/a")
        (wt_a / "codex-b").mkdir()
        self.commit_in(wt_a, "codex-b/file.txt")
        run(["git", "merge", "-q", "--ff-only", "codex/a"], self.repo)
        wt_b, art_b = self.make_worktree("codex/b")
        completed = run([sys.executable, str(SCRIPT), "-C", str(wt_a), "remove", "codex-b", "--json"],
                        self.repo, env=self.env, check=False)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertTrue(wt_a.is_dir(), "the worktree containing ./codex-b was removed")
        self.assertFalse(wt_b.exists())
        self.assertFalse(art_b.exists())

        # A bare word naming only a directory inside wt_a must not select wt_a.
        (wt_a / "notes").mkdir()
        completed = run([sys.executable, str(SCRIPT), "-C", str(wt_a), "remove", "notes", "--json"],
                        self.repo, env=self.env, check=False)
        self.assertTrue(wt_a.is_dir(), "bare word `notes` selected the worktree containing ./notes")
        self.assertEqual(json.loads(completed.stdout).get("error_code"), "worktree_not_found")

    def test_b2_prune_apply_reads_worktrees_inside_the_registry_lock(self):
        original = agent_wt.registry_lock
        racer = {}

        @contextlib.contextmanager
        def lock_after_concurrent_create(directory, **kwargs):
            # A concurrent `create` finishes just before prune acquires the lock.
            racer["worktree"], racer["artifact"] = self.make_worktree("codex/racer")
            with original(directory, **kwargs):
                yield

        with mock.patch.object(agent_wt, "registry_lock", lock_after_concurrent_create):
            agent_wt.cmd_prune(self.parsed("prune", "--apply", "--json"))
        self.assertTrue(racer["artifact"].is_dir(), "prune deleted a worktree created before it took the lock")
        self.assertIn(racer["worktree"], self.registry_paths())

    @unittest.skipIf(os.name == "nt", "ordinary Win11 users cannot create directory symlinks")
    def test_b3a_symlink_and_dotdot_cannot_redirect_artifact_deletion(self):
        victim = self.base / "evil" / "_artifacts" / "demo" / "victim"
        (victim / "sub").mkdir(parents=True)
        (victim / "keep.txt").write_text("keep\n", encoding="utf-8")
        worktree, artifact = self.make_worktree("codex/sym")
        (self.artifacts / "codex-sym-link").symlink_to(victim, target_is_directory=True)
        agent_wt.persist_artifact_root(worktree, self.artifacts / "codex-sym-link" / "sub" / "..")
        completed, payload = self.cli("remove", "codex/sym", "--json", check=False)
        self.assertTrue((victim / "keep.txt").is_file(), "deletion followed codex-sym-link/sub/..")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual(Path(payload["artifact_root"]), artifact)

    @unittest.skipIf(os.name == "nt", "ordinary Win11 users cannot create directory symlinks")
    def test_b3a_symlinked_repo_component_cannot_redirect_artifact_deletion(self):
        # A symlinked <repo> component redirects every derived root.
        self.artifacts.mkdir(parents=True)
        outside = self.base / "outside" / "_artifacts" / "demo"
        (outside / "codex-redirect").mkdir(parents=True)
        (outside / "codex-redirect" / "keep.txt").write_text("keep\n", encoding="utf-8")
        shutil.rmtree(self.artifacts)
        self.artifacts.symlink_to(outside, target_is_directory=True)
        legacy = self.repo.parent / "_worktrees" / "demo" / "codex-redirect"
        run(["git", "worktree", "add", "-q", "-b", "codex/redirect", str(legacy)], self.repo)
        completed, payload = self.cli("remove", "codex/redirect", "--force", "--json", check=False)
        self.assertTrue((outside / "codex-redirect" / "keep.txt").is_file(),
                        "deletion followed a symlinked _artifacts/<repo> component")
        self.assertEqual(payload["error_code"], "artifact_root_unresolved")
        self.assertTrue(legacy.is_dir())

    def test_b3b_force_never_deletes_protected_artifact_directories(self):
        run(["git", "branch", "develop"], self.repo)
        cases = [("master", "master", ()), ("develop", "develop", ("--base", "develop")),
                 ("codex/invest", "_investigations", ())]
        for branch, directory, extra in cases:
            with self.subTest(directory=directory):
                worktree, _artifact = self.make_worktree(branch)
                protected = self.artifacts / directory
                protected.mkdir(parents=True, exist_ok=True)
                (protected / "keep.txt").write_text("keep\n", encoding="utf-8")
                agent_wt.persist_artifact_root(worktree, protected)
                completed, payload = self.cli("remove", branch, "--force", *extra, "--json", check=False)
                self.assertEqual(completed.returncode, 2, completed.stdout)
                self.assertEqual(payload["error_code"], "artifact_root_unsafe")
                self.assertTrue((protected / "keep.txt").is_file())
                self.assertTrue(worktree.is_dir())

    def test_b3c_remove_keeps_artifact_root_shared_with_a_live_sibling(self):
        _worktree, artifact = self.make_worktree("codex/a-b")
        (artifact / "eval.log").write_text("shared\n", encoding="utf-8")
        sibling = self.base / "elsewhere" / "codex-a-b"
        run(["git", "worktree", "add", "-q", "-b", "codex-a/b", str(sibling)], self.repo)
        self.assertEqual(agent_wt.slugify("codex/a-b"), agent_wt.slugify("codex-a/b"))
        completed, payload = self.cli("remove", "codex/a-b", "--force", "--json", check=False)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(payload["error_code"], "artifact_root_unsafe")
        self.assertIn("same artifact root", payload["error"])
        self.assertTrue((artifact / "eval.log").is_file())

    def test_b4_prune_never_deletes_the_base_branch_artifact_dir(self):
        run(["git", "branch", "develop"], self.repo)
        run(["git", "update-ref", "refs/remotes/origin/develop", "HEAD"], self.repo)
        (self.artifacts / "develop").mkdir(parents=True)
        for base in ("develop", "origin/develop"):
            with self.subTest(base=base):
                completed, payload = self.cli("prune", "--apply", "--base", base, "--json")
                self.assertEqual(completed.returncode, 0)
                self.assertTrue((self.artifacts / "develop").is_dir(), f"--base {base} deleted develop/")

    def test_b5_prune_handles_worktree_deleted_with_rm_rf(self):
        plain, plain_artifact = self.make_worktree("codex/rmrf")
        (plain_artifact / "eval.log").write_text("x\n", encoding="utf-8")
        noted, noted_artifact = self.make_worktree("codex/rmrf-noted")
        (noted_artifact / "backlog-open.md").write_text("open\n", encoding="utf-8")
        shutil.rmtree(plain)
        shutil.rmtree(noted)
        completed, payload = self.cli("prune", "--apply", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertFalse(plain_artifact.exists(), "artifact of an rm -rf'd worktree was stranded")
        self.assertTrue((noted_artifact / "backlog-open.md").is_file())
        self.assertEqual(self.registry_paths(), {noted})

    def test_b6_artifact_dir_accepts_file_paths_and_reports_missing_ones(self):
        worktree, artifact = self.make_worktree("codex/file-path")
        _completed, payload = self.cli("artifact-dir", "--path", str(worktree / "README.md"), "--json")
        self.assertEqual(Path(payload["artifact_root"]), artifact)
        completed, payload = self.cli("artifact-dir", "--path", str(worktree / "missing"), "--json", check=False)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(payload["error_code"], "path_not_found")

    def test_b6_remove_rejects_file_artifact_root_before_mutation(self):
        worktree, artifact = self.make_worktree("codex/file-artifact")
        artifact.rmdir()
        artifact.write_text("not a directory\n", encoding="utf-8")
        completed, payload = self.cli("remove", "codex/file-artifact", "--json", check=False)
        self.assertEqual(completed.returncode, 2, completed.stdout + completed.stderr)
        self.assertEqual(payload["error_code"], "artifact_root_unsafe")
        self.assertTrue(worktree.is_dir())
        self.assertTrue(self.branch_exists("codex/file-artifact"))

    def test_b6_rmtree_failure_is_structured_and_retryable(self):
        worktree, artifact = self.make_worktree("codex/rmtree")
        with mock.patch.object(agent_wt.shutil, "rmtree", side_effect=PermissionError("synthetic")):
            try:
                payload, code = agent_wt.cmd_remove(self.parsed("remove", "codex/rmtree", "--json"))
            except OSError as exc:
                self.fail(f"raw OSError escaped remove: {exc!r}")
        self.assertEqual((payload["status"], code), ("partial", 1))
        self.assertFalse(worktree.exists())
        self.assertIn(worktree, self.registry_paths(), "row must stay so prune can finish")

        ok, ok_artifact = self.make_worktree("codex/rmtree-ok")
        run(["git", "worktree", "remove", str(ok)], self.repo)
        real_rmtree = shutil.rmtree

        def fail_one(path, *a, **k):
            if Path(path).name == "codex-rmtree":
                raise PermissionError("synthetic")
            return real_rmtree(path, *a, **k)

        with mock.patch.object(agent_wt.shutil, "rmtree", side_effect=fail_one):
            try:
                payload, code = agent_wt.cmd_prune(self.parsed("prune", "--apply", "--json"))
            except OSError as exc:
                self.fail(f"raw OSError escaped prune: {exc!r}")
        self.assertEqual(code, 1)
        self.assertEqual([Path(item["path"]) for item in payload["failed_artifacts"]], [artifact])
        self.assertFalse(ok_artifact.exists())
        self.assertEqual(self.registry_paths(), {worktree})
        completed, _payload = self.cli("prune", "--apply", "--json")
        self.assertEqual(completed.returncode, 0)
        self.assertFalse(artifact.exists())
        self.assertEqual(self.registry_paths(), set())

    def test_polish_prune_ignores_parents_of_corrupted_registry_roots(self):
        worktree, _artifact = self.make_worktree("codex/corrupt")
        unrelated = self.base / "unrelated"
        (unrelated / "codex-merged").mkdir(parents=True)
        run(["git", "branch", "codex/merged"], self.repo)
        registry = agent_wt.load_registry()
        registry["worktrees"][0]["artifact_root"] = str(unrelated / "x")
        agent_wt.save_registry(registry)
        run(["git", "worktree", "remove", str(worktree)], self.repo)
        _completed, payload = self.cli("prune", "--json")
        scanned = [item["path"] for key in ("orphaned_artifacts", "blocked_artifacts", "untracked_artifacts")
                   for item in payload[key]]
        self.assertFalse([path for path in scanned if Path(path).is_relative_to(unrelated)], scanned)

    def test_polish_prune_apply_drops_rows_without_worktree_path(self):
        registry = agent_wt.load_registry()
        registry["worktrees"].append({"git_common_dir": str((self.repo / ".git").resolve()),
                                      "worktree_path": None, "branch": "lost", "created_at": ""})
        agent_wt.save_registry(registry)
        _completed, payload = self.cli("prune", "--json")
        self.assertEqual(len(payload["stale_registry_entries"]), 1)
        self.cli("prune", "--apply", "--json")
        self.assertEqual(agent_wt.load_registry()["worktrees"], [])

    def test_polish_create_rejects_layout_with_non_canonical_artifact_root(self):
        before = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        completed, payload = self.cli(
            "create", "codex/nested-root", "--root", str(self.base / "data" / "_worktrees" / "sub"),
            "--min-free-gib", "0", "--json", check=False,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(payload["error_code"], "artifact_root_invalid")
        self.assertEqual(run(["git", "worktree", "list", "--porcelain"], self.repo).stdout, before)

    def test_polish_unmerged_hint_names_the_requested_base(self):
        run(["git", "branch", "develop"], self.repo)
        worktree, _artifact = self.make_worktree("codex/hint")
        self.commit_in(worktree, "ahead.txt")
        _completed, payload = self.cli("remove", "codex/hint", "--base", "develop", "--json", check=False)
        message = next(item["message"] for item in payload["guards"]["blockers"]
                       if item["kind"] == "unmerged_commits")
        self.assertIn("--base origin/develop", message)

    def test_polish_remove_deletes_branch_merged_into_base_ahead_of_head(self):
        worktree, _artifact = self.make_worktree("codex/ahead")
        self.commit_in(worktree, "ahead.txt")
        run(["git", "branch", "integration", "codex/ahead"], self.repo)
        completed, payload = self.cli("remove", "codex/ahead", "--base", "integration", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertTrue(payload["branch_deleted"], payload["warnings"])
        self.assertFalse(self.branch_exists("codex/ahead"))

    def test_cli_rejects_unsupported_mutations_without_writes(self):
        before_worktrees = run(["git", "worktree", "list", "--porcelain"], self.repo).stdout
        before_files = {str(p.relative_to(self.base)): p.read_bytes()
                        for p in self.base.rglob("*") if p.is_file()}
        before_directories = {str(p.relative_to(self.base))
                              for p in self.base.rglob("*") if p.is_dir()}
        for argv in [("merge",), ("push",), ("delete-branch",),
                     ("create", "codex/unwanted-setup", "--setup")]:
            with self.subTest(argv=argv):
                completed = run([sys.executable, str(SCRIPT), "-C", str(self.repo), *argv],
                                self.repo, env=self.env, check=False)
                self.assertEqual(completed.returncode, 2, completed.stderr)
                self.assertIn("unrecognized arguments" if "--setup" in argv else "invalid choice",
                              completed.stderr)
        self.assertEqual(run(["git", "worktree", "list", "--porcelain"], self.repo).stdout,
                         before_worktrees)
        self.assertEqual({str(p.relative_to(self.base)): p.read_bytes()
                          for p in self.base.rglob("*") if p.is_file()}, before_files)
        self.assertEqual({str(p.relative_to(self.base))
                          for p in self.base.rglob("*") if p.is_dir()}, before_directories)

    def test_windows_state_path_and_override_contract(self):
        home = Path("C:/Users/Alex")
        state = agent_wt.default_state_home(
            platform_name="nt",
            environ={"LOCALAPPDATA": "C:/Users/Alex/AppData/Local"},
            home=home,
        )
        self.assertEqual(str(state).replace("\\", "/"), "C:/Users/Alex/AppData/Local/agent-wt/state")
        override = self.base / "override-state"
        self.env["AGENT_WT_STATE_HOME"] = str(override)
        _completed, payload = self.cli("list", "--all", "--json")
        self.assertEqual(Path(payload["registry_path"]), (override / "registry.json").resolve())

    def test_windows_path_containment_is_case_insensitive_and_drive_aware(self):
        self.assertTrue(agent_wt.is_within(
            Path("C:/Code/Repo/child"), Path("c:/code/repo"), platform_name="nt"
        ))
        self.assertFalse(agent_wt.is_within(
            Path("D:/Code/Repo"), Path("C:/Code/Repo"), platform_name="nt"
        ))

    def test_allocated_size_has_portable_fallback(self):
        value, kind = agent_wt.stat_allocated_bytes(SimpleNamespace(st_size=1234))
        self.assertEqual((value, kind), (1234, "apparent_fallback"))
        value, kind = agent_wt.stat_allocated_bytes(SimpleNamespace(st_size=9999, st_blocks=4))
        self.assertEqual((value, kind), (2048, "allocated"))

    def test_registry_lock_fails_closed_and_atomic_replace_leaves_valid_json(self):
        state = self.base / "locking-state"
        state.mkdir()
        with agent_wt.registry_lock(state):
            with self.assertRaises(agent_wt.AgentWtError) as raised:
                with agent_wt.registry_lock(state, timeout_seconds=0):
                    pass
            self.assertEqual(raised.exception.code, "registry_lock_timeout")
        with mock.patch.dict(os.environ, {"AGENT_WT_STATE_HOME": str(state)}):
            path = agent_wt.save_registry({"version": 1, "worktrees": [{"branch": "one"}]})
            agent_wt.save_registry({"version": 1, "worktrees": [{"branch": "two"}]})
        self.assertEqual(json.loads(path.read_text())["worktrees"][0]["branch"], "two")
        self.assertEqual(list(state.glob("tmp*")), [])

    def test_subprocess_arguments_remain_literal_during_execution(self):
        arguments = ["branch with spaces", "$(touch must-not-exist)",
                     "; touch must-not-exist", "quote ' and \" double"]
        completed = agent_wt.run(
            [sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))", *arguments],
            cwd=self.repo, env=self.env,
        )
        self.assertEqual(json.loads(completed.stdout), arguments)
        self.assertFalse((self.repo / "must-not-exist").exists())


if __name__ == "__main__":
    unittest.main()
