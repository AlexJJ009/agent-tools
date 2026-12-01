#!/usr/bin/env python3
"""Agent-safe Git workspace inspection and managed worktree lifecycle.

The CLI creates, resolves, guards removal of, and prunes managed worktrees
together with their external artifact roots and registry records. It never
merges, pushes, or runs project hooks. It uses only the Python standard
library and Git.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import enum
import fnmatch
import hashlib
import json
import ntpath
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator, Sequence


VERSION = "0.2.0"
OUTPUT_SCHEMA_VERSION = 1
DEFAULT_MIN_FREE_GIB = 2.0
DEFAULT_SCAN_SECONDS = 8.0
DEFAULT_SCAN_FILES = 200_000
REGISTRY_VERSION = 1
ARTIFACT_ROOT_CONFIG_KEY = "agent-wt.artifactRoot"
# Lower-cased filename patterns for durable records that must be archived
# before an artifact root may be deleted.
DURABLE_ARTIFACT_PATTERNS = ("backlog-*.md", "adr*.md", "*.patch")
PRIMARY_BRANCH_CANDIDATES = ("main", "master")
PROTECTED_ARTIFACT_NAMES = {"main", "master", "_investigations"}

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".tox",
    ".nox",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "_worktrees",
    "_artifacts",
    "_cache",
}

ARTIFACT_NAMES = {
    "artifacts",
    "checkpoints",
    "checkpoint",
    "eval_outputs",
    "logs",
    "metrics",
    "output",
    "outputs",
    "results",
    "runs",
    "validation",
    "wandb",
}

CACHE_NAMES = {
    ".cache",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".turbo",
    ".next",
    "build",
    "dist",
    "target",
}

DEPENDENCY_NAMES = {"node_modules", ".venv", "venv"}
DETECTION_SKIP_DIRS = SKIP_DIRS | ARTIFACT_NAMES | CACHE_NAMES

MARKERS = {
    "node": {"package.json"},
    "pnpm": {"pnpm-lock.yaml"},
    "npm": {"package-lock.json", "npm-shrinkwrap.json"},
    "yarn": {"yarn.lock"},
    "bun": {"bun.lock", "bun.lockb"},
    "python": {"pyproject.toml", "setup.py", "setup.cfg"},
    "uv": {"uv.lock"},
    "requirements": {"requirements.txt", "requirements-dev.txt"},
    "conda": {"environment.yml", "environment.yaml", "conda-lock.yml"},
    "go": {"go.mod"},
    "rust": {"Cargo.toml"},
    "docker": {"compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml", "Dockerfile"},
    "huggingface": {"README.md"},
}


class AgentWtError(RuntimeError):
    """Expected user-facing failure."""

    def __init__(self, message: str, code: str = "agent_wt_error") -> None:
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class RepoInfo:
    root: Path
    git_dir: Path
    common_dir: Path
    branch: str | None
    head: str
    dirty: bool
    remote: str | None
    worktrees: list[dict[str, Any]]


@dataclasses.dataclass
class ScanBudget:
    deadline: float
    max_files: int
    files: int = 0
    truncated: bool = False

    def consume(self) -> bool:
        self.files += 1
        if self.files > self.max_files or time.monotonic() > self.deadline:
            self.truncated = True
            return False
        return True


def run(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            list(argv),
            cwd=str(cwd) if cwd else None,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        if cwd is not None and not Path(cwd).is_dir():
            raise AgentWtError(f"working directory is not a directory: {cwd}", "cwd_unavailable") from exc
        raise
    if check and completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise AgentWtError(
            f"command failed ({completed.returncode}): {shlex.join(argv)}\n{detail}",
            "command_failed",
        )
    return completed


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run(("git", *args), cwd=cwd, check=check)


def canonical_git_path(repo_root: Path, raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        path = repo_root / path
    return path.resolve()


def parse_worktrees(raw: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    # Git 2.35 added ``git worktree list -z``.  Older supported Git releases
    # emit newline-delimited porcelain records instead, with a blank line
    # between worktrees.  Normalize both formats into the same token stream.
    tokens = raw.split("\0") if "\0" in raw else raw.splitlines()
    for token in tokens:
        if not token:
            if current:
                records.append(current)
                current = {}
            continue
        key, _, value = token.partition(" ")
        if key == "worktree":
            current["path"] = value
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch_ref"] = value
            current["branch"] = value.removeprefix("refs/heads/")
        elif key in {"bare", "detached"}:
            current[key] = True
        elif key in {"locked", "prunable"}:
            current[key] = value or True
    if current:
        records.append(current)
    return records


def list_worktrees(root: Path) -> list[dict[str, Any]]:
    nul_result = git(root, "worktree", "list", "--porcelain", "-z", check=False)
    if nul_result.returncode == 0:
        return parse_worktrees(nul_result.stdout)

    legacy_result = git(root, "worktree", "list", "--porcelain", check=False)
    if legacy_result.returncode != 0:
        detail = legacy_result.stderr.strip() or legacy_result.stdout.strip()
        raise AgentWtError(
            f"command failed ({legacy_result.returncode}): git worktree list --porcelain\n{detail}",
            "command_failed",
        )
    return parse_worktrees(legacy_result.stdout)


def get_repo(cwd: Path) -> RepoInfo:
    probe = git(cwd, "rev-parse", "--show-toplevel", check=False)
    if probe.returncode != 0:
        raise AgentWtError(f"not inside a non-bare Git working tree: {cwd}", "not_git_repository")
    root = Path(probe.stdout.strip()).resolve()
    git_dir = canonical_git_path(root, git(root, "rev-parse", "--git-dir").stdout.strip())
    common_dir = canonical_git_path(root, git(root, "rev-parse", "--git-common-dir").stdout.strip())
    branch_result = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else None
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    dirty = bool(git(root, "status", "--porcelain=v1", "--untracked-files=normal").stdout)
    remote_result = git(root, "config", "--get", "remote.origin.url", check=False)
    remote = remote_result.stdout.strip() or None
    return RepoInfo(
        root=root,
        git_dir=git_dir,
        common_dir=common_dir,
        branch=branch,
        head=head,
        dirty=dirty,
        remote=remote,
        worktrees=list_worktrees(root),
    )


def iter_project_files(root: Path, max_depth: int = 3) -> Iterator[Path]:
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.relative_to(root).parts)
        dirs[:] = [name for name in dirs if name not in DETECTION_SKIP_DIRS]
        if depth >= max_depth:
            dirs[:] = []
        for name in files:
            yield current_path / name


def detect_project(root: Path) -> dict[str, Any]:
    found: dict[str, list[str]] = {key: [] for key in MARKERS}
    marker_to_types: dict[str, list[str]] = {}
    for kind, names in MARKERS.items():
        for name in names:
            marker_to_types.setdefault(name, []).append(kind)

    for path in iter_project_files(root):
        for kind in marker_to_types.get(path.name, []):
            found[kind].append(str(path.relative_to(root)))

    # README alone is not evidence of Hugging Face usage. Use common source/config signals.
    hf_evidence: list[str] = []
    for candidate in ("pyproject.toml", "requirements.txt", "environment.yml", "environment.yaml"):
        path = root / candidate
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")[:2_000_000]
            except OSError:
                continue
            if re.search(r"huggingface|transformers|datasets", text, re.IGNORECASE):
                hf_evidence.append(candidate)
    found["huggingface"] = hf_evidence

    detected = sorted(kind for kind, paths in found.items() if paths)
    lockfiles = sorted(
        {path for kind in ("pnpm", "npm", "yarn", "bun", "uv", "requirements", "conda") for path in found[kind]}
    )
    lock_hash = hash_files(root, lockfiles)
    return {
        "detected": detected,
        "markers": {kind: paths for kind, paths in found.items() if paths},
        "lockfiles": lockfiles,
        "lock_hash": lock_hash,
        "setup": setup_plan(root, found),
    }


def hash_files(root: Path, relative_paths: Sequence[str]) -> str | None:
    if not relative_paths:
        return None
    digest = hashlib.sha256()
    for relative in sorted(relative_paths):
        path = root / relative
        try:
            content = path.read_bytes()
        except OSError:
            continue
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


def setup_plan(root: Path, found: dict[str, list[str]]) -> list[dict[str, Any]]:
    plans: list[dict[str, Any]] = []
    root_names = {path.name for path in root.iterdir()} if root.is_dir() else set()
    if "pnpm-lock.yaml" in root_names:
        plans.append({"adapter": "pnpm", "argv": ["pnpm", "install", "--frozen-lockfile"]})
    elif "package-lock.json" in root_names or "npm-shrinkwrap.json" in root_names:
        plans.append({"adapter": "npm", "argv": ["npm", "ci"]})
    elif "yarn.lock" in root_names:
        plans.append({"adapter": "yarn", "argv": ["yarn", "install", "--immutable"]})
    elif "bun.lock" in root_names or "bun.lockb" in root_names:
        plans.append({"adapter": "bun", "argv": ["bun", "install", "--frozen-lockfile"]})
    if "uv.lock" in root_names:
        plans.append({"adapter": "uv", "argv": ["uv", "sync", "--frozen"]})
    elif found.get("requirements") or found.get("conda"):
        plans.append(
            {
                "adapter": "python-manual",
                "argv": None,
                "reason": "requirements/Conda project needs an explicit environment identity; no automatic setup",
            }
        )
    return plans


def slugify(value: str) -> str:
    slug = value.strip().replace("/", "--")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", slug)
    slug = re.sub(r"[-_.]{2,}", "-", slug).strip("-._")
    if not slug:
        raise AgentWtError("branch name does not produce a usable path", "invalid_branch")
    if len(slug) > 96:
        suffix = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
        slug = f"{slug[:87]}-{suffix}"
    return slug


def primary_root(repo: RepoInfo) -> Path:
    """Return the main worktree; path policy is anchored there, not on a linked worktree."""
    # ``git worktree list`` always reports the main worktree first.
    if repo.worktrees and repo.worktrees[0].get("path"):
        return Path(repo.worktrees[0]["path"]).resolve()
    return repo.root


def repo_name(repo: RepoInfo) -> str:
    if repo.remote:
        tail = repo.remote.rstrip("/").rsplit("/", 1)[-1]
        if ":" in tail:
            tail = tail.rsplit(":", 1)[-1]
        name = tail.removesuffix(".git")
        if name:
            return slugify(name)
    return slugify(primary_root(repo).name)


def read_json_object(path: Path, *, code: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentWtError(f"cannot read policy {path}: {exc}", code) from exc
    if not isinstance(value, dict):
        raise AgentWtError(f"policy must contain a JSON object: {path}", code)
    return value


def user_policy_path() -> Path:
    override = os.environ.get("AGENT_WT_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "agent-wt" / "config.json"


def path_policy(repo: RepoInfo, root_override: Path | None) -> tuple[Path, str]:
    if root_override is not None:
        return root_override.expanduser().resolve(), "cli"

    main_root = primary_root(repo)
    repository_policy = main_root / ".agent-wt.json"
    if repository_policy.is_file():
        value = read_json_object(repository_policy, code="repository_policy_invalid")
        configured = value.get("worktree_root")
        if configured:
            candidate = Path(str(configured)).expanduser()
            if not candidate.is_absolute():
                candidate = main_root / candidate
            return candidate.resolve(), "repository"

    user_policy = user_policy_path()
    if user_policy.is_file():
        value = read_json_object(user_policy, code="user_policy_invalid")
        configured = value.get("worktree_root")
        if configured:
            candidate = Path(str(configured)).expanduser()
            if not candidate.is_absolute():
                raise AgentWtError(
                    f"user policy worktree_root must be absolute: {user_policy}",
                    "user_policy_invalid",
                )
            return candidate.resolve(), "user_or_machine"

    configured = os.environ.get("AGENT_WT_ROOT")
    if configured:
        return Path(configured).expanduser().resolve(), "environment"
    return main_root.parent / "_worktrees", "external_sibling_default"


def default_roots(repo: RepoInfo, branch: str, root_override: Path | None) -> dict[str, Any]:
    name = repo_name(repo)
    slug = slugify(branch)
    workspace_root, policy_source = path_policy(repo, root_override)
    shared_parent = workspace_root.parent
    return {
        "workspace_root": workspace_root,
        "worktree": workspace_root / name / slug,
        "artifact_root": shared_parent / "_artifacts" / name / slug,
        "cache_root": shared_parent / "_cache",
        "policy_source": policy_source,
    }


def is_within(path: Path, parent: Path, *, platform_name: str | None = None) -> bool:
    if (platform_name or os.name) == "nt":
        try:
            return ntpath.commonpath((ntpath.normcase(str(path)), ntpath.normcase(str(parent)))) == ntpath.normcase(str(parent))
        except ValueError:
            return False
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def existing_ancestor(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def filesystem_info(path: Path) -> dict[str, Any]:
    ancestor = existing_ancestor(path)
    usage = shutil.disk_usage(ancestor)
    stat = ancestor.stat()
    return {
        "probe_path": str(ancestor),
        "device": stat.st_dev,
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "free_gib": round(usage.free / (1024**3), 3),
    }


def branch_exists(repo: RepoInfo, branch: str) -> bool:
    result = git(repo.root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    return result.returncode == 0


def checked_out_path(repo: RepoInfo, branch: str) -> str | None:
    for item in repo.worktrees:
        if item.get("branch") == branch:
            return item.get("path")
    return None


def validate_branch(repo: RepoInfo, branch: str) -> None:
    result = git(repo.root, "check-ref-format", "--branch", branch, check=False)
    if result.returncode != 0:
        raise AgentWtError(f"invalid branch name: {branch}", "invalid_branch")


def cache_environment(cache_root: Path, artifact_root: Path, repo: RepoInfo, branch: str) -> dict[str, str]:
    namespace = f"{repo_name(repo)}-{slugify(branch)}"
    return {
        "AGENT_WT_ARTIFACT_ROOT": str(artifact_root),
        "CARGO_HOME": str(cache_root / "cargo"),
        "COMPOSE_PROJECT_NAME": namespace[:63].lower(),
        "CONDA_PKGS_DIRS": str(cache_root / "conda-pkgs"),
        "GOCACHE": str(cache_root / "go-build"),
        "GOMODCACHE": str(cache_root / "go-mod"),
        "HF_HOME": str(cache_root / "huggingface"),
        "NPM_CONFIG_CACHE": str(cache_root / "npm"),
        "PIP_CACHE_DIR": str(cache_root / "pip"),
        "PNPM_STORE_DIR": str(cache_root / "pnpm-store"),
        "UV_CACHE_DIR": str(cache_root / "uv"),
        "YARN_CACHE_FOLDER": str(cache_root / "yarn"),
    }


def adapter_guidance(project: dict[str, Any]) -> list[dict[str, str]]:
    guidance: list[dict[str, str]] = []
    mapping = {
        "node": ("package-manager download/content store", "worktree-local node_modules and install state"),
        "pnpm": ("pnpm content-addressed store", "worktree-local node_modules graph"),
        "npm": ("npm download cache", "worktree-local node_modules"),
        "yarn": ("Yarn cache", "worktree-local install state"),
        "bun": ("Bun download cache", "worktree-local installed dependency graph"),
        "python": ("pip/uv wheel and source caches", "worktree-local virtual environment"),
        "uv": ("uv cache", "worktree-local .venv"),
        "requirements": ("pip cache", "worktree-local virtual environment"),
        "conda": ("Conda package cache", "isolated named or prefix environment"),
        "go": ("module and build caches", "worktree-local source and generated outputs"),
        "rust": ("Cargo registry and Git cache", "worktree-local target directory"),
        "docker": ("daemon image/layer cache", "branch-specific Compose project, ports, volumes, and databases"),
        "huggingface": ("HF Hub blobs/snapshots cache", "branch-specific writable training and evaluation artifacts"),
    }
    for adapter in project["detected"]:
        shared, isolated = mapping[adapter]
        guidance.append({"adapter": adapter, "shared": shared, "isolated": isolated})
    guidance.append({
        "adapter": "ml_artifacts",
        "shared": "immutable model/dataset caches only",
        "isolated": "logs, W&B runs, checkpoints, metrics, validation, and generated datasets",
    })
    return guidance


def default_state_home(
    *,
    platform_name: str | None = None,
    environ: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    platform_name = platform_name or os.name
    environ = environ or os.environ
    home = home or Path.home()
    if platform_name == "nt":
        return Path(environ.get("LOCALAPPDATA", home / "AppData" / "Local")) / "agent-wt" / "state"
    return Path(environ.get("XDG_STATE_HOME", home / ".local" / "state")) / "agent-wt"


def registry_dir() -> Path:
    override = os.environ.get("AGENT_WT_STATE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return default_state_home().expanduser().resolve()


@contextlib.contextmanager
def registry_lock(directory: Path, *, timeout_seconds: float = 10.0) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / "registry.lock"
    deadline = time.monotonic() + timeout_seconds
    descriptor: int | None = None
    while descriptor is None:
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise AgentWtError(f"timed out waiting for registry lock: {lock_path}", "registry_lock_timeout")
            time.sleep(0.05)
    try:
        os.write(descriptor, f"pid={os.getpid()} created={time.time()}\n".encode("ascii"))
        os.close(descriptor)
        descriptor = None
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass


def load_registry() -> dict[str, Any]:
    path = registry_dir() / "registry.json"
    if not path.exists():
        return {"version": REGISTRY_VERSION, "worktrees": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentWtError(f"cannot read registry {path}: {exc}", "registry_unreadable") from exc
    if data.get("version") != REGISTRY_VERSION or not isinstance(data.get("worktrees"), list):
        raise AgentWtError(f"unsupported registry format: {path}", "registry_version_unsupported")
    return data


def save_registry(data: dict[str, Any]) -> Path:
    directory = registry_dir()
    path = directory / "registry.json"
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
        temporary = Path(handle.name)
    os.replace(temporary, path)
    return path


def register(entry: dict[str, Any]) -> Path:
    directory = registry_dir()
    with registry_lock(directory):
        data = load_registry()
        return register_unlocked(entry, data)


def register_unlocked(entry: dict[str, Any], data: dict[str, Any]) -> Path:
    target = entry["worktree_path"]
    data["worktrees"] = [item for item in data["worktrees"] if item.get("worktree_path") != target]
    data["worktrees"].append(entry)
    data["worktrees"].sort(key=lambda item: item.get("created_at", ""))
    return save_registry(data)


def registry_entry(path: Path) -> dict[str, Any] | None:
    target = str(path.resolve())
    for item in load_registry()["worktrees"]:
        try:
            if str(Path(item["worktree_path"]).resolve()) == target:
                return item
        except (KeyError, OSError):
            continue
    return None


def unregister_unlocked(worktree_paths: set[str], data: dict[str, Any]) -> list[dict[str, Any]]:
    """Drop rows for the given resolved worktree paths; caller holds the registry lock."""
    rows = [item for item in data["worktrees"] if resolved_text(item.get("worktree_path")) in worktree_paths]
    return drop_rows_unlocked(rows, data)


def drop_rows_unlocked(rows: list[dict[str, Any]], data: dict[str, Any]) -> list[dict[str, Any]]:
    """Drop these exact row objects from ``data``; caller holds the registry lock."""
    ids = {id(row) for row in rows}
    removed = [item for item in data["worktrees"] if id(item) in ids]
    if removed:
        data["worktrees"] = [item for item in data["worktrees"] if id(item) not in ids]
        save_registry(data)
    return removed


def resolved_text(raw: Any) -> str | None:
    if not raw:
        return None
    try:
        return str(Path(str(raw)).resolve())
    except (OSError, RuntimeError):
        return None


def registry_rows_for_repo(repo: RepoInfo, data: dict[str, Any]) -> list[dict[str, Any]]:
    common = str(repo.common_dir)
    return [item for item in data["worktrees"] if resolved_text(item.get("git_common_dir")) == common]


def is_stale_registry_row(row: dict[str, Any], live_paths: set[str]) -> bool:
    """A row is stale when its worktree is gone from disk or from Git's worktree list."""
    path = resolved_text(row.get("worktree_path"))
    return path is None or not Path(path).is_dir() or path not in live_paths


def live_worktrees(repo: RepoInfo) -> list[dict[str, Any]]:
    """Worktrees that still exist on disk; Git keeps listing an ``rm -rf``'d one as prunable."""
    return [
        item for item in repo.worktrees
        if item.get("path") and not item.get("prunable") and Path(item["path"]).is_dir()
    ]


def live_worktree_paths(repo: RepoInfo) -> set[str]:
    return {str(Path(item["path"]).resolve()) for item in live_worktrees(repo)}


def stale_registry_rows(repo: RepoInfo, data: dict[str, Any]) -> list[dict[str, Any]]:
    live = live_worktree_paths(repo)
    return [row for row in registry_rows_for_repo(repo, data) if is_stale_registry_row(row, live)]


def worktree_config_file(worktree: Path) -> Path:
    """Per-worktree config file, the same one ``git config --worktree`` uses.

    Writing it with ``--file`` keeps the value per worktree without turning on
    ``extensions.worktreeConfig`` for the whole repository.
    """
    git_dir = git(worktree, "rev-parse", "--absolute-git-dir").stdout.strip()
    return Path(git_dir).resolve() / "config.worktree"


def persist_artifact_root(worktree: Path, artifact_root: Path) -> Path:
    config = worktree_config_file(worktree)
    git(worktree, "config", "--file", str(config), ARTIFACT_ROOT_CONFIG_KEY, str(artifact_root))
    return config


def persisted_artifact_root(worktree: Path) -> Path | None:
    if not worktree.is_dir():
        return None
    try:
        config = worktree_config_file(worktree)
    except AgentWtError:
        return None
    if not config.is_file():
        return None
    result = git(worktree, "config", "--file", str(config), "--get", ARTIFACT_ROOT_CONFIG_KEY, check=False)
    value = result.stdout.strip()
    return Path(value) if result.returncode == 0 and value else None


def artifact_root_problem(path: Path, repo: RepoInfo) -> str | None:
    """Return why ``path`` is not a canonical ``_artifacts/<repo>/<slug>`` root, or None.

    Every path that artifact-dir prints, remove deletes, or prune deletes
    passes this check; ``--force`` never bypasses it.
    """
    if not path.is_absolute():
        return "path is not absolute"
    if ".." in path.parts:
        return "path contains a '..' component"
    name = repo_name(repo)
    if path.parent.parent.name != "_artifacts" or path.parent.name != name:
        return f"path is not shaped _artifacts/{name}/<slug>"
    for component in (path, path.parent, path.parent.parent):
        if component.is_symlink():
            return f"path component is a symlink: {component}"
    resolved = path.resolve()
    if "_worktrees" in resolved.parts:
        return "path lies inside a _worktrees tree"
    if resolved.parent.parent.name != "_artifacts" or resolved.parent.name != name:
        return f"path is not shaped _artifacts/{name}/<slug>"
    if resolved.name in {"", ".", ".."}:
        return "path has no slug component"
    for item in repo.worktrees:
        if item.get("path") and is_within(resolved, Path(item["path"])):
            return f"path lies inside worktree {item['path']}"
    return None


@dataclasses.dataclass(frozen=True)
class ArtifactResolution:
    worktree: Path
    branch: str | None
    artifact_root: Path
    source: str
    rejected: tuple[dict[str, str], ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "worktree_path": str(self.worktree),
            "branch": self.branch,
            "artifact_root": str(self.artifact_root),
            "artifact_root_source": self.source,
            "artifact_root_exists": self.artifact_root.is_dir(),
            "rejected_candidates": list(self.rejected),
        }


def resolve_artifact_root(
    repo: RepoInfo,
    worktree: Path,
    branch: str | None,
    registry: dict[str, Any] | None = None,
) -> ArtifactResolution:
    """Resolve a worktree's canonical artifact root.

    Order: per-worktree config written by ``create``, then the registry row,
    then derivation from the main checkout's path policy and the branch slug,
    so worktrees created before this key existed resolve without migration.
    """
    worktree = worktree.resolve()
    rejected: list[dict[str, str]] = []
    candidates: list[tuple[str, Path | None]] = [("worktree_config", persisted_artifact_root(worktree))]
    data = registry if registry is not None else load_registry()
    target = str(worktree)
    row = next((item for item in data["worktrees"] if resolved_text(item.get("worktree_path")) == target), None)
    candidates.append(("registry", Path(row["artifact_root"]) if row and row.get("artifact_root") else None))
    if branch:
        candidates.append(("derived", default_roots(repo, branch, None)["artifact_root"]))
    for source, candidate in candidates:
        if candidate is None:
            continue
        problem = artifact_root_problem(candidate, repo)
        if problem is None:
            return ArtifactResolution(worktree, branch, candidate.resolve(), source, tuple(rejected))
        rejected.append({"source": source, "path": str(candidate), "reason": problem})
    detail = "; ".join(f"{item['source']}: {item['path']} ({item['reason']})" for item in rejected)
    raise AgentWtError(
        f"cannot resolve a canonical artifact root for {worktree}"
        + (f": {detail}" if detail else " (detached HEAD and no recorded root)"),
        "artifact_root_unresolved",
    )


def durable_artifacts(root: Path) -> list[str]:
    """List files under ``root`` that look like unarchived backlog/ADR/patch records."""
    if not root.is_dir() or root.is_symlink():
        return []
    found: list[str] = []
    for current, _dirs, files in os.walk(root):
        for name in files:
            lowered = name.lower()
            if any(fnmatch.fnmatchcase(lowered, pattern) for pattern in DURABLE_ARTIFACT_PATTERNS):
                found.append(str((Path(current) / name).relative_to(root)))
    return sorted(found)


def default_base(repo: RepoInfo) -> str:
    for name in PRIMARY_BRANCH_CANDIDATES:
        if branch_exists(repo, name):
            return name
    result = git(repo.root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False)
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    raise AgentWtError("cannot resolve a default base (no main, master or origin/HEAD); pass --base", "base_not_found")


def resolve_base(repo: RepoInfo, base: str | None) -> tuple[str, str]:
    name = base or default_base(repo)
    result = git(repo.root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", check=False)
    if result.returncode != 0:
        raise AgentWtError(f"base does not resolve to a commit: {name}", "base_not_found")
    return name, result.stdout.strip()


def base_branch_names(repo: RepoInfo, base: str) -> set[str]:
    """The base as given and as a branch name with any ``refs/remotes/<remote>/`` stripped."""
    names = {base}
    full = git(repo.root, "rev-parse", "--symbolic-full-name", base, check=False).stdout.strip()
    if full.startswith("refs/heads/"):
        names.add(full.removeprefix("refs/heads/"))
    elif full.startswith("refs/remotes/"):
        names.add(full.split("/", 3)[3] if full.count("/") >= 3 else full)
    return names


def protected_artifact_names(repo: RepoInfo, base: str) -> set[str]:
    """Artifact directory names that remove and prune never delete, even with --force."""
    protected = set(PROTECTED_ARTIFACT_NAMES)
    primary = repo.worktrees[0].get("branch") if repo.worktrees else None
    for name in {*base_branch_names(repo, base), *([primary] if primary else [])}:
        with contextlib.suppress(AgentWtError):
            protected.add(slugify(name))
    return protected


def is_protected_artifact_name(name: str, protected: set[str]) -> bool:
    return name in protected or name.startswith("_")


def is_ancestor(repo: RepoInfo, commit: str, base_sha: str) -> bool:
    return git(repo.root, "merge-base", "--is-ancestor", commit, base_sha, check=False).returncode == 0


def processes_in(worktree: Path, *, proc_root: Path = Path("/proc")) -> tuple[list[dict[str, Any]], bool]:
    """Find other processes whose cwd is the worktree or below it.

    Returns ``(hits, checked)``; ``checked`` is False where ``/proc`` is absent.
    Processes whose cwd link is unreadable (other users) are not visible.
    """
    if not proc_root.is_dir():
        return [], False
    target = str(worktree.resolve())
    hits: list[dict[str, Any]] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            cwd = os.readlink(entry / "cwd")
        except OSError:
            continue
        cwd = cwd.removesuffix(" (deleted)")
        if cwd == target or cwd.startswith(target.rstrip(os.sep) + os.sep):
            try:
                command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            except OSError:
                command = ""
            hits.append({"pid": int(entry.name), "cwd": cwd, "command": command[:200]})
    return sorted(hits, key=lambda item: item["pid"]), True


class BlockerKind(str, enum.Enum):
    PROCESS_CWD = "process_cwd"
    CALLER_CWD = "caller_cwd"
    DIRTY_WORKTREE = "dirty_worktree"
    UNMERGED_COMMITS = "unmerged_commits"
    UNARCHIVED_ARTIFACTS = "unarchived_artifacts"


@dataclasses.dataclass(frozen=True)
class RemovalBlocker:
    kind: BlockerKind
    message: str
    details: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind.value, "message": self.message, "details": list(self.details)}


@dataclasses.dataclass(frozen=True)
class RemovalGuardResult:
    """All removal invariants, evaluated before anything is touched."""

    blockers: tuple[RemovalBlocker, ...]
    notes: tuple[str, ...] = ()

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    def kinds(self) -> set[BlockerKind]:
        return {blocker.kind for blocker in self.blockers}

    def to_json(self) -> dict[str, Any]:
        return {
            "blocked": self.blocked,
            "blockers": [blocker.to_json() for blocker in self.blockers],
            "notes": list(self.notes),
        }


def check_removal_guards(
    repo: RepoInfo,
    worktree: Path,
    commit: str,
    base: tuple[str, str],
    artifact_root: Path | None,
    *,
    keep_artifacts: bool,
    proc_root: Path = Path("/proc"),
) -> RemovalGuardResult:
    blockers: list[RemovalBlocker] = []
    notes: list[str] = []

    hits, checked = processes_in(worktree, proc_root=proc_root)
    if not checked:
        notes.append("process cwd guard unavailable on this platform (/proc absent)")
    if hits:
        blockers.append(RemovalBlocker(
            BlockerKind.PROCESS_CWD,
            f"{len(hits)} process(es) have their working directory inside the worktree",
            tuple(f"pid {item['pid']} cwd={item['cwd']} {item['command']}".rstrip() for item in hits),
        ))
    try:
        caller = Path.cwd().resolve()
    except OSError:
        caller = None
    if caller is not None and is_within(caller, worktree):
        blockers.append(RemovalBlocker(
            BlockerKind.CALLER_CWD,
            "the calling process is running inside the worktree; run remove from another directory",
            (str(caller),),
        ))

    if worktree.is_dir():
        status = git(worktree, "status", "--porcelain=v1", "--untracked-files=normal").stdout
        if status:
            blockers.append(RemovalBlocker(
                BlockerKind.DIRTY_WORKTREE,
                "worktree has uncommitted or untracked changes",
                tuple(status.splitlines()[:50]),
            ))
    else:
        notes.append("worktree directory is already missing; dirty check skipped")

    base_name, base_sha = base
    if not is_ancestor(repo, commit, base_sha):
        remote_hint = base_name if base_name.startswith("origin/") else f"origin/{base_name}"
        blockers.append(RemovalBlocker(
            BlockerKind.UNMERGED_COMMITS,
            f"{commit[:12]} is not merged into base {base_name} ({base_sha[:12]}); "
            f"if the local base is stale, pass --base {remote_hint}",
            (commit,),
        ))

    if artifact_root is not None and not keep_artifacts:
        durable = durable_artifacts(artifact_root)
        if durable:
            blockers.append(RemovalBlocker(
                BlockerKind.UNARCHIVED_ARTIFACTS,
                f"artifact root {artifact_root} holds unarchived backlog/ADR/patch files; "
                "archive them, or pass --keep-artifacts (or --force to delete them)",
                tuple(durable),
            ))
    return RemovalGuardResult(tuple(blockers), tuple(notes))


def resolve_removal_target(repo: RepoInfo, target: str, cwd: Path) -> dict[str, Any]:
    """Match a branch name, worktree path, or worktree slug to one linked worktree."""
    records = [item for item in repo.worktrees if item.get("path")]
    if not records:
        raise AgentWtError("repository reports no worktrees", "worktree_not_found")
    primary = records[0]

    candidate = Path(target).expanduser()
    if not candidate.is_absolute():
        candidate = cwd / candidate
    candidate = candidate.resolve()
    separators = {os.sep, "/"} | ({os.altsep} if os.altsep else set())
    path_like = (Path(target).is_absolute() or target.startswith((".", "~"))
                 or any(sep in target for sep in separators))

    def by_containing_path() -> list[dict[str, Any]]:
        # Only an explicit path may name a worktree by a file inside it; a bare
        # word such as `codex-b` must never select the worktree it sits in.
        if not path_like or not candidate.exists():
            return []
        containing = [item for item in records if is_within(candidate, Path(item["path"]))]
        containing.sort(key=lambda item: len(Path(item["path"]).resolve().parts), reverse=True)
        return containing[:1]

    strategies = (
        lambda: [item for item in records if item.get("branch") == target],
        lambda: [item for item in records if Path(item["path"]).resolve() == candidate],
        lambda: [item for item in records
                 if Path(item["path"]).name == target or (item.get("branch") and slugify(item["branch"]) == target)],
        by_containing_path,
    )
    for strategy in strategies:
        matches = strategy()
        if len(matches) > 1:
            raise AgentWtError(
                f"{target!r} matches several worktrees: " + ", ".join(item["path"] for item in matches),
                "worktree_ambiguous",
            )
        if matches:
            if matches[0] is primary:
                raise AgentWtError(
                    f"refusing to remove the primary checkout: {primary['path']}", "primary_checkout"
                )
            return matches[0]
    raise AgentWtError(f"no linked worktree matches {target!r}", "worktree_not_found")


def remove_artifact_root(path: Path, repo: RepoInfo, protected: set[str]) -> None:
    problem = artifact_root_problem(path, repo)
    if problem is None and is_protected_artifact_name(path.name, protected):
        problem = "directory name is protected"
    if problem is not None:
        raise AgentWtError(f"refusing to delete artifact root {path}: {problem}", "artifact_root_unsafe")
    try:
        shutil.rmtree(path)
    except OSError as exc:
        raise AgentWtError(f"could not fully delete artifact root {path}: {exc}", "artifact_delete_failed") from exc


def artifact_deletion_problem(
    repo: RepoInfo,
    worktree: Path,
    artifact_root: Path,
    protected: set[str],
    registry: dict[str, Any],
) -> str | None:
    """Non-overridable reasons ``remove`` must not delete this artifact root."""
    if artifact_root.exists() and not artifact_root.is_dir():
        return "artifact root exists and is not a directory"
    if is_protected_artifact_name(artifact_root.name, protected):
        return f"artifact directory name {artifact_root.name!r} is protected"
    for item in repo.worktrees:
        other = Path(item.get("path", "")).resolve()
        if not item.get("path") or other == worktree:
            continue
        with contextlib.suppress(AgentWtError):
            if resolve_artifact_root(repo, other, item.get("branch"), registry).artifact_root == artifact_root:
                return f"live worktree {other} resolves to the same artifact root"
    return None


def human_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def stat_allocated_bytes(stat_result: os.stat_result) -> tuple[int, str]:
    blocks = getattr(stat_result, "st_blocks", None)
    if blocks is None:
        return stat_result.st_size, "apparent_fallback"
    return blocks * 512, "allocated"


def directory_allocated_size(path: Path, budget: ScanBudget) -> tuple[int, str]:
    total = 0
    kind = "allocated"
    try:
        stack = [path]
        while stack:
            current = stack.pop()
            if not budget.consume():
                break
            try:
                stat = current.lstat()
            except OSError:
                continue
            value, current_kind = stat_allocated_bytes(stat)
            total += value
            if current_kind == "apparent_fallback":
                kind = current_kind
            if current.is_dir() and not current.is_symlink():
                try:
                    stack.extend(current.iterdir())
                except OSError:
                    continue
    except OSError:
        pass
    return total, kind


def find_named_dirs(root: Path, names: set[str], max_depth: int = 3) -> list[Path]:
    results: list[Path] = []
    for current, dirs, _files in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.relative_to(root).parts)
        kept: list[str] = []
        for name in dirs:
            if name in names:
                results.append(current_path / name)
                continue
            if name in SKIP_DIRS:
                continue
            if depth < max_depth:
                kept.append(name)
        dirs[:] = kept
    return sorted(set(results))


def find_conda_env_links(root: Path, max_depth: int = 3) -> list[Path]:
    results: list[Path] = []
    for current, dirs, _files in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.relative_to(root).parts)
        for name in list(dirs):
            candidate = current_path / name
            if candidate.is_symlink() and (candidate / "conda-meta").is_dir():
                results.append(candidate)
        if depth >= max_depth:
            dirs[:] = []
    return results


def scan_workspace_dirs(
    root: Path,
    *,
    max_seconds: float = DEFAULT_SCAN_SECONDS,
    max_files: int = DEFAULT_SCAN_FILES,
) -> dict[str, Any]:
    budget = ScanBudget(time.monotonic() + max_seconds, max_files)
    entries: list[dict[str, Any]] = []
    kinds = (("dependency", DEPENDENCY_NAMES), ("cache_or_build", CACHE_NAMES), ("artifact", ARTIFACT_NAMES))
    seen: set[Path] = set()
    for kind, names in kinds:
        for path in find_named_dirs(root, names):
            if path in seen:
                continue
            seen.add(path)
            allocated, size_kind = directory_allocated_size(path, budget)
            entries.append(
                {
                    "kind": kind,
                    "path": str(path.relative_to(root)),
                    "allocated_bytes": allocated,
                    "allocated": human_bytes(allocated),
                    "size_kind": size_kind,
                    "symlink": path.is_symlink(),
                }
            )
            if budget.truncated:
                break
        if budget.truncated:
            break
    entries.sort(key=lambda item: item["allocated_bytes"], reverse=True)
    return {
        "entries": entries,
        "truncated": budget.truncated,
        "files_scanned": budget.files,
        "size_semantics": "reported directory sizes are lower bounds when truncated and never prove byte-level deduplication",
        "conda_environment_symlinks": [str(path.relative_to(root)) for path in find_conda_env_links(root)],
    }


def repo_payload(repo: RepoInfo) -> dict[str, Any]:
    current = next((item for item in repo.worktrees if Path(item.get("path", "")).resolve() == repo.root), None)
    return {
        "repo_root": str(repo.root),
        "git_dir": str(repo.git_dir),
        "git_common_dir": str(repo.common_dir),
        "linked_worktree": repo.git_dir != repo.common_dir,
        "branch": repo.branch,
        "head": repo.head,
        "dirty": repo.dirty,
        "remote": repo.remote,
        "worktree_count": len(repo.worktrees),
        "current_worktree": current,
    }


def cmd_inspect(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    repo = get_repo(args.cwd)
    payload = repo_payload(repo)
    payload["project"] = detect_project(repo.root)
    payload["filesystem"] = filesystem_info(repo.root)
    payload["registry_entry"] = registry_entry(repo.root)
    return payload, 0


def cmd_decide(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    repo = get_repo(args.cwd)
    if args.untrusted_users:
        return {
            "recommendation": "unsupported",
            "reasons": ["worktrees share Git metadata/config and are not an untrusted-user boundary"],
            "guidance": "Use a separately owned clone outside agent-wt; v1 does not create or migrate clones.",
            "repo": repo_payload(repo),
        }, 0

    reasons: list[str] = []
    if repo.dirty:
        reasons.append("current checkout has uncommitted or untracked changes")
    flag_reasons = {
        "parallel": "another task or agent must run concurrently",
        "preserve_current": "the current checkout must remain unchanged",
        "long_running": "a long-running process must keep its current files",
        "review": "review work must coexist with active development",
        "hotfix": "a hotfix must start without disturbing current work",
        "shared_working_directory": "trusted collaborators share the same Unix checkout area",
    }
    for name, reason in flag_reasons.items():
        if getattr(args, name):
            reasons.append(reason)
    recommendation = "worktree" if reasons else "branch"
    return {
        "recommendation": recommendation,
        "reasons": reasons or ["one task can safely use the current clean checkout"],
        "repo": repo_payload(repo),
        "caveat": "branch is a ref, not a second workspace" if recommendation == "branch" else None,
    }, 0


def create_plan(args: argparse.Namespace, repo: RepoInfo) -> dict[str, Any]:
    validate_branch(repo, args.branch)
    roots = default_roots(repo, args.branch, args.root)
    target = roots["worktree"].resolve()
    if is_within(target, repo.root) or is_within(target, primary_root(repo)):
        raise AgentWtError(f"refusing worktree inside repository: {target}", "target_inside_repository")
    if target.exists():
        raise AgentWtError(f"target already exists: {target}", "target_exists")
    artifact_root = roots["artifact_root"].resolve()
    if artifact_root.exists() and not artifact_root.is_dir():
        raise AgentWtError(
            f"artifact root exists and is not a directory: {artifact_root}",
            "artifact_path_collision",
        )
    artifact_problem = artifact_root_problem(roots["artifact_root"], repo)
    if artifact_problem is not None:
        raise AgentWtError(
            f"layout gives a non-canonical artifact root {roots['artifact_root']}: {artifact_problem}",
            "artifact_root_invalid",
        )
    checked_out = checked_out_path(repo, args.branch)
    if checked_out:
        raise AgentWtError(f"branch is already checked out at: {checked_out}", "branch_checked_out")
    base_result = git(repo.root, "rev-parse", "--verify", f"{args.base}^{{commit}}", check=False)
    if base_result.returncode != 0:
        raise AgentWtError(f"base does not resolve to a commit: {args.base}", "base_not_found")
    base_sha = base_result.stdout.strip()
    exists = branch_exists(repo, args.branch)
    if exists:
        branch_head = git(repo.root, "rev-parse", f"refs/heads/{args.branch}").stdout.strip()
        if branch_head != base_sha:
            raise AgentWtError(
                f"existing branch {args.branch} is {branch_head[:12]}, not requested base {base_sha[:12]}",
                "branch_base_mismatch",
            )
    repo_fs = filesystem_info(repo.root)
    target_fs = filesystem_info(target)
    warnings: list[str] = []
    if repo_fs["device"] != target_fs["device"]:
        warnings.append("worktree root is on a different filesystem; hardlink-based reuse may degrade to copies")
    min_free_bytes = int(args.min_free_gib * 1024**3)
    if target_fs["free_bytes"] < min_free_bytes and not args.allow_low_space:
        raise AgentWtError(
            f"target filesystem has only {target_fs['free_gib']} GiB free; "
            f"requires {args.min_free_gib} GiB (override with --allow-low-space)",
            "insufficient_space",
        )
    project = detect_project(repo.root)
    env = cache_environment(roots["cache_root"], roots["artifact_root"], repo, args.branch)
    commands: list[list[str]] = []
    if exists:
        commands.append(["git", "worktree", "add", str(target), args.branch])
    else:
        commands.append(["git", "worktree", "add", "-b", args.branch, str(target), base_sha])
    return {
        "repo_root": str(repo.root),
        "git_common_dir": str(repo.common_dir),
        "remote": repo.remote,
        "branch": args.branch,
        "branch_exists": exists,
        "base": args.base,
        "base_sha": base_sha,
        "worktree_path": str(target),
        "workspace_root": str(roots["workspace_root"]),
        "path_policy_source": roots["policy_source"],
        "artifact_root": str(artifact_root),
        "cache_root": str(roots["cache_root"]),
        "filesystem": {"repo": repo_fs, "target": target_fs},
        "project": project,
        "environment": env,
        "adapter_guidance": adapter_guidance(project),
        "commands": commands,
        "warnings": warnings,
        "dry_run": bool(args.dry_run),
    }


def cmd_create(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    repo = get_repo(args.cwd)
    plan = create_plan(args, repo)
    if args.dry_run:
        return plan, 0

    # Acquire, validate, and atomically write the registry before any Git or
    # artifact mutation.  Keeping the same lock through creation prevents two
    # creators from racing and makes stale locks or unreadable/unwritable state
    # fail without leaving an unregistered worktree behind.
    directory = registry_dir()
    with registry_lock(directory):
        registry = load_registry()
        save_registry(registry)

        target = Path(plan["worktree_path"])
        artifact_root = Path(plan["artifact_root"])
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            artifact_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AgentWtError(
                f"cannot prepare worktree or artifact parent: {exc}",
                "workspace_path_unwritable",
            ) from exc

        setup_results = [
            {**item, "status": "planned" if item.get("argv") else "manual"}
            for item in plan["project"]["setup"]
        ]
        created_at = dt.datetime.now(dt.timezone.utc).isoformat()
        entry = {
            "repo_name": repo_name(repo),
            "repo_root": str(repo.root),
            "git_common_dir": str(repo.common_dir),
            "remote": repo.remote,
            "branch": args.branch,
            "base_sha": plan["base_sha"],
            "worktree_path": str(target),
            "artifact_root": str(artifact_root),
            "cache_root": plan["cache_root"],
            "created_at": created_at,
            "owner": os.environ.get("USER") or os.environ.get("USERNAME") or "unknown",
            "task": args.task,
            "project_types": plan["project"]["detected"],
            "lock_hash": plan["project"]["lock_hash"],
            "setup": setup_results,
            "state": "creating",
        }
        # Journal the intended target before Git mutation.  If any later step
        # fails, list --all still exposes a recoverable `creating` entry rather
        # than leaving an invisible worktree outside the registry contract.
        registry_path = register_unlocked(entry, registry)

        try:
            git(repo.root, *plan["commands"][0][1:])
            # Re-detect in the checked-out branch because its lockfiles can differ from the base checkout.
            plan["project"] = detect_project(target)
            setup_results = [
                {**item, "status": "planned" if item.get("argv") else "manual"}
                for item in plan["project"]["setup"]
            ]
            entry.update({
                "project_types": plan["project"]["detected"],
                "lock_hash": plan["project"]["lock_hash"],
                "setup": setup_results,
                "state": "ready",
            })
            registry_path = register_unlocked(entry, registry)
            try:
                plan["artifact_root_config"] = str(persist_artifact_root(target, artifact_root))
            except AgentWtError as exc:
                # The registry and derivation still resolve the root; report, do not fail.
                plan["artifact_root_config"] = None
                plan["warnings"].append(f"could not persist {ARTIFACT_ROOT_CONFIG_KEY}: {exc}")
        except AgentWtError:
            raise
        except OSError as exc:
            raise AgentWtError(
                f"worktree creation stopped after journaling the target: {exc}",
                "create_incomplete",
            ) from exc
    plan.update(
        {
            "created_at": created_at,
            "registry_path": str(registry_path),
            "setup_results": setup_results,
            "dry_run": False,
        }
    )
    return plan, 0


def cmd_list(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.all:
        data = load_registry()
        data["registry_path"] = str(registry_dir() / "registry.json")
        return data, 0
    repo = get_repo(args.cwd)
    registry = load_registry()["worktrees"]
    by_path = {str(Path(item.get("worktree_path", "")).resolve()): item for item in registry if item.get("worktree_path")}
    worktrees = []
    for item in repo.worktrees:
        path = str(Path(item["path"]).resolve())
        worktrees.append({**item, "registered": path in by_path, "registry": by_path.get(path)})
    return {"repo": repo_payload(repo), "worktrees": worktrees}, 0


def cmd_artifact_dir(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    start = args.path.expanduser() if args.path else args.cwd
    if not start.is_absolute():
        start = args.cwd / start
    start = start.resolve()
    if not start.exists():
        raise AgentWtError(f"path does not exist: {start}", "path_not_found")
    if not start.is_dir():
        start = start.parent
    repo = get_repo(start)
    resolution = resolve_artifact_root(repo, repo.root, repo.branch)
    return resolution.to_json(), 0


def cmd_remove(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    with registry_lock(registry_dir()):
        # Read Git state under the lock so a concurrent create cannot be missed.
        repo = get_repo(args.cwd)
        main_root = primary_root(repo)
        if repo.root != main_root:
            # Every Git call must outlive the removal, so none may run from the
            # worktree being removed (``-C`` or the caller may point inside it).
            repo = get_repo(main_root)
        record = resolve_removal_target(repo, args.target, args.cwd)
        worktree = Path(record["path"]).resolve()
        branch = record.get("branch")
        commit = record.get("head") or git(repo.root, "rev-parse", f"refs/heads/{branch}").stdout.strip()
        base = resolve_base(repo, args.base)
        protected = protected_artifact_names(repo, base[0])

        registry = load_registry()
        artifact: ArtifactResolution | None = None
        try:
            artifact = resolve_artifact_root(repo, worktree, branch, registry)
        except AgentWtError:
            if not args.keep_artifacts:
                raise
        if artifact and not args.keep_artifacts:
            problem = artifact_deletion_problem(repo, worktree, artifact.artifact_root, protected, registry)
            if problem is not None:
                raise AgentWtError(
                    f"refusing to delete artifact root {artifact.artifact_root}: {problem}; "
                    "nothing was changed (pass --keep-artifacts to remove only the worktree)",
                    "artifact_root_unsafe",
                )
        guards = check_removal_guards(
            repo, worktree, commit, base,
            artifact.artifact_root if artifact else None,
            keep_artifacts=args.keep_artifacts,
        )
        payload: dict[str, Any] = {
            "worktree_path": str(worktree),
            "branch": branch,
            "base": base[0],
            "base_sha": base[1],
            "artifact_root": str(artifact.artifact_root) if artifact else None,
            "artifact_root_source": artifact.source if artifact else None,
            "keep_artifacts": bool(args.keep_artifacts),
            "force": bool(args.force),
            "guards": guards.to_json(),
            "worktree_removed": False,
            "branch_deleted": False,
            "artifacts_deleted": False,
            "registry_rows_removed": 0,
            "warnings": [],
        }
        if guards.blocked and not args.force:
            payload["status"] = "blocked"
            return payload, 2

        git(main_root, "worktree", "remove", *(["--force"] if args.force else []), str(worktree))
        payload["worktree_removed"] = True

        refreshed = list_worktrees(main_root)
        if branch and branch_exists(repo, branch) and not any(item.get("branch") == branch for item in refreshed):
            # The unmerged guard already proved `commit` is in --base; `git branch -d`
            # would instead judge against this checkout's HEAD, which may lag behind.
            head = git(main_root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).stdout.strip()
            verified = head == commit and is_ancestor(repo, commit, base[1])
            flag = "-D" if args.force or verified else "-d"
            deleted = git(main_root, "branch", flag, branch, check=False)
            payload["branch_deleted"] = deleted.returncode == 0
            if deleted.returncode != 0:
                payload["warnings"].append(
                    f"branch {branch} kept: {(deleted.stderr or deleted.stdout).strip()}"
                )

        if artifact and not args.keep_artifacts and artifact.artifact_root.exists():
            try:
                remove_artifact_root(artifact.artifact_root, repo, protected)
            except AgentWtError as exc:
                # Keep the registry row: its worktree is gone, so `prune --apply` retries the deletion.
                payload["status"] = "partial"
                payload["error_code"] = exc.code
                payload["warnings"].append(f"{exc}; registry row kept so `agent-wt prune --apply` can finish")
                return payload, 1
            payload["artifacts_deleted"] = True

        removed = unregister_unlocked({str(worktree)}, registry)
        payload["registry_rows_removed"] = len(removed)
    payload["status"] = "removed"
    return payload, 0


def plan_prune(repo: RepoInfo, registry: dict[str, Any], base: tuple[str, str], *, force: bool) -> dict[str, Any]:
    """Classify stale registry rows and artifact directories; dry-run and --apply share it."""
    live = live_worktrees(repo)
    stale = stale_registry_rows(repo, registry)
    stale_roots: dict[str, dict[str, Any]] = {}
    for row in stale:
        root = resolved_text(row.get("artifact_root"))
        if root:
            stale_roots[root] = row

    active_roots: set[str] = set()
    active_names: set[str] = set()
    for item in live:
        path = Path(item["path"]).resolve()
        active_names.add(path.name)
        if item.get("branch"):
            active_names.add(slugify(item["branch"]))
        with contextlib.suppress(AgentWtError):
            active_roots.add(str(resolve_artifact_root(repo, path, item.get("branch"), registry).artifact_root))
    primary_branch = repo.worktrees[0].get("branch") if repo.worktrees else None
    protected = protected_artifact_names(repo, base[0])

    branches = git(repo.root, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split()
    merged = set(git(repo.root, "for-each-ref", f"--merged={base[1]}", "--format=%(refname:short)",
                     "refs/heads").stdout.split())
    # Git still treats the branch of a prunable (deleted) worktree as checked out.
    checked_out = {item.get("branch") for item in repo.worktrees if item.get("branch")}
    by_slug: dict[str, list[str]] = {}
    for name in branches:
        with contextlib.suppress(AgentWtError):
            by_slug.setdefault(slugify(name), []).append(name)

    scan_roots = {default_roots(repo, primary_branch or "main", None)["artifact_root"].parent.resolve()}
    for root in stale_roots:
        if artifact_root_problem(Path(root), repo) is None:
            scan_roots.add(Path(root).parent)

    prunable: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    untracked: list[dict[str, Any]] = []
    for scan_root in sorted(scan_roots):
        if not scan_root.is_dir() or scan_root.is_symlink():
            continue
        for child in sorted(scan_root.iterdir()):
            if not child.is_dir() or child.is_symlink():
                continue
            resolved = str(child.resolve())
            name = child.name
            if is_protected_artifact_name(name, protected) or name in active_names or resolved in active_roots:
                continue
            reason = None
            if resolved in stale_roots:
                reason = "stale_registry_entry"
            else:
                same_slug = by_slug.get(name, [])
                if same_slug and all(b in merged and b not in checked_out for b in same_slug):
                    reason = "merged_branch:" + ",".join(same_slug)
            if reason is None or artifact_root_problem(child, repo) is not None:
                kind = "unmerged_branch" if by_slug.get(name) else "unregistered"
                untracked.append({"path": resolved, "reason": kind})
                continue
            durable = durable_artifacts(child)
            item = {"path": resolved, "reason": reason, "durable_files": durable}
            (blocked if durable and not force else prunable).append(item)

    blocked_roots = {item["path"] for item in blocked}
    # Rows whose artifact directory is blocked stay so a later prune still finds it.
    dropped = [row for row in stale if resolved_text(row.get("artifact_root")) not in blocked_roots]
    retained = [row for row in stale if resolved_text(row.get("artifact_root")) in blocked_roots]
    return {
        "base": base[0],
        "base_sha": base[1],
        "stale_registry_entries": [row_summary(row) for row in dropped],
        "retained_registry_entries": [row_summary(row) for row in retained],
        "orphaned_artifacts": prunable,
        "blocked_artifacts": blocked,
        "untracked_artifacts": untracked,
        "failed_artifacts": [],
        "_rows_to_drop": dropped,
        "_protected": protected,
    }


def row_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {"worktree_path": row.get("worktree_path"), "branch": row.get("branch"),
            "artifact_root": row.get("artifact_root"), "state": row.get("state")}


def public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in plan.items() if not key.startswith("_")}


def cmd_prune(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if not args.apply:
        repo = get_repo(args.cwd)
        plan = plan_prune(repo, load_registry(), resolve_base(repo, args.base), force=args.force)
        return {**public_plan(plan), "applied": False, "force": bool(args.force)}, 0
    with registry_lock(registry_dir()):
        # Read Git state under the lock so a worktree created meanwhile is seen as live.
        repo = get_repo(args.cwd)
        base = resolve_base(repo, args.base)
        registry = load_registry()
        plan = plan_prune(repo, registry, base, force=args.force)
        deleted: list[dict[str, Any]] = []
        failed_roots: set[str] = set()
        for item in plan["orphaned_artifacts"]:
            try:
                remove_artifact_root(Path(item["path"]), repo, plan["_protected"])
                deleted.append(item)
            except AgentWtError as exc:
                plan["failed_artifacts"].append({**item, "error_code": exc.code, "error": str(exc)})
                failed_roots.add(item["path"])
        plan["orphaned_artifacts"] = deleted
        # A row whose artifact deletion failed stays, so the next prune retries it.
        rows = [row for row in plan["_rows_to_drop"] if resolved_text(row.get("artifact_root")) not in failed_roots]
        drop_rows_unlocked(rows, registry)
        if failed_roots:
            kept = [row for row in plan["_rows_to_drop"] if row not in rows]
            plan["retained_registry_entries"] += [row_summary(row) for row in kept]
            plan["stale_registry_entries"] = [row_summary(row) for row in rows]
    payload = {**public_plan(plan), "applied": True, "force": bool(args.force)}
    return payload, 1 if failed_roots else 0


def nested_artifact_dirs(repo: RepoInfo) -> list[str]:
    """Find ``_artifacts`` directories created inside a managed ``_worktrees`` root."""
    roots = {path_policy(repo, None)[0].resolve()}
    name = repo_name(repo)
    for item in repo.worktrees[1:]:
        path = Path(item.get("path", "")).resolve()
        if path.parent.name == name:
            roots.add(path.parent.parent)
    found: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        candidates = [root / "_artifacts"]
        with contextlib.suppress(OSError):
            candidates += [child / "_artifacts" for child in root.iterdir() if child.is_dir()]
        found.update(str(path) for path in candidates if path.is_dir())
    return sorted(found)


def cmd_doctor(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    target = args.path.resolve() if args.path else args.cwd
    repo = get_repo(target)
    project = detect_project(repo.root)
    scan = scan_workspace_dirs(
        repo.root,
        max_seconds=args.scan_seconds,
        max_files=args.scan_files,
    )
    errors: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []

    entry = registry_entry(repo.root)
    linked = repo.git_dir != repo.common_dir
    if linked and not entry:
        warnings.append("linked worktree is not recorded in the agent-wt registry")
    if entry and entry.get("branch") != repo.branch:
        errors.append("registry branch does not match the branch currently checked out")
    if entry and entry.get("state", "ready") != "ready":
        errors.append("registry entry records an incomplete worktree creation")
    if (repo.root / ".gitmodules").is_file() and linked:
        warnings.append("Git documents incomplete submodule support with multiple worktrees")
    if repo.dirty:
        notes.append("working tree has uncommitted or untracked changes")

    fs = filesystem_info(repo.root)
    if fs["free_bytes"] < int(args.min_free_gib * 1024**3):
        warnings.append(f"filesystem free space is below {args.min_free_gib} GiB")

    for item in scan["entries"]:
        allocated = item["allocated_bytes"]
        if item["kind"] == "dependency" and item["symlink"]:
            warnings.append(f"whole mutable dependency environment is symlinked: {item['path']}")
        if item["kind"] == "artifact" and allocated >= args.artifact_warning_mib * 1024**2:
            warnings.append(f"large artifact directory remains inside source checkout: {item['path']} ({item['allocated']})")
        if item["kind"] == "cache_or_build" and allocated >= args.build_warning_mib * 1024**2:
            warnings.append(f"large generated cache/build directory: {item['path']} ({item['allocated']})")
    for path in scan["conda_environment_symlinks"]:
        warnings.append(f"whole mutable Conda environment is symlinked: {path}")
    if scan["truncated"]:
        warnings.append("directory size scan hit its time/file budget; reported sizes are lower bounds")

    nested = nested_artifact_dirs(repo)
    for path in nested:
        errors.append(
            f"_artifacts directory nested inside a worktree root: {path}; move its contents to the "
            "path printed by `agent-wt artifact-dir` and delete it"
        )
    stale = stale_registry_rows(repo, load_registry())
    if stale:
        warnings.append(
            f"{len(stale)} registry entr{'y points' if len(stale) == 1 else 'ies point'} to worktrees that no longer "
            "exist; run `agent-wt prune` to review and `agent-wt prune --apply` to clean up"
        )

    worktree_config = git(repo.root, "config", "--bool", "extensions.worktreeConfig", check=False)
    if linked and worktree_config.returncode != 0:
        notes.append("per-worktree Git config is not enabled; repository config and hooks are shared")

    status = "error" if errors else "warning" if warnings else "healthy"
    return {
        "status": status,
        "repo": repo_payload(repo),
        "project": project,
        "filesystem": fs,
        "registry_entry": entry,
        "nested_artifact_dirs": nested,
        "stale_registry_entries": [row.get("worktree_path") for row in stale],
        "scan": scan,
        "errors": errors,
        "warnings": warnings,
        "notes": notes,
    }, 2 if errors else 1 if warnings else 0


def print_human(command: str, payload: dict[str, Any]) -> None:
    if command == "decide":
        print(f"recommendation: {payload['recommendation']}")
        for reason in payload["reasons"]:
            print(f"  - {reason}")
        return
    if command == "create":
        print(f"worktree: {payload['worktree_path']}")
        print(f"branch: {payload['branch']} @ {payload['base_sha']}")
        print(f"artifact root: {payload['artifact_root']}")
        print(f"cache root: {payload['cache_root']}")
        print(f"mode: {'dry-run' if payload.get('dry_run') else 'created'}")
        for warning in payload.get("warnings", []):
            print(f"warning: {warning}", file=sys.stderr)
        return
    if command == "doctor":
        print(f"status: {payload['status']}")
        for error in payload["errors"]:
            print(f"error: {error}")
        for warning in payload["warnings"]:
            print(f"warning: {warning}")
        for note in payload["notes"]:
            print(f"note: {note}")
        return
    if command == "artifact-dir":
        print(payload["artifact_root"])
        return
    if command == "remove":
        print(f"status: {payload['status']}")
        print(f"worktree: {payload['worktree_path']}")
        print(f"artifact root: {payload['artifact_root']}")
        for blocker in payload["guards"]["blockers"]:
            print(f"blocker [{blocker['kind']}]: {blocker['message']}")
            for detail in blocker["details"]:
                print(f"    {detail}")
        for note in payload["guards"]["notes"]:
            print(f"note: {note}")
        for warning in payload["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
        if payload["status"] == "blocked":
            print("nothing was changed; resolve the blockers or pass --force", file=sys.stderr)
        return
    if command == "prune":
        verb = "pruned" if payload["applied"] else "would prune"
        for row in payload["stale_registry_entries"]:
            print(f"{verb} registry entry: {row['worktree_path']}")
        for item in payload["orphaned_artifacts"]:
            print(f"{verb} artifact dir: {item['path']} ({item['reason']})")
        for item in payload["blocked_artifacts"]:
            print(f"blocked artifact dir: {item['path']}: {', '.join(item['durable_files'])}")
        for item in payload.get("failed_artifacts", []):
            print(f"failed artifact dir: {item['path']}: {item['error']}", file=sys.stderr)
        for item in payload["untracked_artifacts"]:
            print(f"kept untracked artifact dir: {item['path']} ({item['reason']})")
        if not payload["applied"]:
            print("dry run; pass --apply to prune")
        return
    if command == "list":
        if "registry_path" in payload:
            for item in payload.get("worktrees", []):
                print(f"{item.get('branch')}\t{item.get('worktree_path')}")
        else:
            for item in payload.get("worktrees", []):
                branch = item.get("branch", "(detached)")
                marker = "managed" if item.get("registered") else "unmanaged"
                print(f"{branch}\t{item.get('path')}\t{marker}")
        return
    print(json.dumps(payload, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-wt",
        description="Inspect, decide, create, list, remove, prune, and diagnose managed Git worktrees.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("-C", "--cwd", type=Path, default=Path.cwd(), help="repository working directory")
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser("inspect", help="inspect repository and project adapters")
    inspect_parser.add_argument("--json", action="store_true")
    inspect_parser.set_defaults(handler=cmd_inspect)

    decide_parser = subparsers.add_parser("decide", help="recommend branch, worktree, or unsupported guidance")
    decide_parser.add_argument("--parallel", action="store_true")
    decide_parser.add_argument("--preserve-current", action="store_true")
    decide_parser.add_argument("--long-running", action="store_true")
    decide_parser.add_argument("--review", action="store_true")
    decide_parser.add_argument("--hotfix", action="store_true")
    decide_parser.add_argument("--shared-working-directory", action="store_true")
    decide_parser.add_argument("--untrusted-users", action="store_true")
    decide_parser.add_argument("--json", action="store_true")
    decide_parser.set_defaults(handler=cmd_decide)

    create_parser = subparsers.add_parser("create", help="create and register a managed worktree")
    create_parser.add_argument("branch")
    create_parser.add_argument("--base", default="HEAD")
    create_parser.add_argument("--root", type=Path, help="managed worktree root")
    create_parser.add_argument("--task", default="manual")
    create_parser.add_argument("--dry-run", action="store_true")
    create_parser.add_argument("--allow-low-space", action="store_true")
    create_parser.add_argument("--min-free-gib", type=float, default=DEFAULT_MIN_FREE_GIB)
    create_parser.add_argument("--json", action="store_true")
    create_parser.set_defaults(handler=cmd_create)

    list_parser = subparsers.add_parser("list", help="list current-repository worktrees or registry entries")
    list_parser.add_argument("--all", action="store_true", help="list all registry entries")
    list_parser.add_argument("--json", action="store_true")
    list_parser.set_defaults(handler=cmd_list)

    artifact_parser = subparsers.add_parser(
        "artifact-dir", help="print the canonical artifact root of the worktree containing a path"
    )
    artifact_parser.add_argument("--path", type=Path, help="any path inside the worktree (default: -C)")
    artifact_parser.add_argument("--json", action="store_true")
    artifact_parser.set_defaults(handler=cmd_artifact_dir)

    remove_parser = subparsers.add_parser(
        "remove", help="remove a linked worktree with its branch, artifact root, and registry row"
    )
    remove_parser.add_argument("target", help="branch name, worktree path, or worktree slug")
    remove_parser.add_argument("--keep-artifacts", action="store_true", help="leave the artifact root in place")
    remove_parser.add_argument("--base", help="merge base for the unmerged-commit guard (default: main, master, origin/HEAD)")
    remove_parser.add_argument("--force", action="store_true", help="override process, dirty, unmerged, and artifact guards")
    remove_parser.add_argument("--json", action="store_true")
    remove_parser.set_defaults(handler=cmd_remove)

    prune_parser = subparsers.add_parser(
        "prune", help="report (or with --apply delete) stale registry rows and orphaned artifact roots"
    )
    prune_parser.add_argument("--apply", action="store_true", help="delete instead of reporting")
    prune_parser.add_argument("--base", help="merge base for merged-branch detection (default: main, master, origin/HEAD)")
    prune_parser.add_argument("--force", action="store_true", help="also delete artifact roots holding backlog/ADR/patch files")
    prune_parser.add_argument("--json", action="store_true")
    prune_parser.set_defaults(handler=cmd_prune)

    doctor_parser = subparsers.add_parser("doctor", help="audit worktree policy and local disk risks")
    doctor_parser.add_argument("path", nargs="?", type=Path)
    doctor_parser.add_argument("--min-free-gib", type=float, default=DEFAULT_MIN_FREE_GIB)
    doctor_parser.add_argument("--artifact-warning-mib", type=int, default=100)
    doctor_parser.add_argument("--build-warning-mib", type=int, default=500)
    doctor_parser.add_argument("--scan-seconds", type=float, default=DEFAULT_SCAN_SECONDS)
    doctor_parser.add_argument("--scan-files", type=int, default=DEFAULT_SCAN_FILES)
    doctor_parser.add_argument("--json", action="store_true")
    doctor_parser.set_defaults(handler=cmd_doctor)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.cwd = args.cwd.expanduser().resolve()
    try:
        payload, exit_code = args.handler(args)
    except AgentWtError as exc:
        if getattr(args, "json", False):
            print(json.dumps({
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "command": args.command,
                "status": "error",
                "error_code": exc.code,
                "error": str(exc),
            }, indent=2, sort_keys=True))
        else:
            print(f"agent-wt: [{exc.code}] {exc}", file=sys.stderr)
        return 2
    payload = {"schema_version": OUTPUT_SCHEMA_VERSION, "command": args.command, **payload}
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_human(args.command, payload)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
