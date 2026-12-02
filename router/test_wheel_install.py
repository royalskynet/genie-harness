import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "wheel_gate.py")


def run(cmd, tmp_path, sid="install-test"):
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"),
               GENIE_PREFS=str(tmp_path / "none.json"),
               GENIE_GATE_LOG=str(tmp_path / "gates.jsonl"))
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "session_id": sid}
    p = subprocess.run([sys.executable, GATE], input=json.dumps(payload), text=True,
                       capture_output=True, env=env)
    assert p.returncode == 0
    return json.loads(p.stdout) if p.stdout.strip() else None


def denied(out):
    return bool(out) and out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_named_package_install_blocks_once_with_lookup_command(tmp_path):
    out = run("npm install left-pad", tmp_path)
    assert denied(out)
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "wheel_registry.py" in reason
    assert "retry the same action" in reason
    assert not denied(run("npm install left-pad", tmp_path))


def test_other_package_managers_block(tmp_path):
    for i, cmd in enumerate(["pip install requests", "brew install jq", "cargo add serde", "go get example.com/mod"]):
        assert denied(run(cmd, tmp_path, "s%d" % i))


def test_bare_lockfile_and_echoed_installs_pass(tmp_path):
    for i, cmd in enumerate(["npm install", "npm ci", "pip install -r requirements.txt", "echo 'npm install left-pad'"]):
        assert not denied(run(cmd, tmp_path, "ok%d" % i))
