#!/usr/bin/env python3
import json
import os
import time
LOG_MAX_BYTES = 1024 * 1024
SAFE_KEYS = ("session_id", "tool", "kind")
def log_path():
    env = os.environ.get("GENIE_GATE_LOG")
    if env == "0":
        return None
    return os.path.expanduser(env or "~/.genie/gates.jsonl")
def record(gate, result, **fields):
    try:
        path = log_path()
        if not path:
            return
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
            os.replace(path, path + ".1")
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "gate": str(gate), "result": str(result)}
        for key in SAFE_KEYS:
            value = fields.get(key)
            if value is not None:
                rec[key] = str(value)[:80]
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception:
        return
