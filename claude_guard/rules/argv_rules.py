"""Project safety checks that need argument values before quoted data is blanked."""

import fnmatch
import re

from .command_rules import invocations

# An option that takes a value consumes the remainder of its cluster or the next word.
_VALUE_FLAGS = {"ssh": "BbcDEeFIiJLlmOoPpQRSWw", "scp": "cDFiJloPSX"}
_SYSTEMD_VALUES = {
    "--unit",
    "--property",
    "--description",
    "--slice",
    "--service-type",
    "--uid",
    "--gid",
    "--working-directory",
    "--setenv",
    "--nice",
    "--host",
    "--machine",
    "--on-active",
    "--on-boot",
    "--on-startup",
    "--on-unit-active",
    "--on-unit-inactive",
    "--on-calendar",
    "--timer-property",
    "--path-property",
    "--socket-property",
    "--job-mode",
    "--expand-environment",
    "--when",
}


def _host(word, *, require_colon=False):
    match = re.match(r"(?:[^/@:]+@)?(\[[^]]+\]|[^/:]+)(:|$)", word)
    if match and (not require_colon or match[2]):
        yield match[1].strip("[]").rstrip(".").lower()


def _jump_hosts(flag, value):
    if flag == "o":
        option = re.match(r"\s*ProxyJump(?:\s*=\s*|\s+)(.+)", value, re.I)
        if not option:
            return
        value = option[1]
    for hop in value.split(","):
        yield from _host(hop.strip())


def _hosts(name, args):
    words = iter(args)
    for word in words:
        if word == "--":
            break
        if not word.startswith("-") or word == "-":
            words = iter([word, *words])
            break
        for idx, flag in enumerate(word[1:], 1):
            if flag in _VALUE_FLAGS[name]:
                value = word[idx + 1:] or next(words, "")
                if flag in "Jo":
                    yield from _jump_hosts(flag, value)
                break
    for word in words:
        uri = word.startswith(name + "://")
        if uri:
            word = word.split("://", 1)[1].split("/", 1)[0]
        yield from _host(word, require_colon=name == "scp" and not uri)
        if name == "ssh":
            break


def _blocking(args):
    words = iter(args)
    for word in words:
        if not word.startswith("-") or word in ("-", "--"):
            break
        if word.startswith("--"):
            if word in {"--wait", "--pipe", "--pty"}:
                return True
            if word in _SYSTEMD_VALUES:
                next(words, None)
            continue
        for idx, flag in enumerate(word[1:], 1):
            if flag in "Pt":
                return True
            if flag in "upEHM":
                if idx == len(word) - 1:
                    next(words, None)
                break
    return False


def check(command, config):
    raw = config.get("raw_ssh") or {}
    systemd = config.get("systemd_run") or {}
    if not raw and not systemd:
        return []
    for name, args in invocations(command):
        if name in _VALUE_FLAGS and any(
            fnmatch.fnmatchcase(host, pattern.lower())
            for host in _hosts(name, args)
            for pattern in raw.get("hosts", ())
        ):
            return [raw.get("error") or "direct SSH/SCP blocked"]
        if name == "systemd-run" and systemd.get("block_wait") and _blocking(args):
            return [systemd.get("error") or "blocking systemd-run blocked"]
    return []
