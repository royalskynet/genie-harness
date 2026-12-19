#!/usr/bin/env python3
import json
import re
import sys
import defer
import gate_log
NOCODE_EXT = (".md", ".txt", ".json", ".jsonl", ".yml", ".yaml", ".csv")
EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
REASON = ("You changed files but ran nothing after the last change. Run it once "
          "and show the real output, or say plainly why it cannot be run.")
NOOP_CMDS = {"cd", "ls", "pwd", "echo", "printf", "date", "which", "command",
             "true", "clear", "cat", "head", "tail", "wc", "open", "mkdir",
             "touch", "tree", "file"}
NOOP_GIT_SUBS = {"status", "diff", "log", "show", "branch", "remote"}
ID_REASON = ("Your reply cites %s, which appears in no tool output or user message "
             "this session. An id can only be quoted, not derived. Run the command and "
             "quote what it returned, or remove the id. Saying plainly that something "
             "is unverified is fine.")
EMPH = re.compile(r"\*\*|__|\*|`")
GH_ISSUE = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)/(?:issues|pull)/(\d+)", re.I)
HASH = re.compile(r"\b[0-9a-f]{7,40}\b")
HEX_RUN = re.compile(r"[0-9a-f]{7,}")
PLACEHOLDER = re.compile(r"^(org|owner|user|username|you|your-?\w*|example|repo|myorg|foo|bar)$", re.I)
def _hexish(t):
    return any(ch in "abcdef" for ch in t)  # 1234567 is a number, not a hash
def unsupported_ids(claim, evidence):
    c, e = EMPH.sub("", claim or ""), EMPH.sub("", evidence or "")
    if not c.strip() or not e.strip():
        return []
    out = []
    for m in GH_ISSUE.finditer(c):
        full, owner, repo, num = m.group(0), m.group(1), m.group(2), m.group(3)
        if PLACEHOLDER.match(owner) or PLACEHOLDER.match(repo) or full in e:
            continue
        if repo in e and re.search(r"(?:\"?number\"?\s*[:=]\s*|#|issues/|pull/)%s\b" % num, e):
            continue
        out.append(full)
    for t in dict.fromkeys(HASH.findall(c)):
        if not _hexish(t) or t in e:
            continue
        if any(_hexish(r) and t.startswith(r) for r in HEX_RUN.findall(e)):
            continue
        out.append(t)
    return out
def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text(b.get("text") if b.get("type") == "text" else b.get("content"))
                         if isinstance(b, dict) else str(b) for b in content)
    return "" if content is None else str(content)
def _lines(path, attachments=False):
    lines = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                line = json.loads(raw)
            except ValueError:
                continue  # half-flushed line must not disable the gate
            if isinstance(line, dict) and isinstance(line.get("message"), dict):
                lines.append((line.get("type"), line["message"].get("content")))
            elif attachments and isinstance(line, dict) and line.get("attachment"):
                lines.append(("user", json.dumps(line["attachment"], ensure_ascii=False)))
    return lines
def invented_ids(path, last_message=None):
    lines = _lines(path, attachments=True)
    evidence = "\n".join(_text(c) for t, c in lines if t == "user")
    claim = last_message
    if claim is None:
        for t, c in reversed(lines):
            if t == "assistant" and isinstance(c, list) and any(
                    isinstance(b, dict) and b.get("type") == "text" for b in c):
                claim = "\n".join(b.get("text", "") for b in c
                                  if isinstance(b, dict) and b.get("type") == "text")
                break
    return unsupported_ids(claim or "", evidence)
def counts_as_run(command):
    text = str(command or "").strip()
    if not text:
        return False
    for seg in text.replace("&&", "\n").replace("||", "\n").replace(";", "\n").replace("|", "\n").split("\n"):
        words = seg.split()
        while words and "=" in words[0] and not words[0].startswith("-"):
            words = words[1:]
        if not words:
            continue
        head = words[0].rsplit("/", 1)[-1]
        if head == "git":
            if len(words) > 1 and words[1] in NOOP_GIT_SUBS:
                continue
            return True
        if head in NOOP_CMDS:
            continue
        return True
    return False
def needs_run(path):
    lines = _lines(path)
    def typed(c):
        return isinstance(c, str) or (isinstance(c, list) and not any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in c))
    users = [i for i, (t, c) in enumerate(lines) if t == "user" and typed(c)]
    if not users:
        return False
    pending = False  # a code edit with no Bash after it
    for t, c in lines[users[-1] + 1:]:
        if t != "assistant" or not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            if b.get("name") == "Bash":
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                if counts_as_run(inp.get("command")):
                    pending = False
            elif b.get("name") in EDIT_TOOLS:
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                p = inp.get("file_path") or inp.get("notebook_path") or ""
                if not str(p).lower().endswith(NOCODE_EXT):
                    pending = True  # unknown path counts as code
    return pending
def emit(data, reason):
    if defer.write(data.get("session_id"), "done_gate", reason):
        return "deferred"
    json.dump({"decision": "block", "reason": reason}, sys.stdout)
    return "deny"
def main():
    outcome = None
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
        if data.get("stop_hook_active") or not data.get("transcript_path"):
            return
        if needs_run(data["transcript_path"]):
            outcome = emit(data, REASON)
            return
        ids = invented_ids(data["transcript_path"], data.get("last_assistant_message"))
        if ids:
            outcome = emit(data, ID_REASON % ", ".join(ids[:5]))
    except Exception:
        outcome = "fail_open"
    finally:
        gate_log.record("done", "deny" if outcome == "deny" else "not_gated", kind=outcome)
if __name__ == "__main__":
    main()
