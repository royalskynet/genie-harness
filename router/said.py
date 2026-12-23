#!/usr/bin/env python3
"""Say a fixed text once per session, and once more after a compact."""
import hashlib, json, os, re
MAIL = re.compile(r"^\u2500{2,} From: [^\n]*\u2500{2,}[ \t]*$(?:.*^\[Agent mail\b[^\n]*|.*)", re.M | re.S)
def owner_text(text):
    """What the owner typed: the message without agent mail and Orca's own blocks."""
    if re.match(r"\s*You are working inside Orca\b", text): return ""
    text = re.split(r"^\[Orca event:", MAIL.sub("\n\n", text), maxsplit=1, flags=re.M)[0]
    parts = re.split(r"\n[ \t]*\n", text)
    return "\n\n".join(p for p in parts if not re.match(r"\s*\[(?:Orca:|Agent mail\b)", p)).strip()
COMPACTED = re.compile(rb'"subtype":\s*"compact_boundary"|"type":\s*"compacted"')
def _compacted(path, offset):
    """(compacted since offset, new offset); only the new tail is read."""
    size = os.path.getsize(path)
    if size < offset: return True, size
    with open(path, "rb") as fh:
        fh.seek(offset)
        tail = fh.read(size - offset)
    cut = tail.rfind(b"\n") + 1  # a half-written line is read again next time
    return bool(COMPACTED.search(tail[:cut])), offset + cut
def first_time(data, text):
    """True when the model does not have `text` yet. Any doubt means True."""
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))
    transcript = data.get("transcript_path")
    if not sid or not transcript: return True
    path = os.path.join(os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state")), "said-" + sid)
    try:
        with open(path, encoding="utf-8") as fh: state = json.load(fh)
        offset, said = int(state["offset"]), list(state["said"])
    except (OSError, ValueError, KeyError, TypeError): offset, said = 0, []
    try:
        compacted, offset = _compacted(transcript, offset)
        if compacted: said = []
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        new = key not in said
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({"offset": offset, "said": said + [key] if new else said}, fh)
        os.replace(path + ".tmp", path)
        return new
    except OSError: return True
