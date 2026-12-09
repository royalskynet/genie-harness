#!/usr/bin/env python3
"""Tiny Semantic Router for Genie Harness.

Codex `UserPromptSubmit` hook. Reads the hook JSON on stdin, prints ONE line
of developer context: `genie: intent=<label> conf=<high|low>`. AGENTS.md decides
what to do with the label, so Codex never spends reasoning on intent detection.

Two tiers, cheapest first:
  1. regex keywords            (0 ms, zero deps)
  2. static embeddings + cosine to intent centroids
     (~0.1 s, CPU only, dep: numpy; model = pruned potion-multilingual-128M,
      greedy longest-match tokenizer, int8 rows -> ~35 MB disk, ~60 MB RAM)

Below threshold the router stays silent: no `intent=` tag and no `DO:` line,
only the turn's prefs. An earlier version emitted `intent=unsure` with a DO
line telling the model to ask which of two readings was meant. 282 logged
routes say that was the wrong trade: 55% of real user turns land below the
threshold, and on those the host model already understands the message better
than a 128M cosine classifier does. A label it cannot stand behind overrides
that understanding -- the model asked a clarifying question instead of just
answering. Abstaining means abstaining: heuristics -> embedding -> say nothing.

Then it dispatches. The label alone made the model look up what to do in a
table; a beginner never types `$wheel`, so the hook says it outright: one `DO:`
line naming the skill to use this turn, followed by the turn's prefs. This is
the only UserPromptSubmit hook; prefs live in prefs.py.

Never fails loudly: any error -> default intent with conf=low.
CLI: `genie_router.py "some text"`  or  `echo text | genie_router.py --text`.
Hook: `genie_router.py [--host codex|claude]` with the hook JSON on stdin.
"""
import json

try:
    from diagnostics import record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timezone

import defer
import gate_log

HERE = os.path.dirname(os.path.abspath(__file__))
# install.sh puts the model in the checkout; the Claude Code plugin puts it in
# ~/.genie/model, because the plugin directory is replaced on every update.
MODEL_DIR = os.environ.get("GENIE_MODEL_DIR") or next(
    (d for d in (os.path.join(HERE, "model"), os.path.expanduser("~/.genie/model"))
     if os.path.isfile(os.path.join(d, "vocab.json"))), os.path.join(HERE, "model"))
INTENTS = json.load(open(os.path.join(HERE, "intents.json"), encoding="utf-8"))
UNSURE = "unsure"

# Long session reminder
# Opt-in (0 = off). The "long sessions crash" premise came from a since-fixed
# client memory leak; a default nag pushes /clear on users who need continuity.
LONG_SESSION_DEFAULT_MIN = 0
LONG_SESSION_THROTTLE_SEC = 30 * 60  # 30 minutes
# Claude gets the static prefs only at SessionStart; in a long session the system
# prompt, skills and tool output are English and the rules (language first) fade.
# Re-send them every Nth prompt. 0 = off.
PREFS_REFRESH_DEFAULT = 24


def _prefs_refresh_due(data):
    """True on every Nth prompt of a session. Counter in $GENIE_STATE_DIR/prefs-<sid>."""
    try:
        n = int(os.environ.get("GENIE_PREFS_REFRESH", str(PREFS_REFRESH_DEFAULT)))
    except ValueError:
        n = PREFS_REFRESH_DEFAULT
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "", data.get("session_id") or "")
    if n <= 0 or not safe_sid:
        return False
    state_dir = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    path = os.path.join(state_dir, "prefs-" + safe_sid)
    try:
        with open(path, encoding="utf-8") as f:
            count = int(f.read().strip() or "0") + 1
    except (OSError, ValueError):
        count = 1
    try:
        os.makedirs(state_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(count))
    except OSError:
        return False  # no counter, no refresh: never resend every turn
    return count % n == 0


def _advisor_intro_once(data, res, host):
    """The genie-advisor instruction line, once per enabled session.

    Off by default: no line, ever, until the user turns it on. The marker turn
    always re-introduces (an enable or a switch should be visible), otherwise
    one line per session, flagged in the state dir. Fails open to silence."""
    try:
        sys.path.insert(0, HERE)
        import advisor
        kind = advisor.configured({"advisor": res.get("advisor", "off")}, host)
        if kind == "off":
            return ""
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or "")) or "unknown"
        state = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
        flag = os.path.join(state, "advisor-introduced-%s" % sid)
        turned_this_message = any("advisor ->" in n for n in res.get("changes", []))
        if not turned_this_message and os.path.exists(flag):
            return ""
        os.makedirs(state, exist_ok=True)
        with open(flag, "w") as fh:
            fh.write(kind)
        return advisor.intro(host)
    except Exception:
        return ""


def _check_long_session(data):
    """Check if session has run long enough to warrant a reminder.
    Returns reminder string or None.
    Reads at most first 20 lines of transcript JSONL for first timestamp.
    Throttles via a mark file in $GENIE_STATE_DIR/long-<session_id>.
    """
    try:
        threshold = int(os.environ.get("GENIE_LONG_SESSION_MIN", str(LONG_SESSION_DEFAULT_MIN)))
    except Exception as _error:
        _diagnostic('genie_router', '_check_long_session', _error)
        threshold = LONG_SESSION_DEFAULT_MIN
    if threshold == 0:
        return None

    transcript_path = data.get("transcript_path")
    session_id = data.get("session_id")
    if not transcript_path or not session_id:
        return None

    # Sanitize session_id for filesystem
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "", session_id)
    if not safe_sid:
        return None

    # Read first timestamp from transcript (max 20 lines)
    ts = None
    try:
        with open(transcript_path, "r", encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i >= 20:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if "timestamp" in rec:
                        ts_str = rec["timestamp"]
                        # Parse ISO8601, handle Z suffix
                        if ts_str.endswith("Z"):
                            ts_str = ts_str[:-1] + "+00:00"
                        ts = datetime.fromisoformat(ts_str)
                        break
                except Exception as _error:
                    _diagnostic('genie_router', '_check_long_session', _error)
                    continue
    except Exception as _error:
        _diagnostic('genie_router', '_check_long_session', _error)
        return None

    if ts is None:
        return None

    # Ensure ts is timezone-aware
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    elapsed_min = int((now - ts).total_seconds() // 60)
    if elapsed_min < threshold:
        return None

    # Throttle: check mark file
    state_dir = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    mark_path = os.path.join(state_dir, f"long-{safe_sid}")
    try:
        os.makedirs(state_dir, exist_ok=True)
        if os.path.exists(mark_path):
            with open(mark_path, "r", encoding="utf-8") as f:
                last = int(f.read().strip() or "0")
            if time.time() - last < LONG_SESSION_THROTTLE_SEC:
                return None
        # Write new mark
        with open(mark_path, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
    except Exception as _error:
        _diagnostic('genie_router', '_check_long_session', _error)
        pass  # throttle is best-effort

    return (
        f"LONG SESSION: this conversation has run {elapsed_min} minutes. "
        f"Long sessions get slower and can crash. Before the next big step, "
        f"write a short progress summary, then suggest starting a fresh conversation "
        f"with /clear (/compact does not free memory)."
    )


# Route extension imports
try:
    sys.path.insert(0, HERE)
    import route_ext as rx
except Exception as _error:
    _diagnostic('genie_router', '_check_long_session', _error)
    rx = None


# "Update Genie" names one exact command, so it is not a research or build turn.
# 精靈 is what Chinese-speaking users call Genie. Verb first, or Genie then verb
# then "latest": "genie 更新後壞了" is a fix, not an update request.
SELF_UPDATE = re.compile(
    r"(?:更新|升級|升级|update|upgrade)\s*(?:一下\s*)?(?:the\s+)?(?:genie|精靈|精灵)"
    r"|(?:genie|精靈|精灵)\s*(?:要|可以)?\s*(?:更新|升級|升级|update|upgrade)\s*(?:到|to)?\s*"
    r"(?:最新|latest)", re.I)
SELF_UPDATE_EXCLUDE = re.compile(
    r"\b(?:not|never|don['’]t|how|why|when|where|whether)\b"
    r"|\b(?:should|can|could|would)\s+i\b"
    r"|不要|別|别|不想|不用|無需|无需|怎麼|怎么|如何|是否|要不要"
    r"|^(?:更新|升級|升级)\s*(?:genie|精靈|精灵)\s*[嗎吗][?？]?$", re.I)


def regex_tier(text):
    low = text.lower()
    # Asking for other people's solutions is research at any length; only a
    # stop case outranks it.
    for kw in INTENTS["intents"]["risky_action"].get("keywords", []):
        if re.search(kw, low):
            return "risky_action", "regex:" + kw
    if SELF_UPDATE.search(low) and not SELF_UPDATE_EXCLUDE.search(low):
        return "update_genie", "regex:self-update"
    for kw in INTENTS.get("wheel_sure", []):
        if re.search(kw, low):
            return "research_needed", "regex-wheel:" + kw
    # ponytail: first matching intent wins, order in intents.json = priority
    for name, spec in INTENTS["intents"].items():
        for kw in spec.get("keywords", []):
            if re.search(kw, low):
                return name, "regex:" + kw
    return None, None


_cache = {}
_warned = set()


def _warn_once(msg):
    """Print to stderr at most once per process. A hook runs one process per
    prompt, so this is once per prompt -- enough to be visible, not enough to
    be noise. C3: a silently degraded router is worse than a loud one."""
    if msg not in _warned:
        _warned.add(msg)
        sys.stderr.write(msg + "\n")


def _load_model():
    if "m" in _cache:
        return _cache["m"]
    import numpy as np

    pieces = json.load(open(os.path.join(MODEL_DIR, "vocab.json"), encoding="utf-8"))
    idx = {p: i for i, p in enumerate(pieces)}
    emb = np.load(os.path.join(MODEL_DIR, "emb_int8.npy"), mmap_mode="r")
    scale = np.load(os.path.join(MODEL_DIR, "scale.npy"))
    _cache["m"] = (idx, max(len(p) for p in pieces), emb, scale, np)
    return _cache["m"]


def tokenize(text):
    """Metaspace + greedy longest match. ponytail: greedy not Viterbi; agreed 10/10
    with the official tokenizer on router labels, swap in `tokenizers` if it drifts."""
    idx, maxlen, _, _, _ = _load_model()
    s = "▁" + unicodedata.normalize("NFKC", text).replace(" ", "▁")
    out, i, n = [], 0, len(s)
    while i < n:
        for L in range(min(maxlen, n - i), 0, -1):
            j = idx.get(s[i:i + L])
            if j is not None:
                out.append(j)
                i += L
                break
        else:
            i += 1  # unknown char: skip
    return out


def embed(text):
    _, _, emb, scale, np = _load_model()
    ids = tokenize(text)
    if not ids:
        return None
    v = (emb[ids].astype(np.float32) * scale[ids][:, None]).mean(0)
    n = np.linalg.norm(v)
    return v / n if n else None


def _centroids():
    if "c" in _cache:
        return _cache["c"]
    np = _load_model()[4]
    cents = {}
    for name, spec in INTENTS["intents"].items():
        vs = [v for v in (embed(e) for e in spec["examples"]) if v is not None]
        if vs:
            c = np.mean(vs, 0)
            cents[name] = c / np.linalg.norm(c)
    _cache["c"] = cents
    return cents


def embedding_tier(text):
    v = embed(text)
    if v is None:
        return None, 0.0
    best, score = None, -1.0
    for name, c in _centroids().items():
        s = float(v @ c)
        if s > score:
            best, score = name, s
    return best, score


def classify(text):
    """-> (intent, score, why). `intent` is UNSURE when the router abstains."""
    text = (text or "").strip()
    if not text:
        return UNSURE, 0.0, "empty"
    name, why = regex_tier(text)
    if name:
        # A keyword in a long message is usually incidental ("...commit 是什麼
        # 是否有必要" is not a teach_me). Past the cap the hit is a guess: tag
        # it, score it below high_threshold so it gets no DO line. risky_action
        # stays sure at any length -- the stop case must not soften.
        # ponytail: char count, so English gets the same cap as CJK; measure
        # per-script from route.log if English long-hits show up.
        prose = SECRET_RUN.sub("", text)  # a pasted key or path is not wording
        if len(prose) > INTENTS.get("regex_sure_len", 40) and name != "risky_action" \
                and not why.startswith("regex-wheel:"):
            return name, 0.5, "regex-long:" + why[len("regex:"):]
        return name, 1.0, why
    try:
        name, score = embedding_tier(text)
    except Exception as e:  # model missing / broken -> stay useful
        _warn_once("genie-router: embedding model unavailable at %s (%s: %s); "
                   "falling back to the default intent. Accuracy is degraded."
                   % (MODEL_DIR, type(e).__name__, e))
        return INTENTS["default"], 0.0, "fallback:" + type(e).__name__
    if name is None or score < INTENTS["threshold"]:
        return UNSURE, score, "below-threshold"
    return name, score, "embedding"


def confidence(intent, score, why):
    """short regex hit = certain; the rest needs to clear high_threshold."""
    if why.startswith(("regex:", "regex-wheel:")):
        return "high"
    if intent == UNSURE or why.startswith(("fallback:", "empty")):
        return "low"
    # "Broken" is a fact about the world, not a tone: embeddings put praise,
    # medical questions and design asks here (10-04..07 log: 48 embedding-only
    # fix_request at conf=high; the sampled ones were none of them broken
    # things). Keywords only.
    if intent in INTENTS.get("embed_never_high", ()):
        return "low"
    return "high" if score >= INTENTS.get("high_threshold", 0.55) else "low"


# Calibration log: one JSONL line per classified prompt, so "the router gets
# this label wrong" is a claim you can check instead of argue about. Purely
# local, opt-out, redacted, and fail-open -- a broken log must never cost the
# user their routing line.
LOG_MAX_BYTES = 1024 * 1024
# API keys, tokens, long paths: any run of 24+ url-safe chars is opaque, not prose.
SECRET_RUN = re.compile(r"[A-Za-z0-9_\-]{24,}")

# High-confidence secret shapes with known prefixes. Only these trigger the
# SECRET: injection line -- the generic SECRET_RUN is too noisy for that.
SECRET_SHAPES = [
    re.compile(r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9])xox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<![A-Za-z0-9])-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def log_path():
    """`GENIE_LOG` wins (a path, or "0" to opt out); default under the real home
    dir, resolved late so a test or the hook's HOME override is honoured."""
    env = os.environ.get("GENIE_LOG")
    if env == "0":
        return None
    if env:
        return os.path.expanduser(env)
    return os.path.join(os.path.expanduser("~/.genie"), "route.log")


def _append_line(path, line):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    # Rotate before appending so a full file is never the one we add to: the
    # previous file stays whole as route.log.1 and the new one starts empty.
    if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
        os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def log_route(text, intent, score, via, conf, ext=None):
    """Append one redacted JSONL record. Every error is swallowed: the hook's
    job is to route, and a permission error in $HOME is not the user's problem
    to solve mid-prompt.

    `GENIE_REPLAY=1` marks the record `"replay": true`. Replaying the log
    through the router to measure a change is the obvious way to test one, and
    it writes every input back as a fresh route: a few hundred of those bury
    the real traffic, and afterwards nothing tells them apart except a guess at
    write density. Set it when feeding the router anything but a live prompt.
    `GENIE_LOG=0` still drops the record entirely.
    `ext` is written only when the route extension ran (non-None)."""
    try:
        path = log_path()
        if not path:
            return
        clean = SECRET_RUN.sub("[REDACTED]", (text or "")[:200])
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "intent": intent, "score": round(float(score), 2),
               "via": via, "conf": conf, "text": clean}
        if ext is not None:
            rec["ext"] = ext
        if os.environ.get("GENIE_REPLAY") not in (None, "", "0"):
            rec["replay"] = True
        _append_line(path, json.dumps(rec, ensure_ascii=False))
    except Exception as _error:
        _diagnostic('genie_router', 'log_route', _error)
        pass


# How each host names a skill. Codex: `$wheel`. Claude Code loads Genie as a
# plugin, so its skills are namespaced and invoked through the Skill tool.
SKILL_REF = {"codex": "$%s", "claude": "the genie-harness:%s skill"}
# wheel left the plugin (royalskynet/wheel-it): on Claude Code it is a user-level
# skill or /wheel command, never `genie-harness:wheel`, which no longer exists.
WHEEL_REF = {"codex": "$wheel", "claude": "the wheel skill (/wheel)"}

# "At most 3 options (simplest -> balanced -> freest)" read as a form with three
# slots: models filled all three even when the evidence picked one, inventing a
# "balanced" choice nobody would take. That is false balance shaped as a menu.
# Shared by DO and DO_NO_WHEEL so the two cannot drift apart.
OPTIONS = ("1 to 3 options, real contenders only (simplest -> balanced -> freest); "
           "if one clearly wins, give just that one and say in one line why the others "
           "lost. Never pad to 3")
ASK_CONSTRAINT = (
    "Never answer only that you cannot. Ask ONE question that first pins down the limiting "
    "constraint. If the goal is clear across plausible readings, ask what must not be touched, "
    "whether spending is allowed, or who will see the result, instead of asking for the goal again. "
    "If the goal is still unclear, offer at most 3 concrete readings of what you can do here "
    "(e.g. a free app or a script), phrased like 'Do you mean A or B? I can ...'. "
    "Say in one plain sentence any part you physically cannot do (e.g. hold a camera)."
)
ASSUMPTIONS = ("After acting, end with a short ASSUMPTIONS list on the last line: "
               "'I worked under these assumptions: …'.")

# intent -> what to do this turn. `{wheel}` etc. become host skill references.
# Wheel-first is the point: once the user's goal is known, find what already
# does it before proposing how. A beginner cannot judge a hand-rolled plan.
DO = {
    # "MUST ... first" is deliberate: a soft "run X" was skipped ~1 in 4 turns
    # in headless Claude Code runs, because the model already "knew" an answer.
    "build_request": "the user wants something that does a job. Your FIRST action this "
                     "turn MUST be {wheel} (Quick), before writing any reply, even if you "
                     "think you know the answer: apps, services, built-in features, "
                     "packages or templates that already do it. Then the verdict in plain "
                     "words and " + OPTIONS + ". Recommend one and wait for their go-ahead "
                     "before building.",
    "research_needed": "your FIRST action this turn MUST be {wheel}, before answering: "
                       "official docs, community consensus, mature repos. Versions and "
                       "prices from official pages, not memory.",
    "execute_request": "use {genie-execute}: do every reversible step in one go, stop only "
                       "before an irreversible one. A new dependency with 2+ candidates -> "
                       "{wheel} first.",
    "fix_request": "use {genie-fix}: something that used to work is broken. Reproduce it "
                   "and read the exact error first. If the cause is not obvious, search the "
                   "exact error text with {wheel}. Fix the cause, not the symptom, then rerun and paste the "
                   "real output. Two failed fixes -> stop and run {wheel}; do not try a third "
                   "variant.",
    "clear_request": "just do it, run it, then say in one line what changed.",
    "teach_me": "use {genie-explain} ({genie-terms} for the one key term); end by checking "
                "they understood.",
    "user_confused": "use {genie-explain}: find the one point they are stuck on and "
                     "re-explain only that, in plain words, every term glossed; one "
                     "analogy at their level, at most 3 sentences; end by asking which "
                     "part is still unclear. Stay at that level for the rest of the "
                     "conversation.",
    "risky_action": "say in one plain sentence what this does and whether it can be undone, "
                    "then wait for a yes.",
    # A long message that only mentions push / delete / rm is usually a work
    # order or an approved plan. Waiting for a yes there re-asks what the user
    # already ordered: Codex sessions stopped on "是否開始？" with the plan approved.
    "risky_ordered": "this message mentions an action that cannot be undone or is seen by "
                     "others. If the message itself orders that exact action (a work order, "
                     "a plan they approved), do it, then say what it did and whether it can "
                     "be undone. Stop for a yes only on such an action the message does not "
                     "already order.",
    "ambiguous_request": ASK_CONSTRAINT + " Once the goal is clear, run {wheel} before proposing how.",
    "continue": "they are answering your last message (a yes or a pick). Carry on with that "
                "plan; do not ask again.",
    "update_genie": "they want Genie (精靈) itself updated to the latest version. Run this "
                    "yourself now, do not hand it to them: `{update}`. Paste the last lines "
                    "of its real output. Then say in one sentence that it takes effect after "
                    "restarting {host_name}, and that their settings in ~/.genie are kept.",
    # No entry for UNSURE on purpose: hook() returns prefs only and never calls
    # dispatch() for it. See the module docstring.
    # model missing (e.g. still downloading): the label is a placeholder, so
    # hand the judgment back instead of dispatching "just do it".
    "degraded": "the intent router could not classify this message (model unavailable). "
                "Judge it yourself: if they want something built or a tool chosen, your "
                "FIRST action MUST be {wheel}; if it is irreversible, confirm first.",
}
WHEEL_INTENTS = ("build_request", "research_needed")
# Intents where doing something beats describing it, so a senior user should be
# pointed at what is already installed rather than at a fresh design.
LOCAL_TOOL_INTENTS = ("build_request", "research_needed", "execute_request",
                      "clear_request", "fix_request")
LOCAL_TOOL_LEVELS = ("advanced", "expert")
# Wheel answers "does a wheel exist?". This asks the narrower question that only
# someone senior should be told: what can I run right now, here. Beginner and
# intermediate users get it as noise -- they cannot read `--help`, and a list of
# tools to try is another thing to fail at.
LOCAL_TOOLS = " Prefer what is already on this machine (skills, CLIs via `--help`, repo scripts)."
# The user turned research off: same flow, no prior-art search.
DO_NO_WHEEL = {
    "build_request": "the user wants something that does a job (research is off, so no "
                     "prior-art search). Give " + OPTIONS + ". Recommend one and wait for "
                     "their go-ahead before building.",
    "research_needed": "answer from official docs (research is off, so no wider search); "
                       "say how current your source is.",
    "execute_request": "use {genie-execute}: do every reversible step in one go, stop only "
                       "before an irreversible one.",
    "fix_request": "use {genie-fix}: something that used to work is broken. Reproduce it "
                   "and read the exact error first (research is off, so no wider search). Fix the cause, not "
                   "the symptom, then rerun and paste the real output. Two failed fixes -> "
                   "stop and report that instead of trying a third variant.",
    "ambiguous_request": ASK_CONSTRAINT,
    "degraded": "the intent router could not classify this message (model unavailable). "
                "Judge it yourself; if it is irreversible, confirm first.",
}


FIXINDEX_FIRST = (" Before anything else run `fixindex find \"<exact error>\"` (their fix log); "
                  "follow a matching entry. After the fix, record it with `fixindex fi`.")

# UserPromptSubmit is a shared pipe: the host also sends turns nobody typed --
# a finished background task, the stdout of a slash command, a pasted block.
# 23 of 282 logged routes were those, and 14 came back `fix_request`, because a
# task report quotes the error it already handled. A label on a machine turn is
# worse than no label: it dispatches skills for work the user never asked for.
# So drop the turn here rather than tighten the classifier -- when a classifier
# misfires, first check its input is the thing it should be classifying.
NOT_USER_TURN = re.compile(
    r"\s*(?:<\s*(?:task-notification|local-command-stdout|local-command-stderr|"
    r"command-message|command-name|command-args|system-reminder|pasted_content|"
    r"function_results|user-prompt-submit-hook)\b"
    r"|\[(?:Artifact comment sent to Claude|Request interrupted)\b)", re.I)


def wheel_ref(res, host):
    """Who looks for prior art this turn, or "" when nobody does."""
    handed = res.get("handed_off", {})
    if handed.get("research"):
        return "%s (the user's prior-art tool)" % handed["research"]
    if res.get("blocks", {}).get("research") == "off":
        return ""
    return WHEEL_REF.get(host, WHEEL_REF["codex"])


LOW_WHEEL_DO = "DO: Run %s (Quick) before designing, installing, or choosing."

LOW_BUILD_WORDS = re.compile(
    r"\b(?:build|create|make|write|implement|install|choose|pick|select)\b"
    r"|做一個|做個|寫一個|寫個|幫我寫|開發|實作|安裝|裝一個|選一個|選哪一?個|哪個好", re.I)


def advance_clarification(session_id, intent):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))
    if not sid:
        return False
    root = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    path = os.path.join(root, "previous-ambiguous-" + sid)
    try:
        if intent == "ambiguous_request":
            os.makedirs(root, exist_ok=True)
            with open(path, "a"):
                pass
        else:
            os.unlink(path)
            return True
    except Exception:
        pass
    return False


# ponytail: surface cues only; inspect the shadow hits before widening the vocabulary.
SPEC_TARGET = re.compile(
    r"\b(?:app|api|script|website|site|report|table|file|repo|package|tool|service|branch)\b"
    r"|檔案|腳本|網站|程式|工具|報告|表格|套件|分支|專案|服務"
    r"|`[^`\n]+`|(?:^|\s)(?:[\w.-]+/[\w./-]+|[\w-]+\.[a-z]{1,8})\b"
    r"|\b(?:build|create|make|write|install|run|deploy)\s+(?:(?:an?|the)\s+)?"
    r"(?!(?:an?|the|it|this|that|something|anything|thing|stuff|now|again)\b)[\w@./-]+", re.I)
SPEC_DONE = re.compile(
    r"\b(?:acceptance|definition of done|done when|until|so that|"
    r"(?:must|should) (?:return|output|show|produce|support|pass)|(?:tests?|checks?) pass)\b"
    r"|驗收|完成條件|做到|直到|能夠|要能|輸出|回傳|通過測試", re.I)


def log_spec_gap(intent, text):
    if (intent in ("build_request", "execute_request")
            and not SPEC_TARGET.search(text) and not SPEC_DONE.search(text)):
        gate_log.record("clarify", "spec_gap", kind="would_be_ambiguous")


HOST_NAME = {"codex": "Codex", "claude": "Claude Code"}


def update_cmd(host):
    """The update command for this install. Codex runs the router from its own
    checkout, so the parent of HERE is the directory to update. The latest
    update.sh is fetched and run, never the local copy: an old copy cannot
    cross a rewritten history (README, Update).
    Claude Code: refresh the marketplace, then run its (now latest)
    safe_update.py, which keeps the old version for sessions still running it.
    Falls back to the plain update when the marketplace copy has no such file."""
    if host == "claude":
        plain = "claude plugin update genie-harness@genie-harness"
        try:
            with open(os.path.expanduser("~/.claude/plugins/known_marketplaces.json"),
                      encoding="utf-8") as fh:
                loc = json.load(fh)["genie-harness"]["installLocation"]
        except (OSError, ValueError, KeyError, TypeError):
            return "claude plugin marketplace update genie-harness && " + plain
        f = shlex.quote(os.path.join(loc, "router", "safe_update.py"))
        return ("claude plugin marketplace update genie-harness && "
                "if [ -f %s ]; then python3 %s genie-harness@genie-harness; else %s; fi"
                % (f, f, plain))
    d = shlex.quote(os.path.dirname(HERE))
    return ("git -C %s fetch -q origin main && bash <(git -C %s show FETCH_HEAD:update.sh) %s"
            % (d, d, d))


def dispatch(intent, res, host="codex"):
    """-> the `DO:` line. `res` is prefs.resolve(); research off or handed to
    another tool changes who looks for prior art, never whether we ask first."""
    ref = SKILL_REF.get(host, SKILL_REF["codex"])
    do = DO.get(intent, DO["clear_request"])
    blocks, handed = res.get("blocks", {}), res.get("handed_off", {})
    # prefs.BUILD saw "about to build" even though the label is something else
    if intent not in WHEEL_INTENTS + ("risky_action", "continue") and \
            blocks.get("research") == "on" and "research" in res.get("turn_overrides", {}):
        if intent == "ambiguous_request":
            do += " Use Quick for that check."
        else:
            do = DO["build_request"]
    wheel = wheel_ref(res, host)
    if not wheel:
        do = DO_NO_WHEEL.get(intent, do)
    # A DO line that names a block the user switched off is an order the model
    # has to disobey; it learns to skip DO lines. Name only what is on.
    if intent == "teach_me":
        if blocks.get("terms") == "off":
            do = do.replace(" ({genie-terms} for the one key term)", "")
        if blocks.get("examples") == "off":
            do = do.replace("use {genie-explain}", "answer directly, no examples or analogies")
    names = ("genie-execute", "genie-explain", "genie-terms", "genie-fix")
    line = "DO: " + do.format(wheel=wheel, update=update_cmd(host),
                              host_name=HOST_NAME.get(host, host),
                              **{n: ref % n for n in names})
    # The user's own fix log knows this machine's past breakages; ask it before the web.
    if intent == "fix_request" and shutil.which("fixindex"):
        line += FIXINDEX_FIRST
    if res.get("level") in LOCAL_TOOL_LEVELS and intent in LOCAL_TOOL_INTENTS:
        line += LOCAL_TOOLS
    return line


def _run_ext(cmd, payload, timeout):
    """Run a configured extension command; stdout on rc=0, else "". Never raises."""
    try:
        p = subprocess.run(cmd, input=json.dumps(payload, ensure_ascii=False),
                           capture_output=True, text=True, timeout=timeout)
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception as _error:
        _diagnostic('genie_router', '_run_ext', _error)
        return ""


def route_ext(data, text, host, intent, conf):
    """User routing table + tier + optional escalate/turn commands, all
    configured in route_ext.json (see route_ext.load_config). Returns (lines, ext_log); ([], None)
    when no config. Shadow mode logs the decision but injects nothing and
    skips turn_cmd, so the L1 gate stays with whoever owns it today."""
    cfg = rx.load_config(host)
    if cfg is None or not rx.eligible(text):
        return [], None
    table = os.path.expanduser(cfg.get("table") or "")
    md = open(table, encoding="utf-8").read() if table and os.path.isfile(table) else ""
    routes = rx.parse_routes(md, cfg.get("heading") or "任務路由表")
    hit, _m, strong = rx.match(routes, text)
    shadow = bool(cfg.get("shadow"))
    route, tier, ask, esc, phase = hit, None, False, None, None
    # Strong local hit is decided for free; everything else (weak hit or no
    # hit at all) is the grey band the escalate command exists for.
    if not strong and cfg.get("escalate_cmd"):
        cmd = list(cfg["escalate_cmd"]) + (["--dry"] if shadow else [])
        out = _run_ext(cmd, {"prompt": text, "transcript_path": data.get("transcript_path", ""),
                             "cwd": data.get("cwd") or os.getcwd(), "session_id": data.get("session_id", ""),
                             "routes": [{"when": r["when"], "action": r["action"]} for r in routes]}, 4)
        try:
            res = json.loads(out.splitlines()[-1]) if out else {}
        except ValueError:
            res = {}
        esc = res.get("status") or "fail"
        if esc == "ok":
            tier = res.get("tier") if res.get("tier") in ("L0", "L1", "L2") else None
            idx = res.get("route")
            # The judge saw the prompt and abstained: that is a verdict, so
            # the weak hit is dropped rather than patched back in.
            route = routes[idx - 1] if isinstance(idx, int) and 1 <= idx <= len(routes) else None
            ask = bool(res.get("ask_first"))
            phase = res.get("phase")
    if tier is None and conf == "high":
        tier = {"risky_action": "L2", "fix_request": "L1"}.get(intent)
    fix = tier == "L1" or phase == "debugging" or (route is not None and rx.is_fix_row(route))
    lines = []
    if not shadow:
        parts = []
        if route:
            parts.append("路由：%s → %s" % (route["when"], route["action"]))
        if tier:
            parts.append("級別 %s" % tier)
        if parts:
            line = "[genie route] " + "｜".join(parts)
            if tier == "L2" and not (route and "wheel" in route["action"]):
                line += "｜動手前先跑 `/wheel` 找最好解法"
            if ask:
                line += "｜有歧義且錯了要重來：先查檔確認，查不到再問使用者"
            lines.append(line + "。照此路由直接執行，不再自行重判；與鐵則衝突以鐵則為準。")
        # Every live eligible turn: turn_cmd clears the previous L1 gate even
        # when this turn opens none.
        if cfg.get("turn_cmd"):
            out = _run_ext(list(cfg["turn_cmd"]), {"prompt": text, "session_id": data.get("session_id", ""), "fix": fix}, 3)
            if out:
                lines.append(out)
    ext = {"len": len(text.strip()), "hit_kw": hit["kw"] if hit else None, "strong": bool(hit and strong),
           "esc": esc, "tier": tier, "route_when": route["when"] if route else None, "fix": fix, "shadow": shadow}
    return lines, ext


def arm_wheel_gate(data, intent, order, ext_log, res, host):
    """Open the wheel gate when this turn must not build before it searches.

    Only on an order (conf=high wheel intent) or an L2 route -- a guess must not
    deny a tool call. The gate itself lives in wheel_gate.py; this is the only
    place that opens it, so research=off or handed to another tool means no gate.
    Fails open: a missing or broken gate module is one less reminder, not an error.
    """
    try:
        if not wheel_ref(res, host):
            return
        tier = (ext_log or {}).get("tier")
        if not ((order and intent in WHEEL_INTENTS) or tier == "L2"):
            return
        sys.path.insert(0, HERE)
        import wheel_gate
        wheel_gate.open_gate(data.get("session_id"))
    except Exception as e:
        sys.stderr.write("genie-router: wheel gate not armed (%s)\n" % e)


# A work order or pasted plan, not a one-line command. A one-liner that says
# force push still waits for a yes; a 40-line plan that mentions push does not.
# ponytail: line/char count only; if real one-line orders run long, add a
# structure signal (headings, numbered steps) from route.log samples.
WORK_ORDER_LINES = 5
WORK_ORDER_CHARS = 400


def is_work_order(text):
    prose = SECRET_RUN.sub("", text or "")
    lines = [l for l in prose.splitlines() if l.strip()]
    return len(lines) >= WORK_ORDER_LINES or len(prose) > WORK_ORDER_CHARS


def hook(raw, host="codex"):
    """UserPromptSubmit: tag + DO + prefs, without an intent tag when the router
    abstains, or nothing at all when the turn is not the user talking.
    Fails open per part."""
    try:
        data = json.loads(raw)
    except Exception as _error:
        _diagnostic('genie_router', 'hook', _error)
        # stdin on this path is always the host's hook JSON. Treating an
        # unparseable payload as the prompt classifies the envelope itself.
        return ""
    if not isinstance(data, dict):
        return ""
    text = data.get("prompt") or data.get("user_prompt") or data.get("message") or ""
    if not isinstance(text, str) or not text.strip():
        return ""
    if NOT_USER_TURN.match(text):
        return ""
    # Secret detection: if the prompt contains a high-confidence secret shape,
    # inject a one-line warning into additionalContext. This runs even when the
    # router abstains (no intent tag, no DO line).
    secret_hit = any(p.search(text) for p in SECRET_SHAPES)
    intent, score, why = classify(text)
    conf = confidence(intent, score, why)
    if os.environ.get("GENIE_DEBUG"):
        sys.stderr.write("genie: %s score=%.2f conf=%s via=%s\n" % (intent, score, conf, why))
    # Abstaining: prefs are knowledge (language, the 4 stop cases, clarity) and
    # hold every turn. The intent tag is a judgment, so it is only stated when
    # the router has one.
    abstain = intent == UNSURE
    degraded = why.startswith("fallback:")
    # Intent-based orders need a sure route. Keyword-based wheel and follow-up
    # orders below don't promote a low-confidence route or arm the wheel gate.
    order = not abstain and (conf == "high" or degraded)
    was_ambiguous = advance_clarification(data.get("session_id"), intent)
    log_spec_gap(intent, text)
    lines = [] if abstain else ["genie: intent=%s conf=%s" % (intent, conf)]
    if secret_hit:
        lines.append(
            "SECRET: the user just pasted what looks like a credential. "
            "Do not repeat its value, do not write it into any file or commit. "
            "In one plain sentence, suggest keeping it in an environment variable or the macOS Keychain instead."
        )

    # Long session reminder: runs even when router abstains
    long_session_reminder = _check_long_session(data)
    if long_session_reminder:
        lines.append(long_session_reminder)

    ext_log = None
    if rx is not None:
        try:
            ext_lines, ext_log = route_ext(data, text, host, intent, conf)
            lines.extend(ext_lines)
        except Exception as e:  # extension broken: plain genie output
            sys.stderr.write("genie-router: route_ext failed (%s)\n" % e)

    do_intent = "degraded" if degraded else intent
    if intent == "risky_action" and is_work_order(text):
        do_intent = "risky_ordered"
    assumptions = intent == "continue" and was_ambiguous
    try:
        sys.path.insert(0, HERE)
        import prefs
        res = prefs.resolve(text)
        do_line = dispatch(do_intent, res, host) if order else ""
        if not order and conf == "low" and LOW_BUILD_WORDS.search(text):
            ref = wheel_ref(res, host)
            if ref:
                do_line = LOW_WHEEL_DO % ref
        if assumptions:
            do_line = (do_line + " " if do_line else "DO: ") + ASSUMPTIONS
        if do_line:
            lines.append(do_line)
        arm_wheel_gate(data, intent, order, ext_log, res, host)
        adv_line = _advisor_intro_once(data, res, host)
        if adv_line:
            lines.append(adv_line)
        # Claude gets the static prefs once from SessionStart; Codex has no such hook.
        due = host == "claude" and _prefs_refresh_due(data)
        ctx = prefs.render_context(res, host, "turn" if host == "claude" else "all", full=due)
        if due and not ctx.startswith("[genie prefs]"):
            ctx = "\n".join(c for c in (prefs.render_context(res, host, "static"), ctx) if c)
        if ctx:
            lines.append(ctx)
    except Exception as e:  # prefs broken: still route
        sys.stderr.write("genie-router: prefs unavailable (%s)\n" % e)
        if order:
            lines.append(dispatch(do_intent, {}, host) + (" " + ASSUMPTIONS if assumptions else ""))
        elif assumptions:
            lines.append("DO: " + ASSUMPTIONS)

    log_route(text, intent, score, why, conf, ext_log)
    return "\n".join(lines)


def main():
    argv = sys.argv[1:]
    host = "codex"
    if argv[:1] == ["--host"] and len(argv) > 1:
        host, argv = argv[1], argv[2:]
    if not argv:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        ctx = hook(raw, host)
        # Notes the Stop gates deferred last turn (defer.py) ride in front of the tag.
        try:
            note = defer.drain(json.loads(raw).get("session_id"))
        except Exception as _error:
            _diagnostic('genie_router', 'main', _error)
            note = ""
        if note:
            ctx = note + ("\n" + ctx if ctx else "")
        if ctx:
            json.dump({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": ctx,
            }}, sys.stdout)
        return
    text = sys.stdin.buffer.read().decode("utf-8", "replace") if argv[0] == "--text" else " ".join(argv)
    intent, score, why = classify(text)
    conf = confidence(intent, score, why)
    if os.environ.get("GENIE_DEBUG"):
        sys.stderr.write("genie: %s score=%.2f conf=%s via=%s\n" % (intent, score, conf, why))
    print("genie: intent=%s conf=%s" % (intent, conf))


if __name__ == "__main__":
    main()
