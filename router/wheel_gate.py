#!/usr/bin/env python3
"""Genie Wheel Gate — Claude Code `PreToolUse` hook: on a turn that needs prior
art, block the first new file and the plan hand-off until the wheel skill ran.

Why a hook and not a rule: wheel-first lived only in the router's `DO:` line,
which is emitted at conf=high. In one measured route.log that was 49 of the
last 300 turns, and `build_request` at conf=high was 0 of them -- so the rule
read as written and never fired. A rule the model can skip is not a gate.
Shape: a flag file the router sets, cleared by the lookup itself rather than
by a claim that it happened.

Gated calls, for the two things wheel exists to catch:
  a file that does not exist yet -> about to build. Claude Code `Write`, Codex
    `apply_patch` (`*** Add File:`), or a shell heredoc into a new path
    (`cat > x <<EOF`) -- a gate that watches one tool is routed around.
  ExitPlanMode                   -> about to decide.
Editing an existing file is never gated: surgical changes need no prior art.
Neither are notes or tests: a test is not a wheel.

Un-armed sessions get one block too: the first new file in a session that has
not looked up prior art at all. The router arms the gate only on conf=high or
L2, and one measured route.log had 358 of its last 400 turns at conf=low, so
most building happened with no gate. That block is a fact (no lookup ran in
this session), not a guess about intent, and it fires once per session.
ponytail: adding a whole subsystem inside an existing file is still not
caught; catching it needs a diff-size signal, add one if route.log shows it.

Blocks once, then gets out of the way. A PreToolUse hook that only
writes additionalContext has no force at all -- the model's prose is already
out -- so this returns permissionDecision deny. It also has an escape valve:
after 2 denies in a session the gate opens, so a misjudged turn cannot lock the
session. Flag older than 6h is stale (a resumed session), killed by
GENIE_WHEEL_GATE=0, and fails OPEN on any exception like every other hook here.
"""
import json

try:
    from diagnostics import record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass

import os
import re
import shlex
import sys
import time

from overlap import registry_cli, wheel_available

try:
    import advisor as _advisor
except Exception:
    _advisor = None


def _advisor_note():
    """Space-prefixed adviser mention for deny reasons; "" when off or broken."""
    try:
        note = _advisor.mention() if _advisor else ""
    except Exception:
        note = ""
    return (" " + note) if note else ""


DEFAULT_STATE_DIR = os.path.expanduser("~/.genie/state")
STALE_SECONDS = 6 * 3600
MAX_DENIES = 2
# Doc files are how thinking gets written down; blocking a note is noise, and
# ExitPlanMode already covers the decision those notes lead to.
DOC_SUFFIXES = (".md", ".txt", ".rst")
# The wheel skill's step 0 is its own registry lookup, so the command that
# proves a search happened is the one the skill always runs first.
# ds-claude writes a work order under task/ and dispatches it; the order is not
# product code, so its verify script is not what this gate exists to catch.
# Only while ds-claude is installed, so other repos' task/ dirs stay gated.
DS_CLAUDE_SKILL = "~/.claude/skills/ds-claude/SKILL.md"
DS_CLAUDE_ORDER = re.compile(r"(?:^|/)task/verify\.sh$")
ADD_FILE = re.compile(r"^\*\*\* Add File: *(.+?) *$", re.M)
# `cat > path <<EOF` / `tee path <<EOF`: a heredoc written to a file is a new
# file by another name. A plain redirect without a heredoc is usually a log.
HEREDOC = re.compile(r"<<-?\s*['\"]?\w")
SEGMENT = re.compile(r";|&&|\|\||\$\(|`")
REDIRECT = re.compile(r"(?:(?<![0-9&>])>(?![>&])|\btee\s+(?:-a\s+)?)\s*['\"]?([^\s'\";|&<>]+)")
TEST_PATH = re.compile(r"(?:^|/)(?:tests?/|test_[^/]*$|[^/]*[._]test\.[^/]*$)")
REASON_FIRST = (
    "Genie wheel gate: first new file in this session and no prior-art search "
    "has run yet. {lookup} Then retry "
    "the same action. If wheel has nothing to add, say so in one line and retry -- "
    "this blocks once."
)
REASON = (
    "Genie wheel gate: this turn is about building, choosing, or installing, and "
    "no prior-art search has run yet. {lookup} "
    "Then retry the same action. If wheel has nothing to add, say so in one "
    "line and retry -- the gate opens after the second block."
)


def state_dir():
    return os.environ.get("GENIE_STATE_DIR", DEFAULT_STATE_DIR)


def gate_path(session_id):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or "")) or "unknown"
    return os.path.join(state_dir(), "wheel-%s" % sid)


def open_gate(session_id):
    """Called by the router: this turn needs prior art before building."""
    path = gate_path(session_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):  # keep the deny count of an open gate
            with open(path, "w") as f:
                f.write("0")
        else:
            os.utime(path, None)
        glog("armed", session_id=session_id)
    except Exception as _error:
        _diagnostic('wheel_gate', 'open_gate', _error)
        glog("not_gated", session_id=session_id)


def seen_path(session_id):
    return gate_path(session_id) + ".seen"


def mark_seen(session_id):
    """This session looked up prior art, or was already told to once."""
    path = seen_path(session_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("1")
    except Exception as _error:
        _diagnostic('wheel_gate', 'mark_seen', _error)
        pass


def fresh(path):
    try:
        return time.time() - os.stat(path).st_mtime <= STALE_SECONDS
    except Exception as _error:
        _diagnostic('wheel_gate', 'fresh', _error)
        return False


def research_off():
    """Nobody looks for prior art (research off, not handed to a tool): the
    router never arms, so the un-armed block must not either. Same test as the
    router's wheel_ref. Unreadable prefs -> treat as off (fail open)."""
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
    try:
        os.unlink(gate_path(session_id))
    except Exception as _error:
        _diagnostic('wheel_gate', 'clear_gate', _error)
        pass


def lookup_instruction():
    cli = registry_cli()
    if cli is None:
        return "Run the wheel skill (/wheel Quick)."
    command = " ".join(shlex.quote(arg) for arg in cli)
    return 'Run this now: ' + command + ' find "<what you are building>" (or /wheel Quick).'


def ran_wheel(tool_name, tool_input, cwd=""):
    """True when this call *is* a prior-art search, not a claim of one."""
    if tool_name == "Bash":
        command = str(tool_input.get("command") or "")
        if "wheel_registry.py" in command:
            try:
                return any(os.path.basename(arg) == "wheel_registry.py"
                           and os.path.isfile(os.path.join(cwd, os.path.expanduser(os.path.expandvars(arg))))
                           for arg in shlex.split(command))
            except ValueError:
                return False
        return ".wheel/registry.tsv" in command
    if tool_name in ("Skill", "SlashCommand"):
        text = " ".join(str(v) for v in tool_input.values() if isinstance(v, str))
        return "wheel" in text.lower()
    return False


def strings(value):
    """Every string inside a tool input: hosts name the patch field differently."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def glog(result, session_id=None, tool=None):
    try:
        import gate_log
        gate_log.record("wheel", result, session_id=session_id, tool=tool)
    except Exception:
        pass


def shell_tokens(command):
    """Tokens of each simple shell command. Enough to know the executable that
    runs; quoting errors fail closed to whitespace splitting, never to a block."""
    parts = re.split(r"&&|\|\||[;|\n]", command or "")
    for part in parts:
        part = part.strip()
        if not part:
            continue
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
        if arg.startswith("-"):
            continue
        out.append(arg)
    return out


def install_command(command):
    """True only for an install command naming at least one package.
    Bare installs and lockfile installs are dependency resolution, not a new
    selection, so they stay outside the wheel gate."""
    for tokens in shell_tokens(command):
        while tokens and ("=" in tokens[0] and not tokens[0].startswith("-") or tokens[0] in ("sudo", "env")):
            tokens = tokens[1:]
        if len(tokens) < 3:
            continue
        exe, sub = tokens[0], tokens[1]
        if exe in ("npm", "pnpm", "yarn", "bun") and sub in ("install", "i", "add") \
                and _args_after_options(tokens[2:]):
            return True
        if exe in ("pip", "pip3") and sub == "install" and _args_after_options(tokens[2:], ("-r", "--requirement")):
            return True
        if exe in ("python", "python3") and len(tokens) >= 5 and tokens[1:3] == ["-m", "pip"] \
                and tokens[3] == "install" and _args_after_options(tokens[4:], ("-r", "--requirement")):
            return True
        if exe == "brew" and sub == "install" and _args_after_options(tokens[2:]):
            return True
        if exe == "cargo" and sub == "add" and _args_after_options(tokens[2:]):
            return True
        if exe == "go" and sub == "get" and _args_after_options(tokens[2:]):
            return True
    return False


def new_paths(tool_name, tool_input):
    """-> paths this call would create (may not all be new; is_new decides)."""
    if tool_name == "Write":
        return [str(tool_input.get("file_path") or "")]
    if tool_name == "Bash":
        # only the line that opens the heredoc: its body is data (a commit
        # message with <a@b.com> is not a redirect)
        # and only the command segment holding the `<<`: a `>log` earlier on
        # the same line (`node t >x.log; git commit -m "$(cat <<EOF`) is not
        # the heredoc's target. `|` is not a split point: `cat <<EOF | tee f`.
        cmd = str(tool_input.get("command") or "")
        return [p for line in cmd.splitlines() if HEREDOC.search(line)
                for seg in SEGMENT.split(line) if HEREDOC.search(seg)
                for p in REDIRECT.findall(seg)]
    if tool_name == "apply_patch" or tool_name.endswith("apply_patch"):
        return [p for s in strings(tool_input) for p in ADD_FILE.findall(s)]
    return []


def is_new(path, cwd):
    if not path or path.lower().endswith(DOC_SUFFIXES) or TEST_PATH.search(path):
        return False
    full = os.path.expanduser(path)
    if not os.path.isabs(full) and cwd:
        full = os.path.join(cwd, full)
    if DS_CLAUDE_ORDER.search(full) and os.path.exists(os.path.expanduser(DS_CLAUDE_SKILL)):
        return False
    return not os.path.exists(full)


def is_gated(tool_name, tool_input, cwd=""):
    if tool_name == "ExitPlanMode":
        return True
    if tool_name == "Bash" and install_command(str(tool_input.get("command") or "")):
        return True
    return any(is_new(p, cwd) for p in new_paths(tool_name, tool_input))


def deny_count(path):
    try:
        with open(path) as f:
            return int(f.read().strip() or 0)
    except Exception as _error:
        _diagnostic('wheel_gate', 'deny_count', _error)
        return 0


def hook(raw):
    """-> the JSON to print, or "" to stay out of the way."""
    if os.environ.get("GENIE_WHEEL_GATE") == "0":
        glog("not_gated")
        return ""
    try:
        data = json.loads(raw or "{}")
    except Exception as _error:
        _diagnostic('wheel_gate', 'hook', _error)
        glog("not_gated")
        return ""
    if not isinstance(data, dict):
        glog("not_gated")
        return ""
    tool_name = data.get("tool_name") or ""
    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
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
    try:
        mtime = os.stat(path).st_mtime
    except Exception as _error:
        _diagnostic('wheel_gate', 'hook', _error)
        # no gate armed: block the session's first new file once
        if tool_name == "ExitPlanMode" or os.environ.get("GENIE_WHEEL_FIRST") == "0" \
                or fresh(seen_path(session_id)) or research_off():
            glog("not_gated", session_id, tool_name)
            return ""
        mark_seen(session_id)
        if not fresh(seen_path(session_id)):
            glog("not_gated", session_id, tool_name)
            return ""  # cannot remember the block -> do not block
        out = deny(REASON_FIRST.format(lookup=lookup_instruction()) + _advisor_note())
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
    out = deny(REASON.format(lookup=lookup_instruction()) + _advisor_note())
    glog("deny", session_id, tool_name)
    return out


def deny(reason):
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}, ensure_ascii=False)


def main():
    try:
        out = hook(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception as _error:
        _diagnostic('wheel_gate', 'main', _error)
        glog("not_gated")
        out = ""  # fail open
    if out:
        sys.stdout.write(out)


if __name__ == "__main__":
    main()
