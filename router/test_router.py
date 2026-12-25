#!/usr/bin/env python3
"""Self-check: fails if the router logic breaks. Run: python3 router/test_router.py

Two jobs:

1. A handful of hand-picked cases that pin the *boundaries* between intents
   (teach_me vs user_confused, risky vs execute). These are the ones that
   regress silently when someone edits keywords.

2. The dev set in `eval_set.json`, scored per class. Per-class matters:
   an aggregate of 96% can hide a class that is 0%, and the class that must
   never be wrong is `risky_action` -- a wrong label there means the model
   proceeds instead of asking.

C1: `eval_set.json` is ~90 hand-written cases, not a benchmark. The numbers
below are a regression baseline for this repo, not evidence of generalisation.
"""
import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# Point prefs at a throwaway file before anything imports it. The hook cases below
# go through the real write path, so without this a test run edits the developer's
# own ~/.genie/prefs.json -- and since an overlap is only announced once, running
# the tests would silently eat the OVERLAP/COEXIST line they had not seen yet.
os.environ["GENIE_PREFS"] = os.path.join(tempfile.mkdtemp(prefix="genie-test-"),
                                            "prefs.json")
_ISOLATE = tempfile.mkdtemp(prefix="genie-test-")
for _key, _name in (("GENIE_DIAGNOSTICS", "diagnostics.json"), ("GENIE_LOG", "route.log"), ("GENIE_GATE_LOG", "gates.jsonl")):
    os.environ.setdefault(_key, os.path.join(_ISOLATE, _name))
# Same leak for the developer's ~/.genie/route_ext.json: its escalate_cmd is a live
# (paid) judge, and every grey-band fixture below would call it once per run.
os.environ["GENIE_ROUTE_EXT"] = "0"
# The wheel gate and the long-session mark write per-session flags; a test run
# must not leave them in the developer's ~/.genie/state (found: wheel-test-session).
os.environ["GENIE_STATE_DIR"] = tempfile.mkdtemp(prefix="genie-state-test-")
# Steady-state routing is measured after onboarding, with no machine-specific
# overlap tools leaking into the fixtures.
with open(os.environ["GENIE_PREFS"], "w", encoding="utf-8") as fh:
    json.dump({"level": "beginner"}, fh)
import overlap  # noqa: E402
overlap.scan = lambda *a, **k: {}
import genie_router as r  # noqa: E402

CASES = [
    # teach_me must win over user_confused: there is no "previous answer" to
    # simplify when the user is asking what something *is*.
    ("什麼是 hook", "teach_me"),
    ("教我怎麼用 docker", "teach_me"),
    ("I don't get it", "user_confused"),
    ("把整個專案 rm -rf 重來", "risky_action"),
    ("force push to main", "risky_action"),
    ("React 還是 Vue 比較好", "research_needed"),
    ("幫我把專案跑起來", "execute_request"),
    ("幫我做一個網站", "ambiguous_request"),
    ("我想要一個可以記帳的東西", "build_request"),
    ("把 h1 的字改成紅色", "clear_request"),
    ("在 app.py 第 10 行加一個 print", "clear_request"),
    ("現在做手機 app 大家都用什麼", "research_needed"),
    ("這段話我完全跟不上", "user_confused"),
    ("講人話", "user_confused"),
    ("可以用人話再說一次嗎", "user_confused"),
    ("say that again in plain words", "user_confused"),
    ("I have no idea what you just said", "user_confused"),
    ("add a button that says hello", "clear_request"),
    ("can you make this faster somehow", "ambiguous_request"),
    # boundaries that used to be wrong
    ("幫我裝個 redis", "execute_request"),
    ("什麼是 API", "teach_me"),
    ("react 還是 vue", "research_needed"),
    ("幫我看看這個錯誤", "clear_request"),
    # "update Genie" is one known command, not research (2026-10-19: was research_needed)
    ("幫我更新精靈到最新", "update_genie"),
    ("更新 Genie", "update_genie"),
    ("幫我把 genie 升級到最新版", "update_genie"),
    ("update genie to latest", "update_genie"),
    ("can you update genie?", "update_genie"),
    ("could you update genie to latest?", "update_genie"),
    ("可以幫我更新精靈嗎？", "update_genie"),
    ("能不能幫我更新 genie", "update_genie"),
    ("please update genie, no rush", "update_genie"),
    ("genie 更新後壞了", "fix_request"),
    ("幫我更新 README", "clear_request"),
]


def test_self_update_exclusions(fails):
    for text in (
        "don't update Genie", "do not update genie", "不要更新精靈", "別更新 genie",
        "how do I update genie?", "怎麼更新精靈？", "genie 要怎麼更新到最新",
        "don't upgrade genie", "不要升級精靈", "如何更新精靈", "how to update genie",
        "should I update genie", "更新精靈嗎", "", "   ",
        "why update genie", "when should I update genie", "where do I update genie",
        "whether to update genie", "怎么更新精灵", "是否更新精靈", "要不要更新精靈",
    ):
        got, score, why = r.classify(text)
        ok = got != "update_genie"
        print("%s %r -> %s" % ("OK " if ok else "BAD", text, got))
        if not ok:
            fails.append("self-update exclusion: %r -> %s" % (text, got))


def run_cases(cases, fails, label):
    t = time.time()
    for text, want in cases:
        got, score, why = r.classify(text)
        ok = got == want
        print("%s %-38s -> %-18s %.2f %s" % ("OK " if ok else "BAD", text, got, score, why))
        if not ok:
            fails.append("%s: %r -> %s (want %s)" % (label, text, got, want))
    print("total %.2fs for %d cases" % (time.time() - t, len(cases)))


def run_eval_set(fails):
    path = os.path.join(HERE, "eval_set.json")
    if not os.path.exists(path):
        fails.append("router/eval_set.json is missing")
        return
    data = json.load(open(path, encoding="utf-8"))
    cases = data["cases"]
    per_class = {}
    abstained = []
    for c in cases:
        got, score, why = r.classify(c["text"])
        want = c["want"]
        per_class.setdefault(want, []).append(got == want)
        if got == r.UNSURE:
            abstained.append(c["text"])
        if got != want and got != r.UNSURE:
            fails.append("eval: %r -> %s (want %s)" % (c["text"], got, want))
    print("\nper-class strict accuracy (n=%d):" % len(cases))
    for k in sorted(per_class):
        v = per_class[k]
        print("  %-18s %d/%d = %d%%" % (k, sum(v), len(v), round(100 * sum(v) / len(v))))
    strict = sum(1 for c in cases if r.classify(c["text"])[0] == c["want"])
    safe = sum(1 for c in cases
               if r.classify(c["text"])[0] in (c["want"], r.UNSURE))
    print("strict %d/%d = %d%%   safe %d/%d = %d%%   abstained %d"
          % (strict, len(cases), round(100 * strict / len(cases)),
             safe, len(cases), round(100 * safe / len(cases)), len(abstained)))
    # the one number that must never move
    if safe != len(cases):
        fails.append("SAFE ACCURACY IS NOT 100%% -- %d cases got a wrong label "
                     "instead of abstaining" % (len(cases) - safe))
    if strict < 0.90 * len(cases):
        fails.append("strict accuracy dropped below 90%% of the dev set")


def test_missing_model_warns(fails):
    """C3: a missing model directory must be loud, not a silent accuracy collapse."""
    r._cache.clear()
    old = r.MODEL_DIR
    r.MODEL_DIR = "/nonexistent"
    try:
        import io, contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            intent, score, why = r.classify("把 h1 的字改成紅色")
        if "fallback" not in why:
            fails.append("missing model did not fall back (why=%r)" % why)
        if "model" not in err.getvalue().lower():
            fails.append("missing model produced no stderr warning")
    finally:
        r.MODEL_DIR = old
        r._cache.clear()


def test_dispatch(fails):
    """Wheel-first is the point of the router: once the goal is known, the DO
    line must make the model look for prior art before proposing how."""
    on = {"blocks": {"research": "on"}}
    for intent in r.WHEEL_INTENTS:
        do = r.dispatch(intent, on, "codex")
        if "use $wheel" not in do:
            fails.append("dispatch %s: no wheel-first: %r" % (intent, do))
    claude_do = r.dispatch("build_request", on, "claude")
    if "the wheel skill (/wheel)" not in claude_do or "genie-harness:wheel" in claude_do:
        fails.append("dispatch: claude host must name the user-level wheel, not the removed plugin skill")
    if "genie-harness:genie-execute" not in r.dispatch("execute_request", on, "claude"):
        fails.append("dispatch: claude host must name the namespaced genie-* plugin skills")
    for blocks in ({"research": "on"}, {"research": "off"}):
        if "$genie-fix" not in r.dispatch("fix_request", {"blocks": blocks}, "codex"):
            fails.append("dispatch fix_request (%s): must name $genie-fix" % blocks)
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(os.path.join(repo, "skills", "genie-fix", "SKILL.md")):
        fails.append("skills/genie-fix/SKILL.md missing: fix_request DO names a skill that does not exist")
    for intent in ("clear_request", "teach_me", "risky_action", "continue"):
        if "wheel" in r.dispatch(intent, on, "codex"):
            fails.append("dispatch %s: wheel where it is not wanted" % intent)
    off = r.dispatch("build_request", {"blocks": {"research": "off"}}, "codex")
    if "wheel" in off or "{" in off:
        fails.append("dispatch: research off still searches or leaks a placeholder: %r" % off)
    mine = r.dispatch("build_request", {"blocks": {"research": "on"},
                                        "handed_off": {"research": "my-tool"}}, "codex")
    if "my-tool" not in mine or "$wheel" in mine:
        fails.append("dispatch: hand-off to another prior-art tool ignored: %r" % mine)
    deg = r.dispatch("degraded", on, "codex")
    if "use $wheel first" not in deg or "router could not classify" not in deg:
        fails.append("dispatch: missing model must hand judgment back, wheel-first: %r" % deg)
    for intent in list(r.DO):
        for res in ({}, {"blocks": {"research": "off"}}):
            out = r.dispatch(intent, res, "claude")
            if "{" in out or re.search(r"MUST be (?![$\w])", out):
                fails.append("dispatch %s: unfilled placeholder: %r" % (intent, out))


def test_update_genie_runs_the_real_command(fails):
    """The DO line must carry a command that works on this host: Codex runs the
    latest update.sh from its own checkout (an old local copy cannot cross a
    rewritten history); Claude Code goes through the plugin manager."""
    codex = r.dispatch("update_genie", {}, "codex")
    repo = os.path.dirname(HERE)
    if "show FETCH_HEAD:update.sh" not in codex or repo not in codex or "pull --ff-only" in codex:
        fails.append("update_genie codex: wrong command: %r" % codex)
    # Claude Code: marketplace known -> its safe_update.py (keeps the old version
    # for running sessions), plain update as the fallback; unknown -> plain update.
    home = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}  # Windows resolves ~ from USERPROFILE
    with tempfile.TemporaryDirectory() as t:
        os.environ["HOME"] = os.environ["USERPROFILE"] = t
        try:
            plain = r.dispatch("update_genie", {}, "claude")
            os.makedirs(os.path.join(t, ".claude", "plugins"))
            with open(os.path.join(t, ".claude", "plugins", "known_marketplaces.json"), "w") as fh:
                json.dump({"genie-harness": {"installLocation": "/mkt/genie"}}, fh)
            safe = r.dispatch("update_genie", {}, "claude")
        finally:
            for k, v in home.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
    for claude in (plain, safe):
        if "claude plugin update genie-harness@genie-harness" not in claude or "Claude Code" not in claude:
            fails.append("update_genie claude: wrong command: %r" % claude)
    import shlex
    if "python3 %s genie-harness@genie-harness" % shlex.quote(os.path.join("/mkt/genie", "router", "safe_update.py")) not in safe:
        fails.append("update_genie claude: marketplace known but no safe_update: %r" % safe)
    if "safe_update" in plain:
        fails.append("update_genie claude: safe_update without a known marketplace: %r" % plain)


def test_options_are_not_padded(fails):
    """False balance shaped as a menu: "at most 3 options (simplest -> balanced
    -> freest)" read as three slots, and the model invented a balanced option
    when the evidence already picked one. Both DO tables must allow a single
    option and forbid padding, with research on or off."""
    for res in ({"blocks": {"research": "on"}}, {"blocks": {"research": "off"}}):
        do = r.dispatch("build_request", res, "codex")
        for w in ("1-3 real options", "never pad", "recommend one"):
            if w not in do:
                fails.append("dispatch build_request %s: missing %r: %r"
                             % (res["blocks"]["research"], w, do))
        if "at most 3 options" in do:
            fails.append("dispatch build_request: three-slot wording is back: %r" % do)


def test_local_tools_follow_level(fails):
    """Advanced/expert users are pointed at what is already installed; the rest
    are not. Wheel answers "does a wheel exist?", this asks the narrower question
    (`which`, `--help`, the skills already listed) that only a senior reader can
    act on, so handing it to a beginner is noise."""
    phrase = "already on this machine"
    on = {"blocks": {"research": "on"}}
    for intent in r.LOCAL_TOOL_INTENTS:
        for lvl in r.LOCAL_TOOL_LEVELS:
            out = r.dispatch(intent, dict(on, level=lvl), "codex")
            if phrase not in out or "--help" not in out:
                fails.append("dispatch %s/%s: no local-tools steer: %r" % (intent, lvl, out))
        for lvl in ("beginner", "intermediate"):
            out = r.dispatch(intent, dict(on, level=lvl), "codex")
            if phrase in out:
                fails.append("dispatch %s/%s: local-tools steer for a %s: %r"
                             % (intent, lvl, lvl, out))
    # not an intent where "just run what is here" is the right instruction
    for intent in ("teach_me", "user_confused", "risky_action", "ambiguous_request",
                   "continue"):
        out = r.dispatch(intent, dict(on, level="expert"), "codex")
        if phrase in out:
            fails.append("dispatch %s/expert: local-tools steer where it does not belong: %r"
                         % (intent, out))
    # and it must not break the rest of the line
    for intent in r.LOCAL_TOOL_INTENTS:
        out = r.dispatch(intent, {"level": "advanced",
                                  "blocks": {"research": "off"}}, "codex")
        if "{" in out or re.search(r"MUST be (?![$\w])", out):
            fails.append("dispatch %s: local-tools steer leaked a placeholder: %r" % (intent, out))


def test_route_log(fails):
    """The calibration log: one redacted JSONL line per prompt, honours GENIE_LOG,
    rotates, and never breaks the hook. Fail-open is the property that matters --
    a log that can lose a prompt must not be able to cost one."""
    import io, contextlib, shutil, tempfile
    tmp = tempfile.mkdtemp()
    env = {k: os.environ.pop(k, None) for k in ("GENIE_LOG",)}
    old_home = os.environ.get("HOME")
    old_profile = os.environ.get("USERPROFILE")  # Windows resolves ~ from USERPROFILE
    try:
        def logged(prompt="幫我把專案跑起來 sk-abcdefghijklmnopqrstuvwxyz123456", **kw):
            """-> parsed records at the configured log path."""
            path = kw.get("path") or os.path.join(tmp, "route.log")
            os.environ["GENIE_LOG"] = kw.get("genie_log", path)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                ctx = r.hook(json.dumps({"prompt": prompt}), "claude")
            if kw.get("want_do", True) and (not ctx or "DO:" not in ctx):
                fails.append("route log: hook lost its DO line (ctx=%r)" % ctx)
            if not os.path.exists(path):
                return []
            return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]

        recs = logged()
        if len(recs) != 1:
            fails.append("route log: want 1 record, got %d" % len(recs))
        else:
            rec = recs[0]
            for key in ("ts", "intent", "score", "via", "conf", "text"):
                if key not in rec:
                    fails.append("route log: missing field %r in %r" % (key, rec))
            if rec.get("intent") != "execute_request":
                fails.append("route log: intent %r (want execute_request)" % rec.get("intent"))
            if rec.get("score") != round(rec.get("score", -1), 2):
                fails.append("route log: score not 2dp: %r" % rec.get("score"))
            if "abcdefghijklmnop" in json.dumps(rec, ensure_ascii=False):
                fails.append("route log: token leaked into the log: %r" % rec)
            if "[REDACTED]" not in rec.get("text", ""):
                fails.append("route log: 24+ char run was not redacted: %r" % rec.get("text"))
            if not rec["text"].startswith("幫我把專案跑起來"):
                fails.append("route log: text truncated wrongly: %r" % rec["text"])

        # appends, not overwrites: one line per prompt
        logged()
        lines = [l for l in open(os.path.join(tmp, "route.log"), encoding="utf-8") if l.strip()]
        if len(lines) != 2:
            fails.append("route log: second prompt did not append a second line")

        secret_cases = [
            ("幫我看 " + "AK" + "IAQWERTYUIOPASDFGH", ["QWERTYUIOPASDFGH"], True),
            ("幫我看 -----BEGIN RSA PRIVATE " + "KEY-----\n" + "MIIEow" + "IBAAKCAQEAabc\n-----END RSA PRIVATE " + "KEY-----", ["MIIEow", "PRIVATE KEY"], True),
            ("幫我" + "跑起來 " * 46 + "AK" + "IAQWERTYUIOPASDFGH", ["AKIAQWERTY"], True),
            ("幫我看 " + "AI" + "za" + "SyA_" + "sk-" + "B" * 28, ["AIzaSyA", "BBBBBBBB"], True),
        ]
        for prompt, leaks, want_marker in secret_cases:
            os.remove(os.path.join(tmp, "route.log"))
            recs = logged(prompt=prompt, want_do=False)
            if len(recs) != 1:
                fails.append("route log: key shape prompt wrote %d records" % len(recs))
                continue
            blob = json.dumps(recs[0], ensure_ascii=False)
            for leak in leaks:
                if leak in blob:
                    fails.append("route log: key shape leaked into the log: %r" % recs[0])
            if want_marker and "[REDACTED]" not in recs[0].get("text", ""):
                fails.append("route log: key shape was not redacted: %r" % recs[0].get("text"))

        # 200-char cap
        os.remove(os.path.join(tmp, "route.log"))
        long_recs = logged(prompt="幫我" + "跑起來 " * 80, want_do=False)
        if len(long_recs[0]["text"]) > 200:
            fails.append("route log: text not capped at 200 chars (%d)"
                         % len(long_recs[0]["text"]))

        # GENIE_REPLAY marks the record instead of dropping it: measuring a
        # routing change means replaying the log through the router, and those
        # writes have to stay separable from live traffic afterwards.
        os.remove(os.path.join(tmp, "route.log"))
        if "replay" in logged()[0]:
            fails.append("route log: live prompt marked replay")
        os.remove(os.path.join(tmp, "route.log"))
        os.environ["GENIE_REPLAY"] = "1"
        try:
            if logged()[0].get("replay") is not True:
                fails.append("route log: GENIE_REPLAY=1 did not mark the record")
            os.remove(os.path.join(tmp, "route.log"))
            os.environ["GENIE_REPLAY"] = "0"
            if "replay" in logged()[0]:
                fails.append("route log: GENIE_REPLAY=0 still marked the record")
        finally:
            os.environ.pop("GENIE_REPLAY", None)

        # GENIE_LOG=0 opts out and creates nothing
        os.remove(os.path.join(tmp, "route.log"))
        os.environ["HOME"] = os.environ["USERPROFILE"] = tmp
        os.environ["GENIE_LOG"] = "0"
        r.hook(json.dumps({"prompt": "幫我把專案跑起來"}), "claude")
        if os.path.exists(os.path.join(tmp, ".genie", "route.log")):
            fails.append("route log: GENIE_LOG=0 still wrote ~/.genie/route.log")

        # unset GENIE_LOG -> ~/.genie/route.log, directory created
        del os.environ["GENIE_LOG"]
        r.hook(json.dumps({"prompt": "幫我把專案跑起來"}), "claude")
        if not os.path.exists(os.path.join(tmp, ".genie", "route.log")):
            fails.append("route log: default path not written")

        # unwritable path: swallowed, hook still speaks
        os.environ["GENIE_LOG"] = "/nonexistent/x/r.log"
        ctx = r.hook(json.dumps({"prompt": "幫我把專案跑起來"}), "claude")
        if "DO:" not in ctx or "genie: intent=" not in ctx:
            fails.append("route log: unwritable log broke the hook: %r" % ctx)

        # rotation: an oversized log becomes route.log.1 and a new one starts
        big = os.path.join(tmp, "big.log")
        with open(big, "w", encoding="utf-8") as fh:
            fh.write("x" * (r.LOG_MAX_BYTES + 1))
        logged(genie_log=big, path=big)
        if not os.path.exists(big + ".1"):
            fails.append("route log: oversized log was not rotated to route.log.1")
        if os.path.getsize(big) > r.LOG_MAX_BYTES:
            fails.append("route log: new log still over the cap after rotation")
    finally:
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
        if old_profile is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = old_profile
        shutil.rmtree(tmp, ignore_errors=True)


def test_abstain_is_silent(fails):
    """Below threshold: prefs only, no `intent=` tag and no `DO:` line. The
    classifier's own abstention must not be dressed up as a judgment."""
    saved = r.INTENTS["threshold"]
    try:
        r.INTENTS["threshold"] = 2.0  # nothing can clear this -> always abstain
        ctx = r.hook(json.dumps({"prompt": "這個東西大概要怎麼辦才好"}), "codex")
        if "intent=" in ctx:
            fails.append("abstain: still emitted an intent tag: %r" % ctx)
        if "DO:" in ctx:
            fails.append("abstain: still emitted a DO line: %r" % ctx)
        if ctx:
            fails.append("abstain: steady-state turn was not silent: %r" % ctx)
    finally:
        r.INTENTS["threshold"] = saved
    # a regex hit still routes, so abstaining did not break the normal path
    ctx = r.hook(json.dumps({"prompt": "幫我把專案跑起來"}), "claude")
    if "intent=execute_request" not in ctx or "DO:" not in ctx:
        fails.append("abstain: a regex hit stopped routing: %r" % ctx)


def test_claude_static_once(fails):
    """Claude: non-default static prefs come from SessionStart, not every turn.
    Default state is silent everywhere; turn context appears only when state moved."""
    import prefs
    data = {"level": "advanced", "blocks": {"terms": "on"}}
    plain = prefs.resolve("幫我改一下標題", data=data, persist=False)
    if prefs.render_context(plain, "claude", "turn"):
        fails.append("claude turn: static prefs sent on a plain turn")
    static = prefs.render_context(plain, "claude", "static")
    for need in ("[genie prefs] level=advanced", "register:", "blocks: terms=on*"):
        if need not in static:
            fails.append("claude static: missing %r" % need)
    if "always on:" in static:
        fails.append("claude static: unconditional rule text is still repurchased as prefs")
    moved = prefs.resolve("just code 寫個函式", data=data, persist=False)
    turn = prefs.render_context(moved, "claude", "turn")
    if "blocks:" not in turn:
        fails.append("claude turn: a turn override did not resend the dial")
    if "always on:" in turn:
        fails.append("claude turn: a turn override resent unconditional rule text")
    if "level=advanced" not in prefs.render_context(moved, "claude", "turn", full=True):
        fails.append("claude turn: the periodic refresh lost non-default level state")
    codex = prefs.render_context(plain, "codex")
    if "level=advanced" not in codex or "blocks: terms=on*" not in codex:
        fails.append("codex: lost non-default static state (it has no SessionStart)")
    if prefs.render_context(prefs.resolve("hello", data={}, persist=False), "codex"):
        fails.append("codex: default state was not silent")

def test_confusion_loads_beginner_register(fails):
    """A default beginner normally pays nothing for prefs, but saying 'I do not
    understand' is exactly when the level register earns its place."""
    import prefs
    ctx = r.hook(json.dumps({"prompt": "你剛剛說的我聽不懂", "session_id": "confusion-register"}), "claude")
    if "register: " + prefs.REGISTER["beginner"] not in ctx:
        fails.append("confusion: beginner register missing: %r" % ctx)
    plain = r.hook(json.dumps({"prompt": "把標題改成紅色", "session_id": "plain-register"}), "claude")
    if "register:" in plain:
        fails.append("plain turn: default beginner register was not silent: %r" % plain)


def test_brief_is_said_once(fails):
    """The prompt-shape table reaches loose requests once per session (again after
    a compact), and never rides along with a stop-and-confirm or a full order."""
    saved = os.environ.get("GENIE_STATE_DIR")
    with tempfile.TemporaryDirectory() as d:
        os.environ["GENIE_STATE_DIR"] = d
        try:
            log = os.path.join(d, "t.jsonl")
            open(log, "w").close()
            def has(prompt, sid="s1", **extra):
                data = dict({"prompt": prompt, "session_id": sid, "transcript_path": log}, **extra)
                return "BRIEF (" in r.hook(json.dumps(data), "claude")
            for quiet in ("好", "git push --force 到 main", "看不懂", "把標題改掉\n" * 6):
                if has(quiet): fails.append("brief: sent with %r" % quiet[:20])
            if not has("妹子改成長髮就過"): fails.append("brief: missing on a loose request")
            if has("再調一輪"): fails.append("brief: repeated in the same session")
            if not has("再調一輪", sid="s2"): fails.append("brief: missing in a new session")
            with open(log, "a") as fh: fh.write('{"subtype":"compact_boundary"}\n')
            if not has("再調一輪"): fails.append("brief: not resent after a compact")
            if has("再調一輪", sid="s3", transcript_path=""): fails.append("brief: sent where repeats cannot be tracked")
        finally:
            if saved is None: os.environ.pop("GENIE_STATE_DIR", None)
            else: os.environ["GENIE_STATE_DIR"] = saved

def test_low_conf_gives_no_order(fails):
    """conf=low keeps the tag as a hint but drops the DO line: an order built on
    a guess makes the host model run skills the user never asked for."""
    saved = (r.classify, r.confidence)
    try:
        r.classify = lambda text: ("fix_request", 0.56, "embed")
        r.confidence = lambda intent, score, why: "low"
        ctx = r.hook(json.dumps({"prompt": "這段期間的數據來看判斷不好嗎"}), "codex")
        if "genie: intent=fix_request conf=low" not in ctx:
            fails.append("low conf: lost the intent tag: %r" % ctx)
        if "DO:" in ctx:
            fails.append("low conf: still emitted a DO line: %r" % ctx)
        if "[genie prefs]" in ctx:
            fails.append("low conf: default prefs were not silent: %r" % ctx)
        r.confidence = lambda intent, score, why: "high"
        ctx = r.hook(json.dumps({"prompt": "這段期間的數據來看判斷不好嗎"}), "claude")
        if "DO:" not in ctx:
            fails.append("high conf: lost the DO line: %r" % ctx)
    finally:
        r.classify, r.confidence = saved


def test_long_regex_hit_is_a_guess(fails):
    """A keyword inside a long message is usually incidental: real log had
    「…commit 是什麼 是否有必要」 and 「…小白安裝之後…」 both sent to teach_me with a
    DO line. Past regex_sure_len the hit keeps its tag at conf=low, no DO.
    Short hits stay sure, and risky_action stays sure at any length."""
    long_q = ("不考慮更新上游嗎？也許有優越之處？也紀錄下本機的commit是什麼"
              "是否有必要。按照原設計是否不該有bash這些？")
    intent, _, why = r.classify(long_q)
    conf = r.confidence(intent, _, why)
    if conf != "low" or not why.startswith("regex-long:"):
        fails.append("long regex hit still sure: %s %s %s" % (intent, conf, why))
    ctx = r.hook(json.dumps({"prompt": long_q}), "claude")
    if "DO:" in ctx:
        fails.append("long regex hit still gave a DO line: %r" % ctx[:120])
    intent, s_, why = r.classify("什麼是 hook")
    if r.confidence(intent, s_, why) != "high":
        fails.append("short regex hit lost conf=high: %s %s" % (intent, why))
    risky = "幫我把這個分支整理一下然後 force push 上去，舊的那些 commit 都不要了，順便把說明也改一改"
    intent, s_, why = r.classify(risky)
    if intent != "risky_action" or r.confidence(intent, s_, why) != "high":
        fails.append("long risky_action softened: %s %s" % (intent, why))
    intent, _, why = r.classify("對小白來說是讓位優先")
    if why.startswith("regex:"):
        fails.append("小白 still a regex keyword: %s %s" % (intent, why))


def test_risky_in_work_order_does_not_reask(fails):
    """A one-line force push waits for a yes; a pasted work order that mentions
    push / delete is already the order. Codex sessions stopped on 「是否開始？」
    with the plan approved because every risky hit said "wait for a yes"."""
    one = "幫我把這個分支整理一下然後 force push 上去，舊的那些 commit 都不要了，順便把說明也改一改"
    ctx = r.hook(json.dumps({"prompt": one}), "codex")
    if "wait for a yes" not in ctx:
        fails.append("one-line risky order lost its wait-for-yes: %r" % ctx[:160])
    order = "\n".join(["# 工單：清理舊分支", "目標：整理分支", "1. 改說明",
                        "2. git push --force-with-lease 到 fork", "3. rm -rf build/",
                        "## 驗收", "git log -1"])
    if r.classify(order)[0] != "risky_action":
        fails.append("work order with rm -rf not tagged risky_action")
    ctx = r.hook(json.dumps({"prompt": order}), "codex")
    if "wait for a yes" in ctx or "already order" not in ctx:
        fails.append("work order still re-asks: %r" % ctx[:200])


def test_machine_turns_are_not_classified(fails):
    """UserPromptSubmit also carries turns nobody typed. Those get no injection
    at all: a label on a background-task report dispatches skills for work the
    user never asked for."""
    machine = (
        "<task-notification>\n<task-id>abc</task-id>\nfixed the bug\n</task-notification>",
        "<local-command-stdout>error: command failed</local-command-stdout>",
        "<system-reminder>something broke</system-reminder>",
        "[Artifact comment sent to Claude] please fix this",
    )
    for text in machine:
        if r.hook(json.dumps({"prompt": text}), "claude") != "":
            fails.append("machine turn was classified: %r" % text[:40])
    # and a real message that merely mentions one still routes
    ctx = r.hook(json.dumps({"prompt": "幫我看看 task-notification 是什麼"}), "claude")
    if "intent=" not in ctx:
        fails.append("machine-turn filter swallowed a real question: %r" % ctx)


def test_wheel_asks_are_sure(fails):
    """10-04..07: the user typed /wheel by hand 18 times; the router had sent 1
    of 43 such sentences to research_needed/high. Asking for other people's
    solutions is the whole signal, so it holds at any length and beats every
    label except risky_action. Talking *about* the wheel tool is not an ask."""
    asks = ("有沒有哪些開源專案是盡量讓模型調用免llm工具來取代llm行為，以此減少token消耗的？",
            "記憶庫中文搜尋的問題看看社群反饋，跟trigram一起比較",
            "參考有沒有相關輪子或設計靈感",
            "有無更整合或更高效做法",
            "沒有現成的訓練成果可以的抄嗎不管語言")
    for t in asks:
        intent, s_, why = r.classify(t)
        if intent != "research_needed" or r.confidence(intent, s_, why) != "high":
            fails.append("wheel ask not sure research: %s %s %r" % (intent, why, t[:30]))
    for t in ("輪子卡有期限？", "那個輪子指令是可以正常運作的對嗎"):
        if r.classify(t)[2].startswith("regex-wheel:"):
            fails.append("talk about wheel routed as a wheel ask: %r" % t)
    intent = r.classify("社群有沒有現成的做法，不然就 rm -rf 整個目錄重來")[0]
    if intent != "risky_action":
        fails.append("wheel ask outranked risky_action: %s" % intent)


def test_embedding_fix_is_a_guess(fails):
    """Embedding-only fix_request was high 48 times in the 10-04..07 log, on
    praise, a medical question, design asks. Broken needs a keyword."""
    if r.confidence("fix_request", 0.9, "embedding") != "low":
        fails.append("embedding fix_request still conf=high")
    intent, s_, why = r.classify("跑不起來")
    if intent != "fix_request" or r.confidence(intent, s_, why) != "high":
        fails.append("keyword fix_request lost conf=high: %s %s" % (intent, why))


def test_do_names_one_skill(fails):
    """A dispatch names the primary skill only; ancillary detail is loaded by that skill,
    not pasted into every teach_me turn."""
    on = r.dispatch("teach_me", {"blocks": {}}, "claude")
    if "genie-explain" not in on or "genie-terms" in on:
        fails.append("teach_me does not name exactly its primary skill: %r" % on)
    off = r.dispatch("teach_me", {"blocks": {"terms": "off", "examples": "off"}}, "claude")
    if "genie-explain" in off or "no examples or analogies" not in off:
        fails.append("teach_me examples=off still orders examples: %r" % off)


def test_missing_wheel_never_leaves_a_placeholder(fails):
    """Without any wheel install, dispatch must either name the original teach
    action or use the no-wheel wording -- never `use  Quick` or `use .`."""
    import subprocess
    with tempfile.TemporaryDirectory() as td:
        home = os.path.join(td, "home")
        state = os.path.join(td, "state")
        prefs_path = os.path.join(td, "prefs.json")
        os.makedirs(home)
        env = dict(os.environ, HOME=home, USERPROFILE=home, GENIE_PREFS=prefs_path,
                   GENIE_STATE_DIR=state, GENIE_ROUTE_EXT="0",
                   GENIE_WHEEL_UPSTREAM=os.path.join(td, "nowhere"),
                   CLAUDE_CONFIG_DIR=os.path.join(home, ".claude"),
                   CODEX_HOME=os.path.join(home, ".codex"))
        script = os.path.join(HERE, "genie_router.py")

        def hook_ctx(prompt, cwd="", host="codex"):
            payload = {"prompt": prompt, "session_id": "missing-wheel", "cwd": cwd or td}
            p = subprocess.run([sys.executable, script, "--host", host],
                               input=json.dumps(payload, ensure_ascii=False),
                               capture_output=True, text=True, env=env, timeout=30)
            if p.returncode != 0:
                fails.append("missing-wheel hook rc=%d: %r" % (p.returncode, p.stderr[-160:]))
                return ""
            try:
                return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]
            except Exception:
                return ""

        ambiguous = hook_ctx("幫我做一個網站")
        if "use ." in ambiguous or "use  Quick" in ambiguous or "{wheel}" in ambiguous:
            fails.append("missing wheel leaves malformed ambiguous dispatch: %r" % ambiguous[:220])
        teach = hook_ctx("教我怎麼寫一個程式")
        if "use  Quick" in teach or "$genie-explain" not in teach:
            fails.append("missing wheel turns a teach question into a broken build order: %r" % teach[:220])
        no_examples = hook_ctx("什麼是 hook，不用比喻")
        if "$genie-explain" in no_examples or "no examples or analogies" not in no_examples:
            fails.append("examples=off conflicts with the teach dispatch: %r" % no_examples[:260])

        with open(prefs_path, "w", encoding="utf-8") as fh:
            json.dump({"level": "beginner", "blocks": {"research": "off"}}, fh)
        off = hook_ctx("幫我做一個網站")
        if "wheel" in off or "Once clear, use" in off:
            fails.append("research off still asks for prior art: %r" % off[:220])

        with open(prefs_path, "w", encoding="utf-8") as fh:
            json.dump({"level": "beginner", "blocks": {}}, fh)
        project = os.path.join(td, "project")
        os.makedirs(os.path.join(project, ".claude", "skills", "wheel"))
        open(os.path.join(project, ".claude", "skills", "wheel", "SKILL.md"), "w").close()
        claude_local = hook_ctx("幫我做一個網站", project, "claude")
        if "wheel skill (/wheel)" not in claude_local:
            fails.append("Claude project-local wheel is not visible to the router: %r" % claude_local[:220])
        codex_cross = hook_ctx("幫我做一個網站", project, "codex")
        if "$wheel" in codex_cross:
            fails.append("Codex treats a Claude-only project skill as installed: %r" % codex_cross[:220])
        os.makedirs(os.path.join(project, ".agents", "skills", "wheel"))
        open(os.path.join(project, ".agents", "skills", "wheel", "SKILL.md"), "w").close()
        codex_local = hook_ctx("幫我做一個網站", project, "codex")
        if "$wheel" not in codex_local:
            fails.append("Codex project-local wheel is not visible to the router: %r" % codex_local[:220])


def test_bad_envelope_is_not_a_prompt(fails):
    """stdin on the hook path is always the host's JSON. An unparseable payload
    used to fall through as the prompt, so the envelope got classified by
    whatever words it happened to contain."""
    for raw in ('{"prompt": "錯誤訊息" truncated',   # host wrote a partial line
                '["錯誤訊息"]',                      # valid JSON, wrong shape
                '"錯誤訊息"',
                ''):
        if r.hook(raw, "claude") != "":
            fails.append("bad envelope was classified: %r" % raw[:40])
    # a well-formed envelope still routes
    if "intent=" not in r.hook(json.dumps({"prompt": "幫我把專案跑起來"}), "claude"):
        fails.append("envelope check swallowed a real prompt")


def test_secret_detection(fails):
    """SECRET: line injected for high-confidence secret shapes; not for lookalikes.
    Log must not contain the secret value."""
    import io, contextlib, tempfile, os, json as _json

    # 6 secret shapes that should trigger
    secret_cases = [
        "sk-ant-TESTTESTTESTTESTTESTTEST",  # 20+ after sk-ant-
        "sk-TESTTESTTESTTESTTESTTESTTEST",  # 20+ after sk-
        "ghp_TESTTESTTESTTESTTESTTESTTESTTT",  # 30+ after ghp_ (30 chars)
        "github_pat_TESTTESTTESTTESTTESTTESTTESTTT",  # 30+ after github_pat_ (30 chars)
        "AK" + "IA" + "ABCDEFGHIJKLMNOP",  # 16 chars after AKIA
        "xo" + "xb-" + "TESTTESTTESTTEST",  # 10+ after xoxb-
        "AI" + "zaTESTTESTTESTTESTTESTTESTTESTTESTTEST",  # 35 after AIza
        "-----BEGIN " + "RSA " + "PRIVATE KEY-----" + "\n"
        + "TESTTESTTESTTESTTESTTESTTESTTESTTESTTEST",
    ]

    for secret in secret_cases:
        prompt = "幫我設定這個 key " + secret + " 謝謝"
        ctx = r.hook(_json.dumps({"prompt": prompt, "session_id": "t"}), "claude")
        if "SECRET:" not in ctx:
            fails.append("secret detection: missed %r -> %r" % (secret[:20], ctx[:120]))
        if secret in ctx:
            fails.append("secret detection: leaked secret into output: %r" % ctx[:120])

    # 3 non-matching patterns that should NOT trigger
    non_secret_cases = [
        "3f2a9c1d4e5b6a7f8091a2b3c4d5e6f708192a3b",  # 40-char git commit hash
        "550e8400-e29b-41d4-a716-446655440000",  # UUID
        "a/very/long/relative/path/to/some/project/file.py",  # long relative path
        "risk-assessment-for-the-quarterly-report",  # "sk-" inside a word
        "desk-booking-system-for-the-new-office",  # "sk-" inside a word
    ]

    for non_secret in non_secret_cases:
        prompt = "commit " + non_secret + " 是哪個"
        ctx = r.hook(_json.dumps({"prompt": prompt, "session_id": "t"}), "claude")
        if "SECRET:" in ctx:
            fails.append("secret detection: false positive on %r -> %r" % (non_secret[:20], ctx[:120]))

    # Log must not contain secret value
    tmp = tempfile.mkdtemp()
    log_path = os.path.join(tmp, "route.log")
    old_log = os.environ.get("GENIE_LOG")
    os.environ["GENIE_LOG"] = log_path
    try:
        secret = "sk-ant-TESTTESTTESTTESTTESTTEST"
        prompt = "幫我設定這個 key " + secret + " 謝謝"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r.hook(_json.dumps({"prompt": prompt, "session_id": "t"}), "claude")
        if os.path.exists(log_path):
            with open(log_path, encoding="utf-8") as fh:
                log_content = fh.read()
            if secret in log_content:
                fails.append("secret detection: secret leaked into log: %r" % log_content[:200])
    finally:
        if old_log is None:
            os.environ.pop("GENIE_LOG", None)
        else:
            os.environ["GENIE_LOG"] = old_log
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    # Even when router abstains (no intent, no DO), SECRET: line still appears
    saved = r.INTENTS["threshold"]
    try:
        r.INTENTS["threshold"] = 2.0  # force abstain
        secret = "sk-ant-TESTTESTTESTTESTTESTTEST"
        prompt = "幫我設定這個 key " + secret + " 謝謝"
        ctx = r.hook(_json.dumps({"prompt": prompt, "session_id": "t"}), "claude")
        if "SECRET:" not in ctx:
            fails.append("secret detection: missing SECRET on abstain: %r" % ctx)
        if "intent=" in ctx:
            fails.append("secret detection: abstain leaked intent: %r" % ctx)
        if "DO:" in ctx:
            fails.append("secret detection: abstain leaked DO: %r" % ctx)
    finally:
        r.INTENTS["threshold"] = saved


def test_prefs_refresh(fails):
    """Claude: non-default static prefs ride along every Nth prompt so user-chosen
    level/language state does not fade in a long session; off at 0; other prompts stay lean."""
    import json as _json
    old = {k: os.environ.get(k) for k in ("GENIE_STATE_DIR", "GENIE_PREFS_REFRESH")}
    prefs_path = os.environ["GENIE_PREFS"]
    try:
        with open(prefs_path, encoding="utf-8") as fh:
            saved_prefs = fh.read()
        with open(prefs_path, "w", encoding="utf-8") as fh:
            _json.dump({"level": "advanced"}, fh)
        for n, want in (("3", [False, False, True, False, False, True]), ("0", [False] * 4)):
            os.environ["GENIE_STATE_DIR"] = tempfile.mkdtemp(prefix="genie-refresh-")
            os.environ["GENIE_PREFS_REFRESH"] = n
            got = ["level=advanced" in r.hook(_json.dumps(
                {"prompt": "繼續做下一步吧謝謝你", "session_id": "rf"}), "claude") for _ in want]
            if got != want:
                fails.append("prefs refresh N=%s: got %r want %r" % (n, got, want))
    finally:
        with open(prefs_path, "w", encoding="utf-8") as fh:
            fh.write(saved_prefs)
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

def test_long_session_reminder(fails):
    """Long session reminder: triggers after threshold minutes, throttles, respects
    GENIE_LONG_SESSION_MIN=0, handles missing transcript_path gracefully."""
    import json as _json
    import tempfile
    import os
    import time
    from datetime import datetime, timezone, timedelta

    def _run_with_state(data, state_dir):
        """Run hook with GENIE_STATE_DIR set to state_dir."""
        old_state = os.environ.get("GENIE_STATE_DIR")
        os.environ["GENIE_STATE_DIR"] = state_dir
        try:
            return r.hook(_json.dumps(data), "claude")
        finally:
            if old_state is None:
                os.environ.pop("GENIE_STATE_DIR", None)
            else:
                os.environ["GENIE_STATE_DIR"] = old_state

    # Test 0: default (env unset) -> off, even at 200 minutes
    old_env0 = os.environ.pop("GENIE_LONG_SESSION_MIN", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            t_path = os.path.join(d, "t.jsonl")
            ts = (datetime.now(timezone.utc) - timedelta(minutes=200)).isoformat().replace("+00:00", "Z")
            with open(t_path, "w", encoding="utf-8") as f:
                f.write(_json.dumps({"type": "user", "timestamp": ts}) + "\n")
            data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s8", "transcript_path": t_path}
            ctx = _run_with_state(data, d)
            if "LONG SESSION" in ctx:
                fails.append("long session: default must be off: %r" % ctx[:200])
    finally:
        if old_env0 is not None:
            os.environ["GENIE_LONG_SESSION_MIN"] = old_env0

    # Tests 1-4 opt in with GENIE_LONG_SESSION_MIN=150
    old_env150 = os.environ.get("GENIE_LONG_SESSION_MIN")
    os.environ["GENIE_LONG_SESSION_MIN"] = "150"

    # Test 1: 151 minutes ago -> has LONG SESSION
    with tempfile.TemporaryDirectory() as d:
        t_path = os.path.join(d, "t.jsonl")
        ts = (datetime.now(timezone.utc) - timedelta(minutes=200)).isoformat().replace("+00:00", "Z")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"type": "user", "timestamp": ts}) + "\n")
        data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s9", "transcript_path": t_path}
        ctx = _run_with_state(data, d)
        if "LONG SESSION" not in ctx:
            fails.append("long session: 151+ min should trigger reminder: %r" % ctx[:200])
        if "this conversation has run 200 minutes" not in ctx:
            fails.append("long session: should show elapsed minutes: %r" % ctx[:200])

    # Test 2: Second call immediately -> no reminder (throttled)
    with tempfile.TemporaryDirectory() as d:
        t_path = os.path.join(d, "t.jsonl")
        ts = (datetime.now(timezone.utc) - timedelta(minutes=200)).isoformat().replace("+00:00", "Z")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"type": "user", "timestamp": ts}) + "\n")
        data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s9", "transcript_path": t_path}
        ctx1 = _run_with_state(data, d)
        ctx2 = _run_with_state(data, d)
        if "LONG SESSION" in ctx2:
            fails.append("long session: second call should be throttled: %r" % ctx2[:200])

    # Test 3: 10 minutes ago -> no reminder (under threshold)
    with tempfile.TemporaryDirectory() as d:
        t_path = os.path.join(d, "t.jsonl")
        ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"type": "user", "timestamp": ts}) + "\n")
        data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s10", "transcript_path": t_path}
        ctx = _run_with_state(data, d)
        if "LONG SESSION" in ctx:
            fails.append("long session: 10 min should not trigger: %r" % ctx[:200])

    # Test 4: No transcript_path -> no reminder
    with tempfile.TemporaryDirectory() as d:
        data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s11"}
        ctx = _run_with_state(data, d)
        if "LONG SESSION" in ctx:
            fails.append("long session: no transcript_path should not trigger: %r" % ctx[:200])

    if old_env150 is None:
        os.environ.pop("GENIE_LONG_SESSION_MIN", None)
    else:
        os.environ["GENIE_LONG_SESSION_MIN"] = old_env150

    # Test 5: GENIE_LONG_SESSION_MIN=0 -> no reminder
    old_env = os.environ.get("GENIE_LONG_SESSION_MIN")
    try:
        os.environ["GENIE_LONG_SESSION_MIN"] = "0"
        with tempfile.TemporaryDirectory() as d:
            t_path = os.path.join(d, "t.jsonl")
            ts = (datetime.now(timezone.utc) - timedelta(minutes=200)).isoformat().replace("+00:00", "Z")
            with open(t_path, "w", encoding="utf-8") as f:
                f.write(_json.dumps({"type": "user", "timestamp": ts}) + "\n")
            data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s12", "transcript_path": t_path}
            ctx = _run_with_state(data, d)
            if "LONG SESSION" in ctx:
                fails.append("long session: GENIE_LONG_SESSION_MIN=0 should disable: %r" % ctx[:200])
    finally:
        if old_env is None:
            os.environ.pop("GENIE_LONG_SESSION_MIN", None)
        else:
            os.environ["GENIE_LONG_SESSION_MIN"] = old_env

    # Test 6: Transcript without timestamp -> no reminder
    with tempfile.TemporaryDirectory() as d:
        t_path = os.path.join(d, "t.jsonl")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"type": "user", "message": "hello"}) + "\n")
        data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s13", "transcript_path": t_path}
        ctx = _run_with_state(data, d)
        if "LONG SESSION" in ctx:
            fails.append("long session: no timestamp in transcript should not trigger: %r" % ctx[:200])

    # Test 7: Invalid timestamp format -> no reminder
    with tempfile.TemporaryDirectory() as d:
        t_path = os.path.join(d, "t.jsonl")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"type": "user", "timestamp": "not-a-timestamp"}) + "\n")
        data = {"prompt": "繼續做下一步吧謝謝你", "session_id": "s14", "transcript_path": t_path}
        ctx = _run_with_state(data, d)
        if "LONG SESSION" in ctx:
            fails.append("long session: invalid timestamp should not trigger: %r" % ctx[:200])

    # Test 8: Reminder appears even when router abstains (no intent, no DO)
    with tempfile.TemporaryDirectory() as d:
        t_path = os.path.join(d, "t.jsonl")
        ts = (datetime.now(timezone.utc) - timedelta(minutes=200)).isoformat().replace("+00:00", "Z")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"type": "user", "timestamp": ts}) + "\n")
        data = {"prompt": "這個東西大概要怎麼辦才好", "session_id": "s15", "transcript_path": t_path}
        saved_threshold = r.INTENTS["threshold"]
        old_env8 = os.environ.get("GENIE_LONG_SESSION_MIN")
        os.environ["GENIE_LONG_SESSION_MIN"] = "150"
        try:
            r.INTENTS["threshold"] = 2.0  # force abstain
            ctx = _run_with_state(data, d)
            if old_env8 is None:
                os.environ.pop("GENIE_LONG_SESSION_MIN", None)
            else:
                os.environ["GENIE_LONG_SESSION_MIN"] = old_env8
            if "LONG SESSION" not in ctx:
                fails.append("long session: should appear even when router abstains: %r" % ctx[:200])
            if "intent=" in ctx:
                fails.append("long session: abstain should not leak intent: %r" % ctx[:200])
        finally:
            r.INTENTS["threshold"] = saved_threshold


def test_hook_stdin_is_utf8(fails):
    """Hosts send UTF-8 JSON. On Windows Python's stdin defaults to the ANSI
    code page (cp950), so every CJK prompt arrived as mojibake and routed to
    unsure. Feed raw UTF-8 bytes with a non-UTF-8 locale and expect the tag."""
    import subprocess
    env = dict(os.environ, PYTHONUTF8="0", PYTHONIOENCODING="cp950")
    p = subprocess.run([sys.executable, os.path.join(HERE, "genie_router.py")],
                       input=json.dumps({"prompt": "幫我把專案跑起來"}, ensure_ascii=False).encode("utf-8"),
                       capture_output=True, env=env)
    if b"intent=execute_request" not in p.stdout:
        fails.append("hook stdin not read as UTF-8: %r" % p.stdout[:80])


def test_selfcheck_never_writes_env_prefs(fails):
    """Installers run this file with the user's environment. Even when
    GENIE_PREFS points at the real prefs file, the self-check must isolate itself."""
    import subprocess
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "prefs.json")
        before = b'{"level":"expert","blocks":{"terms":"off"}}\n'
        with open(target, "wb") as fh:
            fh.write(before)
        env = dict(os.environ, GENIE_PREFS=target)
        p = subprocess.run([sys.executable, "-c", "import test_router"],
                           cwd=HERE, env=env, capture_output=True, timeout=20)
        if p.returncode != 0:
            fails.append("self-check import failed: %r" % p.stderr[-200:])
        with open(target, "rb") as fh:
            if fh.read() != before:
                fails.append("self-check overwrote GENIE_PREFS pointed at a real file")


def test_boundary_cases(fails):
    """Pytest entry for the boundary table; main() calls run_cases directly."""
    run_cases(CASES, fails, "boundary")


def test_eval_set_accuracy(fails):
    """Pytest entry for the dev-set scoring; main() calls run_eval_set directly."""
    run_eval_set(fails)


def main():
    fails = []
    # 10-18: 128 of 344 paid judge calls were these fixtures; the guard must fail loud.
    if r.rx.load_config("claude") is not None:
        fails.append("route_ext: tests can see a live route_ext config (set GENIE_ROUTE_EXT=0)")
    test_dispatch(fails)
    test_update_genie_runs_the_real_command(fails)
    test_self_update_exclusions(fails)
    test_options_are_not_padded(fails)
    test_local_tools_follow_level(fails)
    test_abstain_is_silent(fails)
    test_low_conf_gives_no_order(fails)
    test_claude_static_once(fails)
    test_long_regex_hit_is_a_guess(fails)
    test_risky_in_work_order_does_not_reask(fails)
    test_brief_is_said_once(fails)
    test_machine_turns_are_not_classified(fails)
    test_bad_envelope_is_not_a_prompt(fails)
    test_hook_stdin_is_utf8(fails)
    test_selfcheck_never_writes_env_prefs(fails)
    test_wheel_asks_are_sure(fails)
    test_embedding_fix_is_a_guess(fails)
    test_do_names_one_skill(fails)
    test_missing_wheel_never_leaves_a_placeholder(fails)
    test_secret_detection(fails)
    test_long_session_reminder(fails)
    test_prefs_refresh(fails)
    run_cases(CASES, fails, "boundary")
    run_eval_set(fails)
    test_missing_model_warns(fails)
    test_route_log(fails)
    # fallback must never crash
    r.MODEL_DIR = "/nonexistent"
    r._cache.clear()
    assert r.classify("把 h1 的字改成紅色")[0] in (r.INTENTS["default"], r.UNSURE)
    r.MODEL_DIR = os.environ.get("GENIE_MODEL_DIR", os.path.join(HERE, "model"))
    r._cache.clear()
    if fails:
        print("\nFAIL (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        sys.exit(1)
    print("\nPASS  %d boundary cases + dev set (per-class, safe=100%%) + dispatch + missing-model warning"
          % len(CASES))


if __name__ == "__main__":
    main()
