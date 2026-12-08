#!/usr/bin/env python3
"""Opt-in Claude Code Stop checks for cited claims and reply length."""
import json
import os
import re
import sys

import _router  # noqa: F401  (puts ../router on sys.path)
from claim_check import URL_RE, check_path, check_sha, extract
from done_gate import _lines, _text

GH_COMMIT = re.compile(r"https?://github\.com/[^/?#]+/[^/?#]+/commit/([0-9a-f]{7,40})(?=[?#]|$)",
                       re.I)
LIST_ITEM = re.compile(r"^\s*(?:[-+*]|\d+[.)])\s+(?=\S)")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def urls(text):
    return dict.fromkeys(m.group().rstrip(".,;:!?") for m in URL_RE.finditer(text)
                         if m.group().lower().startswith(("http://", "https://")))


def turn_evidence(path):
    evidence = None
    for role, content in _lines(path):
        if role != "user":
            continue
        results = [b for b in content if isinstance(b, dict)
                   and b.get("type") == "tool_result"] if isinstance(content, list) else []
        if results:
            if evidence is not None:
                evidence.extend(_text(b.get("content")) for b in results if not b.get("is_error"))
        else:
            evidence = [_text(content)]
    return None if evidence is None else "\n".join(evidence)


def claim_feedback(data, reply):
    evidence = turn_evidence(data["transcript_path"])
    if evidence is None:
        return None
    shas, paths = extract(reply)
    evidence_shas, _ = extract(evidence)
    evidence_urls = urls(evidence)
    known_shas = set(evidence_shas)
    known_shas.update(m.group(1).lower() for url in evidence_urls if (m := GH_COMMIT.match(url)))
    full_shas = [sha for sha in known_shas if len(sha) == 40]
    repo = data["cwd"]
    if not os.path.isdir(repo):
        return None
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
                    if run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                        fence = ""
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
            if run[0] != "`" or "`" not in info:
                fence = run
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
        if value.isascii() and value.isdecimal() and 0 < int(value) < count:
            over.append("%d %s (limit %s)" % (count, unit, value))
    return "Shorten the reply: " + ", ".join(over) + "." if over else None


def main():
    try:
        check_claims = os.environ.get("GENIE_CLAIM_GATE") == "1"
        if not check_claims and not any(os.environ.get("GENIE_REPLY_MAX_" + key)
                                        for key in ("CHARS", "LINES", "LIST_ITEMS")):
            return
        data = json.load(sys.stdin)
        if data.get("stop_hook_active"):
            return
        reply = data.get("last_assistant_message")
        if not isinstance(reply, str) or not reply.strip():
            return
        reasons = [length_feedback(reply)]
        if check_claims:
            try:
                reasons.append(claim_feedback(data, reply))
            except Exception:
                pass  # transcript or Git unavailable; keep any independent length finding
        reason = " ".join(filter(None, reasons))
        if reason:
            json.dump({"decision": "block", "reason": "Genie claim_gate: " + reason},
                      sys.stdout)
    except Exception:
        return  # fail open


if __name__ == "__main__":
    main()
