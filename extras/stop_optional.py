#!/usr/bin/env python3
"""One Stop hook for the optional reminder gates: blame, tone, claim, in that order.

Replaces three python processes with one. Each gate's main() runs in-process on the
same stdin. One gate output passes through unchanged; if two or more block in the
same turn, their reasons are merged into one JSON object (three separate objects on
one stdout would not parse as a hook result).
"""
import contextlib
import io
import json
import sys

import _router  # noqa: F401
import blame_gate
import claim_gate
import tone_gate


def main():
    raw = sys.stdin.buffer.read()
    outs = []
    for gate in (blame_gate, tone_gate, claim_gate):
        sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gate.main()
        if buf.getvalue():
            outs.append(buf.getvalue())
    if len(outs) > 1:
        reasons = [json.loads(o).get("reason", "") for o in outs]
        outs = [json.dumps({"decision": "block", "reason": "\n".join(reasons)})]
    sys.stdout.write("".join(outs))


if __name__ == "__main__":
    main()
