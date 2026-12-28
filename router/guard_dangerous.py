#!/usr/bin/env python3
import json
try:
    from gate_common import diag_record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass
import os
import re
import stat
import sys
import gate_common
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard_rules.json"),
          encoding="utf-8") as _rules_file:
    RULES = json.load(_rules_file)
BASH_DENY = [tuple(row) for row in RULES["bash_deny"]]
INLINE = RULES["inline"]
GRX = lambda key, flags=0: re.compile(INLINE[key], flags)
ROOTISH = GRX("rootish")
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
PREDICATES = {"rootish": _rootish, "always": _always, "system_dir": _system_dir, "device": _device, "chmod_system": _chmod_system, "dev": _dev}
TARGET_DENY = [(n, p, PREDICATES[k], r) for n, p, k, r in RULES["target_deny"]]
TARGET_WARN = [tuple(row) for row in RULES["target_warn"]]
PATH_DENY = [tuple(row) for row in RULES["path_deny"]]
SCRIPT_PATH = GRX("script_path", re.IGNORECASE)
CONTENT_RULE_NAMES = frozenset(INLINE["content_rule_names"])
CONTENT_ALLOW = re.compile(r"genie-guard:\s*allow")
CONTENT_KEYS = ("content", "new_string", "new_str", "text", "patch", "input", "body", "script")
PATH_WARN = [tuple(row) for row in RULES["path_warn"]]
LITERAL_RULES = frozenset(INLINE["literal_rules"])
SQL_OR_QUOTE = GRX("sql_or_quote")
def _blank_quotes(cmd):
    def repl(m):
        inner = m.group(0)[1:-1]
        if inner and not re.search(r"[\s|;&<>`]", inner): return inner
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
            if ch == quote: quote = None
        elif ch in "'\"": quote = ch
        elif ch == "#" and (i == 0 or cmd[i - 1].isspace()):
            skip = True
            continue
        out.append(ch)
    return "".join(out)
WRAPPER_RE = GRX("wrapper", re.IGNORECASE)
def _wrapped_scripts(cmd):
    out = []
    for m in WRAPPER_RE.finditer(cmd):
        rest = cmd[m.end():]
        qm = re.match(r"(['\"])(.*?)(?<!\\)\1", rest, re.DOTALL)
        if qm: out.append(qm.group(2))
    return out
HEREDOC_RE = GRX("heredoc")
SHELL_FEED_RE = GRX("shell_feed")
def _blank_heredocs(cmd):
    lines = cmd.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = HEREDOC_RE.search(line)
        i += 1
        if not m: continue
        feeds_shell = bool(SHELL_FEED_RE.search(line[:m.start()]))
        tag, strip_tabs = m.group(3), m.group(1) == "-"
        while i < len(lines):
            body = lines[i]
            end = (body.lstrip("\t") if strip_tabs else body) == tag
            out.append(body if (end or feeds_shell) else " " * len(body))
            i += 1
            if end: break
    return "\n".join(out)
# SQL rules need quoted text, so they used to read heredoc bodies too. A body that only becomes file text
# is data; a body an interpreter reads is code, but `|` glued to a keyword there is a regex alternation.
SQL_ALTERNATION = re.compile(r"\|(?=(?:TRUNCATE|DROP)\b)", re.IGNORECASE)
# zsh glob alternation: the `|` in *.(js|sh) is not a pipe.
GLOB_ALT_RE = re.compile(r"(?<=\*\.)\((?:[\w.*-]+\|)+[\w.*-]+\)")
# Quoted text handed to a read-only search is a pattern. Not when a database client is in the same command.
SEARCH_ARGS_RE = re.compile(r"((?:^|[;&|\n])\s*(?:[ef]?grep|rg)\b)((?:'[^'\n]*'|\"(?:[^\"$`\\\n]|\\[^\"\n])*\"|[^;&|\n'\"$`(){}<>\\])*)")
DB_CLIENT_RE = re.compile(r"\b(?:mysql|mysqldump|psql|sqlite3?|mariadb|sqlcmd|pgcli|mycli|duckdb|clickhouse)\b", re.IGNORECASE)
# `cat > file <<TAG`: the body becomes file text, so names in it are not arguments of that cat.
CAT_SINK_RE = re.compile(r"(?:^|[;&|]\s*)cat\s*>>?\s*(?:\"[^\"`]*\"|'[^']*'|[^\s'\"|;&<>()`]+)\s*$")
def _mask_search(cmd):
    if DB_CLIENT_RE.search(cmd): return cmd
    def repl(m):
        return m.group(1) + re.sub(r"[|;&]", "_", m.group(2))
    return SEARCH_ARGS_RE.sub(repl, cmd)
CODE_FEED_RE = re.compile(r"\b(?:python[23]?|node|ruby|perl)\b[^|;&]*$")
SINK_TO_FILE_RE = re.compile(r"^\s*(?:cat\s*>>?\s*|tee\s+(?:-a\s+)?)(['\"]?)([^\s'\"|;&<>$`*?]+)\1\s*$")
SINK_FILE_FIRST_RE = re.compile(r"^\s*>>?\s*(['\"]?)([^\s'\"|;&<>$`*?]+)\1\s*$")
PROSE_FILE_RE = re.compile(r"[^.]\.(?:md|markdown|rst|txt|log|csv|tsv)$", re.IGNORECASE)
# Allowlist, not a list of ways to run a file: npm, make, git hooks, globs and $(...) can all run it indirectly.
INERT_RE = re.compile(r"^\s*(?:(?:cd|ls|cat|head|tail|wc|echo|printf|true|test|mkdir|pwd|stat|cmp|diff|grep)\b[^$`<>*?\[{\\]*)?$")
def _sink_target(line, m):
    before, after = line[:m.start()], line[m.end():]
    hit = SINK_TO_FILE_RE.match(before) if not after.strip() else None
    if hit is None and before.strip() == "cat": hit = SINK_FILE_FIRST_RE.match(after)
    return hit.group(2) if hit else None
def _sql_text(cmd):
    lines = cmd.split("\n")
    parts, i = [], 0          # [text, sink path or None]
    while i < len(lines):
        line = lines[i]
        parts.append([line, None])
        m = HEREDOC_RE.search(line)
        i += 1
        if not m: continue
        target = _sink_target(line, m) if m.group(2) else None  # unquoted tag: the shell runs $(...) in the body
        ext = os.path.basename(target) if target else ""
        if not PROSE_FILE_RE.search(ext): target = None  # .mjs, .sql, Makefile, package.json: a later call can run it
        is_code = ext.endswith((".py", ".rb", ".pl")) or bool(CODE_FEED_RE.search(line[:m.start()]))
        body = []
        while i < len(lines) and (lines[i].lstrip("\t") if m.group(1) == "-" else lines[i]) != m.group(3):
            body.append(lines[i])
            i += 1
        i += 1                # the closing tag is not a command
        text = "\n".join(body)
        parts.append([SQL_ALTERNATION.sub("_", text) if is_code else text, target])
    skip = {k for n, (_, target) in enumerate(parts) if target for k in (n - 1, n)}
    rest = "\n".join(t for k, (t, _) in enumerate(parts) if k not in skip)
    if all(INERT_RE.match(seg) for seg in re.split(r"[;&|\n]", rest)): parts = [p for p in parts if p[1] is None]
    return "\n".join(t for t, _ in parts)
def _clean_path(s):
    junk = re.compile(r"^-|[0-7]{3,4}$|^(?:[ugoa]*[+=-])+$")
    toks = [t for t in s.strip().strip("'\"").split() if not junk.match(t)]
    return " ".join(toks)
ASSIGN_RE = GRX("assign")
def _resolve_local_vars(cmd):
    found = []
    values = {}
    for m in ASSIGN_RE.finditer(cmd):
        name, raw = m.group(1), m.group(2)
        if raw[0] == raw[-1] and raw[0] in "\"'": raw = raw[1:-1]
        found.append((name, raw, m.end()))
        values.setdefault(name, set()).add(raw)
    ambiguous = {n for n, vs in values.items() if len(vs) > 1}
    out = cmd
    for name, value, end in sorted(found, key=lambda a: -a[2]):
        if name in ambiguous: continue
        tail = re.sub(r"\$\{%s\}|\$%s\b" % (re.escape(name), re.escape(name)), lambda _: value, out[end:])
        out = out[:end] + tail
    return out
BASH_DENY_C = [(n, re.compile(p, re.IGNORECASE), r) for n, p, r in BASH_DENY]
TARGET_DENY_C = [(n, re.compile(p, re.IGNORECASE), pred, r) for n, p, pred, r in TARGET_DENY]
TARGET_WARN_C = [(n, re.compile(p, re.IGNORECASE), r) for n, p, r in TARGET_WARN]
PATH_DENY_C = [(n, re.compile(p), r) for n, p, r in PATH_DENY]
PATH_WARN_C = [(n, re.compile(p), r) for n, p, r in PATH_WARN]
def inspect_command(cmd, _depth=0, skip=()):
    if not cmd or not isinstance(cmd, str): return []
    hits = []
    stripped = _strip_comments(cmd)
    stripped = _resolve_local_vars(stripped)
    if _depth < 4:
        for inner in _wrapped_scripts(stripped): hits.extend(inspect_command(inner, _depth + 1, skip))
    if any(h[0] == "deny" for h in hits): return [h for h in hits if h[0] == "deny"][:1]
    live = _blank_quotes(_blank_heredocs(stripped))  # prose-safe: literals become spaces
    live = GLOB_ALT_RE.sub(lambda m: m.group(0).replace("|", "_"), live)
    sql_live = re.sub(r"[\"']", "", _sql_text(_mask_search(stripped)))  # literals rules need the statement text
    for name, rx, reason in BASH_DENY_C:
        if name in skip: continue
        hay = sql_live if name in LITERAL_RULES else live
        if rx.search(hay): hits.append(("deny", name, reason))
    if any(h[0] == "deny" for h in hits): return [h for h in hits if h[0] == "deny"]
    hits = inspect_secret_readout(stripped)
    if hits: return hits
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
        if not m: continue
        try: path = _clean_path(m.group(1))
        except Exception as _error:
            _diagnostic('guard_dangerous', 'inspect_command', _error)
            path = ""
        if name == "rm-home-tree" and not re.match(r"^(?:~/|/home/)[^\s]", path): continue
        hits.append(("warn", name, reason))
        break
    return hits
GIT_WARN = [tuple(row) for row in RULES["git_warn"]]
GIT_WARN_C = [(n, cond, re.compile(p), r) for n, cond, p, r in GIT_WARN]
SECRET_FILE = GRX("secret_file")
SECRET_READOUT_REASON = INLINE["secret_readout_reason"]
READER_RE = GRX("reader")
ENV_DUMP_RE = GRX("env_dump")
VAR_REF = GRX("var_ref")
SECRET_NAME = GRX("secret_name", re.IGNORECASE)
def _is_secret_path(tok):
    return bool(SECRET_FILE.search(tok.strip().strip("\"'")))
def _split_cat_heredocs(cmd):
    lines = cmd.split("\n")
    outer, bodies, i = [], [], 0
    while i < len(lines):
        line = lines[i]
        m = HEREDOC_RE.search(line)
        if not m or not CAT_SINK_RE.search(line[:m.start()]) or line[m.end():].strip():
            outer.append(line)
            i += 1
            continue
        tag, strip_tabs = m.group(3), m.group(1) == "-"
        end = None
        for j in range(i + 1, len(lines)):
            if (lines[j].lstrip("\t") if strip_tabs else lines[j]) == tag:
                end = j
                break
        if end is None:
            outer.append(line)
            i += 1
            continue
        outer.append(line)
        bodies.append("\n".join(lines[i + 1:end]))
        outer.append(lines[end])
        i = end + 1
    return "\n".join(outer), bodies
def inspect_secret_readout(cmd):
    if not cmd or not isinstance(cmd, str): return []
    outer, bodies = _split_cat_heredocs(cmd)
    for body in bodies:
        hits = inspect_secret_readout(body)
        if hits: return hits
    live = _blank_quotes(_strip_comments(outer))
    deny = [("deny", "secret-readout", SECRET_READOUT_REASON)]
    for m in READER_RE.finditer(live):
        if any(_is_secret_path(tok) for tok in m.group(1).split()): return deny
    if any(ENV_DUMP_RE.fullmatch(seg) for seg in re.split(r"[|;&]", live)): return deny
    for m in re.finditer(r"(?<![\w.-])printenv\b([^|;&]*)", live):
        if any(SECRET_NAME.search(a) for a in m.group(1).split()): return deny
    for m in re.finditer(r"\b(?:echo|printf)\b([^|;&]*)", live):
        if any(SECRET_NAME.search(v.group(1)) for v in VAR_REF.finditer(m.group(1))): return deny
    return []
def inspect_read_path(path):
    if not path or not isinstance(path, str): return []
    base = os.path.basename(os.path.expanduser(path.strip()))
    if _is_secret_path(base): return [("deny", "secret-readout", SECRET_READOUT_REASON)]
    return []
def _git_changes(cwd):
    import subprocess
    try:
        out = subprocess.run(["git", "-C", cwd or ".", "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True, timeout=2).stdout
    except Exception as _error:
        _diagnostic('guard_dangerous', '_git_changes', _error)
        return None
    return [l[3:].split(" -> ")[-1].strip('"') for l in out.splitlines() if len(l) > 3]
def inspect_git(cmd, cwd=None):
    if not cmd or not isinstance(cmd, str): return []
    live = _blank_quotes(_strip_comments(cmd))
    for name, cond, rx, reason in GIT_WARN_C:
        if not rx.search(live): continue
        if cond == "dirty":
            if _git_changes(cwd) == []:
                continue  # clean tree: nothing to lose; unknown state still warns
        elif cond == "secret":
            named = any(SECRET_FILE.search(t) for t in cmd.split())
            if not named and not any(SECRET_FILE.search(c) for c in _git_changes(cwd) or []): continue
        return [("warn", name, reason)]
    return []
def inspect_path(path):
    if not path or not isinstance(path, str): return []
    p = os.path.expanduser(path.strip())
    if not (os.path.isabs(p) or p.startswith(("/", "\\"))):  # on Windows "/etc/x" has no drive yet is not relative
        return []  # relative -> inside the project; not our business
    home = os.path.expanduser("~")
    forms = [p]
    if os.sep != "/": forms.append(p.replace(os.sep, "/"))  # the rules are written with "/"
    if home and os.path.normcase(p).startswith(os.path.normcase(home)):
        forms.append("~" + p[len(home):].replace(os.sep, "/"))   # so `~/.ssh/id_rsa` rules match absolute paths
    for name, rx, reason in PATH_DENY_C:
        if any(rx.match(f) for f in forms): return [("deny", name, reason)]
    for name, rx, reason in PATH_WARN_C:
        if any(rx.match(f) for f in forms): return [("warn", name, reason)]
    return []
def inspect_text(path, text):
    if not text or not isinstance(text, str) or not path: return []
    base = os.path.basename(str(path))
    if not (SCRIPT_PATH.search(base) or text.lstrip().startswith("#!")): return []
    hits = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("+"):
            line = line[1:].strip()          # apply_patch diff body
        if not line or CONTENT_ALLOW.search(line): continue
        if base.endswith((".py", ".rb", ".pl", ".js", ".mjs", ".cjs", ".ts")): line = SQL_ALTERNATION.sub("_", line)
        for severity, name, reason in inspect_command(line):
            if name in CONTENT_RULE_NAMES:
                hits.append((severity, "content:" + name, "This script would run: " + reason))
                break
        else:
            for name, rx, pred, reason in TARGET_DENY_C:
                m = rx.search(_blank_quotes(line))
                if m and pred(_clean_path(m.group(1))):
                    hits.append(("deny", "content:" + name, "This script would run: " + reason))
                    break
        if hits: return hits[:1]
    return []
def _out(payload):
    text = json.dumps(payload, ensure_ascii=False)
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None: sys.stdout.write(text)
    else: buf.write(text.encode("utf-8"))
def _handed_off():
    try:
        import prefs
        data = prefs.load()
        if not data.get("owners", {}).get("guard"): return False
        import overlap
        return bool(prefs.owner_of("guard", data, overlap.scan()))
    except Exception as _error:
        _diagnostic('guard_dangerous', '_handed_off', _error)
        return False
ADMIN_RULE = "sudo-privileged"
def _local_admin_allow():
    """Whole commands the user approved on this machine: {"sudo-privileged": ["..."]}. Any doubt means an empty list."""
    try:
        path = os.path.expanduser("~/.genie/guard-allow.json")
        if not os.path.lexists(path): return frozenset()
        # NONBLOCK: opening a FIFO must not hang the hook. No getuid (Windows): ownership is unknown, so stay empty.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, encoding="utf-8") as fh:
            st = os.fstat(fh.fileno())
            if not hasattr(os, "getuid") or st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022:
                return frozenset()
            data = json.load(fh)
        rows = data.get(ADMIN_RULE) if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, str) for r in rows): return frozenset()
        return frozenset(rows)
    except Exception as _error:
        _diagnostic('guard_dangerous', '_local_admin_allow', _error)
        return frozenset()
def _allowed_rules():
    raw = os.environ.get("GENIE_GUARD_ALLOW", "")
    return {n.strip() for n in raw.split(",") if n.strip()}
def _log_bypass(what):
    try:
        log = os.path.expanduser("~/.claude/logs/genie-guard-bypass.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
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
        if not isinstance(tool_input, dict): return
        hits = []
        if data.get("tool_name") == "Read": hits = inspect_read_path(tool_input.get("file_path"))
        else:
            command = tool_input.get("command")
            hits = inspect_command(command)
            if data.get("tool_name") == "Bash" and any(h[1] == ADMIN_RULE for h in hits) and command.strip() in _local_admin_allow():
                hits = inspect_command(command, skip=(ADMIN_RULE,))  # every other rule still judges the command
                _log_bypass("guard-allow.json bypass: rule %s" % ADMIN_RULE)
            if not hits: hits = inspect_git(tool_input.get("command"), data.get("cwd"))
            if not hits:
                for key in ("file_path", "path", "notebook_path"):
                    if tool_input.get(key):
                        hits = inspect_path(tool_input[key])
                        if hits: break
        if not hits:
            target = next((tool_input.get(k) for k in ("file_path", "path") if tool_input.get(k)), None)
            if target:
                for key in CONTENT_KEYS:
                    if tool_input.get(key):
                        hits = inspect_text(target, tool_input[key])
                        if hits: break
        allowed = _allowed_rules()
        if allowed:
            for _, name, _r in hits:
                if name in allowed:
                    _log_bypass("GENIE_GUARD_ALLOW bypass: rule %s" % name)
                    kind = "bypass"
            hits = [h for h in hits if h[1] not in allowed]
        if not hits: return
        severity, name, reason = hits[0]
        sys.stderr.write("genie-guard: %s by rule %s\n" % (severity, name))
        if severity == "deny":
            _out(gate_common.pre_deny_obj(reason))
            result = "deny"
            kind = None
        else:
            _out(gate_common.context_obj("PreToolUse", reason))
            kind = "warning"
    except Exception as _error:
        kind = "fail_open"
        _diagnostic('guard_dangerous', 'main', _error)
    finally: gate_common.gate_record("guard_dangerous", result, kind=kind)
if __name__ == "__main__": main()
