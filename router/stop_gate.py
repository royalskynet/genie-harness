#!/usr/bin/env python3
"""One Stop-hook process for the four reply-check gates.

The individual modules keep their rules and tests; this dispatcher runs them in
the hooks.json order on the same stdin. One gate's output passes through byte for
byte. If several gates block in the same turn, their reasons are merged into one
JSON object, because concatenated JSON objects are not a valid hook response.
"""
import contextlib
import io
import json
import sys

import blame_gate
import claim_gate
import done_gate
import tone_gate

GATES = (done_gate, blame_gate, tone_gate, claim_gate)


def main():
    raw = sys.stdin.buffer.read()
    outs = []
    real_stdin = sys.stdin
    try:
        for gate in GATES:
            sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                gate.main()
            if buf.getvalue():
                outs.append(buf.getvalue())
    finally:
        sys.stdin = real_stdin
    if len(outs) > 1:
        reasons = [json.loads(out).get("reason", "") for out in outs]
        outs = [json.dumps({"decision": "block", "reason": "\n".join(reasons)})]
    sys.stdout.write("".join(outs))


if __name__ == "__main__":
    main()
