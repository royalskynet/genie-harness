#!/usr/bin/env python3
import json
import os
import re
import sys
import gate_common
DATA = gate_common.load_data("gate_data.json")
import time
IRREVERSIBLE = re.compile(DATA["decide"]["irreversible"], re.I)
RECOMMENDED = re.compile(r"\(recommended\)|（建議）|\(建議\)|（推薦）", re.I)
SOURCE = "Genie decide_gate: "
LOG_MAX_BYTES = 1024 * 1024  # same cap as route.log; one older file kept as .1
TAKE = DATA["decide"]["take"]
LINT = DATA["decide"]["lint"]
def judge(question):
    if not isinstance(question, dict) or question.get("multiSelect"): return None
    options = [o for o in question.get("options") or [] if isinstance(o, dict)]
    if len(options) < 2: return None
    blob = " ".join([str(question.get("question") or "")] + [
        "%s %s" % (o.get("label") or "", o.get("description") or "") for o in options])
    recs = [o for o in options if RECOMMENDED.search(str(o.get("label") or ""))]
    if IRREVERSIBLE.search(blob):
        if len(recs) != 1: return ("lint", LINT % "no single option is marked as the recommendation")
        if len(str(recs[0].get("description") or "").strip()) < 4: return ("lint", LINT % "the recommended option gives no reason")
        return None
    if len(recs) == 1: return ("take", TAKE % RECOMMENDED.sub("", str(recs[0].get("label"))).strip())
    return None
def log_deny(kind, questions):
    try:
        env = os.environ.get("GENIE_DECIDE_LOG")
        if env == "0": return
        path = os.path.expanduser(env or "~/.genie/decide.log")
        parent = os.path.dirname(path)
        if parent: os.makedirs(parent, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES: os.replace(path, path + ".1")
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind,
               "question": " | ".join(str((q or {}).get("question") or "")[:200]
                                      for q in questions if isinstance(q, dict))}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception: return
def main():
    result = "not_gated"
    kind = None
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
        if not isinstance(data, dict) or data.get("tool_name") != "AskUserQuestion": return
        questions = (data.get("tool_input") or {}).get("questions") or []
        verdicts = [v for v in (judge(q) for q in questions) if v]
        lints = [t for k, t in verdicts if k == "lint"]
        takes = [t for k, t in verdicts if k == "take"]
        reason = lints[0] if lints else (" ".join(takes) if takes and len(takes) == len(questions) else None)
        if reason:
            kind = "lint" if lints else "take"
            log_deny(kind, questions)
            json.dump(gate_common.pre_deny_obj(SOURCE + reason), sys.stdout)
            result = "deny"
    except Exception: kind = "fail_open"
    finally: gate_common.gate_record("decide", result, kind=kind)
if __name__ == "__main__": main()
