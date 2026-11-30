#!/usr/bin/env python3
"""Zero-token gate telemetry summary.

Usage: python3 router/gate_stats.py [gates.jsonl]
Prints counts per gate, how often a lookup followed a deny in the same
session, and how often the escape valve opened. No model call.
"""
import json
import os
import sys
from collections import Counter, defaultdict

RESULTS = ("armed", "deny", "pass_after_lookup", "opened_after_max", "not_gated")


def read_rows(path):
    with open(os.path.expanduser(path), encoding="utf-8") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except Exception:
                continue
            if isinstance(row, dict) and row.get("gate") and row.get("result"):
                yield row


def summarize(rows):
    rows = list(rows)
    gates = sorted({str(r["gate"]) for r in rows})
    out = []
    for gate in gates:
        mine = [r for r in rows if r["gate"] == gate]
        counts = Counter(str(r["result"]) for r in mine)
        by_session = defaultdict(list)
        for r in mine:
            by_session[str(r.get("session_id") or "-")].append(str(r["result"]))
        followed = denied_sessions = 0
        for results in by_session.values():
            if "deny" not in results:
                continue
            denied_sessions += 1
            first = results.index("deny")
            if "pass_after_lookup" in results[first + 1:]:
                followed += 1
        deny = counts.get("deny", 0)
        opened = counts.get("opened_after_max", 0)
        pct = lambda a, b: "0%" if not b else "%d%%" % round(100.0 * a / b)
        out.append({
            "gate": gate,
            "events": len(mine),
            "deny": deny,
            "pass_after_lookup": counts.get("pass_after_lookup", 0),
            "opened_after_max": opened,
            "not_gated": counts.get("not_gated", 0),
            "lookup_after_deny": "%d/%d (%s)" % (followed, denied_sessions, pct(followed, denied_sessions)),
            "escape_share": pct(opened, deny),
        })
    return out


def render(rows):
    lines = ["gate\tevents\tdeny\tpass_after_lookup\topened_after_max\tnot_gated\tlookup_after_deny\tescape_share"]
    for row in rows:
        lines.append("\t".join(str(row[k]) for k in (
            "gate", "events", "deny", "pass_after_lookup", "opened_after_max",
            "not_gated", "lookup_after_deny", "escape_share")))
    return "\n".join(lines) + "\n"


def main(argv):
    path = argv[1] if len(argv) > 1 else os.environ.get("GENIE_GATE_LOG", "~/.genie/gates.jsonl")
    try:
        sys.stdout.write(render(summarize(read_rows(path))))
    except OSError as e:
        sys.stderr.write("gate_stats: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
