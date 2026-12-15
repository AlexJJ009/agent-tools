"""Stateless Paseo model-dispatch PreToolUse guard for Antigravity ACP sessions.

Registered globally in `~/.gemini/config/hooks.json` so it runs only when Gemini / Antigravity
dispatches agents or commands (never when the user launches Codex or Paseo agents directly, and
never inside Codex's own subagent calls):

  1. Built-in `antigravity` provider is disabled -> require `better-paseo-antigravity/<gemini-model>`.
  2. Antigravity-hosted Claude models (`(antigravity|better-paseo-antigravity)/claude-*`, or native
     Antigravity `swarm` targeting `claude*`) are forbidden.
  3. Codex / GPT dispatch must explicitly target `codex/gpt-6.3-astra` with
     `settings.thinkingOptionId == "high"` (omitting `thinkingOptionId` silently falls back to
     Paseo's `medium`, and `low`/`medium`/`xhigh`/`max`/`ultra`/`persistent` are disallowed).
  4. Passing `--block-claude` (pre-wired in `~/.gemini/config/hooks.json` under the disabled-by-default
     `paseo-retire-claude` hook) additionally blocks all `claude/*` Paseo dispatches and `claude` CLI
     invocations once the Claude subscription expires.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
import traceback

from . import acp
from .parse import QUOTING, SHELL, executable_text, strip_comments

ALLOW_MARKER = "# guard:allow"
HEADER = "Blocked by the Paseo model dispatch guard:"
FOOTER = "Fix the Paseo provider/model/thinkingOptionId arguments (or add `# guard:allow <reason>` on an explicit user shell command)."

SOLE_GPT_MODEL = "gpt-6.3-astra"
REQUIRED_GPT_EFFORT = "high"
CODEX_ONLY_HIGH_EFFORTS = frozenset({"ultra", "persistent"})
ANTIGRAVITY_PROVIDERS = frozenset({"antigravity", "better-paseo-antigravity"})
SHELL_WRAPPERS = frozenset({"env", "nice", "nohup", "setsid", "stdbuf", "time"})


def _as_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {}
    return {}


def _split_provider_spec(provider: str, explicit_model: str | None = None) -> tuple[str, str]:
    raw = (provider or "").strip()
    model = (explicit_model or "").strip()
    if "/" in raw:
        prov, slash_model = raw.split("/", 1)
        return prov.strip().lower(), (model or slash_model.strip())
    return raw.lower(), model


def _is_claude_name(text: str) -> bool:
    return bool(re.search(r"(?:^|[/-])claude(?:-|$|\b)", (text or "").strip(), re.IGNORECASE))


def _is_gpt_model_name(text: str) -> bool:
    low = (text or "").strip().lower()
    return low.startswith(("gpt-", "o1", "o3", "o4", "codex/"))


def _check_target(
    provider: str,
    model: str | None,
    thinking: object,
    *,
    require_codex_thinking: bool,
    thinking_present: bool,
    block_claude: bool,
) -> list[str]:
    reasons: list[str] = []
    prov, resolved_model = _split_provider_spec(provider, model)

    if prov == "antigravity":
        reasons.append(
            f"built-in provider `antigravity` is disabled (got `{provider}`): "
            "use `better-paseo-antigravity/gemini-4-*` instead"
        )
    if prov in ANTIGRAVITY_PROVIDERS and _is_claude_name(resolved_model):
        reasons.append(
            f"Antigravity-hosted Claude model `{provider}` is forbidden: "
            "use `better-paseo-antigravity/gemini-4-*` (or `claude/*` while the Claude subscription is active)"
        )

    if block_claude and (prov == "claude" or _is_claude_name(resolved_model)):
        reasons.append(
            f"Claude models are retired (`--block-claude` active; got `{provider or resolved_model}`): "
            f"use `better-paseo-antigravity/gemini-4-*` or `codex/{SOLE_GPT_MODEL}` (`thinkingOptionId: {REQUIRED_GPT_EFFORT!r}`)"
        )

    is_codex = prov == "codex" or (not prov and _is_gpt_model_name(resolved_model))
    if is_codex:
        bare_model = resolved_model.split("/", 1)[-1] if resolved_model.lower().startswith("codex/") else resolved_model
        if bare_model != SOLE_GPT_MODEL:
            reasons.append(
                f"Codex dispatch must target `codex/{SOLE_GPT_MODEL}` (got provider={provider!r}, model={resolved_model!r}): "
                f"`{SOLE_GPT_MODEL}` is the sole permitted GPT model"
            )
        if require_codex_thinking or thinking_present:
            if thinking != REQUIRED_GPT_EFFORT:
                reasons.append(
                    f"`codex/{SOLE_GPT_MODEL}` dispatch requires explicit `thinkingOptionId: {REQUIRED_GPT_EFFORT!r}` "
                    f"(got {thinking!r}): omitting it falls back to `medium`, and other effort tiers are disallowed"
                )
    elif thinking_present and isinstance(thinking, str) and thinking.strip().lower() in CODEX_ONLY_HIGH_EFFORTS:
        reasons.append(
            f"`thinkingOptionId: {thinking!r}` is disallowed for orchestrated workers; "
            f"use `thinkingOptionId: {REQUIRED_GPT_EFFORT!r}` on `codex/{SOLE_GPT_MODEL}`"
        )

    return reasons


def _check_mcp_create_agent(args: dict, *, block_claude: bool) -> list[str]:
    provider = str(args.get("provider") or "")
    settings = _as_dict(args.get("settings"))
    return _check_target(
        provider,
        None,
        settings.get("thinkingOptionId"),
        require_codex_thinking=True,
        thinking_present="thinkingOptionId" in settings,
        block_claude=block_claude,
    )


def _check_mcp_update_agent(args: dict, *, block_claude: bool) -> list[str]:
    settings = _as_dict(args.get("settings"))
    model_raw = settings.get("model")
    model = str(model_raw) if isinstance(model_raw, str) else ""
    provider = "codex" if model.lower().startswith("codex/") else ""
    return _check_target(
        provider,
        model,
        settings.get("thinkingOptionId"),
        require_codex_thinking=False,
        thinking_present="thinkingOptionId" in settings,
        block_claude=block_claude,
    )


def _check_mcp_schedule(args: dict, *, block_claude: bool) -> list[str]:
    provider = str(args.get("provider") or "")
    model_raw = args.get("model")
    model = str(model_raw) if isinstance(model_raw, str) else None
    return _check_target(
        provider,
        model,
        None,
        require_codex_thinking=False,
        thinking_present=False,
        block_claude=block_claude,
    )


def _check_swarm(args: dict) -> list[str]:
    action = str(args.get("action") or "").strip().lower()
    model = str(args.get("model") or "").strip()
    if action in {"add", "model"} and _is_claude_name(model):
        return [
            f"Antigravity `swarm` cannot select Claude model `{model}`: "
            "Antigravity-hosted Claude models are forbidden"
        ]
    return []


def _extract_flag(tokens: list[str], names: set[str]) -> tuple[bool, str | None]:
    found = False
    value: str | None = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            break
        if tok in names:
            found = True
            value = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
            continue
        for flag in names:
            if tok.startswith(flag + "="):
                found = True
                value = tok.split("=", 1)[1]
                break
        i += 1
    return found, value


def _unwrap_command_tokens(words: list[str]) -> list[str]:
    """Strip leading VAR=val assignments and common wrappers (`env`, `timeout`, `nohup`, ...) to reach argv[0]."""
    i = 0
    while i < len(words):
        w = words[i]
        if re.match(r"^[A-Za-z_]\w*=", w):
            i += 1
            continue
        base = w.rsplit("/", 1)[-1]
        if base in SHELL_WRAPPERS:
            i += 1
            while i < len(words) and (words[i].startswith("-") or re.match(r"^[A-Za-z_]\w*=", words[i])):
                i += 1
            continue
        if base == "timeout":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                if words[i] in {"-k", "-s", "--kill-after", "--signal"}:
                    i += 2
                else:
                    i += 1
            if i < len(words):
                i += 1  # duration token
            continue
        break
    return words[i:]


def _check_paseo_cli(tokens: list[str], *, block_claude: bool) -> list[str]:
    # Strip global paseo flags (`--home X`, `--host X`, `-o X`, `--format X`, `--json`, `-q`, ...)
    idx = 1
    while idx < len(tokens) and tokens[idx].startswith("-"):
        if tokens[idx] in {"--home", "--host", "-o", "--format"}:
            idx += 2
        else:
            idx += 1
    if idx >= len(tokens):
        return []

    sub = tokens[idx]
    rest = tokens[idx + 1 :]
    if sub == "agent" and rest:
        sub = f"agent:{rest[0]}"
        rest = rest[1:]
    elif sub == "schedule" and rest:
        sub = f"schedule:{rest[0]}"
        rest = rest[1:]

    if sub not in {"run", "agent:run", "agent:update", "schedule:create", "schedule:add", "schedule:update"}:
        return []

    has_prov, prov = _extract_flag(rest, {"--provider", "-p"})
    has_model, model = _extract_flag(rest, {"--model", "-m"})
    has_think, think = _extract_flag(rest, {"--thinking"})
    is_run = sub in {"run", "agent:run"}

    if not (has_prov or has_model or has_think):
        return []

    return _check_target(
        prov or "",
        model,
        think,
        require_codex_thinking=is_run,
        thinking_present=has_think,
        block_claude=block_claude,
    )


def _check_shell_text(text: str, *, block_claude: bool, depth: int = 0) -> list[str]:
    if depth > 3:
        return []
    reasons: list[str] = []
    cleaned = strip_comments(executable_text(text))
    for segment in re.split(r"[;|&\n]+|\$\(|`", cleaned):
        segment = segment.strip().lstrip("(").rstrip(")")
        if not segment:
            continue
        try:
            words = shlex.split(segment)
        except ValueError:
            words = segment.split()
        tokens = _unwrap_command_tokens(words)
        if not tokens:
            continue
        cmd = tokens[0].rsplit("/", 1)[-1]
        if cmd in QUOTING:
            continue
        if SHELL.fullmatch(cmd):
            # Inspect `bash -c '...'` / `sh -lc '...'` inner command strings.
            for idx, tok in enumerate(tokens[1:], start=1):
                if tok.startswith("-") and "c" in tok and not tok.startswith("--"):
                    if idx + 1 < len(tokens):
                        reasons.extend(_check_shell_text(tokens[idx + 1], block_claude=block_claude, depth=depth + 1))
                    break
            continue
        if cmd == "paseo":
            reasons.extend(_check_paseo_cli(tokens, block_claude=block_claude))
        elif block_claude and cmd == "claude":
            reasons.append(
                "Claude CLI is retired (`--block-claude` active): "
                f"dispatch via Paseo to `better-paseo-antigravity/gemini-4-*` or `codex/{SOLE_GPT_MODEL}` (`--thinking {REQUIRED_GPT_EFFORT}`)"
            )
    return reasons


def _check_run_command(args: dict, *, block_claude: bool) -> list[str]:
    command = str(args.get("CommandLine") or "")
    if not command or ALLOW_MARKER in command:
        return []
    return _check_shell_text(command, block_claude=block_claude)


def problems(event: dict, *, block_claude: bool = False) -> list[str]:
    call = event.get("toolCall") or {}
    name = call.get("name") or ""
    args = _as_dict(call.get("args"))

    if name == "mcp_paseo_create_agent":
        return _check_mcp_create_agent(args, block_claude=block_claude)
    if name == "mcp_paseo_update_agent":
        return _check_mcp_update_agent(args, block_claude=block_claude)
    if name in {"mcp_paseo_create_schedule", "mcp_paseo_update_schedule"}:
        return _check_mcp_schedule(args, block_claude=block_claude)
    if name == "swarm":
        return _check_swarm(args)
    if name == acp.SHELL_TOOL:
        return _check_run_command(args, block_claude=block_claude)
    return []


def deny(reasons: list[str]) -> int:
    body = "\n".join([HEADER] + [f"- {item}" for item in reasons] + [FOOTER])
    print(json.dumps({"decision": "deny", "reason": body}))
    return 0


def run_hook(argv=None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--block-claude", action="store_true")
    opts, _ = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    try:
        event = acp.read_event()
        if event is None:
            return 0
        if event.get("hookEventName") not in (None, "PreToolUse"):
            return 0
        found = problems(event, block_claude=opts.block_claude)
    except Exception:  # noqa: BLE001 - fail-closed under ACP
        return deny([f"guard raised an exception, refusing the call until it is fixed:\n{traceback.format_exc()}"])
    if not found:
        return 0
    return deny(found)
