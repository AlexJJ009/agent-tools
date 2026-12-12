"""Claude discovery links and managed rule file for Agent Tools skills.

This adapter links shipped skills from the install root into ~/.claude/skills,
writes the managed rule file directly at ~/.claude/rules/agent-tools.md, and
disables automatic memory. It does not register hooks in ~/.claude/settings.json
(the stateless PreToolUse `claude-bash-guard` launcher is installed separately
into ~/.local/bin). Installing never writes inside the install root checkout.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import install_skills as skills  # noqa: E402

RULE = ".claude/rules/agent-tools.md"
RULE_HEADER = "# Agent Tools — Claude Code adapter\n"


def contract_path(home: Path) -> Path:
    return skills.install_root(home) / "shared/writing/reader-facing-contract.md"


def _legacy_context_target(rule: Path) -> Path | None:
    """Return the logical target when `rule` is a legacy symlink ending in `/claude/context.md`."""
    if not rule.is_symlink():
        return None
    target = Path(os.path.abspath(rule.parent / os.readlink(rule)))
    if target.as_posix().endswith("/claude/context.md"):
        return target
    return None


def _inside_git_checkout(path: Path) -> bool:
    """True when `path` or any ancestor contains a `.git` entry."""
    resolved = path.resolve(strict=False)
    return any((parent / ".git").exists() for parent in (resolved, *resolved.parents))


def _cleanup_legacy_context_target(target: Path) -> None:
    """Remove an obsolete `.../claude/context.md` file only when it sits outside a `.git` checkout."""
    if not target.is_file() or target.is_symlink() or _inside_git_checkout(target):
        return
    target.unlink()
    parent = target.parent
    if parent.name == "claude" and parent.is_dir() and not parent.is_symlink() and not any(parent.iterdir()):
        parent.rmdir()


def _is_owned_rule_file(rule: Path) -> bool:
    """True when `rule` is a regular file starting with the Agent Tools adapter header."""
    if rule.is_symlink() or not rule.is_file():
        return False
    try:
        return rule.read_text(encoding="utf-8").startswith(RULE_HEADER)
    except (OSError, UnicodeDecodeError):
        return False


def _ensure_owned_rule(rule: Path, home: Path) -> Path | None:
    """Validate ownership of `rule` before writing; return legacy symlink target if upgrading."""
    safe_target(rule, home)
    if not rule.exists() and not rule.is_symlink():
        return None
    legacy = _legacy_context_target(rule)
    if legacy is not None:
        return legacy
    if _is_owned_rule_file(rule):
        return None
    raise ValueError(f"unmanaged Claude file/directory preserved: {rule}")


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=".agent-tools-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chmod(raw, mode)
        os.replace(raw, path)
    finally:
        if os.path.exists(raw):
            os.unlink(raw)


def safe_target(path: Path, home: Path) -> None:
    if not path.parent.resolve().is_relative_to(home.resolve()):
        raise ValueError(f"destination escapes profile: {path}")


def read_settings(home: Path) -> dict:
    path = home / ".claude/settings.json"
    safe_target(path, home)
    if path.is_symlink():
        raise ValueError(f"settings symlink preserved: {path}")
    data = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        raise ValueError("settings must be a JSON object with an object-valued hooks entry")
    return data


def context(home: Path, core_source: Path | None = None) -> str:
    contract = contract_path(home)
    if not contract.is_file():
        raise ValueError(f"shared writing contract missing: {contract}; run scripts/install.sh to link the install root")
    core_import = ""
    if core_source is not None:
        core_source = core_source.resolve()
        if not core_source.is_file():
            raise ValueError(f"Agent Core Claude context missing: {core_source}")
        if (home / ".claude/CLAUDE.md").resolve() != core_source:
            # Preserve the user's global file; Claude expands native imports
            # from the separate managed rules view instead.
            core_import = f"@{core_source.as_posix()}\n\n"
    return (RULE_HEADER + "\n"
            + core_import
            + "Use the installed Agent Tools skills when the current request matches their descriptions. "
            "Their source is the Agent Tools install root; Claude discovery links are views.\n\n"
            + f"For all reader-facing output, follow the [shared writing contract](<{contract.as_posix()}>). "
            "Read it when not already in context.\n\n"
            "After pushing a GitHub PR, start `ci-watch <PR> --repo OWNER/NAME` with `run_in_background` and act on "
            "its exit: 1 prints the failure to fix, 2 means no check ran (not a pass).\n")


def install_cli() -> None:
    # A PATH entry can be a broken npm shim. Prefer the native user launcher;
    # bootstrap with the official installer when it is absent or unusable.
    binary = Path.home() / ".local/bin/claude"
    try:
        usable = binary.is_file() and subprocess.run([str(binary), "--version"], capture_output=True).returncode == 0
    except OSError:
        usable = False
    if usable:
        subprocess.run([str(binary), "install", "latest"], check=True)
    else:
        with tempfile.TemporaryDirectory(prefix="agent-tools-claude-") as tmp:
            script = Path(tmp) / "install.sh"
            subprocess.run(["curl", "-fsSL", "--connect-timeout", "20", "--max-time", "120",
                            "https://claude.ai/install.sh", "-o", str(script)], check=True)
            subprocess.run(["bash", str(script), "latest"], check=True)
    subprocess.run([str(Path.home() / ".local/bin/claude"), "--version"], check=True)


def link(path: Path, target: Path, home: Path) -> bool:
    """Create or repoint a symlink only when it is absent or already ours; return whether it changed."""
    safe_target(path, home)
    if path.is_symlink() and Path(os.path.abspath(path.parent / os.readlink(path))) == target:
        return False
    if path.exists() or path.is_symlink():
        raise ValueError(f"unmanaged Claude file/directory preserved: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return True


def check(home: Path, core: Path | None = None) -> dict:
    install_root = skills.install_root(home)
    drift = skills.check_links(home, home / ".claude/skills", install_root)
    if drift:
        raise ValueError("Claude skill links missing or changed: " + ", ".join(drift))
    rule = home / RULE
    safe_target(rule, home)
    if rule.is_symlink() or not rule.is_file():
        raise ValueError(f"Claude rule file missing or not a regular file: {rule}")
    actual = rule.read_text(encoding="utf-8")
    if core is not None:
        core_source = (core / "adapters/claude/CLAUDE.md").resolve()
        if actual != context(home, core_source):
            raise ValueError("managed Claude rule file changed; rerun installation")
    elif not actual.startswith(RULE_HEADER):
        raise ValueError(f"managed Claude rule header missing: {rule}")
    settings = read_settings(home)
    if settings.get("autoMemoryEnabled") is not False:
        raise ValueError("autoMemoryEnabled is not false")
    return {"status": "checked", "skills": len(skills.KEPT), "settings": str(home / ".claude/settings.json")}


def install(home: Path, core: Path) -> dict:
    install_root = skills.install_root(home)
    core_source = (core / "adapters/claude/CLAUDE.md").resolve()
    if not core_source.is_file():
        raise ValueError(f"Agent Core Claude context missing: {core_source}")
    for name in skills.KEPT:
        skills.source_dir(install_root, name)
    context(home, core_source)  # fails before any write when the contract is absent
    rule = home / RULE
    legacy_target = _ensure_owned_rule(rule, home)  # fails before any write when rule is unmanaged
    settings_path = home / ".claude/settings.json"
    settings = read_settings(home)
    merged = dict(settings)
    merged["autoMemoryEnabled"] = False
    changes = []
    if merged != settings:
        atomic_write(settings_path, (json.dumps(merged, indent=2) + "\n").encode())
        changes.append("settings")
    result = skills.link_skills(home, home / ".claude/skills", install_root)
    core_view = home / ".claude/CLAUDE.md"
    if not core_view.exists() and not core_view.is_symlink() and link(core_view, core_source, home):
        changes.append("core")
    rendered = context(home, core_source)  # after the global link: it decides whether Core is imported
    if legacy_target is not None:
        rule.unlink()
        atomic_write(rule, rendered.encode("utf-8"))
        _cleanup_legacy_context_target(legacy_target)
        changes.append("rule")
    elif not rule.is_file() or rule.read_text(encoding="utf-8") != rendered:
        atomic_write(rule, rendered.encode("utf-8"))
        changes.append("rule")
    return {**check(home, core), "status": "updated" if changes or result["linked"] or result["removed"] else "checked",
            "changes": changes, "preserved": result["preserved"]}


def remove(home: Path) -> dict:
    """Remove the links and managed rule this adapter creates; settings and ~/.claude/CLAUDE.md are left as they are."""
    removed = skills.remove_links(home / ".claude/skills", skills.install_root(home))
    rule = home / RULE
    safe_target(rule, home)
    legacy_target = _legacy_context_target(rule)
    if legacy_target is not None:
        rule.unlink()
        _cleanup_legacy_context_target(legacy_target)
    elif _is_owned_rule_file(rule):
        rule.unlink()
    return {"status": "removed", "skills": removed, "shared_packages": "preserved"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--remove", action="store_true")
    parser.add_argument("--install-cli", action="store_true", help="install/update official native latest CLI")
    parser.add_argument("--agent-core-home", type=Path, default=Path(os.environ.get("AGENT_CORE_HOME", Path.home() / "agent-core")))
    args = parser.parse_args(argv)
    if platform.system() != "Linux":
        parser.error("this adapter supports Linux/WSL Unix profiles only")
    if (args.check or args.remove) and args.install_cli:
        parser.error("check/remove cannot install the CLI")
    home = Path.home().resolve()
    try:
        if args.check:
            result = check(home, args.agent_core_home.resolve())
        elif args.remove:
            result = remove(home)
        else:
            if args.install_cli:
                install_cli()
            result = install(home, args.agent_core_home.resolve())
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 1
