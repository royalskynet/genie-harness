#!/usr/bin/env python3
import json
try:
    from gate_common import diag_record as _diagnostic
except Exception:
    def _diagnostic(*args):
        pass
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
import gate_common
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.environ.get("GENIE_MODEL_DIR") or next( (d for d in (os.path.join(HERE, "model"), os.path.expanduser("~/.genie/model")) if os.path.isfile(os.path.join(d, "vocab.json"))), os.path.join(HERE, "model"))
INTENTS = json.load(open(os.path.join(HERE, "intents.json"), encoding="utf-8"))
ROUTE_DATA = json.load(open(os.path.join(HERE, "route_data.json"), encoding="utf-8"))
RRX = lambda key: re.compile(ROUTE_DATA[key], re.I)
UNSURE = "unsure"
LONG_SESSION_DEFAULT_MIN = 0
LONG_SESSION_THROTTLE_SEC = 30 * 60  # 30 minutes
PREFS_REFRESH_DEFAULT = 24
def _prefs_refresh_due(data):
    try: n = int(os.environ.get("GENIE_PREFS_REFRESH", str(PREFS_REFRESH_DEFAULT)))
    except ValueError: n = PREFS_REFRESH_DEFAULT
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "", data.get("session_id") or "")
    if n <= 0 or not safe_sid: return False
    state_dir = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    path = os.path.join(state_dir, "prefs-" + safe_sid)
    try:
        with open(path, encoding="utf-8") as f:
            count = int(f.read().strip() or "0") + 1
    except (OSError, ValueError): count = 1
    try:
        os.makedirs(state_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(count))
    except OSError:
        return False  # no counter, no refresh: never resend every turn
    return count % n == 0
def _check_long_session(data):
    try: threshold = int(os.environ.get("GENIE_LONG_SESSION_MIN", str(LONG_SESSION_DEFAULT_MIN)))
    except Exception as _error:
        _diagnostic('genie_router', '_check_long_session', _error)
        threshold = LONG_SESSION_DEFAULT_MIN
    if threshold == 0: return None
    transcript_path = data.get("transcript_path")
    session_id = data.get("session_id")
    if not transcript_path or not session_id: return None
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "", session_id)
    if not safe_sid: return None
    ts = None
    try:
        with open(transcript_path, "r", encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i >= 20: break
                line = line.strip()
                if not line: continue
                try:
                    rec = json.loads(line)
                    if "timestamp" in rec:
                        ts_str = rec["timestamp"]
                        if ts_str.endswith("Z"): ts_str = ts_str[:-1] + "+00:00"
                        ts = datetime.fromisoformat(ts_str)
                        break
                except Exception as _error:
                    _diagnostic('genie_router', '_check_long_session', _error)
                    continue
    except Exception as _error:
        _diagnostic('genie_router', '_check_long_session', _error)
        return None
    if ts is None: return None
    if ts.tzinfo is None: ts = ts.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    elapsed_min = int((now - ts).total_seconds() // 60)
    if elapsed_min < threshold: return None
    state_dir = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    mark_path = os.path.join(state_dir, f"long-{safe_sid}")
    try:
        os.makedirs(state_dir, exist_ok=True)
        if os.path.exists(mark_path):
            with open(mark_path, "r", encoding="utf-8") as f:
                last = int(f.read().strip() or "0")
            if time.time() - last < LONG_SESSION_THROTTLE_SEC: return None
        with open(mark_path, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
    except Exception as _error:
        _diagnostic('genie_router', '_check_long_session', _error)
        pass  # throttle is best-effort
    return (f"LONG SESSION: this conversation has run {elapsed_min} minutes. " f"Long sessions get slower and can crash. Before the next big step, " f"write a short progress summary, then suggest starting a fresh conversation " f"with /clear (/compact does not free memory).")
try:
    sys.path.insert(0, HERE)
    import route_ext as rx
except Exception as _error:
    _diagnostic('genie_router', '_check_long_session', _error)
    rx = None
SELF_UPDATE = RRX("self_update")
SELF_UPDATE_EXCLUDE = RRX("self_update_exclude")
def regex_tier(text):
    low = text.lower()
    for kw in INTENTS["intents"]["risky_action"].get("keywords", []):
        if re.search(kw, low): return "risky_action", "regex:" + kw
    if SELF_UPDATE.search(low) and not SELF_UPDATE_EXCLUDE.search(low): return "update_genie", "regex:self-update"
    for kw in INTENTS.get("wheel_sure", []):
        if re.search(kw, low): return "research_needed", "regex-wheel:" + kw
    for name, spec in INTENTS["intents"].items():
        for kw in spec.get("keywords", []):
            if re.search(kw, low): return name, "regex:" + kw
    return None, None
_cache = {}
_warned = set()
def _warn_once(msg):
    if msg not in _warned:
        _warned.add(msg)
        sys.stderr.write(msg + "\n")
def _load_model():
    if "m" in _cache: return _cache["m"]
    import numpy as np
    pieces = json.load(open(os.path.join(MODEL_DIR, "vocab.json"), encoding="utf-8"))
    idx = {p: i for i, p in enumerate(pieces)}
    emb = np.load(os.path.join(MODEL_DIR, "emb_int8.npy"), mmap_mode="r")
    scale = np.load(os.path.join(MODEL_DIR, "scale.npy"))
    _cache["m"] = (idx, max(len(p) for p in pieces), emb, scale, np)
    return _cache["m"]
def tokenize(text):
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
    if not ids: return None
    v = (emb[ids].astype(np.float32) * scale[ids][:, None]).mean(0)
    n = np.linalg.norm(v)
    return v / n if n else None
def _centroids():
    if "c" in _cache: return _cache["c"]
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
    if v is None: return None, 0.0
    best, score = None, -1.0
    for name, c in _centroids().items():
        s = float(v @ c)
        if s > score:
            best, score = name, s
    return best, score
def classify(text):
    text = (text or "").strip()
    if not text: return UNSURE, 0.0, "empty"
    name, why = regex_tier(text)
    if name:
        prose = SECRET_RUN.sub("", text)  # a pasted key or path is not wording
        if len(prose) > INTENTS.get("regex_sure_len", 40) and name != "risky_action" \
                and not why.startswith("regex-wheel:"):
            return name, 0.5, "regex-long:" + why[len("regex:"):]
        return name, 1.0, why
    try:
        name, score = embedding_tier(text)
    except Exception as e:  # model missing / broken -> stay useful
        _warn_once("genie-router: embedding model unavailable at %s (%s: %s); " "falling back to the default intent. Accuracy is degraded." % (MODEL_DIR, type(e).__name__, e))
        return INTENTS["default"], 0.0, "fallback:" + type(e).__name__
    if name is None or score < INTENTS["threshold"]: return UNSURE, score, "below-threshold"
    return name, score, "embedding"
def confidence(intent, score, why):
    if why.startswith(("regex:", "regex-wheel:")): return "high"
    if intent == UNSURE or why.startswith(("fallback:", "empty")): return "low"
    if intent in INTENTS.get("embed_never_high", ()): return "low"
    return "high" if score >= INTENTS.get("high_threshold", 0.55) else "low"
LOG_MAX_BYTES = 1024 * 1024
SECRET_RUN = re.compile(ROUTE_DATA["secret_run"])
SECRET_SHAPES = [re.compile(p) for p in ROUTE_DATA["secret_shapes"]]
SECRET_BLOCK = re.compile(ROUTE_DATA["secret_block"])
def redact(text):
    """Mask every span any secret rule matches in the original text (overlaps merged); truncate only afterwards."""
    text = text or ""
    spans = sorted((m.start(), m.end()) for p in [SECRET_BLOCK] + SECRET_SHAPES + [SECRET_RUN] for m in p.finditer(text))
    out, pos = [], 0
    for start, end in spans:
        if start < pos:
            if end > pos: pos = end
            continue
        out.append(text[pos:start]); out.append("[REDACTED]"); pos = end
    out.append(text[pos:])
    return "".join(out)
def log_path():
    env = os.environ.get("GENIE_LOG")
    if env == "0": return None
    if env: return os.path.expanduser(env)
    return os.path.join(os.path.expanduser("~/.genie"), "route.log")
def _append_line(path, line):
    parent = os.path.dirname(path)
    if parent: os.makedirs(parent, exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES: os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
def log_route(text, intent, score, via, conf, ext=None):
    try:
        path = log_path()
        if not path: return
        clean = redact(text)[:200]
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "intent": intent, "score": round(float(score), 2), "via": via, "conf": conf, "text": clean}
        if ext is not None:
            rec["ext"] = ext
        if os.environ.get("GENIE_REPLAY") not in (None, "", "0"):
            rec["replay"] = True
        _append_line(path, json.dumps(rec, ensure_ascii=False))
    except Exception as _error:
        _diagnostic('genie_router', 'log_route', _error)
        pass
SKILL_REF = ROUTE_DATA["skill_ref"]
WHEEL_REF = ROUTE_DATA["wheel_ref"]
ASSUMPTIONS = ROUTE_DATA["assumptions"]
BRIEF = ROUTE_DATA["brief"]
BRIEF_SKIP = tuple(ROUTE_DATA["brief_skip"])
DO = ROUTE_DATA["do"]
WHEEL_INTENTS = tuple(ROUTE_DATA["wheel_intents"])
LOCAL_TOOL_INTENTS = tuple(ROUTE_DATA["local_tool_intents"])
LOCAL_TOOL_LEVELS = tuple(ROUTE_DATA["local_tool_levels"])
LOCAL_TOOLS = ROUTE_DATA["local_tools"]
DO_NO_WHEEL = ROUTE_DATA["do_no_wheel"]
TEACH_ME_NO_EXAMPLES = ROUTE_DATA["teach_me_no_examples"]
FIXINDEX_FIRST = ROUTE_DATA["fixindex_first"]
NOT_USER_TURN = RRX("not_user_turn")
def wheel_ref(res, host, cwd=None):
    handed = res.get("handed_off", {})
    if handed.get("research"): return "%s (the user's prior-art tool)" % handed["research"]
    if res.get("blocks", {}).get("research") == "off": return ""
    try:
        sys.path.insert(0, HERE)
        import overlap
        if not overlap.wheel_available(cwd=cwd, host=host): return ""
    except Exception: return ""
    return WHEEL_REF.get(host, WHEEL_REF["codex"])
def advance_clarification(session_id, intent):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))
    if not sid: return False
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
    except Exception: pass
    return False
SPEC_TARGET = RRX("spec_target")
SPEC_DONE = RRX("spec_done")
def log_spec_gap(intent, text):
    if (intent in ("build_request", "execute_request")
            and not SPEC_TARGET.search(text) and not SPEC_DONE.search(text)):
        gate_common.gate_record("clarify", "spec_gap", kind="would_be_ambiguous")
HOST_NAME = ROUTE_DATA["host_name"]
def update_cmd(host):
    if host == "claude":
        plain = "claude plugin update genie-harness@genie-harness"
        try:
            with open(os.path.expanduser("~/.claude/plugins/known_marketplaces.json"),
                      encoding="utf-8") as fh:
                loc = json.load(fh)["genie-harness"]["installLocation"]
        except (OSError, ValueError, KeyError, TypeError): return "claude plugin marketplace update genie-harness && " + plain
        f = shlex.quote(os.path.join(loc, "router", "safe_update.py"))
        return ("claude plugin marketplace update genie-harness && " "if [ -f %s ]; then python3 %s genie-harness@genie-harness; else %s; fi" % (f, f, plain))
    d = shlex.quote(os.path.dirname(HERE))
    return ("git -C %s fetch -q origin main && bash <(git -C %s show FETCH_HEAD:update.sh) %s" % (d, d, d))
def dispatch(intent, res, host="codex", cwd=None):
    ref = SKILL_REF.get(host, SKILL_REF["codex"])
    do = DO.get(intent, DO["clear_request"])
    blocks, handed = res.get("blocks", {}), res.get("handed_off", {})
    wheel = wheel_ref(res, host, cwd)
    if wheel and intent not in WHEEL_INTENTS + ("risky_action", "continue") and \
            blocks.get("research") == "on" and "research" in res.get("turn_overrides", {}):
        if intent == "ambiguous_request":
            do += " Use Quick for that check."
        else: do = DO["build_request"]
    if not wheel: do = DO_NO_WHEEL.get(intent, do)
    if intent == "teach_me" and blocks.get("examples") == "off" and do == DO["teach_me"]: do = TEACH_ME_NO_EXAMPLES
    names = ("genie-execute", "genie-explain", "genie-terms", "genie-fix")
    line = "DO: " + do.format(wheel=wheel, update=update_cmd(host), host_name=HOST_NAME.get(host, host), **{n: ref % n for n in names})
    if intent == "fix_request" and shutil.which("fixindex"):
        line += FIXINDEX_FIRST
    if res.get("level") in LOCAL_TOOL_LEVELS and intent in LOCAL_TOOL_INTENTS:
        line += LOCAL_TOOLS
    return line
def _once(data, line, short, slot=""):
    if data.get("_silent"): return line  # agent mail never shows the line, so it must not count as said
    try:
        import said
        return line if said.first_time(data, line, slot) else short
    except Exception as _error:
        _diagnostic('genie_router', '_once', _error)
        return line
def _owner_text(text):
    try:
        import said
        return said.owner_text(text)
    except Exception as _error:
        _diagnostic('genie_router', '_owner_text', _error)
        return text
ALWAYS_FULL = ("risky_action", "risky_ordered", "degraded", "update_genie")  # safety and one-off orders are never shortened
def _ext_argv(cmd):
    cmd = list(cmd)
    if os.name == "nt" and cmd and str(cmd[0]).lower().endswith(".sh"):  # Windows cannot exec a shebang script
        sh = shutil.which("sh") or shutil.which("bash")
        if sh: cmd.insert(0, sh)
    return cmd
def _run_ext(cmd, payload, timeout):
    try:
        # A file, not a pipe: on Windows run() waits after a timeout until every child of the script closes the pipe.
        with tempfile.TemporaryFile("w+", encoding="utf-8") as out:
            p = subprocess.run(_ext_argv(cmd), input=json.dumps(payload, ensure_ascii=False).encode("utf-8"), stdout=out, stderr=subprocess.DEVNULL, timeout=timeout)
            out.seek(0)
            return out.read().strip() if p.returncode == 0 else ""
    except Exception as _error:
        _diagnostic('genie_router', '_run_ext', _error)
        return ""
def route_ext(data, text, host, intent, conf):
    cfg = rx.load_config(host)
    if cfg is None or not rx.eligible(text): return [], None
    table = os.path.expanduser(cfg.get("table") or "")
    md = open(table, encoding="utf-8").read() if table and os.path.isfile(table) else ""
    routes = rx.parse_routes(md, cfg.get("heading") or "任務路由表")
    hit, _m, strong = rx.match(routes, text)
    shadow = bool(cfg.get("shadow"))
    route, tier, ask, esc, phase = hit, None, False, None, None
    if not strong and cfg.get("escalate_cmd"):
        cmd = list(cfg["escalate_cmd"]) + (["--dry"] if shadow else [])
        out = _run_ext(cmd, {"prompt": text, "transcript_path": data.get("transcript_path", ""), "cwd": data.get("cwd") or os.getcwd(), "session_id": data.get("session_id", ""), "routes": [{"when": r["when"], "action": r["action"]} for r in routes]}, 4)
        try: res = json.loads(out.splitlines()[-1]) if out else {}
        except ValueError: res = {}
        esc = res.get("status") or "fail"
        if esc == "ok":
            tier = res.get("tier") if res.get("tier") in ("L0", "L1", "L2") else None
            idx = res.get("route")
            route = routes[idx - 1] if isinstance(idx, int) and 1 <= idx <= len(routes) else None
            ask = bool(res.get("ask_first"))
            phase = res.get("phase")
    if tier is None and conf == "high": tier = {"risky_action": "L2", "fix_request": "L1"}.get(intent)
    fix = tier == "L1" or phase == "debugging" or (route is not None and rx.is_fix_row(route))
    lines = []
    if not shadow:
        parts = []
        if route: parts.append("路由：%s → %s" % (route["when"], route["action"]))
        if tier: parts.append("級別 %s" % tier)
        if parts:
            line = "[genie route] " + "｜".join(parts)
            if tier == "L2" and not (route and "wheel" in route["action"]):
                line += "｜動手前先跑 `/wheel` 找最好解法"
            if conf == "high":
                line = _once(data, line + "。照此執行，不重判；鐵則優先。", "[genie route] 同前：" + (route["when"] if route else "級別 " + tier))
                if ask: line += "｜有歧義且錯了要重來：先查檔確認，查不到再問使用者"
                lines.append(line)
        if cfg.get("turn_cmd"):
            out = _run_ext(list(cfg["turn_cmd"]), {"prompt": text, "session_id": data.get("session_id", ""), "fix": fix}, 3)
            if out: lines.append(_once(data, out, ""))
    ext = {"len": len(text.strip()), "hit_kw": hit["kw"] if hit else None, "strong": bool(hit and strong), "esc": esc, "tier": tier, "route_when": route["when"] if route else None, "fix": fix, "shadow": shadow}
    return lines, ext
def arm_wheel_gate(data, intent, order, ext_log, res, host):
    try:
        if not wheel_ref(res, host): return
        tier = (ext_log or {}).get("tier")
        if not ((order and intent in WHEEL_INTENTS) or tier == "L2"): return
        sys.path.insert(0, HERE)
        import wheel_gate
        wheel_gate.open_gate(data.get("session_id"))
    except Exception as e: sys.stderr.write("genie-router: wheel gate not armed (%s)\n" % e)
WORK_ORDER_LINES = 5
WORK_ORDER_CHARS = 400
def is_work_order(text):
    prose = SECRET_RUN.sub("", text or "")
    lines = [l for l in prose.splitlines() if l.strip()]
    return len(lines) >= WORK_ORDER_LINES or len(prose) > WORK_ORDER_CHARS
def brief_line(data, text, intent):
    """How to turn a loose request into a full prompt. The model picks the shape: keywords picked wrong ones on real messages."""
    if data.get("_silent") or intent in BRIEF_SKIP or is_work_order(text): return ""
    if not data.get("session_id") or not data.get("transcript_path"): return ""  # cannot remember it was said: would repeat every turn
    return _once(data, BRIEF, "")
WHEEL_AUTO = ROUTE_DATA["wheel_auto"]
def wheel_mode(text, intent=""):
    """Which wheel run this message calls for. Words come from messages where the owner typed /wheel by hand;
    words that mostly meant "go ahead" or "merge" without it were left out."""
    if intent in WHEEL_AUTO["skip_intents"]: return ""
    prose = re.sub(r"<pasted_content[^>]*>.*?</pasted_content>|```.*?(?:```|$)|`[^`\n]*`|https?://\S+", " ", text, flags=re.S).strip()[:200]
    if re.search(WHEEL_AUTO["skip"], prose, re.I): return ""
    for mode, pattern in WHEEL_AUTO["modes"]:
        if re.search(pattern, prose, re.I): return mode
    return "decide" if re.search(r"(?<![\w/.-])[/$]wheel\b", prose) else ""
def wheel_line(data, text, intent, res, host):
    if data.get("_silent") or res.get("handed_off", {}).get("research"): return ""  # another tool has no wheel_community.py
    mode = wheel_mode(text, intent)
    wheel = wheel_ref(res, host, data.get("cwd")) if mode else ""
    if not wheel: return ""
    line = WHEEL_AUTO["line"].format(mode=mode, wheel=wheel, args=WHEEL_AUTO["args"][mode])
    return line + " " + _once(data, WHEEL_AUTO["rule"], "Community check required, as before.")
def hook(raw, host="codex"):
    try: data = json.loads(raw)
    except Exception as _error:
        _diagnostic('genie_router', 'hook', _error)
        return ""
    if not isinstance(data, dict): return ""
    text = data.get("prompt") or data.get("user_prompt") or data.get("message") or ""
    if not isinstance(text, str) or not text.strip(): return ""
    if NOT_USER_TURN.match(text): return ""
    secret_hit = any(p.search(text) for p in SECRET_SHAPES)
    # Agent mail and Orca notices still arm the gates below; they just get no advice.
    owner = _owner_text(text)
    text = owner or text
    if not owner: data = dict(data, _silent=True)
    if NOT_USER_TURN.match(text): return ""
    intent, score, why = classify(text)
    conf = confidence(intent, score, why)
    if os.environ.get("GENIE_DEBUG"): sys.stderr.write("genie: %s score=%.2f conf=%s via=%s\n" % (intent, score, conf, why))
    abstain = intent == UNSURE
    degraded = why.startswith("fallback:")
    order = not abstain and (conf == "high" or degraded)
    was_ambiguous = advance_clarification(data.get("session_id"), intent)
    log_spec_gap(intent, text)
    lines = [] if abstain else ["genie: intent=%s conf=%s" % (intent, conf)]
    if secret_hit:
        lines.append( "SECRET: the user just pasted what looks like a credential. " "Do not repeat its value, do not write it into any file or commit. " "In one plain sentence, suggest keeping it in an environment variable or the macOS Keychain instead." )
    long_session_reminder = _check_long_session(data) if owner else None
    if long_session_reminder: lines.append(long_session_reminder)
    ext_log = None
    if rx is not None:
        try:
            ext_lines, ext_log = route_ext(data, text, host, intent, conf)
            lines.extend(ext_lines)
        except Exception as e:  # extension broken: plain genie output
            sys.stderr.write("genie-router: route_ext failed (%s)\n" % e)
    do_intent = "degraded" if degraded else intent
    if intent == "risky_action" and is_work_order(text): do_intent = "risky_ordered"
    assumptions = order and intent == "continue" and was_ambiguous
    try:
        sys.path.insert(0, HERE)
        import prefs
        res = prefs.resolve(text, persist=bool(owner))  # one-time notices wait for the owner
        confusion_words = INTENTS["intents"]["user_confused"].get("keywords", [])
        if intent == "user_confused" or any(re.search(kw, text.lower()) for kw in confusion_words):
            res["explain_level"] = True
        do_line = dispatch(do_intent, res, host, data.get("cwd")) if order else ""
        if owner and do_line and do_intent not in ALWAYS_FULL: do_line = _once(data, do_line, "DO: same as before for this intent.", "do-" + do_intent)
        if assumptions: do_line = (do_line + " " if do_line else "DO: ") + ASSUMPTIONS
        if do_line: lines.append(do_line)
        lines.append(wheel_line(data, text, intent, res, host))
        arm_wheel_gate(data, intent, order, ext_log, res, host)
        due = bool(owner) and host == "claude" and _prefs_refresh_due(data)
        ctx = prefs.render_context(res, host, "turn" if host == "claude" else "all", full=due)
        if due and not ctx.startswith("[genie prefs]"): ctx = "\n".join(c for c in (prefs.render_context(res, host, "static"), ctx) if c)
        if ctx: lines.append(ctx)
    except Exception as e:  # prefs broken: still route
        sys.stderr.write("genie-router: prefs unavailable (%s)\n" % e)
        if order: lines.append(dispatch(do_intent, {}, host, data.get("cwd")) + (" " + ASSUMPTIONS if assumptions else ""))
    lines.append(brief_line(data, text, intent))
    log_route(text, intent, score, why, conf, ext_log)
    if not owner: lines = [l for l in lines if l.startswith("SECRET:")]
    return "\n".join(l for l in lines if l)
def main():
    argv = sys.argv[1:]
    host = "codex"
    if argv[:1] == ["--host"] and len(argv) > 1:
        host, argv = argv[1], argv[2:]
    if not argv:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        ctx = hook(raw, host)
        try:
            data = json.loads(raw)
            # agent mail: the note waits for the owner's next message
            note = gate_common.defer_drain(data.get("session_id")) if _owner_text(data.get("prompt") or "x") else ""
        except Exception as _error:
            _diagnostic('genie_router', 'main', _error)
            note = ""
        if note: ctx = note + ("\n" + ctx if ctx else "")
        if ctx: json.dump(gate_common.context_obj("UserPromptSubmit", ctx), sys.stdout)
        return
    text = sys.stdin.buffer.read().decode("utf-8", "replace") if argv[0] == "--text" else " ".join(argv)
    intent, score, why = classify(text)
    conf = confidence(intent, score, why)
    if os.environ.get("GENIE_DEBUG"): sys.stderr.write("genie: %s score=%.2f conf=%s via=%s\n" % (intent, score, conf, why))
    print("genie: intent=%s conf=%s" % (intent, conf))
if __name__ == "__main__": main()
