#!/usr/bin/env python3
"""Genie Delegate Gate — PreToolUse hook on Claude Task/Agent and Codex spawn_agent.

A delegation prompt without a machine-checkable acceptance command makes the
host trust a report. Require one fenced command block with at least one command
that can fail; echo/true-only blocks do not count. Denies include a small work
order template, block at most twice per session, and fail open.
"""
import json
import os
import re
import sys

MAX_DENIES = 2
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
SHELL_LANGUAGES = ("", "bash", "sh", "shell", "zsh", "console")
NOOP = re.compile(r"^\s*(?:echo\b.*|true\s*(?:#.*)?|:\s*(?:#.*)?)$")
TEMPLATE = """Genie delegate gate: the delegation prompt has no machine-checkable acceptance command. Add one fenced block whose exit code proves completion, then retry the same delegation. Shape:

Context: <everything the agent needs, with absolute paths>
Do: <the one change>
Acceptance:
```bash
python3 -m pytest path/to/test.py -q
```
The command must be able to fail; echo/true does not count."""


def state_path(session_id):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or "")) or "unknown"
    root = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    return os.path.join(root, "delegate-" + sid)


def prompts(tool, tool_input):
    if not isinstance(tool_input, dict):
        return
    if tool != "spawn_agent":
        yield tool_input.get("prompt")
        return
    message = tool_input.get("message")
    if message is not None:
        yield message
        return
    items = tool_input.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("type") == "text":
                yield item.get("text")


def useful_command(block):
    for raw in block.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or NOOP.match(line):
            continue
        # prompt symbols and shell continuations are not the command itself
        line = line.lstrip("$> ").rstrip("\\")
        if line and not NOOP.match(line):
            return True
    return False


def has_acceptance(prompt):
    if not isinstance(prompt, str):
        return False
    opening = ""
    language = ""
    block = []
    for line in prompt.splitlines():
        match = FENCE.match(line)
        if not opening:
            if match:
                opening, info = match.groups()
                language = info.strip().lower()
        elif (match and match[1][0] == opening[0]
              and len(match[1]) >= len(opening) and not match[2].strip()):
            if language in SHELL_LANGUAGES and useful_command("\n".join(block)):
                return True
            opening = ""
            block.clear()
        elif language in SHELL_LANGUAGES:
            block.append(line)
    return False


def count(path):
    try:
        return int(open(path).read().strip() or "0")
    except Exception:
        return 0


def deny(reason):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
        "permissionDecision": "deny", "permissionDecisionReason": reason}}, ensure_ascii=False)


def hook(raw):
    if os.environ.get("GENIE_DELEGATE_GATE") == "0":
        return ""
    try:
        data = json.loads(raw or "{}")
        if not isinstance(data, dict):
            return ""
        tool = data.get("tool_name") or ""
        if tool not in ("Task", "Agent", "spawn_agent"):
            return ""
        session_id = data.get("session_id")
        if any(has_acceptance(prompt) for prompt in prompts(tool, data.get("tool_input"))):
            try:
                import gate_log
                gate_log.record("delegate", "not_gated", session_id=session_id, tool=tool)
            except Exception:
                pass
            return ""
        path = state_path(session_id)
        n = count(path) + 1
        if n > MAX_DENIES:
            try:
                import gate_log
                gate_log.record("delegate", "opened_after_max", session_id=session_id, tool=tool)
            except Exception:
                pass
            return ""
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").write(str(n))
        except Exception:
            return ""
        try:
            import gate_log
            gate_log.record("delegate", "deny", session_id=session_id, tool=tool)
        except Exception:
            pass
        return deny(TEMPLATE)
    except Exception:
        return ""


def main():
    out = hook(sys.stdin.buffer.read().decode("utf-8", "replace"))
    if out:
        sys.stdout.write(out)


if __name__ == "__main__":
    main()
