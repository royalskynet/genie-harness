#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
CHOICES = ("on", "codex", "claude", "off")
HOSTS = ("claude", "codex", "opencode")
OFF_WORDS = {"off", "0", "none", "disable", "disabled", ""}
MAX_PROMPT_BYTES = 4096
MAX_ANSWER_CHARS = 2048
DAILY_CAP = 3
DEFAULT_TIMEOUT = 30
def raw_choice(data=None):
    raw = data.get("advisor") if isinstance(data, dict) else None
    value = str(raw or "off").strip().lower()
    if value in OFF_WORDS:
        return "off"
    return value if value in CHOICES else "off"
def caller(host=None):
    env = (os.environ.get("GENIE_CALLER") or "").strip().lower()
    return env if env in HOSTS else host
def _installed(kind):
    name = "GENIE_CLAUDE_BIN" if kind == "claude" else "GENIE_CODEX_BIN"
    return bool(shutil.which(os.environ.get(name, kind)))
def configured(data=None, host=None):
    value = raw_choice(data)
    if value != "on":
        return value
    host = caller(host)
    wanted = {"claude": ("codex",), "codex": ("claude",)}.get(host, ("codex", "claude"))
    for kind in wanted:
        if _installed(kind):
            return kind
    return "off"
def command_for(kind):
    if kind == "claude":
        exe = _exe(os.environ.get("GENIE_CLAUDE_BIN", "claude"))
        return [exe, "-p", "--output-format", "text", "--permission-mode", "plan",
                "--permission-prompts", "none", "--no-session-persistence"]
    exe = _exe(os.environ.get("GENIE_CODEX_BIN", "codex"))
    return [exe, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
            "--color", "never", "-"]
def _exe(name):
    return shutil.which(name) or name
def _cap_path():
    return os.path.join(os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state")),
                        "advisor-cap.json")
def cap_left(today=None):
    try:
        today = today or time.strftime("%Y-%m-%d")
        with open(_cap_path(), encoding="utf-8") as fh:
            state = json.load(fh)
        used = state.get("count", 0) if state.get("date") == today else 0
        return max(0, DAILY_CAP - used)
    except Exception:
        return DAILY_CAP
def cap_take():
    today = time.strftime("%Y-%m-%d")
    path = _cap_path()
    try:
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
        except Exception:
            state = {}
        used = state.get("count", 0) if state.get("date") == today else 0
        if used >= DAILY_CAP:
            return False
        parent = os.path.dirname(path)
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".cap-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"date": today, "count": used + 1}, fh)
        os.replace(tmp, path)
        return True
    except Exception:
        return False
def log_path():
    if os.environ.get("GENIE_ADVISOR_LOG") == "0":
        return None
    return os.path.expanduser(os.environ.get("GENIE_ADVISOR_LOG") or "~/.genie/advisor.jsonl")
def log_consult(kind, seconds, prompt_bytes, ok, detail=""):
    path = log_path()
    if not path:
        return True  # explicitly disabled: nothing to prove
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": str(kind),
               "seconds": round(seconds, 1), "prompt_bytes": prompt_bytes, "ok": bool(ok)}
        if detail:
            rec["detail"] = str(detail)[:80]
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + chr(10))
        return True
    except Exception:
        return False
def usage(path=None, today=None):
    today = today or time.strftime("%Y-%m-%d")
    count, seconds, Bytes = 0, 0.0, 0
    try:
        with open(path or log_path() or os.devnull, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if str(rec.get("ts", "")).startswith(today):
                    count += 1
                    seconds += float(rec.get("seconds", 0))
                    Bytes += int(rec.get("prompt_bytes", 0))
    except Exception:
        pass
    return count, seconds, Bytes
def consult(prompt, kind=None, cwd=None, timeout=None, runner=None, host=None):
    if os.environ.get("GENIE_ADVISOR_CHILD"):
        return ""  # recursion guard: the adviser's own child never consults
    try:
        import prefs as _prefs
        data = _prefs.load()
    except Exception:
        data = {}
    kind = kind or configured(data, host)
    if kind == "off":
        return ""
    prompt_bytes = len(prompt.encode("utf-8", "replace"))
    if prompt_bytes > MAX_PROMPT_BYTES:
        log_consult(kind, 0, prompt_bytes, False, "prompt_over_4kib")
        return ""
    if runner is None and not _installed(kind):
        log_consult(kind, 0, prompt_bytes, False, "not_installed")
        return ""
    if not cap_take():
        log_consult(kind, 0, prompt_bytes, False, "daily_cap")
        return ""
    try:
        seconds = float(timeout if timeout is not None else os.environ.get("GENIE_ADVISOR_TIMEOUT", str(DEFAULT_TIMEOUT)))
    except (TypeError, ValueError):
        seconds = float(DEFAULT_TIMEOUT)
    env = dict(os.environ)
    env.update({
        "GENIE_FOCUS_GATE": "0",
        "GENIE_ROUTE_EXT": "0",
        "GENIE_ADVISOR_CHILD": "1",
        "CLAUDE_CODE_DISABLE_ADVISOR_TOOL": "1",
    })
    run = runner or subprocess.run
    started = time.time()
    try:
        proc = run(command_for(kind), input=prompt.encode("utf-8", "replace"),
                   capture_output=True, timeout=seconds, cwd=cwd or None, env=env)
    except Exception:
        log_consult(kind, time.time() - started, prompt_bytes, False, "spawn_or_timeout")
        if os.environ.get("GENIE_ADVISOR_DEBUG"):
            import traceback
            sys.stderr.write("genie advisor: " + traceback.format_exc() + chr(10))
        return ""
    ok = getattr(proc, "returncode", 1) == 0
    detail = ""
    if not ok:
        err = getattr(proc, "stderr", "")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        detail = "rc=%s" % getattr(proc, "returncode", "?")
        if os.environ.get("GENIE_ADVISOR_DEBUG"):
            sys.stderr.write("genie advisor rc=%s: %s%s" % (
                getattr(proc, "returncode", "?"), err[-400:], chr(10)))
    if not log_consult(kind, time.time() - started, prompt_bytes, ok, detail):
        return ""  # unwritable log: the answer is unusable, the spend invisible
    if not ok:
        return ""
    out = proc.stdout
    text = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)
    return text[:MAX_ANSWER_CHARS]
def _hook_host():
    try:
        import overlap
        return "claude" if overlap.on_claude() else "codex"
    except Exception:
        return None
def _pipe_command(host):
    cmd = 'python3 "%s"' % os.path.abspath(__file__)
    return cmd + (" --host %s" % host if host in HOSTS else "")
def mention(host=None):
    try:
        import prefs as _prefs
        data = _prefs.load()
    except Exception:
        data = {}
    host = caller(host or _hook_host())
    kind = configured(data, host)
    if kind == "off":
        return ""
    return ("A second-opinion adviser (%s CLI) is available: pipe the question and the key "
            "facts into `%s` -- read-only, one shot -- and weigh its answer "
            "like a colleague's, not an order." % (kind, _pipe_command(host)))
def intro(host=None):
    host = caller(host)
    kind = configured(_safe_prefs(), host)
    if kind == "off":
        return ""
    return ("genie-advisor is on (%s CLI). When a choice would change the approach, an error "
            "repeats, or a doubt would change the delivery, pipe one question and the key "
            "facts into `%s` and weigh the answer like a colleague's, not an "
            "order. Leave out secrets and the full conversation; at most a few consultations "
            "a day." % (kind, _pipe_command(host)))
def _safe_prefs():
    try:
        import prefs as _prefs
        return _prefs.load()
    except Exception:
        return {}
def json_objects(text):
    decoder = json.JSONDecoder()
    for pos, char in enumerate(text or ""):
        if char != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(text[pos:])
        except ValueError:
            continue
        if isinstance(obj, dict):
            yield obj
def parse_verdict(text):
    found = [obj for obj in json_objects(text) if isinstance(obj.get("verdict"), str)]
    if not found:
        return None
    obj = found[-1]
    verdict = obj["verdict"].strip().lower()
    if verdict not in ("on_track", "off_track", "unclear"):
        return None
    try:
        confidence = float(obj.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    return {"verdict": verdict, "confidence": max(0.0, min(1.0, confidence)),
            "reason": str(obj.get("reason") or "")[:500]}
def main(argv):
    args = list(argv[1:])
    host = None
    if args[:1] == ["--host"] and len(args) > 1:
        host, args = args[1].strip().lower(), args[2:]
        if host not in HOSTS:
            host = None
    prompt = " ".join(args) if args else sys.stdin.read()
    sys.stdout.write(consult(prompt, host=host))
    return 0
if __name__ == "__main__":
    sys.exit(main(sys.argv))
