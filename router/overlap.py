#!/usr/bin/env python3
import glob
import json
import os
import re
import shutil
import sys
GENIE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlap_data.json"),
          encoding="utf-8") as _data_file:
    OVERLAP_DATA = json.load(_data_file)
CAPS = OVERLAP_DATA["caps"]
SIGNATURES = {k: re.compile(v, re.I) for k, v in OVERLAP_DATA["signatures"].items()}
RECOMMEND = OVERLAP_DATA["recommend"]
COEXIST = OVERLAP_DATA["coexist"]
NOTIFY = ("route", "done")
_EVENTS = {"guard": ("PreToolUse",), "research": None, "style": None,
           "route": ("UserPromptSubmit",), "done": ("Stop",)}
def codex_home():
    return os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
def on_claude():
    return bool(os.environ.get("CLAUDE_PLUGIN_ROOT"))
def hooks_file(home=None):
    if home:
        return os.path.join(home, "hooks.json")
    if on_claude():
        return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"),
                            "settings.json")
    return os.path.join(codex_home(), "hooks.json")
def skill_dirs():
    if on_claude():
        return [os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"),
                             "skills")]
    return [os.path.expanduser("~/.agents/skills"), os.path.join(codex_home(), "skills")]
def _is_genie(path):
    try:
        return os.path.realpath(path).startswith(os.path.realpath(GENIE_DIR) + os.sep)
    except Exception:
        return False
def wheel_upstream():
    repo = os.environ.get("GENIE_WHEEL_UPSTREAM") or os.path.join(
        os.path.expanduser("~"), "dev", "wheel")  # same default as install.sh
    return os.path.join(repo, "skills", "wheel", "SKILL.md")
def _name(text, rx):
    for seg in re.split(r"[\s/\\'\"]+", text):
        if rx.search(seg):
            return re.sub(r"\.(js|mjs|ts|py|sh)$", "", seg).lower()
    return ""
def scan(home=None, dirs=None):
    found = {c: set() for c in CAPS}
    try:
        with open(hooks_file(home), encoding="utf-8") as fh:
            cfg = json.load(fh)
        hooks = cfg.get("hooks", {})
        plugins = [k.split("@")[0] for k, v in (cfg.get("enabledPlugins") or {}).items() if v]
    except Exception:
        hooks, plugins = {}, []
    for event, entries in (hooks.items() if isinstance(hooks, dict) else ()):
        for e in entries if isinstance(entries, list) else ():
            for h in (e.get("hooks") or []) if isinstance(e, dict) else ():
                cmd = h.get("command", "") if isinstance(h, dict) else ""
                if not isinstance(cmd, str) or not cmd or GENIE_DIR in cmd or "genie" in cmd.lower():
                    continue
                for cap, rx in SIGNATURES.items():
                    if _EVENTS[cap] and event not in _EVENTS[cap]:
                        continue
                    n = _name(cmd, rx)
                    if n:
                        found[cap].add(n)
    for d in dirs if dirs is not None else skill_dirs():
        try:
            names = os.listdir(d)
        except Exception:
            continue
        for n in names:
            if n.startswith(".") or n.startswith("genie") or _is_genie(os.path.join(d, n)):
                continue
            if n.lower() == "wheel":  # a copy of Genie's own skill: duplicates() reports it
                continue
            for cap, rx in SIGNATURES.items():
                if _EVENTS[cap] is None and rx.search(n):
                    found[cap].add(n.lower())
    for n in plugins:
        if not n.startswith("genie"):
            for cap, rx in SIGNATURES.items():
                if _EVENTS[cap] is None and rx.search(n):
                    found[cap].add(n.lower())
    return {c: sorted(v) for c, v in found.items() if v}
WHEEL_REGISTRY = os.path.expanduser("~/.wheel/registry.tsv")
def wheel_skill_cli():
    return os.path.join(os.path.dirname(wheel_upstream()), "scripts", "wheel_registry.py")
def registry_cli():
    path = os.path.realpath(wheel_skill_cli())
    if not os.path.isfile(path):
        return None
    return [sys.executable, path]
def wheel_available(dirs=None, cwd=None, host=None):
    try:
        if os.path.isfile(wheel_upstream()) or registry_cli() is not None:
            return True
        scan_dirs = list(dirs if dirs is not None else skill_dirs())
        root = os.path.abspath(os.path.expanduser(cwd)) if cwd else ""
        claude_host = host == "claude" or (host is None and on_claude())
        if root:
            if claude_host:
                scan_dirs.append(os.path.join(root, ".claude", "skills"))
            else:
                scan_dirs.extend(os.path.join(root, d, "skills")
                                 for d in (".agents", ".codex"))
        for d in scan_dirs:
            if os.path.exists(os.path.join(d, "wheel")):
                return True
        claude = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        if os.path.isfile(os.path.join(claude, "commands", "wheel.md")):
            return True
        if root and claude_host and os.path.isfile(os.path.join(root, ".claude", "commands", "wheel.md")):
            return True
    except Exception:
        pass
    return False
def legacy_registries():
    claude = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return [os.path.join(claude, "wheel", "registry.tsv"),
            os.path.join(codex_home(), "wheel", "registry.tsv")]
def _same_skill(path):
    if _is_genie(path):
        return True
    ours = wheel_upstream()
    theirs = os.path.join(path, "SKILL.md")
    try:
        return os.path.isfile(ours) and os.path.isfile(theirs) and os.path.samefile(ours, theirs)
    except Exception:
        return False
def duplicates(dirs=None):
    out = []
    for d in dirs if dirs is not None else skill_dirs():
        p = os.path.join(d, "wheel")
        try:
            if os.path.isdir(p) and not _same_skill(p):
                out.append(("dup:skill:" + p,
                            "a separate copy of $wheel is installed at %s. Two copies drift "
                            "apart. Diff it against the wheel skill Genie links "
                            "(royalskynet/wheel-it), move any local-only rule into "
                            "the user's CLAUDE.md/AGENTS.md, then replace it with a symlink to "
                            "that same skill (show the exact path, wait for a yes)" % p))
        except Exception:
            pass
        cmd = os.path.join(os.path.dirname(d), "commands", "wheel.md")
        try:
            if os.path.isfile(cmd):
                out.append(("dup:command:" + cmd,
                            "a /wheel command at %s stands in for the wheel skill Genie links "
                            "(royalskynet/wheel-it). Move its local-only notes into the "
                            "user's CLAUDE.md, link %s to that skill, then remove the command "
                            "(show the exact paths, wait for a yes)" % (cmd, p)))
        except Exception:
            pass
    for r in legacy_registries():
        try:
            if os.path.isfile(r) and not (os.path.exists(WHEEL_REGISTRY)
                                          and os.path.samefile(r, WHEEL_REGISTRY)):
                out.append(("dup:registry:" + r,
                            "wheel cards are also kept in %s, so $wheel step 0 misses them. "
                            "Append its lines to %s, then replace its folder with a symlink to "
                            "~/.wheel (reversible; say what you did)" % (r, WHEEL_REGISTRY)))
        except Exception:
            pass
    return out
COMPANIONS = [tuple(row) for row in OVERLAP_DATA["companions"]]
def missing_companions(found):
    names = {n for v in found.values() for n in v}
    out = []
    for name, why, how in COMPANIONS:
        cache = glob.glob(os.path.join(codex_home(), "plugins", "cache", "*", name))
        if shutil.which(name) or any(name in n for n in names) or (cache and not on_claude()):
            continue
        out.append((name, why, how))
    return out
if __name__ == "__main__":
    print(json.dumps(scan(), indent=2))
