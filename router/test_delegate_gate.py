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


def reminded(out):
    out = (out or {}).get("hookSpecificOutput", {})
    assert "permissionDecision" not in out, "a process gate must never decide"
    return out.get("additionalContext", "").startswith("Reminder only")


def test_prompt_without_acceptance_is_denied_with_template(tmp_path):
    out = run(task("fix the bug in /tmp/x"), tmp_path)
    assert reminded(out)
    assert "machine-checkable acceptance command" in out["hookSpecificOutput"]["additionalContext"]


def test_echo_only_block_does_not_count(tmp_path):
    assert reminded(run(task("do it\n```bash\necho done\ntrue\n```"), tmp_path))


def test_failing_capable_command_passes(tmp_path):
    assert not reminded(run(task("do it\nAcceptance:\n```bash\npython3 -m pytest router -q\n```"), tmp_path))


def test_non_shell_fences_do_not_turn_prose_into_acceptance(tmp_path):
    prompt = "Before:\n```python\nx = 1\n```\nRename x to y.\n```python\ny = 1\n```"
    assert reminded(run(task(prompt), tmp_path))
    assert reminded(run(task(prompt + "\n```bash\npython3 -m pytest", "unclosed"), tmp_path))
    assert not reminded(run(task(prompt + "\n```bash\npython3 -m pytest\n```"), tmp_path))


def test_indented_fences_in_list_items(tmp_path):
    prompt = "1. Work:\n    ```python\n    x = 1\n    ```\n    Rename x to y."
    prompt += "\n    ```python\n    y = 1\n    ```\n2. Acceptance:"
    assert reminded(run(task(prompt), tmp_path))
    command = prompt + "\n    ```bash\n    python3 -m pytest"
    assert reminded(run(task(command, "unclosed-indented"), tmp_path))
    assert not reminded(run(task(command + "\n    ```"), tmp_path))


def test_agent_uses_only_the_subagent_prompt(tmp_path):
    acceptance = "```bash\npython3 -m pytest\n```"
    payload = {"tool_name": "Agent", "session_id": "agent",
               "tool_input": {"prompt": "Rename x to y.", "description": acceptance}}
    assert reminded(run(payload, tmp_path))
    payload["tool_input"]["prompt"] += "\n" + acceptance
    assert not reminded(run(payload, tmp_path))


def test_codex_spawn_agent_uses_delivered_message_or_text_items(tmp_path):
    acceptance = "```bash\npython3 -m pytest\n```"
    payload = {"tool_name": "spawn_agent", "session_id": "codex",
               "tool_input": {"message": "Rename x to y.", "agent_type": "worker"}}
    assert reminded(run(payload, tmp_path))
    payload["tool_input"]["message"] += "\n" + acceptance
    assert not reminded(run(payload, tmp_path))
    payload["session_id"] = "codex-items"
    payload["tool_input"] = {"items": [{"type": "text", "text": "Rename x to y."}]}
    assert reminded(run(payload, tmp_path))
    payload["tool_input"]["items"].append({"type": "text", "text": acceptance})
    assert not reminded(run(payload, tmp_path))


def test_reminds_once_and_bad_json_open(tmp_path):
    assert reminded(run(task("x", "v"), tmp_path))
    assert not reminded(run(task("x", "v"), tmp_path))  # said once per session
    assert not reminded(run(task("x", "v"), tmp_path))
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"))
    p = subprocess.run([sys.executable, GATE], input="not json", text=True, capture_output=True, env=env)
    assert p.returncode == 0 and not p.stdout.strip()
