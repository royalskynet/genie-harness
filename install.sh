#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CODEX="${CODEX_HOME:-$HOME/.codex}"
SKILLS="$HOME/.agents/skills"
MARK="<!-- genie-harness -->"
PY=""
for c in python3 python; do  # stock Windows has only `python`; its `python3` is a Store stub that exits non-zero
  if "$c" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "genie: Python 3 not found (tried python3, python)" >&2; exit 1; }
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) WINDOWS=1 ;; *) WINDOWS="" ;; esac
if [ -n "$WINDOWS" ]; then export PYTHONUTF8=1; fi  # else Python prints paths in the ANSI code page and dies on what it cannot encode
link_dir() {  # link_dir TARGET DEST. Git Bash copies on a plain `ln -s`: ask for a real symlink, else a junction
  if [ -z "$WINDOWS" ]; then ln -s "$1" "$2"; return; fi
  MSYS=winsymlinks:nativestrict ln -s "$1" "$2" 2>/dev/null && return 0
  cmd //c mklink //J "$(cygpath -w "$2")" "$(cygpath -w "$1")" >/dev/null
}
mkdir -p "$CODEX"
printf '%s\n' installing > "$CODEX/.genie-install-revision"
if grep -qsF genie_router.py "$CODEX/hooks.json"; then echo "genie-harness already installed -> refreshing (update mode)"; else echo "genie-harness not installed yet -> fresh install"; fi
if "$PY" -c "import numpy" 2>/dev/null; then
  [ -f "$HERE/router/model/vocab.json" ] || "$PY" "$HERE/router/setup_model.py"
  "$PY" "$HERE/router/test_router.py" >/dev/null && echo "router self-check: PASS"
else
  echo "numpy not found: Genie still works, but intent routing uses keywords only." >&2
  echo "For better routing, install it for this Python with: python3 -m pip install --user numpy" >&2
  echo "If pip reports externally-managed-environment (for example, Homebrew Python), use:" >&2
  echo "  python3 -m pip install --user --break-system-packages numpy" >&2
  echo "Then run this installer again to download the router model." >&2
fi
mkdir -p "$SKILLS" "$CODEX"
wheel_upstream() {
  local name="$1" dir="${GENIE_WHEEL_UPSTREAM:-$HOME/dev/wheel}"
  [ "$name" = wheel ] || return 1
  [ -f "$dir/skills/wheel/SKILL.md" ] || return 1
  echo "$dir/skills/wheel"
}
SKILL_DIRS=("$HERE"/skills/*)
[ -e "$HERE/skills/wheel" ] || SKILL_DIRS+=("$HERE/skills/wheel")
is_genie_link() {
  local dest="$1" name="$2" target
  [ -L "$dest" ] || return 1
  target="$(readlink "$dest")"
  case "$target" in
    */genie-harness/skills/"$name") return 0 ;;
    *) return 1 ;;
  esac
}
for d in "${SKILL_DIRS[@]}"; do
  name="$(basename "$d")"
  upstream="$(wheel_upstream "$name" || true)"
  if [ -n "$upstream" ]; then
    d="$upstream"
  elif [ "$name" = wheel ] && [ ! -e "$HERE/skills/wheel" ] && [ -L "$SKILLS/wheel" ]; then
    echo "refusing to repoint $SKILLS/wheel: upstream wheel clone is missing" >&2
    exit 1
  fi
  dest="$SKILLS/$name"
  backup="$dest.bak-genie"
  if [ -L "$dest" ]; then continue; fi
  if [ -e "$dest" ] || [ -L "$dest" ]; then
    if [ -e "$backup" ] || [ -L "$backup" ]; then
      echo "cannot replace $dest: backup already exists at $backup" >&2
      exit 1
    fi
  fi
done
A="$CODEX/AGENTS.md"
if ! grep -qF "$MARK" "$A" 2>/dev/null && [ -f "$A" ] &&
   { [ -e "$A.bak-genie" ] || [ -L "$A.bak-genie" ]; }; then
  echo "cannot append to $A: backup already exists at $A.bak-genie" >&2
  exit 1
fi
for d in "${SKILL_DIRS[@]}"; do
  name="$(basename "$d")"
  upstream="$(wheel_upstream "$name" || true)"
  if [ -n "$upstream" ]; then d="$upstream"; fi
  dest="$SKILLS/$name"
  backup="$dest.bak-genie"
  if [ ! -e "$d" ] && [ ! -L "$dest" ]; then
    echo "skipping $name: upstream clone not found (set GENIE_WHEEL_UPSTREAM)" >&2
    continue
  fi
  if [ -L "$dest" ] && { [ "$(readlink "$dest")" = "$d" ] || { [ -n "$WINDOWS" ] && [ "$dest" -ef "$d" ]; }; }; then
    continue
  elif [ -L "$dest" ]; then
    if [ ! -e "$d" ]; then
      echo "refusing to link $dest -> $d: target does not exist" >&2
      exit 1
    fi
    if [ -n "$WINDOWS" ]; then rm -f "$dest" && link_dir "$d" "$dest"; else ln -sfn "$d" "$dest"; fi
  else
    if [ -e "$dest" ] || [ -L "$dest" ]; then mv "$dest" "$backup"; fi
    link_dir "$d" "$dest"
  fi
done
echo "skills linked -> $SKILLS"
"$PY" - "$HERE" "$CODEX" <<'EOF'
import hashlib, json, os, re, shlex, shutil, sys
here, codex = sys.argv[1], sys.argv[2]
if os.name == "nt": here, codex = os.path.normpath(here), os.path.normpath(codex)  # Codex keys trust on the native path
path, cfg = os.path.join(codex, "hooks.json"), os.path.join(codex, "config.toml")
PY = shlex.quote(sys.executable)
def _cmd(script):
    if os.name == "nt":  # Codex runs hooks through cmd.exe there: double quotes only, also around & and the like
        return " ".join(a if re.fullmatch(r"[\w.:\\/-]+", a) else '"%s"' % a
                        for a in (sys.executable, os.path.join(here, "router", script)))
    return "%s %s" % (PY, shlex.quote(os.path.join(here, "router", script)))
def _state_key(line):  # the key of a [hooks.state.<key>] header; Codex on Windows writes it single-quoted
    m = re.fullmatch(r"""\[hooks\.state\.(?:'([^']*)'|("(?:[^"\\]|\\.)*"))\]""", line.strip())
    if not m: return None
    if m.group(1) is not None: return m.group(1)
    try: return json.loads(m.group(2))
    except ValueError: return None
def _state_header(key):
    return "[hooks.state.%s]" % ("'%s'" % key if "\\" in key and "'" not in key else json.dumps(key))
EDIT_MATCHER = "Bash|Write|Edit|apply_patch|MultiEdit"
HOOKS = [
    ("UserPromptSubmit", None, "genie_router.py", 5),
    ("PreToolUse", EDIT_MATCHER, "guard_dangerous.py", 5),
    # wheel-first had no hook on Codex at all: only claude/hooks.json carried it
    ("PreToolUse", EDIT_MATCHER, "wheel_gate.py", 5),
    ("PreToolUse", "spawn_agent", "delegate_gate.py", 5),
]
data = {"hooks": {}}
already_installed = False
changed = False
if os.path.exists(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
# Retired Genie hook files must be dropped, or Codex runs a missing file every prompt.
RETIRED = ("prefs_hook.py", "focus_gate.py")
for _lst in data.get("hooks", {}).values():
    for _e in _lst:
        _keep = [hh for hh in _e.get("hooks", [])
                 if not any(r in hh.get("command", "") and "genie" in hh.get("command", "")
                            for r in RETIRED)]
        if len(_keep) != len(_e.get("hooks", [])):
            _e["hooks"] = _keep
            changed = True
            print("  removed retired genie hook")
# One registration entry per event and matcher, several hook objects inside it (Codex
# hooks.json schema). Match entries/hooks by script filename, not by the last
# token of the quoted command (which breaks when the checkout path has spaces).
for _event, _matcher in dict.fromkeys((h[0], h[1]) for h in HOOKS):
    _ev_hooks = [h for h in HOOKS if h[:2] == (_event, _matcher)]
    _scripts = [h[2] for h in _ev_hooks]
    _lst = data.setdefault("hooks", {}).setdefault(_event, [])
    _idx = next((i for i, e in enumerate(_lst)
                 if any(any(_s in hh.get("command", "") for _s in _scripts)
                        for hh in e.get("hooks", []))), None)
    if _idx is None:
        _entry = {"hooks": []}
        if _matcher:
            _entry["matcher"] = _matcher
        _lst.append(_entry)
        _idx = len(_lst) - 1
    else: already_installed = True
    for _, _, _s, _t in _ev_hooks:
        _c = _cmd(_s)
        _hooks = _lst[_idx].setdefault("hooks", [])
        _hidx = next((i for i, hh in enumerate(_hooks) if _s in hh.get("command", "")), None)
        if _hidx is None:
            _hooks.append({"type": "command", "command": _c, "timeout": _t})
            changed = True
            print("  added %s -> %s" % (_event, _s))
        elif _hooks[_hidx]["command"] != _c:
            _hooks[_hidx] = {"type": "command", "command": _c, "timeout": _t}
            changed = True
            print("  updated %s -> %s" % (_event, _s))
        else: print("  already present: %s" % _s)

def backup_once(filename):
    backup = filename + ".bak-genie"
    if os.path.lexists(filename) and not os.path.lexists(backup): shutil.copy2(filename, backup, follow_symlinks=False)

# Trust identities must match Codex hook_hash (codex-rs hooks/src/engine/discovery.rs).
_sections = []
for _event, _matcher, _script, _timeout in HOOKS:
    _key = "UserPromptSubmit" if _event == "UserPromptSubmit" else "PreToolUse"
    _tkey = "user_prompt_submit" if _event == "UserPromptSubmit" else "pre_tool_use"
    _lst = data["hooks"][_key]
    _idx = next((i for i, e in enumerate(_lst)
                 if any(_script in h.get("command", "") for h in e.get("hooks", []))), None)
    if _idx is None: continue
    _hooks = _lst[_idx]["hooks"]
    _hidx = next(i for i, h in enumerate(_hooks) if _script in h.get("command", ""))
    ident = {"event_name": _tkey,
             "hooks": [{"type": "command", "command": _hooks[_hidx]["command"],
                        "timeout": _timeout, "async": False}]}
    _m = _lst[_idx].get("matcher")
    if _m is not None:
        ident["matcher"] = _m
    digest = "sha256:" + hashlib.sha256(
        json.dumps(ident, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    _sections.append(("%s:%s:%d:%d" % (path, _tkey, _idx, _hidx), digest))
old = open(cfg, encoding="utf-8").read() if os.path.exists(cfg) else ""
new_lines = list(old.splitlines())
for key, digest in _sections:
    try: start = next(i for i, line in enumerate(new_lines) if _state_key(line) == key)
    except StopIteration:
        new_lines.extend([""] if new_lines and new_lines[-1].strip() else [])
        new_lines.extend([_state_header(key), 'trusted_hash = "%s"' % digest])
    else:
        end = next((i for i in range(start + 1, len(new_lines))
                    if new_lines[i].lstrip().startswith("[")
                    and new_lines[i].rstrip().endswith("]")), len(new_lines))
        hash_line = next((i for i in range(start + 1, end)
                          if re.match(r"^\s*trusted_hash\s*=", new_lines[i])), None)
        if hash_line is None: new_lines.insert(end, 'trusted_hash = "%s"' % digest)
        elif re.fullmatch(r'\s*trusted_hash\s*=\s*"%s"\s*' % re.escape(digest),
                          new_lines[hash_line]) is None:
            indent = re.match(r"^\s*", new_lines[hash_line]).group(0)
            new_lines[hash_line] = indent + 'trusted_hash = "%s"' % digest
new = "\n".join(new_lines) + ("\n" if old.endswith("\n") or new_lines else "")
hook_text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
hook_changed = changed and hook_text != (open(path, encoding="utf-8").read() if os.path.exists(path) else "")
config_changed = new != old
for filename, will_change in ((path, hook_changed), (cfg, config_changed)):
    backup = filename + ".bak-genie"
    if will_change and not already_installed and os.path.lexists(filename) and os.path.lexists(backup): raise SystemExit("cannot update %s: backup already exists at %s" % (filename, backup))
if hook_changed:
    backup_once(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(hook_text)
    print("hook updated ->", path)
else: print("hook already current")
if config_changed:
    backup_once(cfg)
    with open(cfg, "w", encoding="utf-8") as f:
        f.write(new)
    print("hook trust updated ->", cfg)
else: print("hook trust already current")

EOF
"$PY" "$HERE/router/agents_block.py" "$A" "$HERE/AGENTS.md"
PY="$(command -v "$PY")"
_GUARD="$("$PY" -c 'import os,sys; print(os.path.join(sys.argv[1],"router","guard_dangerous.py"))' "$HERE")"
_ROUTER="$("$PY" -c 'import os,sys; print(os.path.join(sys.argv[1],"router","genie_router.py"))' "$HERE")"
SMOKE_TMP="$(mktemp -d)"
export GENIE_STATE_DIR="$SMOKE_TMP/state" GENIE_LOG=0 GENIE_ROUTE_EXT=0 GENIE_GATE_LOG=0 GENIE_DIAGNOSTICS=0
if [ -f "$_GUARD" ]; then
  echo '{"tool_name":"Bash","tool_input":{"command":"rm -rf /"}}' \
    | GENIE_PREFS="$SMOKE_TMP/guard-prefs.json" "$PY" "$_GUARD" \
    | grep -q '"permissionDecision": "deny"' \
    && echo "guard smoke test: PASS" \
    || { echo "guard smoke test: FAILED"; exit 1; }
fi
if [ -f "$_ROUTER" ]; then
  echo '{"prompt":"幫我把專案跑起來"}' \
    | GENIE_PREFS="$SMOKE_TMP/router-prefs.json" "$PY" "$_ROUTER" \
    | grep -q "genie: intent=" \
    && echo "router smoke test: PASS" \
    || { echo "router smoke test: FAILED"; exit 1; }
fi
if [ -f "$_ROUTER" ]; then
  echo '{"prompt":"什麼是 hook"}' \
    | GENIE_PREFS="$SMOKE_TMP/explain-prefs.json" "$PY" "$_ROUTER" \
    | grep -q "genie-explain" \
    && echo "prefs smoke test: PASS" \
    || { echo "prefs smoke test: FAILED"; exit 1; }
fi
"$PY" "$HERE/router/overlap.py" 2>/dev/null | "$PY" -c '
import json, sys
found = json.load(sys.stdin)
for job, tools in sorted(found.items()):
    print("overlap: %s also done by %s -> Genie will ask you who owns it" % (job, ", ".join(tools)))
' 2>/dev/null || true
echo "done. first codex prompt: Genie introduces itself and asks your level."
echo "done. try:  codex 'React 還是 Vue 比較好'"
if [ -d "$HERE/.git" ]; then git -C "$HERE" rev-parse HEAD > "$CODEX/.genie-install-revision"; fi
