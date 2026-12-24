import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BLAME_TEXT = "The failure was because the model is too weak for this."


def run(script, data, *args, **env):
    with tempfile.TemporaryDirectory() as tmp:
        e = dict(os.environ, GENIE_STATE_DIR=tmp, GENIE_GATE_LOG="0", **env)
        return subprocess.run([sys.executable, os.path.join(HERE, script)] + list(args), input=json.dumps(data),
                              capture_output=True, text=True, env=e).stdout


def test_single_note_passes_through_unchanged():
    data = {"last_assistant_message": BLAME_TEXT}  # no session id -> blame_gate answers at Stop
    assert run("stop_gate.py", data) == run("stop_gate.py", data, "--only", "blame") != ""


def test_two_notes_merge_into_one_json_in_gate_order():
    data = {"last_assistant_message": BLAME_TEXT}
    env = {"GENIE_REPLY_MAX_CHARS": "10"}
    out = json.loads(run("stop_gate.py", data, **env))
    blame = json.loads(run("stop_gate.py", data, "--only", "blame", **env))["hookSpecificOutput"]["additionalContext"]
    claim = json.loads(run("stop_gate.py", data, "--only", "claim", **env))["hookSpecificOutput"]["additionalContext"]
    assert out == {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": blame + "\n" + claim}}


if __name__ == "__main__":
    test_single_note_passes_through_unchanged()
    test_two_notes_merge_into_one_json_in_gate_order()
    print("PASS stop dispatcher")
