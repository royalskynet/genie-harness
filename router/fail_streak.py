#!/usr/bin/env python3
"""Genie Fail Streak — Claude Code `PostToolUse` / `PostToolUseFailure` hook:
track consecutive failures of the same command fingerprint and warn once at 2.

Events (official Claude Code hook docs): Bash failure only emits `PostToolUseFailure`
with `error` string (often starts with `Exit code N`), **no** `tool_response`.
Success only emits `PostToolUse`. The two are mutually exclusive.

State: `$GENIE_STATE_DIR/fail-<session_id>.json` (default `~/.genie/state`),
atomic write via temp file + os.replace. session_id sanitized to `[A-Za-z0-9_-]`.
Cleanup: remove `fail-*.json` with mtime > 7 days on every run.
Failure policy: fail OPEN — any exception → no output, exit 0.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import gate_log

try:
    import advisor as _advisor
except Exception:
    _advisor = None


def _advisor_mention():
    try:
        return _advisor.mention() if _advisor else ""
    except Exception:
        return ""

DEFAULT_STATE_DIR = os.path.expanduser("~/.genie/state")
EXCLUDED_COMMANDS = frozenset(("grep", "rg", "test", "[", "diff", "cmp"))
FINGERPRINT_SKIP_PREFIXES = ("sudo",)
WARNING_MESSAGE = (
    "Genie: the same operation ({fp}) failed twice in a row. "
    "Stop. Re-read the error text, state your hypothesis in one sentence. "
    "Before blaming the model or a timeout, list three alternative causes that a "
    "check could prove wrong (stale config or state, permissions, wrong route or "
    "path, a dependency not running) and run the smallest check for each. "
    "Swapping models, raising the timeout, resending or restarting is not a fix "
    "until those are ruled out. Then try once more. If it fails a third time, "
    "change approach or ask the user."
)


# wheel-it owns force mode; this hook only reports "failed twice after wheel
# ran". Optional: no wheel-it installed -> the plain warning, nothing else.
WHEEL_CLI = "~/.claude/skills/wheel/scripts/wheel_registry.py"


def _wheel_trip(state_dir, session_id, fp):
    """-> wheel-it's force/pause text, or "" when wheel did not run this session
    (wheel_gate's .seen flag) or wheel-it is not installed."""
    seen = os.path.join(state_dir, "wheel-%s.seen" % _sanitize_session_id(session_id))
    cli = os.path.expanduser(os.environ.get("GENIE_WHEEL_CLI") or WHEEL_CLI)
    if not os.path.exists(seen) or not os.path.exists(cli):
        return ""
    try:
        p = subprocess.run([sys.executable, cli, "force", "trip", fp],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def _sanitize_session_id(sid):
    if not isinstance(sid, str):
        return "unknown"
    return re.sub(r"[^A-Za-z0-9_-]", "", sid) or "unknown"


def _extract_fingerprint(command):
    if not command or not isinstance(command, str):
        return None
    tokens = command.strip().split()
    if not tokens:
        return None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if "=" in tok and not tok.startswith("-"):
            i += 1
            continue
        if tok in FINGERPRINT_SKIP_PREFIXES:
            i += 1
            continue
        break

    if i >= len(tokens):
        return None

    first = tokens[i]
    if i + 1 < len(tokens):
        second = tokens[i + 1]
        if not second.startswith("-"):
            return first + " " + second
    return first


# "Stop after the same fix fails twice" is not about Bash alone: the loop that
# actually happens is Edit failing on the same file over and over (old_string
# not found), and a Bash-only matcher never saw it. The file is the fingerprint
# there, the way the first word is for a command.
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def _edit_fingerprint(tool_name, tool_input):
    path = (tool_input or {}).get("file_path") or (tool_input or {}).get("notebook_path")
    if not isinstance(path, str) or not path.strip():
        return None
    return "%s %s" % (tool_name, os.path.basename(path.rstrip("/")))


def _is_excluded_failure(command, error):
    fp = _extract_fingerprint(command)
    if not fp:
        return False
    first_token = fp.split()[0]
    if first_token not in EXCLUDED_COMMANDS:
        return False
    return "Exit code 1" in error


def _state_path(state_dir, session_id):
    safe_sid = _sanitize_session_id(session_id)
    return os.path.join(state_dir, f"fail-{safe_sid}.json")


def _load_state(state_dir, session_id):
    path = _state_path(state_dir, session_id)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"counts": {}, "warned": {}}


def _save_state(state_dir, session_id, state):
    path = _state_path(state_dir, session_id)
    os.makedirs(state_dir, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=state_dir, delete=False, prefix=".fail-", suffix=".tmp"
    ) as tf:
        json.dump(state, tf)
        tmp_name = tf.name
    try:
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except Exception:
            pass
        raise


def _cleanup_old_files(state_dir):
    try:
        cutoff = time.time() - 7 * 86400
        for entry in os.scandir(state_dir):
            if not entry.name.startswith("fail-") or not entry.name.endswith(".json"):
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    os.unlink(entry.path)
            except Exception:
                pass
    except Exception:
        pass


def track(data):
    tool_name = data.get("tool_name")
    if tool_name != "Bash" and tool_name not in EDIT_TOOLS:
        return

    hook_event = data.get("hook_event_name")
    session_id = data.get("session_id")
    tool_input = data.get("tool_input") or {}
    command = tool_input.get("command")
    error = data.get("error")

    if not session_id:
        return
    # One fingerprint either way, so the counting below stays untouched.
    if tool_name != "Bash":
        command = _edit_fingerprint(tool_name, tool_input)
    if not command:
        return

    state_dir = os.environ.get("GENIE_STATE_DIR", DEFAULT_STATE_DIR)

    _cleanup_old_files(state_dir)
    state = _load_state(state_dir, session_id)
    fp = _extract_fingerprint(command)
    if not fp:
        return

    counts = state.setdefault("counts", {})
    warned = state.setdefault("warned", {})

    if hook_event == "PostToolUseFailure":
        if _is_excluded_failure(command, error or ""):
            return
        counts[fp] = counts.get(fp, 0) + 1
        if counts[fp] >= 2 and not warned.get(fp):
            warned[fp] = True
            _save_state(state_dir, session_id, state)
            text = WARNING_MESSAGE.format(fp=fp)
            trip = _wheel_trip(state_dir, session_id, fp)
            if trip:
                text += "\n" + trip
            note = _advisor_mention()
            if note:
                text += "\n" + note
            out = {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUseFailure",
                    "additionalContext": text,
                }
            }
            json.dump(out, sys.stdout, ensure_ascii=False)
            return "warning"
        _save_state(state_dir, session_id, state)
    elif hook_event == "PostToolUse" and fp in counts:
        counts[fp] = 0
        warned.pop(fp, None)
        _save_state(state_dir, session_id, state)


def main():
    kind = None
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace") or "{}"
        kind = track(json.loads(raw))
    except Exception:
        kind = "fail_open"
    finally:
        gate_log.record("fail_streak", "not_gated", kind=kind)


if __name__ == "__main__":
    main()