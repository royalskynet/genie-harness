import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "delegate_gate.py")


def run(payload, tmp_path):
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"),
               GENIE_GATE_LOG=str(tmp_path / "gates.jsonl"))
    p = subprocess.run([sys.executable, GATE], input=json.dumps(payload), text=True,
                       capture_output=True, env=env)
    assert p.returncode == 0
    return json.loads(p.stdout) if p.stdout.strip() else None


def task(prompt, sid="s"):
    return {"tool_name": "Task", "session_id": sid, "tool_input": {"prompt": prompt}}


def denied(out):
    return bool(out) and out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_prompt_without_acceptance_is_denied_with_template(tmp_path):
    out = run(task("fix the bug in /tmp/x"), tmp_path)
    assert denied(out)
    assert "machine-checkable acceptance command" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_echo_only_block_does_not_count(tmp_path):
    assert denied(run(task("do it\n```bash\necho done\ntrue\n```"), tmp_path))


def test_failing_capable_command_passes(tmp_path):
    assert not denied(run(task("do it\nAcceptance:\n```bash\npython3 -m pytest router -q\n```"), tmp_path))


def test_second_escape_valve_and_bad_json_open(tmp_path):
    assert denied(run(task("x", "v"), tmp_path))
    assert denied(run(task("x", "v"), tmp_path))
    assert not denied(run(task("x", "v"), tmp_path))
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"))
    p = subprocess.run([sys.executable, GATE], input="not json", text=True, capture_output=True, env=env)
    assert p.returncode == 0 and not p.stdout.strip()
