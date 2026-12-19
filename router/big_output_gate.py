#!/usr/bin/env python3
import json
import os
import sys
from datetime import datetime, timezone
import gate_log
DEFAULT_LIMIT = 200
WARNING = (
    "Genie: {tool} returned {lines} lines (over the ~{limit}-line budget). "
    "That whole result now sits in context and is re-sent every request. "
    "Next time filter at the source -- head, rg -m, jq, --max-count, a "
    "script that prints only the needed rows."
)
def _text_of(resp):
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        parts = [v for k, v in resp.items()
                 if k in ("stdout", "stderr", "output", "content", "text",
                          "result", "error", "message") and isinstance(v, str)]
        if parts:
            return "\n".join(parts)
    return json.dumps(resp, ensure_ascii=False)
def _limit():
    try:
        return int(os.environ.get("GENIE_BIG_OUTPUT_LINES") or DEFAULT_LIMIT)
    except ValueError:
        return DEFAULT_LIMIT
def _shadow_enabled():
    return os.environ.get("GENIE_BIG_OUTPUT_SHADOW") in ("1", "true", "yes", "on")
def _shadow_log_path():
    return os.environ.get(
        "GENIE_BIG_OUTPUT_SHADOW_LOG",
        os.path.expanduser("~/.claude/guard-state/big-output-shadow.jsonl"))
def _write_shadow(data, lines, limit):
    path = _shadow_log_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    rec = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "tool": data.get("tool_name") or "tool",
        "lines": lines,
        "limit": limit,
        "session_id": data.get("session_id"),
    }
    with open(path, "a", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
def main():
    kind = None
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace") or "{}"
        data = json.loads(raw)
        if not isinstance(data, dict):
            return
        text = _text_of(data.get("tool_response"))
        if not text:
            return
        lines = text.count("\n") + 1
        limit = _limit()
        if lines <= limit:
            return
        if _shadow_enabled():
            _write_shadow(data, lines, limit)
            kind = "shadow"
            return
        out = {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": WARNING.format(
                    tool=data.get("tool_name") or "tool",
                    lines=lines, limit=limit),
            }
        }
        json.dump(out, sys.stdout, ensure_ascii=False)
        kind = "warning"
    except Exception:
        kind = "fail_open"
    finally:
        gate_log.record("big_output", "not_gated", kind=kind)
if __name__ == "__main__":
    main()
