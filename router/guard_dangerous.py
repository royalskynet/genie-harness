#!/usr/bin/env python3
import json
try:
    from diagnostics import record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass
import os
import re
import sys
import gate_log
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard_rules.json"),
          encoding="utf-8") as _rules_file:
    RULES = json.load(_rules_file)
BASH_DENY = [tuple(row) for row in RULES["bash_deny"]]
ROOTISH = re.compile(r"^(?:/|/\*|~+|~/+$|~/\*|\$HOME|\$\{HOME\}|/home/[^/]+|\*|\.\.|~/\.\w*)$")
def _rootish(path):
    return bool(ROOTISH.match(path))
def _always(_path):
    return True
def _system_dir(path):
    return bool(re.match(r"^/(?:etc|System|usr|bin|sbin|private/etc|var|opt|home)(?:/|$)", path))
def _device(path):
    return bool(re.match(r"^(?:/dev/|/dev/\w|/Volumes/\w*\s*$|/System/Volumes/Data/?$)", path))
def _chmod_system(path):
    return bool(re.match(r"^/(?:etc|System|usr|bin|sbin|private/etc|var|opt)?/?$|^\s*$", path)) \
        or bool(re.match(r"^/(?:etc|System|usr|bin|sbin|private/etc|var|opt)(?:/|$)", path))
def _dev(path):
    return path.startswith("/dev/")
PREDICATES = {"rootish": _rootish, "always": _always, "system_dir": _system_dir,
              "device": _device, "chmod_system": _chmod_system, "dev": _dev}
TARGET_DENY = [(n, p, PREDICATES[k], r) for n, p, k, r in RULES["target_deny"]]
TARGET_WARN = [tuple(row) for row in RULES["target_warn"]]
PATH_DENY = [tuple(row) for row in RULES["path_deny"]]
SCRIPT_PATH = re.compile(r"(?:\.sh|\.bash|\.zsh|\.ksh|\.py|\.rb|\.pl|\.ps1|\.bat|\.cmd|\.mk|\.service|\.plist|\.fish|\.zshrc|\.bashrc|\.profile|Makefile|makefile|Dockerfile|Containerfile|GNUmakefile)$", re.IGNORECASE)
CONTENT_RULE_NAMES = frozenset((
    "force-push-protected", "delete-remote-branch", "rewrite-all-refs",
    "drop-database", "drop-table", "truncate-table", "db-reset",
    "curl-pipe-shell", "sudo-privileged", "terraform-destroy",
    "s3-remove-bucket", "cloud-delete", "filesystem-wipe",
    "launch-agent-register", "git-clean-force", "mv-root-to-devnull",
    "find-root-delete", "python-rmtree-root", "shell-history-wipe",
))
CONTENT_ALLOW = re.compile(r"genie-guard:\s*allow")
CONTENT_KEYS = ("content", "new_string", "new_str", "text", "patch", "input", "body", "script")
PATH_WARN = [tuple(row) for row in RULES["path_warn"]]
LITERAL_RULES = frozenset((
    "drop-database", "drop-table", "truncate-table",
    "python-rmtree-root", "os-remove-device",
))
SQL_OR_QUOTE = re.compile(r"'[^']*'|\"[^\"]*\"")
def _blank_quotes(cmd):
    def repl(m):
        inner = m.group(0)[1:-1]
        if inner and not re.search(r"[\s|;&<>`]", inner):
            return inner
        return " " * len(m.group(0))
    return SQL_OR_QUOTE.sub(repl, cmd)
def _strip_comments(cmd):
    out, quote, skip = [], None, False
    for i, ch in enumerate(cmd):
        if skip:
            if ch == "\n":
                skip = False
                out.append(ch)
            continue
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or cmd[i - 1].isspace()):
            skip = True
            continue
        out.append(ch)
    return "".join(out)
WRAPPER_RE = re.compile(
    r"\b(?:(?:bash|sh|zsh|ksh|dash|ash)\s+(?:-\S+\s+)*-c"
    r"|eval"
    r"|(?:python[23]?|node|ruby|perl)\s+(?:-\S+\s+)*-[ce])\s*",
    re.IGNORECASE)
def _wrapped_scripts(cmd):
    out = []
    for m in WRAPPER_RE.finditer(cmd):
        rest = cmd[m.end():]
        qm = re.match(r"(['\"])(.*?)(?<!\\)\1", rest, re.DOTALL)
        if qm:
            out.append(qm.group(2))
    return out
HEREDOC_RE = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
SHELL_FEED_RE = re.compile(r"(?:^|[\s|;&(])(?:(?:ba|z|k|da|a|fi)?sh|eval|source|\.)\s+(?:-\S+\s+)*(?:-\s+)?$")
def _blank_heredocs(cmd):
    lines = cmd.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = HEREDOC_RE.search(line)
        i += 1
        if not m:
            continue
        feeds_shell = bool(SHELL_FEED_RE.search(line[:m.start()]))
        tag, strip_tabs = m.group(3), m.group(1) == "-"
        while i < len(lines):
            body = lines[i]
            end = (body.lstrip("\t") if strip_tabs else body) == tag
            out.append(body if (end or feeds_shell) else " " * len(body))
            i += 1
            if end:
                break
    return "\n".join(out)
def _clean_path(s):
    junk = re.compile(r"^-|[0-7]{3,4}$|^(?:[ugoa]*[+=-])+$")
    toks = [t for t in s.strip().strip("'\"").split() if not junk.match(t)]
    return " ".join(toks)
ASSIGN_RE = re.compile(
    r"(?:^|[;&\n])\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|[^\s;&|]+)"
)
def _resolve_local_vars(cmd):
    found = []
    values = {}
    for m in ASSIGN_RE.finditer(cmd):
        name, raw = m.group(1), m.group(2)
        if raw[0] == raw[-1] and raw[0] in "\"'":
            raw = raw[1:-1]
        found.append((name, raw, m.end()))
        values.setdefault(name, set()).add(raw)
    ambiguous = {n for n, vs in values.items() if len(vs) > 1}
    out = cmd
    for name, value, end in sorted(found, key=lambda a: -a[2]):
        if name in ambiguous:
            continue
        tail = re.sub(r"\$\{%s\}|\$%s\b" % (re.escape(name), re.escape(name)),
                      lambda _: value, out[end:])
        out = out[:end] + tail
    return out
BASH_DENY_C = [(n, re.compile(p, re.IGNORECASE), r) for n, p, r in BASH_DENY]
TARGET_DENY_C = [(n, re.compile(p, re.IGNORECASE), pred, r) for n, p, pred, r in TARGET_DENY]
TARGET_WARN_C = [(n, re.compile(p, re.IGNORECASE), r) for n, p, r in TARGET_WARN]
PATH_DENY_C = [(n, re.compile(p), r) for n, p, r in PATH_DENY]
PATH_WARN_C = [(n, re.compile(p), r) for n, p, r in PATH_WARN]
def inspect_command(cmd, _depth=0):
    if not cmd or not isinstance(cmd, str):
        return []
    hits = []
    stripped = _strip_comments(cmd)
    stripped = _resolve_local_vars(stripped)
    if _depth < 4:
        for inner in _wrapped_scripts(stripped):
            hits.extend(inspect_command(inner, _depth + 1))
    if any(h[0] == "deny" for h in hits):
        return [h for h in hits if h[0] == "deny"][:1]
    live = _blank_quotes(_blank_heredocs(stripped))  # prose-safe: literals become spaces
    sql_live = re.sub(r"[\"']", "", stripped)  # literals rules need the statement text
    for name, rx, reason in BASH_DENY_C:
        hay = sql_live if name in LITERAL_RULES else live
        if rx.search(hay):
            hits.append(("deny", name, reason))
    if any(h[0] == "deny" for h in hits):
        return [h for h in hits if h[0] == "deny"]
    hits = inspect_secret_readout(stripped)
    if hits:
        return hits
    for name, rx, pred, reason in TARGET_DENY_C:
        for m in rx.finditer(live):
            try:
                if pred(_clean_path(m.group(1))):
                    hits.append(("deny", name, reason))
                    return hits
            except Exception as _error:
                _diagnostic('guard_dangerous', 'inspect_command', _error)
                continue
    for name, rx, reason in TARGET_WARN_C:
        m = rx.search(live)
        if not m:
            continue
        try:
            path = _clean_path(m.group(1))
        except Exception as _error:
            _diagnostic('guard_dangerous', 'inspect_command', _error)
            path = ""
        if name == "rm-home-tree" and not re.match(r"^(?:~/|/home/)[^\s]", path):
            continue
        hits.append(("warn", name, reason))
        break
    return hits
GIT_WARN = [tuple(row) for row in RULES["git_warn"]]
GIT_WARN_C = [(n, cond, re.compile(p), r) for n, cond, p, r in GIT_WARN]
SECRET_FILE = re.compile(
    r"(?:^|/)(?:\.env(?!\.(?:example|sample|template)\b)(?:\.[\w.-]+)?|[^/]+\.(?:pem|key|p12)"
    r"|id_(?:rsa|ed25519|ecdsa)|credentials(?:\.json)?|secrets?\.(?:json|ya?ml|env))$")
SECRET_READOUT_REASON = (
    "The value would be copied into this conversation and sent to the model provider. "
    "改做：只看變數名用 `cut -d= -f1 .env`；確認有沒有設用 `test -n \"$X\" && echo set`。"
)
READER_RE = re.compile(r"\b(?:cat|less|more|head|tail|bat|nl|strings|xxd|od)\b([^|;&]*)")
ENV_DUMP_RE = re.compile(r"\s*(?:printenv|env|set)\s*")
VAR_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD", re.IGNORECASE)
def _is_secret_path(tok):
    return bool(SECRET_FILE.search(tok.strip().strip("\"'")))
def inspect_secret_readout(cmd):
    if not cmd or not isinstance(cmd, str):
        return []
    live = _blank_quotes(_strip_comments(cmd))
    deny = [("deny", "secret-readout", SECRET_READOUT_REASON)]
    for m in READER_RE.finditer(live):
        if any(_is_secret_path(tok) for tok in m.group(1).split()):
            return deny
    if any(ENV_DUMP_RE.fullmatch(seg) for seg in re.split(r"[|;&]", live)):
        return deny
    for m in re.finditer(r"(?<![\w.-])printenv\b([^|;&]*)", live):
        if any(SECRET_NAME.search(a) for a in m.group(1).split()):
            return deny
    for m in re.finditer(r"\b(?:echo|printf)\b([^|;&]*)", live):
        if any(SECRET_NAME.search(v.group(1)) for v in VAR_REF.finditer(m.group(1))):
            return deny
    return []
def inspect_read_path(path):
    if not path or not isinstance(path, str):
        return []
    base = os.path.basename(os.path.expanduser(path.strip()))
    if _is_secret_path(base):
        return [("deny", "secret-readout", SECRET_READOUT_REASON)]
    return []
def _git_changes(cwd):
    import subprocess
    try:
        out = subprocess.run(["git", "-C", cwd or ".", "status", "--porcelain",
                              "--untracked-files=all"], capture_output=True, text=True,
                             timeout=2).stdout
    except Exception as _error:
        _diagnostic('guard_dangerous', '_git_changes', _error)
        return None
    return [l[3:].split(" -> ")[-1].strip('"') for l in out.splitlines() if len(l) > 3]
def inspect_git(cmd, cwd=None):
    if not cmd or not isinstance(cmd, str):
        return []
    live = _blank_quotes(_strip_comments(cmd))
    for name, cond, rx, reason in GIT_WARN_C:
        if not rx.search(live):
            continue
        if cond == "dirty":
            if _git_changes(cwd) == []:
                continue  # clean tree: nothing to lose; unknown state still warns
        elif cond == "secret":
            named = any(SECRET_FILE.search(t) for t in cmd.split())
            if not named and not any(SECRET_FILE.search(c) for c in _git_changes(cwd) or []):
                continue
        return [("warn", name, reason)]
    return []
def inspect_path(path):
    if not path or not isinstance(path, str):
        return []
    p = os.path.expanduser(path.strip())
    if not os.path.isabs(p):
        return []  # relative -> inside the project; not our business
    home = os.path.expanduser("~")
    forms = [p]
    if home and p.startswith(home):
        forms.append("~" + p[len(home):])   # so `~/.ssh/id_rsa` rules match absolute paths
    for name, rx, reason in PATH_DENY_C:
        if any(rx.match(f) for f in forms):
            return [("deny", name, reason)]
    for name, rx, reason in PATH_WARN_C:
        if any(rx.match(f) for f in forms):
            return [("warn", name, reason)]
    return []
def inspect_text(path, text):
    if not text or not isinstance(text, str) or not path:
        return []
    base = os.path.basename(str(path))
    if not (SCRIPT_PATH.search(base) or text.lstrip().startswith("#!")):
        return []
    hits = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("+"):
            line = line[1:].strip()          # apply_patch diff body
        if not line or CONTENT_ALLOW.search(line):
            continue
        for severity, name, reason in inspect_command(line):
            if name in CONTENT_RULE_NAMES:
                hits.append((severity, "content:" + name,
                             "This script would run: " + reason))
                break
        else:
            for name, rx, pred, reason in TARGET_DENY_C:
                m = rx.search(_blank_quotes(line))
                if m and pred(_clean_path(m.group(1))):
                    hits.append(("deny", "content:" + name,
                                 "This script would run: " + reason))
                    break
        if hits:
            return hits[:1]
    return []
def _out(payload):
    text = json.dumps(payload, ensure_ascii=False)
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:
        sys.stdout.write(text)
    else:
        buf.write(text.encode("utf-8"))
def _handed_off():
    try:
        import prefs
        data = prefs.load()
        if not data.get("owners", {}).get("guard"):
            return False
        import overlap
        return bool(prefs.owner_of("guard", data, overlap.scan()))
    except Exception as _error:
        _diagnostic('guard_dangerous', '_handed_off', _error)
        return False
def _allowed_rules():
    raw = os.environ.get("GENIE_GUARD_ALLOW", "")
    return {n.strip() for n in raw.split(",") if n.strip()}
def _log_bypass(what):
    try:
        log = os.path.expanduser("~/.claude/logs/genie-guard-bypass.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a") as fh:
            fh.write("%s\n" % what)
    except Exception as _error:
        _diagnostic('guard_dangerous', '_log_bypass', _error)
        pass
def main():
    result = "not_gated"
    kind = None
    try:
        if os.environ.get("GENIE_ALLOW_DANGEROUS") == "1":
            _log_bypass("GENIE_ALLOW_DANGEROUS=1 bypass active")
            kind = "bypass"
            return
        if _handed_off():
            kind = "handed_off"
            return
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
        tool_input = data.get("tool_input")
        if not isinstance(tool_input, dict):
            return
        hits = []
        if data.get("tool_name") == "Read":
            hits = inspect_read_path(tool_input.get("file_path"))
        else:
            hits = inspect_command(tool_input.get("command"))
            if not hits:
                hits = inspect_git(tool_input.get("command"), data.get("cwd"))
            if not hits:
                for key in ("file_path", "path", "notebook_path"):
                    if tool_input.get(key):
                        hits = inspect_path(tool_input[key])
                        if hits:
                            break
        if not hits:
            target = next((tool_input.get(k) for k in ("file_path", "path") if tool_input.get(k)), None)
            if target:
                for key in CONTENT_KEYS:
                    if tool_input.get(key):
                        hits = inspect_text(target, tool_input[key])
                        if hits:
                            break
        allowed = _allowed_rules()
        if allowed:
            for _, name, _r in hits:
                if name in allowed:
                    _log_bypass("GENIE_GUARD_ALLOW bypass: rule %s" % name)
                    kind = "bypass"
            hits = [h for h in hits if h[1] not in allowed]
        if not hits:
            return
        severity, name, reason = hits[0]
        sys.stderr.write("genie-guard: %s by rule %s\n" % (severity, name))
        if severity == "deny":
            _out({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }})
            result = "deny"
            kind = None
        else:
            _out({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": reason,
            }})
            kind = "warning"
    except Exception as _error:
        kind = "fail_open"
        _diagnostic('guard_dangerous', 'main', _error)
    finally:
        gate_log.record("guard_dangerous", result, kind=kind)
if __name__ == "__main__":
    main()
