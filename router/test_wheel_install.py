import json
import os
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "wheel_gate.py")


def run(cmd, tmp_path, sid="install-test", env_extra=None):
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"),
               GENIE_PREFS=str(tmp_path / "none.json"),
               GENIE_GATE_LOG=str(tmp_path / "gates.jsonl"))
    env.update(env_extra or {})
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "session_id": sid}
    p = subprocess.run([sys.executable, GATE], input=json.dumps(payload), text=True,
                       capture_output=True, env=env)
    assert p.returncode == 0
    return json.loads(p.stdout) if p.stdout.strip() else None


def reminded(out):
    out = (out or {}).get("hookSpecificOutput", {})
    assert "permissionDecision" not in out, "a process gate must never decide"
    return out.get("additionalContext", "").startswith("Reminder only")


def test_named_package_install_reminds_once_with_lookup_command(tmp_path):
    upstream = tmp_path / "wheel checkout"
    cli = upstream / "skills" / "wheel" / "scripts" / "wheel_registry.py"
    cli.parent.mkdir(parents=True)
    cli.touch()
    env = {"GENIE_WHEEL_UPSTREAM": str(upstream)}
    out = run("npm install left-pad", tmp_path, env_extra=env)
    assert reminded(out)
    reason = out["hookSpecificOutput"]["additionalContext"]
    assert "/wheel Quick" in reason
    assert "[有效]" in reason
    assert "wheel_registry.py" not in reason
    assert "carry on" in reason
    assert not reminded(run("npm install left-pad", tmp_path, env_extra=env))


def test_other_package_managers_remind(tmp_path):
    for i, cmd in enumerate(["pip install requests", "brew install jq", "cargo add serde", "go get example.com/mod"]):
        assert reminded(run(cmd, tmp_path, "s%d" % i))


def test_npm_boolean_flags_do_not_consume_the_package(tmp_path):
    for flag in ("--save-dev", "--save-exact", "-D"):
        assert reminded(run("npm install %s left-pad" % flag, tmp_path, "named-" + flag))
        assert not reminded(run("npm install " + flag, tmp_path, "bare-" + flag))


def test_bare_lockfile_and_echoed_installs_pass(tmp_path):
    for i, cmd in enumerate(["npm install", "npm ci", "pip install -r requirements.txt", "echo 'npm install left-pad'"]):
        assert not reminded(run(cmd, tmp_path, "ok%d" % i))
