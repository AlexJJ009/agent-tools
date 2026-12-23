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
                if idx == len(word) - 1:
                    next(words, None)
                break
    for word in words:
        uri = word.startswith(name + "://")
        if uri:
            word = word.split("://", 1)[1].split("/", 1)[0]
        match = re.match(r"(?:[^/@:]+@)?(\[[^]]+\]|[^/:]+)(:|$)", word)
        if match and (name == "ssh" or uri or match[2]):
            yield match[1].strip("[]").rstrip(".").lower()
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
