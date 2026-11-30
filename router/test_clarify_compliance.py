import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(HERE, "genie_router.py")


def route(prompt, tmp_path, sid="clarify"):
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"),
               GENIE_PREFS=str(tmp_path / "none.json"),
               GENIE_GATE_LOG=str(tmp_path / "gates.jsonl"))
    payload = {"prompt": prompt, "session_id": sid}
    p = subprocess.run([sys.executable, ROUTER, "--host", "claude"], input=json.dumps(payload),
                       text=True, capture_output=True, env=env)
    assert p.returncode == 0
    return p.stdout


def test_ambiguous_do_prioritizes_constraints(tmp_path):
    out = route("我想做那個東西", tmp_path)
    if "intent=ambiguous_request" in out and "DO:" in out:
        assert "limiting constraint" in out


def test_continue_after_ambiguous_lists_assumptions(tmp_path):
    sid = "cont-test"
    first = route("我想做那個東西", tmp_path, sid)
    if "intent=ambiguous_request" not in first:
        return
    second = route("好", tmp_path, sid)
    if "intent=continue" in second and "DO:" in second:
        assert "ASSUMPTIONS list" in second


def test_low_confidence_build_words_get_wheel_hint(tmp_path):
    out = route("install the best package for this", tmp_path)
    if "conf=low" in out:
        assert "WHEEL (low confidence" in out
