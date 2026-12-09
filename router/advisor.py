#!/usr/bin/env python3
"""Genie-advisor: a second-opinion CLI the main model can consult. Default OFF.

The design borrows Claude Code's advisor pattern — the model consults a second
opinion before committing to an approach, when an error recurs, or when a doubt
would change the delivery — with three corrections informed by the complaints
about the original (anthropics/claude-code#112874, #111573):

1. No full-transcript re-reads. The model composes one question with the key
   facts; prompts over 4 KiB are refused, answers are capped at 2 KiB.
2. The spend is measurable. Every attempt appends one metadata line to
   ~/.genie/advisor.jsonl (never content), and a consult that cannot be logged
   does not run. `python3 router/prefs.py advisor usage` reads it back.
3. A machine-wide cap of 3 consultations per local day, shared by both hosts,
   plus a recursion guard: the adviser's own child process cannot consult.

Config: prefs.json `advisor` = on | codex | claude | off (default off). `on`
picks the CLI the current host is not. There is no env override by design:
`!advisor off` in chat must be enough to stop every future call.

CLI use (how the model consults):  echo "question and key facts" | python3 router/advisor.py --host <claude|codex>
`--host` names the CLI the caller is running in, so `on` resolves to the other
one. intro() and mention() print the command with it already filled in.
"""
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
    """The stored preference, normalised; default off."""
    raw = data.get("advisor") if isinstance(data, dict) else None
    value = str(raw or "off").strip().lower()
    if value in OFF_WORDS:
        return "off"
    return value if value in CHOICES else "off"


def caller(host=None):
    """Who is asking: claude | codex | opencode | None.

    The router's --host is a rendering mode, and OpenCode borrows codex's. Its
    plugin sets GENIE_CALLER=opencode on the scripts it spawns so that `on`
    does not rule Codex out for a host that is not Codex."""
    env = (os.environ.get("GENIE_CALLER") or "").strip().lower()
    return env if env in HOSTS else host


def _installed(kind):
    name = "GENIE_CLAUDE_BIN" if kind == "claude" else "GENIE_CODEX_BIN"
    return bool(shutil.which(os.environ.get(name, kind)))


def configured(data=None, host=None):
    """The CLI to call today: codex | claude | off.

    `on` = an installed CLI the caller is not: the other one for claude and
    codex, either (codex first) for OpenCode or an unknown caller. Nothing
    suitable installed -> off, so the model is never pointed at a missing CLI."""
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
    """Argv for one non-interactive adviser call. The prompt goes on stdin."""
    if kind == "claude":
        exe = _exe(os.environ.get("GENIE_CLAUDE_BIN", "claude"))
        return [exe, "-p", "--output-format", "text", "--permission-mode", "plan",
                "--permission-prompts", "none", "--no-session-persistence"]
    exe = _exe(os.environ.get("GENIE_CODEX_BIN", "codex"))
    return [exe, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
            "--color", "never", "-"]


def _exe(name):
    # On Windows both CLIs are npm `.CMD` shims, which subprocess cannot start
    # by bare name; the resolved full path runs fine. A miss keeps the bare
    # name so the error message still says what was not found.
    return shutil.which(name) or name


# --- daily cap ---------------------------------------------------------------

def _cap_path():
    return os.path.join(os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state")),
                        "advisor-cap.json")


def cap_left(today=None):
    """Consultations left today, machine-wide. Never raises."""
    try:
        today = today or time.strftime("%Y-%m-%d")
        with open(_cap_path(), encoding="utf-8") as fh:
            state = json.load(fh)
        used = state.get("count", 0) if state.get("date") == today else 0
        return max(0, DAILY_CAP - used)
    except Exception:
        return DAILY_CAP


def cap_take():
    """Reserve one of today's consultations, atomically. False when exhausted.

    A best-effort counter, not a lock: two hosts racing can overrun by one.
    Tightening that needs a real lock; add it if the log shows races, not before.
    """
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


# --- usage log ----------------------------------------------------------------

def log_path():
    if os.environ.get("GENIE_ADVISOR_LOG") == "0":
        return None
    return os.path.expanduser(os.environ.get("GENIE_ADVISOR_LOG") or "~/.genie/advisor.jsonl")


def log_consult(kind, seconds, prompt_bytes, ok, detail=""):
    """One metadata line per attempt. Returns False when the write fails —
    the caller treats an unwritable log as a reason not to consult at all,
    because spend you cannot see is how the original design hurt people.
    Never writes content: detail carries only a short error class."""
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
    """(count, total_seconds, total_prompt_bytes) for one local day."""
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


# --- the consult --------------------------------------------------------------

def consult(prompt, kind=None, cwd=None, timeout=None, runner=None, host=None):
    """Run the adviser and return at most 2 KiB of answer; "" on any failure.

    The child explicitly gets the gates and the adviser itself disabled, or a
    Claude adviser would start sessions that ask for another adviser,
    recursively. Bytes rather than text=True on the pipe: the locale encoding
    (cp950 on a Traditional-Chinese Windows) would corrupt anything outside it.
    """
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
        # an explicit `!advisor claude` without claude: do not spend a slot on it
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
    """The host a gate hook is running in. Gates get no --host argument, but
    Claude Code sets CLAUDE_PLUGIN_ROOT for plugin hooks (overlap.on_claude);
    the only other host that registers these gates is Codex."""
    try:
        import overlap
        return "claude" if overlap.on_claude() else "codex"
    except Exception:
        return None


def _pipe_command(host):
    """The command the model is told to run. It carries the host, so the CLI
    resolves `on` to the same adviser the sentence around it names."""
    cmd = 'python3 "%s"' % os.path.abspath(__file__)
    return cmd + (" --host %s" % host if host in HOSTS else "")


def mention(host=None):
    """One-line how-to-consult sentence for gate messages; "" when the feature is off.

    Gates surface this at the moment a second opinion pays: before a build
    (wheel gate) and after repeated failure (fail_streak). The model runs the
    CLI itself, the way Claude Code's advisor is a tool the model chooses to
    call -- so the cost only lands when the situation earns it.
    """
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
    """The standing one-line instruction the router injects once per session."""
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
    """Every parseable JSON object in noisy CLI output, in input order."""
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
    """The last object with a verdict field, normalised, or None."""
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
