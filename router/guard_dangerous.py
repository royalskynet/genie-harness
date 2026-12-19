#!/usr/bin/env python3
"""Genie Guard — Codex `PreToolUse` hard gate for catastrophic commands.

Why this exists: Genie's `risky_action` intent is a 7-way cosine classifier. It is
good enough to make the model *say* "this cannot be undone". It is nowhere near
good enough to be the thing that actually stops `rm -rf ~`. Published work on
bypassing LLM guardrails reports evasion success rates up to 100% against
classifier-style defences, and the worst-case recall of a 7-way centroid
classifier on unseen phrasing is simply unknown. So the intent tag stays a hint
and this script becomes the gate.

Two tiers, because `PreToolUse` supports both:

  DENY  -> `permissionDecision: "deny"` with a plain-language reason.
  WARN  -> `additionalContext` only. The call proceeds, but the model is told the
           command is heavier than it looks. This is what keeps the gate honest
           about its own limits: some things are genuinely ambiguous, and
           guessing wrong either way is worse than saying so.

  DENY is for catastrophe: self-destruction, lost history, lost data, leaked
  credentials, invisible published artifacts, privilege escalation.
  WARN is for "this might be fine, or might be the end of your project".

  Reading is not denied. Printing a credential's *value* is (`secret-readout`):
  once it is on stdout it is in the transcript, and the transcript is sent to the
  model provider. `cut -d= -f1 .env` and `test -n "$X"` stay allowed.

Deliberately allowed: ordinary destructive-but-recoverable work
(`rm -rf node_modules`, `rm -rf dist`, `git reset --hard` on a feature branch).
Over-blocking a beginner's normal work is its own failure mode.

Known gap, on purpose: `rm -rf ~/Documents` is WARN-tier, not denied. There is
no reliable way to tell a project checkout from personal data, and inventing a
fuzzy heuristic would block real work. Codex's own sandbox mode and approval
policy are the boundary here; this complements them, it does not replace them.

Known gap, narrowed but not closed: variable indirection. `_resolve_local_vars`
expands literal `NAME=VALUE` assignments (command start or after `;`/`&&`/
newline, optional `export`) before matching, so `X=/; rm -rf $X` is caught.
It is still not a shell parser: pipes, subshells and arithmetic are untouched,
expanded text is never re-expanded, and a name assigned two different values is
left alone. The literal, hardcoded forms (`$HOME`, `${HOME}`, `~`) are still
recognized directly.

Failure policy: fail OPEN. Any internal error allows the call, because a guard
that breaks your terminal is worse than one that misses a phrase.

Escape hatch: GENIE_ALLOW_DANGEROUS=1 skips every rule.

Handoff: Genie is not a security suite. If the user picked another command guard
(`!owner guard=<tool>`) and that tool is a PreToolUse hook in Codex right now,
this gate stands down. Both conditions are required, so a prefs file alone can
never leave the machine unguarded, and uninstalling the other tool brings this
gate back on its own.
"""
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

# --- rule data -------------------------------------------------------------
# Regexes are applied to the command with quoted string literals blanked out, so
# prose that merely mentions a scary word ("echo 'how do I wipe the disk?'")
# cannot trip the gate. The patterns and user-facing remediation text are data,
# not control flow, so they live in guard_rules.json.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard_rules.json"),
          encoding="utf-8") as _rules_file:
    RULES = json.load(_rules_file)

BASH_DENY = [tuple(row) for row in RULES["bash_deny"]]

# --- target-dependent deny predicates ---------------------------------------
# The danger is the *path*, not the verb. guard_rules.json names one of these
# predicates for each command pattern.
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

# --- write-target rules (apply_patch / Write / Edit file_path) ---------------
PATH_DENY = [tuple(row) for row in RULES["path_deny"]]

# Content scan (premortem A1): the easiest way past a `command`-only gate is to
# write a script and then run it. So writes to anything script-shaped get their
# body scanned too. Narrower rule set than the command gate on purpose --
# `rm -rf build` in a Makefile clean target is normal work.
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

# Rules whose target is *inside* a string literal (SQL statements, Python string
# args) must read the quotes-stripped variant. Everything else reads the
# quotes-blanked variant so prose mentioning a scary word cannot trip the gate.
LITERAL_RULES = frozenset((
    "drop-database", "drop-table", "truncate-table",
    "python-rmtree-root", "os-remove-device",
))
SQL_OR_QUOTE = re.compile(r"'[^']*'|\"[^\"]*\"")


def _blank_quotes(cmd):
    """Replace quoted literals with spaces so prose can't trip a rule.

    Exception: a quoted literal with no whitespace inside it (`"$HOME"`, `"~"`,
    `"/etc/passwd"`) is a path or token, not prose, so it is unquoted and kept
    live instead of blanked. Without this, `rm -rf "$HOME"` loses its target
    entirely and neither denies nor warns.
    """
    def repl(m):
        inner = m.group(0)[1:-1]
        # `'curl|sh'` has no space but is not a path: quoted, `|;&<>` are plain text
        if inner and not re.search(r"[\s|;&<>`]", inner):
            return inner
        return " " * len(m.group(0))
    return SQL_OR_QUOTE.sub(repl, cmd)


def _strip_comments(cmd):
    """Drop shell comments: `#` at a word start, outside quotes, to end of line.
    A `#` inside a quoted message (`'see #47'`) used to cut the line there,
    which unbalanced every later quote and let quoted prose run as live text."""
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


# Interpreters that run a quoted string as code (`sh -c "..."`, `eval "..."`,
# `python -c "..."`). Their payload sits inside quotes that `_blank_quotes`
# would otherwise erase as prose -- so it has to be inspected before blanking.
WRAPPER_RE = re.compile(
    r"\b(?:(?:bash|sh|zsh|ksh|dash|ash)\s+(?:-\S+\s+)*-c"
    r"|eval"
    r"|(?:python[23]?|node|ruby|perl)\s+(?:-\S+\s+)*-[ce])\s*",
    re.IGNORECASE)


def _wrapped_scripts(cmd):
    """Return the quoted payload of any indirect-execution wrapper in `cmd`."""
    out = []
    for m in WRAPPER_RE.finditer(cmd):
        rest = cmd[m.end():]
        qm = re.match(r"(['\"])(.*?)(?<!\\)\1", rest, re.DOTALL)
        if qm:
            out.append(qm.group(2))
    return out


# Heredoc body as data: `python3 - <<'PY'` text that only mentions a command
# should not trip the rules. A body fed to a shell (`bash <<EOF`) stays live.
HEREDOC_RE = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
SHELL_FEED_RE = re.compile(r"(?:^|[\s|;&(])(?:(?:ba|z|k|da|a|fi)?sh|eval|source|\.)\s+(?:-\S+\s+)*(?:-\s+)?$")


def _blank_heredocs(cmd):
    """Blank the body of every heredoc whose command is not a shell.

    ponytail: one heredoc per opener line; a Python body that calls
    os.system("git clean -fdx") is no longer seen by the command rules (the
    literal rules still read the raw text). Upgrade by parsing the body per
    interpreter if that gap matters.
    """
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
    """Strip non-path tokens from a captured argument tail.

    `chmod -R 777 /` captures "-R 777 /"; only the path is interesting, so drop
    flags, octal modes and symbolic mode specs.
    """
    junk = re.compile(r"^-|[0-7]{3,4}$|^(?:[ugoa]*[+=-])+$")
    toks = [t for t in s.strip().strip("'\"").split() if not junk.match(t)]
    return " ".join(toks)


# Literal `NAME=VALUE` assignments: command start, or after `;`/`&&`/newline,
# optional `export` prefix. This exists so `X=/; rm -rf $X` is seen as what it
# is. Not a shell parser: pipes, subshells and arithmetic are untouched.
ASSIGN_RE = re.compile(
    r"(?:^|[;&\n])\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|[^\s;&|]+)"
)


def _resolve_local_vars(cmd):
    """Expand literal `NAME=VALUE` assignments so `$NAME` can be matched.

    Only assignments at the command start or after `;`/`&&`/newline count, the
    value is taken literally (quotes stripped), and only `$NAME`/`${NAME}`
    occurrences *after* the assignment are replaced. A name assigned two
    different values is left alone -- guessing which one the shell would use is
    how false denies happen.
    """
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
    # Backward order: each replacement only rewrites text at or after its own
    # assignment, so earlier assignments' positions stay valid.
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
    """-> list of (severity, rule, reason). severity in {'deny','warn'}."""
    if not cmd or not isinstance(cmd, str):
        return []
    hits = []
    stripped = _strip_comments(cmd)
    stripped = _resolve_local_vars(stripped)

    # Indirect execution (`sh -c "..."`, `eval "..."`, `python -c "..."`) hides
    # its payload inside quotes that the prose-safe blanking below is designed
    # to erase. Inspect the unwrapped payload first; a bounded depth stops
    # pathological self-nesting from recursing forever.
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

    # Printing a secret is its own catastrophe, and it is a function of the
    # command rather than of a keyword, so it lives next to the tables above
    # rather than inside one of them.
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

    # warn tier: only when nothing was denied. Kept narrow on purpose -- a warn on
    # every `rm -rf node_modules` would train the user to ignore the tier.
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


# --- beginner footguns that depend on the repo's state ---------------------
# Warn only: each is fine in the right state, and a beginner cannot tell the
# states apart. `dirty` rules stay quiet on a clean tree, so the common
# `git reset --hard` on a feature branch costs nothing.
GIT_WARN = [tuple(row) for row in RULES["git_warn"]]
GIT_WARN_C = [(n, cond, re.compile(p), r) for n, cond, p, r in GIT_WARN]
SECRET_FILE = re.compile(
    r"(?:^|/)(?:\.env(?!\.(?:example|sample|template)\b)(?:\.[\w.-]+)?|[^/]+\.(?:pem|key|p12)"
    r"|id_(?:rsa|ed25519|ecdsa)|credentials(?:\.json)?|secrets?\.(?:json|ya?ml|env))$")


# --- secret-readout ----------------------------------------------------------
# A credential's *value* is the one thing this gate cannot let through quietly:
# once it is printed it is in the transcript, and the transcript goes to the
# model provider and stays in the user's scrollback. `rm -rf /` is a disaster you
# can undo by not running it; this one is done the moment it prints.
#
# Reading is still allowed. Only the value is denied: `cut -d= -f1 .env`,
# `grep -c`, `wc -l` and `test -f` hand over a name or a number, which is exactly
# what you need to answer "is this set?" without handing over the secret.
SECRET_READOUT_REASON = (
    "The value would be copied into this conversation and sent to the model provider. "
    "改做：只看變數名用 `cut -d= -f1 .env`；確認有沒有設用 `test -n \"$X\" && echo set`。"
)
# Commands whose whole job is to put a file's bytes on stdout.
READER_RE = re.compile(r"\b(?:cat|less|more|head|tail|bat|nl|strings|xxd|od)\b([^|;&]*)")
# `printenv`/`env`/`set` with no argument dump every variable in the environment.
ENV_DUMP_RE = re.compile(r"\s*(?:printenv|env|set)\s*")
# `$NAME` / `${NAME}` in an echo/printf argument.
VAR_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
# A variable whose *name* says it holds a credential.
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD", re.IGNORECASE)


def _is_secret_path(tok):
    """True when an argument names a credential file. `SECRET_FILE` is the one
    definition of "looks like a secret file" in this file -- reused, not copied."""
    return bool(SECRET_FILE.search(tok.strip().strip("\"'")))


def inspect_secret_readout(cmd):
    """-> [] or [("deny", "secret-readout", reason)] for a command that would
    print a credential's value.

    Three shapes, all of them a deliberate move rather than an accident:
    a file reader aimed at a secret file, a whole-environment dump, or an
    echo/printf interpolating a variable named like a credential.
    """
    if not cmd or not isinstance(cmd, str):
        return []
    live = _blank_quotes(_strip_comments(cmd))
    deny = [("deny", "secret-readout", SECRET_READOUT_REASON)]

    for m in READER_RE.finditer(live):
        if any(_is_secret_path(tok) for tok in m.group(1).split()):
            return deny
    # Bare `printenv`/`env`/`set` is the whole environment, keys included --
    # also as the head of a pipeline (`env | grep TOKEN`). With arguments, `env`
    # runs a command and `set` sets shell options (`gh secret set API_KEY`,
    # `env API_KEY=x node app` print nothing), so only `printenv NAME` -- whose
    # arguments are names to print -- is a lookup worth denying.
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
    """The `Read` tool only ever gets the value-leak rule.

    The write-target rules below are about *writing* into a system or credential
    file, which is a different mistake from reading one, and applying them to
    `Read` would block ordinary debugging. So: does the filename look like a
    secret file, and nothing else.
    """
    if not path or not isinstance(path, str):
        return []
    base = os.path.basename(os.path.expanduser(path.strip()))
    if _is_secret_path(base):
        return [("deny", "secret-readout", SECRET_READOUT_REASON)]
    return []


def _git_changes(cwd):
    """-> changed/untracked paths git would see, or None when unknown."""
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
    """State-aware warn tier. Runs `git status` only when a rule's text matched."""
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
    """Scan the body of a script-shaped write for catastrophic commands.

    Returns [] unless `path` is script-shaped. A `# genie-guard: allow` comment
    on the offending line suppresses it -- a deliberately narrow opt-out, for
    the script that genuinely has to `sudo` or `rm -rf` a build directory.
    """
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
    # ensure_ascii=False plus an explicit utf-8 write: the deny reason carries
    # its `改做：` line, and json.dump's default escaping would ship it as
    # \\uXXXX -- unreadable to the person the message is for.
    text = json.dumps(payload, ensure_ascii=False)
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:
        sys.stdout.write(text)
    else:
        buf.write(text.encode("utf-8"))


def _handed_off():
    """True when the user gave this job to another installed command guard.

    Two gates, both required: the user chose it (`!owner guard=<tool>`), and that
    tool is a PreToolUse hook in Codex right now. A prefs file alone, hostile or
    stale, can never leave the machine with no guard at all.
    """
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
    """Rule names this environment has whitelisted via `GENIE_GUARD_ALLOW`.

    Why per-rule and not just `GENIE_ALLOW_DANGEROUS=1`: an unattended bot that
    legitimately maintains its own launchd jobs needs exactly one rule to stand
    down, and turning off all 60-odd of them to get it is the worse trade. Comma
    separated, rule names as they appear in the tables above.
    """
    raw = os.environ.get("GENIE_GUARD_ALLOW", "")
    return {n.strip() for n in raw.split(",") if n.strip()}


def _log_bypass(what):
    # Premortem A7: a bypass that leaves no trace gets discovered months later,
    # by which point nobody remembers turning it on. Make it loud.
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
            # A read has no write target, so the write-path rules below are the
            # wrong instrument for it. Only the value-leak rule applies.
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
