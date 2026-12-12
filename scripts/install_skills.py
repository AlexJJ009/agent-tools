#!/usr/bin/env python3
"""Link Agent Tools skills into user-level client skill directories.

The skills are ordinary directories shipped in the install root
(~/.local/lib/agent-tools/skills/<name>). This installer creates discovery symlinks
into ~/.agents/skills/, ~/.claude/skills/ (when ~/.claude exists or --claude is
passed), and links manage-worktrees into ${CODEX_HOME:-~/.codex}/skills/ when
Codex home exists.

Existing owned symlinks (including legacy ~/.agents/skills/* -> ~/.claude/skills/*)
are repointed to the install root. Existing real directories at a managed skill path
are replaced with a symlink when byte-identical to the shipped skill, or moved to
~/.agent-tools-backups/<name>-<ts> before linking when locally modified. Foreign
symlinks pointing outside owned roots are preserved. Standard library only.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys

KEPT = (
    "academic-writing",
    "teaching-reconstruction",
    "retrieval-practice",
    "teaching-dag-builder",
    "learning-artifact-compiler",
    "task-routing",
    "manage-worktrees",
    "pstack-architect",
    "pstack-blast-radius",
    "pstack-correct",
    "pstack-create-verification-skill",
    "pstack-maintain-verification-skill",
    "pstack-no-comments",
    "pstack-no-prose",
    "pstack-overnight-contract",
    "pstack-poteto-mode",
    "pstack-prd",
    "pstack-reframe",
    "pstack-sharpen",
    "pstack-show-me-your-work",
)
# Skills removed by ADR 0012 and 0013; only discovery symlinks that point at agent-tools locations are removed.
RETIRED = (
    "intent-to-contract",
    "acceptance-gate",
    "infra-verification",
    "reviewer-brief",
    "cleaner",
    "work-report",
    "knowledge-deposition-doc",
    "codex-win11-patch-safety",
    "evidence-anchor",
)
CODEX_SKILLS = ("manage-worktrees",)


def install_root(home: Path | None = None) -> Path:
    """Return the logical install root: AGENT_TOOLS_INSTALL_ROOT, else <home>/.local/lib/agent-tools."""
    value = os.environ.get("AGENT_TOOLS_INSTALL_ROOT")
    if value:
        path = Path(value).expanduser()
    else:
        base = Path(home).expanduser() if home is not None else Path.home()
        path = base / ".local/lib/agent-tools"
    if not path.is_absolute():
        raise ValueError(f"install root must be absolute: {path}")
    return Path(os.path.abspath(path))


def source_dir(install: Path, name: str) -> Path:
    path = install / "skills" / name
    if not (path / "SKILL.md").is_file():
        raise ValueError(f"skill source missing: {path}; run scripts/install.sh to link the install root")
    return path


def owned_roots(home: Path, install: Path) -> tuple[Path, ...]:
    """Locations whose symlink targets this installer owns and may repoint."""
    roots: list[Path] = [
        install,
        install.resolve(),
        home / ".local/share/agent-tools",
        home / ".local/share/agent-workflow",
        home / ".agents/skills",
        home / ".claude/skills",
    ]
    source_env = os.environ.get("AGENT_TOOLS_SOURCE_ROOT")
    if source_env:
        roots.append(Path(source_env).expanduser().resolve())
    return tuple(roots)


def _target(link: Path) -> Path:
    return Path(os.path.abspath(link.parent / os.readlink(link)))


def _is_agent_tools_checkout_skill(target: Path, skill_name: str) -> bool:
    """True when `target` is `<repo>/skills/<skill_name>` inside an agent-tools checkout."""
    if target.name != skill_name or target.parent.name != "skills":
        return False
    return (target.parent.parent / "scripts/install_skills.py").is_file()


def _owned(link: Path, roots: tuple[Path, ...]) -> bool:
    target = _target(link)
    return (
        not target.exists()
        or any(target == root or target.is_relative_to(root) for root in roots)
        or _is_agent_tools_checkout_skill(target, link.name)
    )


def _tree_bytes(root: Path) -> dict[str, bytes] | None:
    """Map relative POSIX paths to file bytes; returns None if any internal symlink or special file is found."""
    files: dict[str, bytes] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root)
        if "__pycache__" in rel.parts or rel.suffix == ".pyc" or rel.name == ".DS_Store":
            continue
        if entry.is_symlink():
            return None
        if entry.is_file():
            files[rel.as_posix()] = entry.read_bytes()
        elif not entry.is_dir():
            return None
    return files


def _dirs_match(existing: Path, source: Path) -> bool:
    existing_files = _tree_bytes(existing)
    source_files = _tree_bytes(source)
    return existing_files is not None and source_files is not None and existing_files == source_files


def _backup_existing_dir(home: Path, name: str, existing: Path) -> Path:
    backup_root = home / ".agent-tools-backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_root / f"{name}-{ts}"
    counter = 1
    while dest.exists() or dest.is_symlink():
        dest = backup_root / f"{name}-{ts}-{counter}"
        counter += 1
    shutil.move(str(existing), str(dest))
    return dest


def link_skills(
    home: Path,
    base: Path,
    install: Path,
    names: tuple[str, ...] = KEPT,
) -> dict[str, list[str]]:
    """Link `names` in `base` to `install/skills/<name>` and drop owned links to retired skills."""
    home, base, install = Path(home), Path(base), Path(install)
    if not base.resolve(strict=False).is_relative_to(home.resolve()):
        raise ValueError(f"skills directory escapes profile: {base}")
    roots = owned_roots(home, install)
    targets = {name: source_dir(install, name) for name in names}  # refuse before any write
    result: dict[str, list[str]] = {
        "linked": [],
        "unchanged": [],
        "removed": [],
        "preserved": [],
        "backed_up": [],
    }
    for name, target in targets.items():
        link = base / name
        if link.is_symlink() and _target(link) == target:
            result["unchanged"].append(name)
        elif link.is_symlink() and _owned(link, roots):
            link.unlink()
            link.symlink_to(target, target_is_directory=True)
            result["linked"].append(name)
        elif link.is_dir() and not link.is_symlink():
            if _dirs_match(link, target):
                shutil.rmtree(link)
            else:
                backup = _backup_existing_dir(home, name, link)
                result["backed_up"].append(str(backup))
            link.symlink_to(target, target_is_directory=True)
            result["linked"].append(name)
        elif link.exists() or link.is_symlink():
            result["preserved"].append(name)
        else:
            base.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target, target_is_directory=True)
            result["linked"].append(name)
    result["removed"] = prune_retired(home, base, install)
    return result


def prune_retired(home: Path, base: Path, install: Path) -> list[str]:
    """Remove discovery symlinks for retired skills that point at agent-tools locations."""
    roots = owned_roots(Path(home), Path(install))
    removed = []
    for name in RETIRED:
        link = Path(base) / name
        if link.is_symlink() and _owned(link, roots):
            link.unlink()
            removed.append(name)
    return removed


def check_links(home: Path, base: Path, install: Path, names: tuple[str, ...] = KEPT) -> list[str]:
    """Names whose link is missing or does not point at the install root."""
    return [
        name
        for name in names
        if not (Path(base) / name).is_symlink() or _target(Path(base) / name) != source_dir(install, name)
    ]


def remove_links(base: Path, install: Path, names: tuple[str, ...] = KEPT) -> list[str]:
    removed = []
    for name in names:
        link = Path(base) / name
        if link.is_symlink() and _target(link) == Path(install) / "skills" / name:
            link.unlink()
            removed.append(name)
    return removed


def _codex_home(home: Path) -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else home / ".codex"


def _targets_for_profile(home: Path, *, include_claude: bool) -> list[tuple[Path, tuple[str, ...]]]:
    targets: list[tuple[Path, tuple[str, ...]]] = [(home / ".agents/skills", KEPT)]
    if include_claude or (home / ".claude").is_dir():
        targets.append((home / ".claude/skills", KEPT))
    codex = _codex_home(home)
    if codex.is_dir() and codex.resolve(strict=False).is_relative_to(home.resolve()):
        targets.append((codex / "skills", CODEX_SKILLS))
    return targets


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="read-only: verify managed skill symlinks")
    parser.add_argument("--claude", action="store_true", help="also link/check ~/.claude/skills")
    args = parser.parse_args(argv)
    home = Path.home().resolve()
    try:
        install = install_root(home)
        targets = _targets_for_profile(home, include_claude=args.claude)
        if args.check:
            drifts = {str(base): check_links(home, base, install, names) for base, names in targets}
            any_drift = any(drifts.values())
            print(json.dumps({
                "status": "drift" if any_drift else "pass",
                "skills_dir": str(home / ".agents/skills"),
                "drift": drifts.get(str(home / ".agents/skills"), []),
                "targets": drifts,
            }))
            return 1 if any_drift else 0
        summary: dict[str, dict[str, list[str]]] = {}
        preserved_all: list[str] = []
        backed_up_all: list[str] = []
        for base, names in targets:
            res = link_skills(home, base, install, names)
            summary[str(base)] = res
            preserved_all.extend(f"{base}/{n}" for n in res["preserved"])
            backed_up_all.extend(res["backed_up"])
        primary = summary[str(home / ".agents/skills")]
        print(json.dumps({
            "status": "installed",
            "skills_dir": str(home / ".agents/skills"),
            **primary,
            "targets": summary,
        }))
        if backed_up_all:
            print("backed up modified skill directories: " + ", ".join(backed_up_all), file=sys.stderr)
        if preserved_all:
            print("preserved existing entries: " + ", ".join(preserved_all), file=sys.stderr)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
