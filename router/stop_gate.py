#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
import gate_common
import prefs
DATA = gate_common.load_data("gate_data.json")
SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b")
URL_CHAR = r"""(?:[^\s<>()\[\]`"'“”‘’，。、！？；]|'(?!/>)(?=[\w/%~+@=]))"""
URL_RE = re.compile(r"[a-zA-Z][\w+.-]*://(?:%s|\(%s+\)|\[(?!\^)%s*\])+"
                    % (URL_CHAR, URL_CHAR, URL_CHAR))
BARE_PATH_RE = re.compile(r"[\w.~+-]*/[\w./+-]*")
PATH_LITERAL_RE = re.compile(r"[\w.~+ -]*/[\w./+ -]*")
PATH_TOKEN_RE = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)(?P<code>[^\n]*?)(?<!`)(?P=ticks)(?!`)|(?P<path>%s)"
    % BARE_PATH_RE.pattern)
SLASH_COMMAND_RE = re.compile(r"/[\w-]+")
def path_tokens(text):
    for m in PATH_TOKEN_RE.finditer(text):
        code = m.group("code")
        if code is None:
            yield m.group("path")
        elif PATH_LITERAL_RE.fullmatch(code):
            yield code
        else:
            yield from BARE_PATH_RE.findall(code)
def extract(text):
    body = URL_RE.sub(" ", text)
    shas, seen_sha = [], set()
    for m in SHA_RE.finditer(body):
        tok = m.group(0)
        if not any(c.isdigit() for c in tok):
            continue  # all-letter hex word (deadbeef, facade): prose, not a sha
        if len(tok) < 40 and tok.isdigit():
            continue  # pure digits: a number, not a sha
        if tok not in seen_sha:
            seen_sha.add(tok)
            shas.append(tok)
    paths, seen_path = [], set()
    for tok in path_tokens(body):
        if "://" in tok or tok.startswith(("www.", "ftp.")):
            continue  # URL, not a path claim
        has_trailing_slash = tok.rstrip(".").endswith("/")
        tok = tok.rstrip("/.")
        if not has_trailing_slash and SLASH_COMMAND_RE.fullmatch(tok):
            continue  # ambiguous bare /name (e.g. /goal), not evidence of a file claim
        if not (tok.startswith(("/", "~/", "./", "../")) or "." in tok):
            continue  # bare a/b with no anchor or extension: not a path claim
        if tok and tok not in seen_path:
            seen_path.add(tok)
            paths.append(tok)
    return shas, paths
def check_sha(repo, sha, *, strict=False):
    try:
        p = subprocess.run(
            ["git", "-C", repo, "cat-file", "-e", "%s^{commit}" % sha],
            capture_output=True, timeout=1 if strict else 10,
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1"))
        return p.returncode == 0
    except Exception:
        if strict:
            raise
        return False
def check_path(repo, tok):
    p = os.path.expanduser(tok)
    if not os.path.isabs(p): p = os.path.join(repo, p)
    return os.path.exists(p)
DONE_REASON = DATA["done"]["reason"]
NOCODE_EXT = (".md", ".txt", ".json", ".jsonl", ".yml", ".yaml", ".csv")
EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
NOOP_CMDS = set(DATA["done"]["noop_cmds"])
NOOP_GIT_SUBS = {"status", "diff", "log", "show", "branch", "remote"}
ID_REASON = DATA["done"]["id_reason"]
EMPH = re.compile(r"\*\*|__|\*|`")
GH_ISSUE = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)/(?:issues|pull)/(\d+)", re.I)
HASH = re.compile(r"\b[0-9a-f]{7,40}\b")
HEX_RUN = re.compile(r"[0-9a-f]{7,}")
PLACEHOLDER = re.compile(r"^(org|owner|user|username|you|your-?\w*|example|repo|myorg|foo|bar)$", re.I)
def _hexish(t):
    return any(ch in "abcdef" for ch in t)  # 1234567 is a number, not a hash
def unsupported_ids(claim, evidence):
    c, e = EMPH.sub("", claim or ""), EMPH.sub("", evidence or "")
    if not c.strip() or not e.strip(): return []
    out = []
    for m in GH_ISSUE.finditer(c):
        full, owner, repo, num = m.group(0), m.group(1), m.group(2), m.group(3)
        if PLACEHOLDER.match(owner) or PLACEHOLDER.match(repo) or full in e: continue
        if repo in e and re.search(r"(?:\"?number\"?\s*[:=]\s*|#|issues/|pull/)%s\b" % num, e): continue
        out.append(full)
    for t in dict.fromkeys(HASH.findall(c)):
        if not _hexish(t) or t in e: continue
        if any(_hexish(r) and t.startswith(r) for r in HEX_RUN.findall(e)): continue
        out.append(t)
    return out
def invented_ids(path, last_message=None):
    lines = gate_common.transcript_lines(path, attachments=True)
    evidence = "\n".join(gate_common.content_text(c) for t, c in lines if t == "user")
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
    if not text: return False
    for seg in text.replace("&&", "\n").replace("||", "\n").replace(";", "\n").replace("|", "\n").split("\n"):
        words = seg.split()
        while words and "=" in words[0] and not words[0].startswith("-"): words = words[1:]
        if not words: continue
        head = words[0].rsplit("/", 1)[-1]
        if head == "git":
            if len(words) > 1 and words[1] in NOOP_GIT_SUBS: continue
            return True
        if head in NOOP_CMDS: continue
        return True
    return False
def needs_run(path):
    lines = gate_common.transcript_lines(path)
    def typed(c):
        return isinstance(c, str) or (isinstance(c, list) and not any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in c))
    users = [i for i, (t, c) in enumerate(lines) if t == "user" and typed(c)]
    if not users: return False
    pending = False  # a code edit with no Bash after it
    for t, c in lines[users[-1] + 1:]:
        if t != "assistant" or not isinstance(c, list): continue
        for b in c:
            if not isinstance(b, dict) or b.get("type") != "tool_use": continue
            if b.get("name") == "Bash":
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                if counts_as_run(inp.get("command")): pending = False
            elif b.get("name") in EDIT_TOOLS:
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                p = inp.get("file_path") or inp.get("notebook_path") or ""
                if not str(p).lower().endswith(NOCODE_EXT):
                    pending = True  # unknown path counts as code
    return pending
def emit(data, reason):
    if gate_common.defer_write(data.get("session_id"), "done_gate", reason): return "deferred"
    json.dump(gate_common.stop_block_obj(reason), sys.stdout)
    return "deny"
BLAME_REASON = DATA["blame"]["reason"]
BLAME = re.compile(DATA["blame"]["blame"], re.I)
DONE = re.compile(DATA["blame"]["done"], re.I)
def blames(text):
    t = str(text or "")
    return bool(t) and bool(BLAME.search(t)) and not DONE.search(t)
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
LISTY = re.compile(r"^\s*(?:[-*+|]|\d+[.)])")
CHECKS = [(n, re.compile(p)) for n, p in DATA["tone"]["checks"]]
CLAUSE = re.compile(r"[，,。！？；;\n]")
DASH = re.compile(r"——|—")
CJK = re.compile(r"[一-鿿]")
def scan(text):
    body = CODE.sub("", str(text or ""))
    lines = [ln for ln in body.splitlines() if not LISTY.match(ln)]
    prose = "\n".join(lines)
    cjk = len(CJK.findall(prose))
    if cjk < 20: return []
    hits = []
    for name, rx in CHECKS:
        m = rx.search(prose)
        if m: hits.append((name, m.group(0)))
    for clause in CLAUSE.split(prose):
        if clause.count("、") >= 3:
            hits.append(("頓號連排", clause.strip()[:30]))
            break
    dashes = len(DASH.findall(prose))
    if dashes and (cjk < 300 or dashes > max(2, cjk * 2 // 1000)): hits.append(("破折號", "%d 個／%d 字" % (dashes, cjk)))
    return hits
def note(hits):
    parts = "；".join("%s「%s」" % (n, ex) for n, ex in hits[:4])
    return ("tone_gate: last reply hit AI-tone patterns: %s. Write the next reply "
            "without them (fixes in genie-humanizer); do not rewrite the last one." % parts)
GH_COMMIT = re.compile(DATA["claim"]["gh_commit"], re.I)
LIST_ITEM = re.compile(r"^\s*(?:[-+*]|\d+[.)])\s+(?=\S)")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
def urls(text):
    return dict.fromkeys(m.group().rstrip(".,;:!?") for m in URL_RE.finditer(text)
                         if m.group().lower().startswith(("http://", "https://")))
def turn_evidence(path):
    evidence = None
    for role, content in gate_common.transcript_lines(path):
        if role != "user": continue
        results = [b for b in content if isinstance(b, dict)
                   and b.get("type") == "tool_result"] if isinstance(content, list) else []
        if results:
            if evidence is not None: evidence.extend(gate_common.content_text(b.get("content")) for b in results if not b.get("is_error"))
        else: evidence = [gate_common.content_text(content)]
    return None if evidence is None else "\n".join(evidence)
def claim_feedback(data, reply):
    evidence = turn_evidence(data["transcript_path"])
    if evidence is None: return None
    shas, paths = extract(reply)
    evidence_shas, _ = extract(evidence)
    evidence_urls = urls(evidence)
    known_shas = set(evidence_shas)
    known_shas.update(m.group(1).lower() for url in evidence_urls if (m := GH_COMMIT.match(url)))
    full_shas = [sha for sha in known_shas if len(sha) == 40]
    repo = data["cwd"]
    if not os.path.isdir(repo): return None
    missing = [url for url in urls(reply) if url not in evidence_urls]
    missing.extend(sha for sha in shas if sha not in known_shas
                   and sum(full.startswith(sha) for full in full_shas) != 1
                   and not check_sha(repo, sha, strict=True))
    missing.extend(path for path in paths if not check_path(repo, path))
    if missing:
        return ("These references could not be verified: %s. Cite evidence from "
                "this turn, verify them locally, remove them, or explicitly "
                "mark them as unverified." % ", ".join(missing[:5]))
    return None
def list_item_count(lines):
    fence = ""
    indent = 0
    count = 0
    for line in lines:
        if fence:
            if not indent or not line.strip() or line.startswith(" " * indent):
                marker = FENCE.match(line[indent:])
                if marker:
                    run, rest = marker.groups()
                    if run[0] == fence[0] and len(run) >= len(fence) and not rest.strip(): fence = ""
                continue
            fence = ""  # an outdented line ends the list item and its fence
        item = LIST_ITEM.match(line)
        indent = item.end() if item else 0
        if item:
            count += 1
        line = line[indent:]
        marker = FENCE.match(line)
        if marker:
            run, info = marker.groups()
            if run[0] != "`" or "`" not in info: fence = run
    return count
def length_feedback(reply):
    lines = reply.splitlines()
    limits = [
        ("characters", len(reply), "GENIE_REPLY_MAX_CHARS"),
        ("lines", len(lines), "GENIE_REPLY_MAX_LINES"),
        ("list items", list_item_count(lines), "GENIE_REPLY_MAX_LIST_ITEMS"),
    ]
    over = []
    for unit, count, key in limits:
        value = os.environ.get(key, "")
        if value.isascii() and value.isdecimal() and 0 < int(value) < count: over.append("%d %s (limit %s)" % (count, unit, value))
    return "Shorten the reply: " + ", ".join(over) + "." if over else None

def write_done(data, reason):
    if gate_common.defer_write(data.get("session_id"), "done_gate", reason): return "", "deferred"
    return json.dumps(gate_common.stop_block_obj(reason)), "deny"
def eval_done(data):
    outcome, out = None, ""
    try:
        if data.get("stop_hook_active") or not data.get("transcript_path"): return ""
        if needs_run(data["transcript_path"]):
            out, outcome = write_done(data, DONE_REASON)
        else:
            ids = invented_ids(data["transcript_path"], data.get("last_assistant_message"))
            if ids: out, outcome = write_done(data, ID_REASON % ", ".join(ids[:5]))
    except Exception: outcome = "fail_open"
    finally: gate_common.gate_record("done", "deny" if outcome == "deny" else "not_gated", kind=outcome)
    return out
def eval_blame(data):
    outcome, out = None, ""
    try:
        if not isinstance(data, dict) or data.get("stop_hook_active"): return ""
        text = data.get("last_assistant_message")
        if text is None and data.get("transcript_path"): text = gate_common.last_assistant_text(data["transcript_path"])
        if blames(text):
            if gate_common.defer_write(data.get("session_id"), "blame_gate", BLAME_REASON): outcome = "deferred"
            else:
                out = json.dumps(gate_common.stop_block_obj(BLAME_REASON))
                outcome = "deny"
    except Exception: outcome = "fail_open"
    finally: gate_common.gate_record("blame", "deny" if outcome == "deny" else "not_gated", kind=outcome)
    return out
def eval_tone(data):
    kind = None
    try:
        if not isinstance(data, dict) or data.get("stop_hook_active"): return ""
        if prefs.block_state("humanize", prefs.load()) == "off": return ""
        text = data.get("last_assistant_message")
        if text is None and data.get("transcript_path"): text = gate_common.last_assistant_text(data["transcript_path"])
        hits = scan(text)
        if hits and gate_common.defer_write(data.get("session_id"), "tone_gate", note(hits)): kind = "deferred"
    except Exception: kind = "fail_open"
    finally: gate_common.gate_record("tone", "not_gated", kind=kind)
    return ""
def eval_claim(data):
    try:
        check_claims = os.environ.get("GENIE_CLAIM_GATE") == "1"
        if not check_claims and not any(os.environ.get("GENIE_REPLY_MAX_" + key)
                                        for key in ("CHARS", "LINES", "LIST_ITEMS")):
            return ""
        if data.get("stop_hook_active"): return ""
        reply = data.get("last_assistant_message")
        if not isinstance(reply, str) or not reply.strip(): return ""
        reasons = [length_feedback(reply)]
        if check_claims:
            try: reasons.append(claim_feedback(data, reply))
            except Exception:
                pass  # transcript or Git unavailable; keep any independent length finding
        reason = " ".join(filter(None, reasons))
        if reason: return json.dumps(gate_common.stop_block_obj("Genie claim_gate: " + reason))
    except Exception:
        pass  # fail open
    return ""
def main():
    argv = sys.argv[1:]
    only = argv[1] if argv[:1] == ["--only"] and len(argv) > 1 else None
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try: data = json.loads(raw or "{}")
    except Exception:
        for gate in ("done", "blame", "tone"):
            if only in (None, gate): gate_common.gate_record(gate, "not_gated", kind="fail_open")
        return
    evals = {"done": eval_done, "blame": eval_blame, "tone": eval_tone, "claim": eval_claim}
    chosen = (evals[only],) if only in evals else (eval_done, eval_blame, eval_tone, eval_claim)
    outs = [out for out in (fn(data) for fn in chosen) if out]
    if len(outs) > 1:
        reasons = [json.loads(out).get("reason", "") for out in outs]
        outs = [json.dumps(gate_common.stop_block_obj("\n".join(reasons)))]
    sys.stdout.write("".join(outs))
if __name__ == "__main__": main()
