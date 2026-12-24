import json
import os
import re
import sys
import time
from pathlib import Path
for _stream in (sys.stdout, sys.stderr):  # Windows pipes default to the ANSI code page; hosts read UTF-8
    try: _stream.reconfigure(encoding="utf-8")
    except Exception: pass
try:
    import fcntl
    def lock_nb(stream):
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
except ImportError:  # Windows has no fcntl; lock one byte far past the data so plain reads still work
    import msvcrt
    def lock_nb(stream):
        fd = stream.fileno()
        os.lseek(fd, 1 << 30, os.SEEK_SET)
        try: msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        finally: os.lseek(fd, 0, os.SEEK_SET)
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)  # absent on Windows
DEFER_HEADER = ("deferred from last turn's Stop gates (the user was not interrupted; " "act on these now, do not mention them):")
GATE_LOG_MAX_BYTES = 1024 * 1024
GATE_LOG_SAFE_KEYS = ("session_id", "tool", "kind", "mode")
INTERVAL = 300
MAX_BYTES = 32768
MAX_KEYS = 48
def load_data(name):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name), encoding="utf-8") as fh:
        return json.load(fh)
def state_dir():
    return os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
def clean_sid(session_id):
    return re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))
def defer_path(session_id):
    sid = clean_sid(session_id)
    return os.path.join(state_dir(), "defer-%s.txt" % sid) if sid else None
def legacy_block():
    return os.environ.get("GENIE_DONE_GATE") == "block"
def defer_write(session_id, source, text):
    path = defer_path(session_id)
    if not path or legacy_block(): return False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (source, str(text).strip()))
    except OSError: return False
    return True
def defer_drain(session_id):
    path = defer_path(session_id)
    if not path or not os.path.exists(path): return ""
    try:
        with open(path, encoding="utf-8") as fh:
            body = fh.read().strip()
        os.remove(path)
    except OSError: return ""
    return DEFER_HEADER + "\n" + body if body else ""
def gate_log_path():
    env = os.environ.get("GENIE_GATE_LOG")
    if env == "0": return None
    return os.path.expanduser(env or "~/.genie/gates.jsonl")
def gate_record(gate, result, **fields):
    try:
        path = gate_log_path()
        if not path: return
        parent = os.path.dirname(path)
        if parent: os.makedirs(parent, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > GATE_LOG_MAX_BYTES: os.replace(path, path + ".1")
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "gate": str(gate), "result": str(result)}
        for key in GATE_LOG_SAFE_KEYS:
            value = fields.get(key)
            if value is not None: rec[key] = str(value)[:80]
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception: return
def diag_record(hook, stage, error):
    try:
        target = os.environ.get('GENIE_DIAGNOSTICS')
        if target == '0': return
        path = Path(target).expanduser() if target else Path.home() / '.genie' / 'diagnostics.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT | O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+', encoding='utf-8') as stream:
            lock_nb(stream)
            try:
                data = json.loads(stream.read(MAX_BYTES + 1))
                if not isinstance(data, dict) or len(data) > MAX_KEYS: data = {}
            except (ValueError, TypeError): data = {}
            version = json.loads((Path(__file__).resolve().parents[1] / '.claude-plugin/plugin.json').read_text(encoding='utf-8'))['version']
            key = '|'.join((hook[:40], stage[:40], type(error).__name__[:80], str(version)[:40]))
            now = time.time()
            item = data.get(key, {})
            if not isinstance(item, dict): item = {}
            count = min(int(item.get('count', 0)) + 1, 2**63 - 1)
            last = float(item.get('reported_at', 0))
            published = int(item.get('reported_count', 0))
            if now - last >= INTERVAL or now < last:
                last, published = now, count
                event = dict(hook=hook[:40], stage=stage[:40], exception_type=type(error).__name__[:80], version=str(version)[:40], count=count, time=now)
                log = path.with_suffix('.log')
                line = json.dumps(event) + '\n'
                if log.exists() and log.stat().st_size + len(line.encode()) > MAX_BYTES: os.replace(log, str(log) + '.1')
                log_fd = os.open(str(log), os.O_WRONLY | os.O_CREAT | os.O_APPEND | O_NOFOLLOW, 0o600)
                with os.fdopen(log_fd, 'w', encoding='utf-8') as output:
                    output.write(line)
            if key not in data and len(data) >= MAX_KEYS:
                del data[next(iter(data))]
            data[key] = dict(count=count, reported_at=last, reported_count=published)
            payload = json.dumps(data, sort_keys=True)
            if len(payload.encode()) > MAX_BYTES:
                data = {key: data[key]}
                payload = json.dumps(data)
            stream.seek(0)
            stream.write(payload)
            stream.truncate()
    except Exception: pass

def content_text(content):
    if isinstance(content, str): return content
    if isinstance(content, list):
        return "\n".join(content_text(b.get("text") if b.get("type") == "text" else b.get("content")) if isinstance(b, dict) else str(b) for b in content)
    return "" if content is None else str(content)
def transcript_lines(path, attachments=False):
    lines = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try: line = json.loads(raw)
            except ValueError: continue
            if isinstance(line, dict) and isinstance(line.get("message"), dict): lines.append((line.get("type"), line["message"].get("content")))
            elif attachments and isinstance(line, dict) and line.get("attachment"): lines.append(("user", json.dumps(line["attachment"], ensure_ascii=False)))
    return lines
def last_assistant_text(path):
    last = ""
    for role, content in transcript_lines(path):
        if role == "assistant" and isinstance(content, list):
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if texts: last = "\n".join(texts)
    return last


def hook_obj(event, **fields):
    return {"hookSpecificOutput": dict({"hookEventName": event}, **fields)}
def pre_deny_obj(reason):
    return hook_obj("PreToolUse", permissionDecision="deny", permissionDecisionReason=reason)
def context_obj(event, text):
    return hook_obj(event, additionalContext=text)
def pre_remind_obj(reason):
    """Process gates (wheel, delegate, decide) advise; only guard_dangerous denies."""
    return context_obj("PreToolUse", "Reminder only, nothing was blocked. " + reason)
def stop_block_obj(reason):
    return {"decision": "block", "reason": reason}
def stop_answer(session_id, source, reason):
    """Park a Stop note for the next prompt. Without a session id it has no address, so it goes out as plain context."""
    if defer_write(session_id, source, reason): return "", "deferred"
    if legacy_block(): return json.dumps(stop_block_obj(reason)), "deny"
    return json.dumps(context_obj("Stop", reason)), "reminded"
