#!/usr/bin/env python3
import json
import gate_common
try:
    from gate_common import diag_record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass
import os
import re
import shlex
import subprocess
import sys
import time
from overlap import registry_cli, wheel_available
DATA = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gate_data.json"), encoding="utf-8"))
DEFAULT_STATE_DIR = os.path.expanduser("~/.genie/state")
STALE_SECONDS = 6 * 3600
MAX_DENIES = 2
DOC_SUFFIXES = (".md", ".txt", ".rst")
DS_CLAUDE_SKILL = "~/.claude/skills/ds-claude/SKILL.md"
DS_CLAUDE_ORDER = re.compile(r"(?:^|/)task/verify\.sh$")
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
WHEEL_FIND_TIMEOUT = 3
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
def _registry_find_allows(keywords):
    cli = registry_cli()
    if not cli or not keywords: return False
    try:
        p = subprocess.run(cli + ["find"] + list(keywords), capture_output=True, text=True, timeout=WHEEL_FIND_TIMEOUT)
    except Exception as _error:
        _diagnostic('wheel_gate', 'registry_find', _error)
        return False
    if p.returncode != 0: return False
    return any(line.lstrip().startswith("[有效]") for line in p.stdout.splitlines())
def ran_wheel(tool_name, tool_input, cwd=""):
    if tool_name == "Bash":
        command = str(tool_input.get("command") or "")
        for tokens in shell_tokens(command):
            script, rest = _executed_script(tokens)
            if not script: continue
            base = os.path.basename(script)
            if base == "wheel_community.py":
                if _existing_script(script, cwd): return True
                continue
            if base != "wheel_registry.py": continue
            sub = rest[0] if rest else ""
            if sub == "add":
                if _existing_script(script, cwd): return True
                continue
            if sub == "find" and _registry_find_allows([a for a in rest[1:] if a]):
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
def glog(result, session_id=None, tool=None):
    try: gate_common.gate_record("wheel", result, session_id=session_id, tool=tool)
    except Exception: pass
def shell_tokens(command):
    parts = re.split(r"&&|\|\||[;|\n]", command or "")
    for part in parts:
        part = part.strip()
        if not part: continue
        try:
            yield shlex.split(part)
        except Exception:
            yield part.split()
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
def new_paths(tool_name, tool_input):
    if tool_name == "Write": return [str(tool_input.get("file_path") or "")]
    if tool_name == "Bash":
        cmd = str(tool_input.get("command") or "")
        return [p for line in cmd.splitlines() if HEREDOC.search(line) for seg in SEGMENT.split(line) if HEREDOC.search(seg) for p in REDIRECT.findall(seg)]
    if tool_name == "apply_patch" or tool_name.endswith("apply_patch"): return [p for s in strings(tool_input) for p in ADD_FILE.findall(s)]
    return []
def is_new(path, cwd):
    if not path or path.lower().endswith(DOC_SUFFIXES) or TEST_PATH.search(path): return False
    full = os.path.expanduser(path)
    if not os.path.isabs(full) and cwd: full = os.path.join(cwd, full)
    if DS_CLAUDE_ORDER.search(full) and os.path.exists(os.path.expanduser(DS_CLAUDE_SKILL)): return False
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
        out = deny(REASON_FIRST.format(lookup=lookup_instruction()))
        glog("deny", session_id, tool_name)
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
    out = deny(REASON.format(lookup=lookup_instruction()))
    glog("deny", session_id, tool_name)
    return out
def deny(reason):
    return json.dumps(gate_common.pre_deny_obj(reason), ensure_ascii=False)
def main():
    try: out = hook(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception as _error:
        _diagnostic('wheel_gate', 'main', _error)
        glog("not_gated")
        out = ""  # fail open
    if out: sys.stdout.write(out)
if __name__ == "__main__": main()
