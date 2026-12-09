#!/usr/bin/env python3
"""Self-check for genie-advisor. Run: python3 router/test_advisor.py

The feature is default OFF: nothing may surface or run until the user enables
it. Costs are capped and visible. Every failure fails open to silence.
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import advisor  # noqa: E402
import prefs  # noqa: E402

fails = []


def check(name, cond):
    if not cond:
        fails.append(name)


class Env:
    def __init__(self, **kv):
        self.kv = kv

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in self.kv}
        for k in self.kv:
            os.environ.pop(k, None)
        os.environ.update({k: v for k, v in self.kv.items() if v is not None})
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


def fake_runner(stdout=b"advice", rc=0, seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append({"cmd": cmd, "input": kw.get("input"), "env": kw.get("env", {})})

        class P:
            pass
        p = P()
        p.returncode = rc
        p.stdout = stdout
        p.stderr = b"err"
        return p
    return run


TMP = tempfile.mkdtemp(prefix="advisor-test-")
PF = os.path.join(TMP, "p.json")


def fresh_env(tag):
    """Every cap-sensitive block gets an unused state dir: the cap is
    machine-wide per day, so sharing one would leak between blocks."""
    return {"GENIE_PREFS": PF, "GENIE_STATE_DIR": os.path.join(TMP, "state-" + tag),
            "GENIE_ADVISOR_LOG": os.path.join(TMP, "log-" + tag + ".jsonl"),
            "GENIE_ADVISOR": None, "GENIE_ADVISOR_CHILD": None, "GENIE_ADVISOR_TIMEOUT": None,
            "GENIE_CODEX_BIN": None, "GENIE_CLAUDE_BIN": None}


def enabled(env, kind="codex"):
    os.environ.update(env)
    prefs.save({"advisor": kind}, PF)


def main():
    # --- resolution: default off, `on` picks the other host's CLI ---
    with Env(**fresh_env("resolve")):
        check("default is off", advisor.configured(prefs.load()) == "off")
        prefs.save({"advisor": "on"}, PF)
        check("on+claude host -> codex", advisor.configured(prefs.load(), "claude") == "codex")
        check("on+codex host -> claude", advisor.configured(prefs.load(), "codex") == "claude")
        prefs.save({"advisor": "claude"}, PF)
        check("explicit claude", advisor.configured(prefs.load(), "codex") == "claude")
        prefs.save({"advisor": "garbage"}, PF)
        check("garbage normalises to off", advisor.raw_choice(prefs.load()) == "off")

    # --- marker end to end ---
    res = prefs.resolve("try this !advisor on", path=PF)
    check("marker on", res["advisor"] == "on" and any("advisor -> on" in n for n in res["changes"]))
    res = prefs.resolve("again", path=PF)
    check("marker persists", res["advisor"] == "on")
    res = prefs.resolve("stop !advisor off", path=PF)
    check("marker off", res["advisor"] == "off")

    # --- consult: off means zero calls, ever ---
    seen = []
    with Env(**fresh_env("off")):
        prefs.save({}, PF)
        out = advisor.consult("question", runner=fake_runner(seen=seen))
    check("off: no output", out == "")
    check("off: zero spawns", not seen)

    # --- enabled: one call, answer capped, prompt bytes on stdin ---
    seen = []
    env = fresh_env("on")
    with Env(**env):
        prefs.save({"advisor": "codex"}, PF)
        out = advisor.consult("question", runner=fake_runner(stdout=b"x" * 3000, seen=seen))
    check("answer returned", out.startswith("x"))
    check("answer capped at 2KiB", len(out) == advisor.MAX_ANSWER_CHARS)
    check("stdin is utf-8 bytes", seen and isinstance(seen[0]["input"], bytes))
    check("child recursion guard", seen and seen[0]["env"].get("GENIE_ADVISOR_CHILD") == "1")
    check("child claude advisor disabled", seen and seen[0]["env"].get("CLAUDE_CODE_DISABLE_ADVISOR_TOOL") == "1")

    # --- prompt over 4KiB refused before spawning ---
    seen = []
    with Env(**fresh_env("big")):
        prefs.save({"advisor": "codex"}, PF)
        out = advisor.consult("x" * 5000, runner=fake_runner(seen=seen))
    check("oversize prompt refused", out == "" and not seen)

    # --- daily cap: 3 pass, the 4th never spawns ---
    seen = []
    with Env(**fresh_env("cap")):
        prefs.save({"advisor": "codex"}, PF)
        runner = fake_runner(seen=seen)
        outs = [advisor.consult("q%d" % i, runner=runner) for i in range(5)]
    check("cap allows exactly 3 spawns", len(seen) == advisor.DAILY_CAP)
    check("cap blocks 4th and 5th", outs[3] == "" and outs[4] == "")
    check("first three answered", all(outs[i] for i in range(3)))

    # --- recursion guard: the adviser's own child never consults ---
    seen = []
    child_env = fresh_env("child")
    child_env.pop("GENIE_ADVISOR_CHILD", None)
    with Env(GENIE_ADVISOR_CHILD="1", **child_env):
        prefs.save({"advisor": "codex"}, PF)
        out = advisor.consult("q", runner=fake_runner(seen=seen))
    check("advisor child never consults", out == "" and not seen)

    # --- usage log: metadata only, failure logged too ---
    env = fresh_env("log")
    with Env(**env):
        prefs.save({"advisor": "codex"}, PF)
        advisor.consult("secret question", runner=fake_runner(stdout=b"ok"))
        advisor.consult("again", runner=fake_runner(rc=1))
        lines = open(env["GENIE_ADVISOR_LOG"], encoding="utf-8").read().strip().splitlines()
    check("two attempts logged", len(lines) == 2)
    if len(lines) == 2:
        rec = json.loads(lines[0])
        check("log fields", rec["kind"] == "codex" and rec["ok"] is True and "seconds" in rec)
        check("failure logged not ok", json.loads(lines[1])["ok"] is False)
        check("log has no content", "secret question" not in "".join(lines))

    # --- mention/intro surface only when enabled ---
    with Env(**fresh_env("mention")):
        prefs.save({}, PF)
        check("mention empty when off", advisor.mention() == "")
        check("intro empty when off", advisor.intro() == "")
        prefs.save({"advisor": "codex"}, PF)
        check("mention present when on", "advisor.py" in advisor.mention())
        check("intro is advice not verdict", "colleague" in advisor.intro())

    # --- router injection: once per session, none when off, re-shown on the enable turn ---
    import genie_router
    with Env(**fresh_env("router")):
        prefs.save({"advisor": "codex"}, PF)
        payload = json.dumps({"prompt": "幫我看這個", "session_id": "adv-sess"})
        first = genie_router.hook(payload, "codex")
        second = genie_router.hook(payload, "codex")
        check("router injects intro once", "genie-advisor is on" in first)
        check("router stays quiet after", "genie-advisor is on" not in second)
        prefs.save({"advisor": "off"}, PF)
        third = genie_router.hook(json.dumps({"prompt": "嗨", "session_id": "adv-off"}), "codex")
        check("off: no intro", "genie-advisor" not in third)
        resavvy = genie_router.hook(json.dumps({"prompt": "試試 !advisor claude", "session_id": "adv-sess"}), "codex")
        check("enable turn re-introduces", "genie-advisor is on" in resavvy)

    # --- gates carry the wiring ---
    for gate in ("fail_streak.py", "wheel_gate.py"):
        with open(os.path.join(HERE, gate), encoding="utf-8") as fh:
            check("%s wired to adviser" % gate, "advisor" in fh.read())

    # --- verdict parser kept for downstream consumers ---
    v = advisor.parse_verdict('noise {"verdict":"off_track","confidence":0.9,"reason":"r"} tail')
    check("verdict parser", v and v["verdict"] == "off_track")

    if fails:
        print("FAIL (%d):" % len(fails))
        for f in fails:
            print(" -", f)
        return 1
    print("advisor self-check: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
