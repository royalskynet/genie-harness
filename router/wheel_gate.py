#!/usr/bin/env python3
import datetime
import glob
import json
import gate_common
try:
    from gate_common import diag_record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass
import os
import re
import sys
import time
from overlap import wheel_available, wheel_upstream
DATA = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gate_data.json"), encoding="utf-8"))
DEFAULT_STATE_DIR = os.path.expanduser("~/.genie/state")
STALE_SECONDS = 6 * 3600
MAX_DENIES = 2
DOC_SUFFIXES = (".md", ".txt", ".rst")
DS_CLAUDE_SKILL = "~/.claude/skills/ds-claude/SKILL.md"
DS_CLAUDE_ORDER = re.compile(r"(?:^|/)task/verify\.sh$")
O_SKILL = "~/.claude/skills/o/SKILL.md"
O_ORDER = re.compile(r"/\.local/share/o/tickets/[^/]+/[^/]+$")
ADD_FILE = re.compile(r"^\*\*\* Add File: *(.+?) *$", re.M)
HEREDOC = re.compile(r"<<-?\s*['\"]?\w")
SEGMENT = re.compile(r";|&&|\|\||\$\(|`")
REDIRECT = re.compile(r"(?:(?<![0-9&>])>(?![>&])|\btee\s+(?:-a\s+)?)\s*['\"]?([^\s'\";|&<>]+)")
TEST_PATH = re.compile(r"(?:^|/)(?:tests?/|test_[^/]*$|[^/]*[._]test\.[^/]*$)")
REASON_FIRST = DATA["wheel"]["reason_first"]
REASON = DATA["wheel"]["reason"]
def state_dir():
    return os.environ.get("GENIE_STATE_DIR", DEFAULT_STATE_DIR)
def gate_path(session_id):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or "")) or "unknown"
    return os.path.join(state_dir(), "wheel-%s" % sid)
def open_gate(session_id):
    path = gate_path(session_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):  # keep the deny count of an open gate
            with open(path, "w") as f:
                f.write("0")
        else: os.utime(path, None)
        glog("armed", session_id=session_id)
    except Exception as _error:
        _diagnostic('wheel_gate', 'open_gate', _error)
        glog("not_gated", session_id=session_id)
def seen_path(session_id):
    return gate_path(session_id) + ".seen"
def mark_seen(session_id):
    path = seen_path(session_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("1")
    except Exception as _error:
        _diagnostic('wheel_gate', 'mark_seen', _error)
        pass
def fresh(path):
    try: return time.time() - os.stat(path).st_mtime <= STALE_SECONDS
    except Exception as _error:
        _diagnostic('wheel_gate', 'fresh', _error)
        return False
def research_off():
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import prefs
        res = prefs.resolve(None, persist=False)
        return not res.get("handed_off", {}).get("research") \
            and res.get("blocks", {}).get("research") == "off"
    except Exception as _error:
        _diagnostic('wheel_gate', 'research_off', _error)
        return True
def clear_gate(session_id):
    try: os.unlink(gate_path(session_id))
    except Exception as _error:
        _diagnostic('wheel_gate', 'clear_gate', _error)
        pass
def lookup_instruction():
    return ("Run the wheel skill (/wheel Quick) first. "
            "Checking old cards only counts if the result has a line starting [有效].")
def _executed_script(tokens):
    """(script_arg, rest) for a simple command that executes a script; echo/args-提到不算。"""
    toks = list(tokens)
    while toks and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]) or toks[0] in ("sudo", "env", "command", "nohup", "time")):
        first = toks.pop(0)
        if first in ("sudo", "env"):
            while toks and toks[0].startswith("-"): toks.pop(0)
    if not toks: return None, []
    prog = os.path.basename(toks[0])
    if prog.startswith("python") or prog in ("node", "bun", "deno", "sh", "bash", "zsh"):
        i = 1
        while i < len(toks) and toks[i].startswith("-"):
            if toks[i] in ("-c", "-m", "-e", "--eval"): return None, []
            i += 1
        if i >= len(toks): return None, []
        return toks[i], toks[i + 1:]
    return toks[0], toks[1:]
def _existing_script(arg, cwd):
    return os.path.isfile(os.path.join(cwd, os.path.expanduser(os.path.expandvars(arg))))

def _wheel_skill_roots(cwd=""):
    home = os.path.expanduser("~")
    claude = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
    codex = os.environ.get("CODEX_HOME") or os.path.join(home, ".codex")
    roots = [os.path.join(claude, "skills", "wheel"),
             os.path.join(home, ".agents", "skills", "wheel"),
             os.path.join(codex, "skills", "wheel"),
             os.path.dirname(wheel_upstream())]
    plugin = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if plugin:
        roots.extend([os.path.join(plugin, "skills", "wheel"), plugin])
    for pat in (os.path.join(claude, "plugins", "cache", "*", "*", "skills", "wheel"),):
        try: roots.extend(glob.glob(pat))
        except Exception: pass
    if cwd:
        root = os.path.abspath(os.path.expanduser(cwd))
        roots.extend([os.path.join(root, ".claude", "skills", "wheel"),
                      os.path.join(root, ".agents", "skills", "wheel"),
                      os.path.join(root, ".codex", "skills", "wheel")])
    return roots

def _allowed_script(arg, cwd, filename):
    """Only resolve a real script at <known wheel skill dir>/scripts/<filename>."""
    try:
        raw = os.path.expanduser(os.path.expandvars(str(arg or "")))
        if not raw: return None
        path = raw if os.path.isabs(raw) else (os.path.join(cwd, raw) if cwd else os.path.abspath(raw))
        path = os.path.abspath(path)
        if os.path.basename(path) != filename or not os.path.isfile(path): return None
        real = os.path.realpath(path)
        for root in _wheel_skill_roots(cwd):
            if not root: continue
            target = os.path.realpath(os.path.join(root, "scripts", filename))
            if real == target and os.path.isfile(target): return real
    except Exception as _error:
        _diagnostic('wheel_gate', 'allowed_script', _error)
    return None

REGISTRY_COLUMNS = 5
REGISTRY_DATE_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")

def _registry_find_valid(keywords):
    """Read-only registry lookup matching wheel_registry.py cmd_find/read_rows/_expired."""
    if not keywords: return False
    try:
        path = os.environ.get("WHEEL_REGISTRY") or os.path.expanduser("~/.wheel/registry.tsv")
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                rows = [line.rstrip("\r\n") for line in fh]
        except (OSError, ValueError, TypeError):
            return False
        keys = [str(k).lower() for k in keywords if k]
        if not keys: return False
        hits = [text for text in rows if any(k in text.lower() for k in keys)]
        for text in hits[-5:]:
            due = None
            if text.count("\t") == REGISTRY_COLUMNS - 1:
                raw = text.split("\t")[4].strip()
                if REGISTRY_DATE_RE.match(raw or ""):
                    try: due = datetime.datetime.fromisoformat(raw).date()
                    except ValueError: due = None
            if due is not None and due >= datetime.date.today():
                return True
        return False
    except Exception as _error:
        _diagnostic('wheel_gate', 'registry_find_data', _error)
        return False

def _find_invocation(tokens, cwd):
    script, rest = _executed_script(tokens)
    if not script or os.path.basename(script) != "wheel_registry.py": return None
    if (rest[0] if rest else "") != "find": return None
    keywords = [a for a in rest[1:] if a]
    if not keywords: return None
    path = _allowed_script(script, cwd, "wheel_registry.py")
    return (path, keywords) if path else None

def ran_wheel(tool_name, tool_input, cwd=""):
    if tool_name == "Bash":
        command = str(tool_input.get("command") or "")
        segments = list(shell_tokens(command))
        if len(segments) == 1:
            found = _find_invocation(segments[0], cwd)
            if found and _registry_find_valid(found[1]): return True
        for tokens in segments:
            script, rest = _executed_script(tokens)
            if not script: continue
            base = os.path.basename(script)
            if base == "wheel_community.py":
                if _existing_script(script, cwd): return True
                continue
            if base != "wheel_registry.py": continue
            sub = rest[0] if rest else ""
            if sub == "add" and _allowed_script(script, cwd, "wheel_registry.py"):
                return True
        return False
    if tool_name in ("Skill", "SlashCommand"):
        text = " ".join(str(v) for v in tool_input.values() if isinstance(v, str))
        return "wheel" in text.lower()
    return False
def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
def glog(result, session_id=None, tool=None, mode=None):
    try: gate_common.gate_record("wheel", result, session_id=session_id, tool=tool, mode=mode)
    except Exception: pass
def shell_tokens(command):
    """Split shell operators outside quotes; quoted spaces/|/;/newlines stay in one token."""
    s = command or ""
    segments, tokens, buf, quote = [], [], [], None
    def flush_word():
        if buf:
            tokens.append("".join(buf)); buf.clear()
    def flush_segment():
        flush_word()
        if tokens:
            segments.append(tokens[:]); tokens.clear()
    i = 0
    while i < len(s):
        ch = s[i]
        if quote:
            if ch == quote:
                quote = None; i += 1; continue
            if ch == "\\" and quote == '"' and i + 1 < len(s):
                nxt = s[i + 1]
                if nxt in '"\\$`': buf.append(nxt)
                else: buf.append(ch + nxt)
                i += 2; continue
            buf.append(ch); i += 1; continue
        if ch in ("'", '"'):
            quote = ch; i += 1; continue
        if ch == "\\" and i + 1 < len(s):
            buf.append(s[i + 1]); i += 2; continue
        if s.startswith("&&", i) or s.startswith("||", i):
            flush_segment(); i += 2; continue
        if ch == "#" and (i == 0 or s[i - 1] in " \t\n;|&("):  # a comment runs to the end of the line
            while i < len(s) and s[i] != "\n": i += 1
            continue
        if ch in ";|\n":
            flush_segment(); i += 1; continue
        if ch.isspace():
            flush_word(); i += 1; continue
        buf.append(ch); i += 1
    flush_segment()
    for seg in segments:
        yield seg
def _args_after_options(args, valued=()):
    out = []
    skip = 0
    for arg in args:
        if skip:
            skip -= 1
            continue
        if arg in valued:
            skip = 1
            continue
        if arg.startswith("-"): continue
        out.append(arg)
    return out
def install_command(command):
    for tokens in shell_tokens(command):
        while tokens and ("=" in tokens[0] and not tokens[0].startswith("-") or tokens[0] in ("sudo", "env")): tokens = tokens[1:]
        if len(tokens) < 3: continue
        exe, sub = tokens[0], tokens[1]
        if exe in ("npm", "pnpm", "yarn", "bun") and sub in ("install", "i", "add") \
                and _args_after_options(tokens[2:]):
            return True
        if exe in ("pip", "pip3") and sub == "install" and _args_after_options(tokens[2:], ("-r", "--requirement")): return True
        if exe in ("python", "python3") and len(tokens) >= 5 and tokens[1:3] == ["-m", "pip"] \
                and tokens[3] == "install" and _args_after_options(tokens[4:], ("-r", "--requirement")):
            return True
        if exe == "brew" and sub == "install" and _args_after_options(tokens[2:]): return True
        if exe == "cargo" and sub == "add" and _args_after_options(tokens[2:]): return True
        if exe == "go" and sub == "get" and _args_after_options(tokens[2:]): return True
    return False
SCRATCH = re.compile(r"^(?:/private)?/tmp/[^\s'\"]+$")
HEREDOC_BODY = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n(?:.*?\n)??\t*\2(?=\n|$)", re.S)
DATA_SINK_RE = re.compile(r"(?:^|[;&|])\s*(?:cat|tee)\b[^|;&]*$")
def _drop_data_heredocs(cmd):
    def repl(m):
        line_start = m.string.rfind("\n", 0, m.start()) + 1
        before = m.string[line_start:m.start()]
        first = m.group(0).split("\n", 1)[0]
        # Unknown programs may run the body; only cat/tee are known data sinks.
        if DATA_SINK_RE.search(before) and not re.search(r"[|;&]", m.group(3)):
            return first
        return m.group(0)
    return HEREDOC_BODY.sub(repl, cmd)
PATH_ASSIGN_RE = re.compile(r"(?:^|(?<=[;&\n]))\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|]+)(?=[\s;&|]|$)", re.M)
PATH_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
def _expand_path_vars(path, cmd):
    values, blocked = {}, set()
    for m in PATH_ASSIGN_RE.finditer(cmd):
        name, value = m.group(1), m.group(2)
        if value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if "$(" in value or "`" in value or (name in values and values[name] != value):
            blocked.add(name)
            continue
        values[name] = value
    values = {n: v for n, v in values.items() if n not in blocked}
    out = path
    for _ in range(3):
        def repl(m):
            name = m.group(1) or m.group(2)
            return values.get(name, m.group(0))
        expanded = PATH_VAR_RE.sub(repl, out)
        if expanded == out: break
        out = expanded
    return os.path.expandvars(out)
WRITES = re.compile(r"(?:\.open\(\s*|\bopen\([^\n]*,\s*)(?:mode\s*=\s*)?['\"](?=[rbt]*[wax+])[rbtwax+]+['\"]|\.write(?:_text|_bytes|lines)?\(|(?:write|append)File|\b(?:shutil|subprocess|child_process|(?<!-)exec|eval)\b|\bos\.(?:system|popen|rename|replace|link|symlink)")
def throwaway(path, cmd):
    # A read-only script written to /tmp and run by the same command is a question being asked, not a thing
    # being built. One that writes files, is copied out, or is left there unrun still counts as a new file.
    if not SCRATCH.match(path) or ".." in path or WRITES.search(cmd): return False
    shell = HEREDOC_BODY.sub(r"\3", cmd)
    ran = re.search(r"(?:^|[;&|\n]\s*)(?:/[\w./-]+/)?(?:python3?|node|ruby|perl)(?:\s+-\S+)*\s+['\"]?%s(?=['\"\s;&|)]|$)" % re.escape(path), shell)
    kept = re.search(r"\b(?:cp|mv|ln|install|rsync|scp|ditto|tar|zip|launchctl|crontab)\b", shell)
    return bool(ran) and not kept
def new_paths(tool_name, tool_input):
    if tool_name == "Write": return [str(tool_input.get("file_path") or "")]
    if tool_name == "Bash":
        cmd = str(tool_input.get("command") or "")
        scan = _drop_data_heredocs(cmd)
        found = [p for line in scan.splitlines() if HEREDOC.search(line) for seg in SEGMENT.split(line) if HEREDOC.search(seg) for p in REDIRECT.findall(seg)]
        return [_expand_path_vars(p, cmd) for p in found if not throwaway(p, cmd)]
    if tool_name == "apply_patch" or tool_name.endswith("apply_patch"): return [p for s in strings(tool_input) for p in ADD_FILE.findall(s)]
    return []
def is_new(path, cwd):
    if not path or path.lower().endswith(DOC_SUFFIXES) or TEST_PATH.search(path.replace(os.sep, "/")): return False  # patterns use "/"
    full = os.path.expanduser(path)
    if not os.path.isabs(full) and cwd: full = os.path.join(cwd, full)
    full = os.path.normpath(full)
    if DS_CLAUDE_ORDER.search(full.replace(os.sep, "/")) and os.path.exists(os.path.expanduser(DS_CLAUDE_SKILL)): return False
    if O_ORDER.search(full.replace(os.sep, "/")) and os.path.exists(os.path.expanduser(O_SKILL)): return False
    return not os.path.exists(full)
def is_gated(tool_name, tool_input, cwd=""):
    if tool_name == "ExitPlanMode": return True
    if tool_name == "Bash" and install_command(str(tool_input.get("command") or "")): return True
    return any(is_new(p, cwd) for p in new_paths(tool_name, tool_input))
def deny_count(path):
    try:
        with open(path) as f:
            return int(f.read().strip() or 0)
    except Exception as _error:
        _diagnostic('wheel_gate', 'deny_count', _error)
        return 0
def hook(raw):
    if os.environ.get("GENIE_WHEEL_GATE") == "0":
        glog("not_gated")
        return ""
    try: data = json.loads(raw or "{}")
    except Exception as _error:
        _diagnostic('wheel_gate', 'hook', _error)
        glog("not_gated")
        return ""
    if not isinstance(data, dict):
        glog("not_gated")
        return ""
    tool_name = data.get("tool_name") or ""
    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict): tool_input = {}
    session_id = data.get("session_id")
    cwd = str(data.get("cwd") or "")
    if not wheel_available(cwd=cwd):
        glog("not_gated")
        return ""
    if ran_wheel(tool_name, tool_input, cwd):
        glog("pass_after_lookup", session_id, tool_name)
        clear_gate(session_id)
        mark_seen(session_id)
        return ""
    if not is_gated(tool_name, tool_input, cwd):
        glog("not_gated", session_id, tool_name)
        return ""
    path = gate_path(session_id)
    try: mtime = os.stat(path).st_mtime
    except Exception as _error:
        _diagnostic('wheel_gate', 'hook', _error)
        if tool_name == "ExitPlanMode" or os.environ.get("GENIE_WHEEL_FIRST") == "0" \
                or fresh(seen_path(session_id)) or research_off():
            glog("not_gated", session_id, tool_name)
            return ""
        mark_seen(session_id)
        if not fresh(seen_path(session_id)):
            glog("not_gated", session_id, tool_name)
            return ""  # cannot remember the block -> do not block
        out = remind(REASON_FIRST.format(lookup=lookup_instruction()))
        glog("deny", session_id, tool_name, mode="remind")
        return out
    if time.time() - mtime > STALE_SECONDS:
        clear_gate(session_id)
        glog("not_gated", session_id, tool_name)
        return ""
    n = deny_count(path) + 1
    if n > MAX_DENIES:
        clear_gate(session_id)  # escape valve: never lock a session
        glog("opened_after_max", session_id, tool_name)
        return ""
    try:
        with open(path, "w") as f:
            f.write(str(n))
    except Exception as _error:
        _diagnostic('wheel_gate', 'hook', _error)
        glog("not_gated", session_id, tool_name)
        return ""  # cannot count denies -> do not deny
    mark_seen(session_id)
    out = remind(REASON.format(lookup=lookup_instruction())) if n == 1 else ""  # say it once; the count and the log go on
    glog("deny", session_id, tool_name, mode="remind")
    return out
def remind(reason):
    return json.dumps(gate_common.pre_remind_obj(reason), ensure_ascii=False)
def main():
    try: out = hook(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception as _error:
        _diagnostic('wheel_gate', 'main', _error)
        glog("not_gated")
        out = ""  # fail open
    if out: sys.stdout.write(out)
if __name__ == "__main__": main()
