#!/usr/bin/env python3
import json
import os
import re
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import overlap  # noqa: E402
LEVELS = ("beginner", "intermediate", "advanced", "expert")
STATES = ("on", "auto", "off")
ADVISORS = ("on", "codex", "claude", "off")
PREFS_DATA = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "prefs_data.json"), encoding="utf-8"))
LEVEL_DEFAULTS = PREFS_DATA["level_defaults"]
REGISTER = PREFS_DATA["register"]
BLOCK_HINT = PREFS_DATA["block_hint"]
BLOCKS = tuple(LEVEL_DEFAULTS["beginner"].keys())
MARKER = re.compile(r"!\s*(?:no[- ]\s*)?(terms|examples|steps|research|confirm|humanize)\s*"
                    r"(?:=\s*)?(on|auto|off)?\b", re.IGNORECASE)
NOUN = r"(小百科|百科|術語|解釋|說明|步驟|拆解|類比|比喻|搜尋|研究|社群|確認|glossary|explanation|example|step)"
GAP = r"[^，。；！？\n]{0,12}?"
NEG_OFF = r"(?:不要|不用|不需要|停止|不|別|勿|stop|don't|do not|no|skip|without)"
NEG_ON = r"(?:打開|開啟|恢復|加回|回來|enable|turn back on|bring back)"
GIVE = r"(?:給|出|附|加|講|說|寫|show|give)"
DURABLE_OFF = re.compile(
    NEG_OFF + r"再" + GIVE + GAP + NOUN + r"|"
    r"(?:關掉|停用|永久(?:關閉|停用))(?:掉)?" + NOUN + r"|"
    r"(?:停止|永久|一直)" + GIVE + r"?" + GAP + NOUN + r"|" +
    r"\b(?:stop|quit|no more)\b" + GAP + NOUN, re.IGNORECASE)
DURABLE_ON = re.compile(
    r"(?:把|請)?" + NOUN + r"(?:重新)?" + NEG_ON + r"|" +
    NEG_ON + NOUN, re.IGNORECASE)
TURN_OFF = re.compile(
    NEG_OFF + GIVE + r"?" + GAP + NOUN + r"|" +
    r"\b(?:no|skip|without)\s+(?:the\s+)?(?:glossary|terms?|explanations?|steps?|examples?)\b",
    re.IGNORECASE)
TURN_ON = re.compile(
    r"(什麼是|什麼叫做|教我|講清楚|解釋一下|說明一下|"
    r"\bwhat is\b|\bexplain\b|\bteach me\b)", re.IGNORECASE)
TURN_ON_BLOCK = "terms"
BUILD = re.compile(
    r"(?:寫|做|弄|建|架|開發)(?:一個|一支|一套|個|支|套)[^，。；\n]{0,8}?"
    r"(?:程式|腳本|工具|網站|網頁|app|系統|bot|機器人|外掛|插件|套件|服務|功能|爬蟲|後台|介面|頁面|api)|"
    r"自己(?:寫|做|刻|造)|從零(?:開始)?(?:寫|做)|自動化|"
    r"\b(?:build|write|make|create|code)\s+(?:me\s+)?an?\s+(?:\w+\s+){0,3}?"
    r"(?:app|tool|script|bot|scraper|site|website|service|plugin|extension|cli|api)\b|"
    r"\bfrom scratch\b",
    re.IGNORECASE)
JUST_CODE = re.compile(
    r"\bjust (?:code|the code|do it|answer)\b|"
    r"直接(?:給|說|做|講)(?:我)?(?:程式碼|代碼|重點|答案|結果)", re.IGNORECASE)
JUST_CODE_BLOCKS = ("terms", "examples", "steps")
LEVEL_MARKER = re.compile(r"!\s*level\s*(?:=\s*)?(beginner|intermediate|advanced|expert)\b",
                          re.IGNORECASE)
OWNER_NAME = re.compile(r"[\w.@-]{1,60}")
OWNER_MARKER = re.compile(r"!\s*owner\s+(guard|research|style)\s*=\s*([\w.@-]{1,60})",
                          re.IGNORECASE)
ADVISOR_MARKER = re.compile(r"!\s*advisor\s*(?:=\s*)?(on|codex|claude|off)\b",
                            re.IGNORECASE)
CN_TO_BLOCK = PREFS_DATA["cn_to_block"]
EN_TO_BLOCK = PREFS_DATA["en_to_block"]
def default_path():
    return os.environ.get("GENIE_PREFS") or os.path.expanduser("~/.genie/prefs.json")
def _blank(data):
    out = {"level": "beginner", "blocks": {}}
    if not isinstance(data, dict):
        return out
    lvl = data.get("level")
    if lvl in LEVELS:
        out["level"] = lvl
    blocks = data.get("blocks")
    if isinstance(blocks, dict):
        for k, v in blocks.items():
            if k in BLOCKS and v in STATES:
                out["blocks"][k] = v
    owners = data.get("owners")
    if isinstance(owners, dict):
        for k, v in owners.items():
            if k in overlap.CAPS and isinstance(v, str) and OWNER_NAME.fullmatch(v):
                out.setdefault("owners", {})[k] = v.lower()
    seen = data.get("seen")
    if isinstance(seen, list):
        out["seen"] = [s for s in seen if isinstance(s, str)][:200]
    lang = data.get("lang")
    if isinstance(lang, str) and lang.strip():
        out["lang"] = lang.strip()[:40]
    adv = data.get("advisor")
    if isinstance(adv, str) and adv.lower() in ADVISORS:
        out["advisor"] = adv.lower()
    return out
def load(path=None):
    p = path or default_path()
    try:
        with open(p, encoding="utf-8") as fh:
            return _blank(json.load(fh))
    except Exception:
        return _blank({})
def save(data, path=None):
    p = path or default_path()
    clean = _blank(data)
    d = os.path.dirname(p) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".prefs-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
def block_state(name, data):
    pinned = data.get("blocks", {}).get(name)
    if pinned:
        return pinned
    return LEVEL_DEFAULTS.get(data.get("level", "beginner"), {}).get(name, "auto")
def owner_of(cap, data, found):
    o = data.get("owners", {}).get(cap, "")
    if cap == "research" and o == "wheel":
        return o if os.path.isfile(overlap.wheel_upstream()) else ""
    return o if o and o != "genie" and o in found.get(cap, ()) else ""
_NOUN_RE = re.compile(NOUN, re.IGNORECASE)
def _block_of(m):
    cands = [g for g in (m.groups() or ()) if g]
    cands.append(m.group(0))
    for c in cands:
        if c in CN_TO_BLOCK:
            return CN_TO_BLOCK[c]
        if c.lower() in EN_TO_BLOCK:
            return EN_TO_BLOCK[c.lower()]
        hit = _NOUN_RE.search(c)
        if hit:
            tok = hit.group(1)
            return CN_TO_BLOCK.get(tok, "") or EN_TO_BLOCK.get(tok.lower(), "")
    return ""
def parse_prompt(prompt, data=None):
    turn = {}
    durable = {}
    notes = []
    pinned = data.get("blocks", {}) if isinstance(data, dict) else {}
    if not prompt or not isinstance(prompt, str):
        return turn, durable, notes
    for m in MARKER.finditer(prompt):
        name, state = m.group(1).lower(), (m.group(2) or "toggle").lower()
        if state == "toggle":
            negated = bool(re.match(r"\s*!\s*no[- ]", m.group(0), re.IGNORECASE))
            already = name in turn or name in durable or name in pinned
            state = "off" if (negated or already) else "on"
        if state in STATES:
            durable[name] = state
            notes.append("%s -> %s (marker)" % (name, state))
    for rx, state, bucket in ((DURABLE_OFF, "off", durable), (DURABLE_ON, "auto", durable)):
        for m in rx.finditer(prompt):
            name = _block_of(m)
            if name:
                bucket[name] = state
                notes.append("%s -> %s (phrasing)" % (name, state))
    if JUST_CODE.search(prompt):
        for b in JUST_CODE_BLOCKS:
            turn[b] = "off"
    if BUILD.search(prompt) and "off" not in (pinned.get("research"), durable.get("research")):
        turn["research"] = "on"
    for rx, state in ((TURN_OFF, "off"), (TURN_ON, "on")):
        for m in rx.finditer(prompt):
            name = TURN_ON_BLOCK if state == "on" else _block_of(m)
            if name:
                turn[name] = state
    return turn, durable, notes
def resolve(prompt=None, data=None, persist=True, path=None, found=None, dups=None):
    first_run = data is None and not os.path.exists(path or default_path())
    if found is None:
        found = {}
        if data is None:
            try:
                found = overlap.scan()
            except Exception:
                pass
    if dups is None:
        dups = overlap.duplicates() if data is None else []
    data = _blank(data) if data is not None else load(path)
    turn, durable, notes = parse_prompt(prompt, data)
    text = prompt if isinstance(prompt, str) else ""
    lvl = LEVEL_MARKER.search(text)
    if lvl and lvl.group(1).lower() != data["level"]:
        notes.append("level -> %s (marker)" % lvl.group(1).lower())
    adv = ADVISOR_MARKER.search(text)
    if adv and adv.group(1).lower() != data.get("advisor", "off"):
        notes.append("advisor -> %s (marker)" % adv.group(1).lower())
    owners = {m.group(1).lower(): m.group(2).lower() for m in OWNER_MARKER.finditer(text)}
    for cap, who in owners.items():
        notes.append("owner of %s -> %s (marker)" % (cap, who))
    seen = set(data.get("seen", []))
    fresh = {c: n for c, n in found.items() if any("%s:%s" % (c, x) not in seen for x in n)}
    ask = {c: n for c, n in fresh.items()
           if c not in overlap.NOTIFY
           and c not in owners and c not in (data.get("owners") or {})}
    tell = {c: n for c, n in fresh.items() if c in overlap.NOTIFY}
    new_dups = [(k, m) for k, m in dups if k not in seen]
    if (durable or lvl or owners or adv or ask or tell or new_dups or first_run) and persist:
        merged = _blank(data)
        merged["blocks"].update(durable)
        if lvl:
            merged["level"] = lvl.group(1).lower()
        if owners:
            merged.setdefault("owners", {}).update(owners)
        if adv:
            merged["advisor"] = adv.group(1).lower()
        merged["seen"] = sorted(seen | {"%s:%s" % (c, x) for c, n in found.items() for x in n}
                                | {k for k, _ in new_dups})
        try:
            save(merged, path)
            data = merged
        except Exception:
            notes.append("(could not write prefs file; change applies to this turn only)")
    if lvl:  # applies this turn even if the write failed
        data = dict(data, level=lvl.group(1).lower())
    if owners:
        data = dict(data, owners=dict(data.get("owners", {}), **owners))
    if adv:
        data = dict(data, advisor=adv.group(1).lower())
    states = {b: block_state(b, data) for b in BLOCKS}
    handed = {c: owner_of(c, data, found) for c in overlap.CAPS}
    if handed["research"]:
        states["research"] = "off"
        turn.pop("research", None)  # the other tool does its own build nudge
        notes[:] = [n for n in notes if "about to build" not in n]
    if handed["style"]:
        for b in STYLE_BLOCKS:
            states[b] = "off"
    for name, st in turn.items():
        states[name] = st
    return {
        "level": data["level"],
        "pinned": dict(data["blocks"]),
        "turn_overrides": turn,
        "changes": notes,
        "blocks": states,
        "first_run": first_run,
        "ask_owner": ask,
        "coexist": tell,
        "duplicates": [m for _, m in new_dups],
        "handed_off": {c: o for c, o in handed.items() if o},
        "lang": data.get("lang"),
        "advisor": data.get("advisor", "off"),
        "missing": overlap.missing_companions(found) if first_run else [],
    }
STYLE_BLOCKS = ("terms", "examples", "humanize")
CLI = "python3 " + os.path.abspath(__file__)
ONBOARDING = (
    "FIRST RUN. Before answering, introduce Genie in at most 3 short lines: it explains "
    "things at the user's level, looks for an existing tool before building one, and "
    "stops before anything irreversible. Then ask ONE question, which level fits them: "
    "beginner (everyday analogies + glossary) / intermediate (analogies from tools they "
    "use) / advanced (adjacent tech, no glossary) / expert (no analogies: mechanism, "
    "trade-off, source). Say that at every level Genie still checks how others already "
    "solved it before building, since that is worth knowing even for an expert, and "
    "that `!research off` turns it off. They can answer `!level <l>` or in plain words; "
    "on plain words run `%s set level <l>`. Then answer their message." % CLI)
def _visible_turn_overrides(res):
    return {k: v for k, v in res.get("turn_overrides", {}).items()
            if not (v == "on" and k in ("terms", "research"))}
def _block_diffs(res):
    level_defaults = LEVEL_DEFAULTS.get(res.get("level"), LEVEL_DEFAULTS["beginner"])
    handed = res.get("handed_off", {})
    out = {}
    for name in BLOCKS:
        if handed.get("research") and name == "research":
            continue
        if handed.get("style") and name in STYLE_BLOCKS:
            continue
        state = res["blocks"].get(name, "auto")
        if name in _visible_turn_overrides(res) or state != level_defaults.get(name, "auto"):
            out[name] = state
    return out
def _compact_blocks(res, names):
    parts = []
    for name in BLOCKS:
        if name not in names:
            continue
        mark = "~" if name in _visible_turn_overrides(res) else ("*" if name in res.get("pinned", {}) else "")
        parts.append("%s=%s%s" % (name, res["blocks"].get(name, "auto"), mark))
    return " ".join(parts)
def _conditional_lines(res):
    handed = res.get("handed_off", {})
    head = []
    if res.get("level") != "beginner":
        head.append("level=%s" % res["level"])
    diffs = _block_diffs(res)
    if diffs:
        head.append("blocks: " + _compact_blocks(res, diffs))
    lines = []
    if head or res.get("lang"):
        lines.append("[genie prefs] " + " ".join(head) if head else "[genie prefs]")
    if res.get("lang"):
        lines.append("language: always answer in %s, whatever they write in, notes between tool calls too" % res["lang"])
    if (res.get("level") != "beginner" or res.get("explain_level")) and not handed.get("style"):
        if not lines:
            lines.append("[genie prefs]")
        lines.append("register: " + REGISTER.get(res["level"], REGISTER["beginner"]))
    hints = [h for b, h in BLOCK_HINT.items()
             if b in diffs and diffs[b] != "off"]
    if hints:
        lines.append("when to add: " + "; ".join(hints))
    return lines
def render_context(res, host="codex", part="all", full=False):
    news = []
    if part in ("all", "turn"):
        if res.get("first_run"):
            news.append(ONBOARDING)
        news += _notices(res)
    changed = bool(res.get("changes") or _visible_turn_overrides(res))
    lines = []
    if part in ("all", "static") or full or (part == "turn" and (changed or res.get("explain_level"))):
        lines = _conditional_lines(res)
    if part in ("all", "turn") and changed:
        if not lines:
            lines.append("[genie prefs]")
        lines.append("changed this message: " + ("; ".join(res["changes"]) or "turn-only override"))
    if part == "dial":
        diffs = _block_diffs(res)
        lines = ["[genie prefs] blocks: " + _compact_blocks(res, diffs)] if diffs else []
    return "\n".join(news + lines)
def _notices(res):
    lines = []
    if res.get("first_run"):
        for name, why, how in res.get("missing", []):
            lines.append("OPTIONAL, not installed: %s (%s). Mention it once, in one line, "
                         "with how to add it: %s. Do not install it yourself." % (name, why, how))
    for cap, names in sorted(res.get("ask_owner", {}).items()):
        other = "/".join(names)
        lines.append(
            "OVERLAP: %s also does `%s` (%s). Ask the user once, in the same message as "
            "anything else you ask, who should own it, with this advice: %s. "
            "On their answer run `%s set owner %s <genie|%s>`. If they pick Genie, offer "
            "to turn %s's version off, show the exact change and wait for a yes (it is "
            "their config, not Genie's). Do not ask them to compare or merge the rules, and "
            "never suggest Genie step aside on its own: say which checks they would lose."
            % (other, cap, overlap.CAPS[cap],
                                             overlap.RECOMMEND[cap].format(other=other),
                                             CLI, cap, names[0], other))
    for cap, names in sorted(res.get("coexist", {}).items()):
        other = "/".join(names)
        lines.append(
            "COEXIST: %s also does `%s` (%s). Nothing to decide and nothing to turn off: "
            "%s. Tell the user once, in one line, so a second nudge is not a surprise."
            % (other, cap, overlap.CAPS[cap], overlap.COEXIST[cap].format(other=other)))
    for msg in res.get("duplicates", []):
        lines.append("DUPLICATE: " + msg + ". Raise it once, alongside anything else you ask.")
    return lines
USAGE = """genie prefs
  (no args)                 show current settings
  set level <l>             beginner | intermediate | advanced | expert
  set owner <job> <who>     guard | research | style -> genie or the other tool
  set lang <language>       always reply in it (e.g. "Traditional Chinese"); "off" to follow theirs
  set advisor <kind>        on | codex | claude | off — Genie-advisor second opinion (default off)
  advisor usage             today's advisor consultations and their size
  set <block> <state>       %s
  clear <block>             back to following your level
  reset                     forget everything
  path                      where this file lives
""" % " | ".join("%s=%s" % (b, s) for b in BLOCKS for s in STATES)
def main(argv):
    args = list(argv[1:])
    p = default_path()
    if not args or args[0] in ("show", "list", "get"):
        data = load(p)
        print("level: %s" % data["level"])
        for b in BLOCKS:
            src = "pinned" if b in data["blocks"] else "from level"
            print("  %-9s %-4s (%s)" % (b, block_state(b, data), src))
        for cap, who in sorted(data.get("owners", {}).items()):
            print("owner: %-8s %s" % (cap, who))
        if data.get("lang"):
            print("lang: %s" % data["lang"])
        print("advisor: %s%s" % (data.get("advisor", "off"),
                                 "" if "advisor" in data else " (default)"))
        print("file: %s" % p)
        return 0
    if args[0] == "path":
        print(p)
        return 0
    if args[0] == "context":  # Claude SessionStart: the static block, once per session
        ctx = render_context(resolve(None, persist=False), "claude", "static")
        if ctx:
            print(ctx)
        return 0
    if args[0] == "reset":
        save(_blank({}), p)
        print("reset to defaults (level=beginner)")
        return 0
    if args[0] == "advisor" and len(args) >= 2 and args[1] == "usage":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import advisor as _adv
        count, seconds, nbytes = _adv.usage()
        print("today: %d consultation%s, %.0fs wall, %d prompt bytes (log: %s)"
              % (count, "" if count == 1 else "s", seconds, nbytes, _adv.log_path() or "disabled"))
        return 0
    if args[0] == "set" and len(args) >= 2:
        data = load(p)
        key, val = args[1], (args[2] if len(args) > 2 else "")
        if key == "level":
            if val not in LEVELS:
                print("level must be one of: %s" % ", ".join(LEVELS))
                return 2
            data["level"] = val
        elif key == "owner" and len(args) > 3:
            if val not in overlap.CAPS or not OWNER_NAME.fullmatch(args[3]):
                print("usage: set owner <%s> <genie|tool>" % "|".join(overlap.CAPS))
                return 2
            data.setdefault("owners", {})[val] = args[3].lower()
        elif key == "lang":
            if val in ("", "off"):
                data.pop("lang", None)
            else:
                data["lang"] = " ".join(args[2:])[:40]
        elif key == "advisor":
            if val not in ADVISORS:
                print("advisor must be one of: %s" % ", ".join(ADVISORS))
                return 2
            data["advisor"] = val
        elif key in BLOCKS:
            if val not in STATES:
                print("%s must be one of: %s" % (key, ", ".join(STATES)))
                return 2
            data["blocks"][key] = val
        else:
            print("unknown key: %s\n\n%s" % (key, USAGE))
            return 2
        save(data, p)
        print("saved: level=%s %s %s" % (data["level"],
                                         json.dumps(data["blocks"], ensure_ascii=False),
                                         json.dumps(data.get("owners", {}))))
        return 0
    if args[0] == "clear" and len(args) >= 2:
        data = load(p)
        if args[1] == "advisor":
            if "advisor" in data:
                del data["advisor"]
                save(data, p)
                print("cleared advisor (back to off)")
            else:
                print("advisor was not pinned")
            return 0
        if args[1] in data["blocks"]:
            del data["blocks"][args[1]]
            save(data, p)
            print("cleared %s" % args[1])
        else:
            print("%s was not pinned" % args[1])
        return 0
    sys.stdout.write(USAGE)
    return 2
if __name__ == "__main__":
    sys.exit(main(sys.argv))
