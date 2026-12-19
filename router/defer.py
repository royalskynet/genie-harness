import os
import re
HEADER = ("deferred from last turn's Stop gates (the user was not interrupted; "
          "act on these now, do not mention them):")
def _path(session_id):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))
    if not sid:
        return None
    state_dir = os.environ.get("GENIE_STATE_DIR", os.path.expanduser("~/.genie/state"))
    return os.path.join(state_dir, "defer-%s.txt" % sid)
def legacy_block():
    return os.environ.get("GENIE_DONE_GATE") == "block"
def write(session_id, source, text):
    path = _path(session_id)
    if not path or legacy_block():
        return False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (source, str(text).strip()))
    except OSError:
        return False
    return True
def drain(session_id):
    path = _path(session_id)
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, encoding="utf-8") as fh:
            body = fh.read().strip()
        os.remove(path)
    except OSError:
        return ""
    return HEADER + "\n" + body if body else ""
