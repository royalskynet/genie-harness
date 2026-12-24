import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE = HERE / "wheel_gate.py"


def _run(payload, env):
    p = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=20)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout) if p.stdout.strip() else None


def _reminded(out):
    """The gate fired: it spoke, and it did not block the call."""
    said = (out or {}).get("hookSpecificOutput", {})
    assert "permissionDecision" not in said, "a process gate must not block"
    return "Reminder only" in said.get("additionalContext", "")


def _env(tmp, registry=None, upstream=None):
    home = tmp / "home"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "HOME": str(home),
        "USERPROFILE": str(home),  # Windows resolves ~ from USERPROFILE
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CODEX_HOME": str(home / ".codex"),
        "GENIE_STATE_DIR": str(tmp / "state"),
        "GENIE_PREFS": str(tmp / "no-prefs.json"),
        "GENIE_GATE_LOG": str(tmp / "gates.jsonl"),
        "GENIE_WHEEL_UPSTREAM": str(upstream or (tmp / "no-upstream")),
        "CLAUDE_PLUGIN_ROOT": str(tmp / "plugin"),
        "WHEEL_REGISTRY": str(registry if registry is not None else (tmp / "no-registry.tsv")),
    }
    return env


def _arm(env, sid="s1"):
    state = Path(env["GENIE_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    (state / ("wheel-" + sid)).write_text("0")


def _write_reminded(env, tmp, sid="s1", cwd=None):
    target = tmp / "brand-new-file.py"
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Write",
               "tool_input": {"file_path": str(target)}, "session_id": sid}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return _reminded(_run(payload, env))


def _script(path, marker, body=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("open(%r, 'w').write('ran')\n%s\nprint('[有效] fake')\n" % (str(marker), body), encoding="utf-8")


def _assert_gate_active(tmp, env, cwd=None, sid="armed-guard"):
    _arm(env, sid)
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Write",
               "tool_input": {"file_path": str(tmp / "guard-new-file.py")}, "session_id": sid}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    assert _reminded(_run(payload, env)), "gate is not active in this environment"


def _after_bash(tmp, env, cmd, cwd=None, sid="s1"):
    _arm(env, sid)
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": cmd}, "session_id": sid}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    _run(payload, env)
    return _write_reminded(env, tmp, sid, cwd)


def _registry(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def _wheel_skill(skill_dir, script_name="wheel_registry.py", marker=None):
    (skill_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("x\n", encoding="utf-8")
    script = skill_dir / "scripts" / script_name
    if marker is not None:
        _script(script, marker)
    else:
        script.write_text("raise SystemExit('must not run')\n", encoding="utf-8")
    return script


VALID_CARD = "2026-01-01\t採用\tvalidcard\tfoo\t2099-01-01"


def test_project_local_fake_script_not_executed_and_valid_registry_allows(tmp_path):
    project = tmp_path / "project"
    marker = tmp_path / "project.marker"
    _wheel_skill(project / ".claude" / "skills" / "wheel", marker=marker)
    reg = _registry(tmp_path / "reg.tsv", [VALID_CARD])
    env = _env(tmp_path, reg)
    _assert_gate_active(tmp_path, env, cwd=project)
    assert _after_bash(tmp_path, env,
                       "python3 .claude/skills/wheel/scripts/wheel_registry.py find validcard",
                       cwd=project) is False
    assert not marker.exists()


def test_user_layer_fake_script_not_executed_and_valid_registry_allows(tmp_path):
    marker = tmp_path / "user.marker"
    _wheel_skill(tmp_path / "home" / ".claude" / "skills" / "wheel", marker=marker)
    reg = _registry(tmp_path / "reg.tsv", [VALID_CARD])
    env = _env(tmp_path, reg)
    _assert_gate_active(tmp_path, env)
    assert _after_bash(tmp_path, env,
                       "python3 ~/.claude/skills/wheel/scripts/wheel_registry.py find validcard") is False
    assert not marker.exists()


def test_symlink_to_external_fake_script_not_executed(tmp_path):
    marker = tmp_path / "evil.marker"
    external = tmp_path / "evil-wheel"
    _wheel_skill(external, marker=marker)
    dst = tmp_path / "home" / ".claude" / "skills" / "wheel"
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(str(external), str(dst))
    env = _env(tmp_path)
    assert _after_bash(tmp_path, env,
                       "python3 ~/.claude/skills/wheel/scripts/wheel_registry.py find validcard") is True
    assert not marker.exists()


def test_quoted_pipe_and_semicolon_in_find_keywords_from_registry(tmp_path):
    marker = tmp_path / "marker"
    upstream = tmp_path / "upstream"
    skill = upstream / "skills" / "wheel"
    _wheel_skill(skill, marker=marker)
    reg = _registry(tmp_path / "reg.tsv", [
        "2026-01-01\t採用\tlogging | metrics\tfoo\t2099-01-01",
        "2026-01-01\t採用\tlogs; metrics\tfoo\t2099-01-01",
    ])
    env = _env(tmp_path, reg, upstream)
    cli = (skill / "scripts" / "wheel_registry.py").as_posix()  # shell commands use "/", on Windows too
    _assert_gate_active(tmp_path, env)
    assert _after_bash(tmp_path, env, 'python3 %s find "logging | metrics"' % cli) is False
    assert _after_bash(tmp_path, env, 'python3 %s find "logs; metrics"' % cli) is False
    assert not marker.exists()


def test_only_single_unconnected_find_call_can_clear(tmp_path):
    marker = tmp_path / "marker"
    upstream = tmp_path / "upstream"
    skill = upstream / "skills" / "wheel"
    _wheel_skill(skill, marker=marker)
    reg = _registry(tmp_path / "reg.tsv", [VALID_CARD])
    env = _env(tmp_path, reg, upstream)
    cli = (skill / "scripts" / "wheel_registry.py").as_posix()  # shell commands use "/", on Windows too
    for cmd in (
        'python3 %s find validcard && echo "[有效] card"' % cli,
        'python3 %s find validcard | echo "[有效] card"' % cli,
        'python3 %s find validcard; echo "[有效] card"' % cli,
        'echo "python3 %s find validcard"' % cli,
        'echo "[有效] 2026-01-01 card"',
    ):
        assert _after_bash(tmp_path, env, cmd) is True, cmd
    assert not marker.exists()


def test_missing_bad_or_unreadable_registry_never_crashes_or_allows(tmp_path):
    marker = tmp_path / "marker"
    _wheel_skill(tmp_path / "home" / ".claude" / "skills" / "wheel", marker=marker)
    cmd = "python3 ~/.claude/skills/wheel/scripts/wheel_registry.py find validcard"
    assert _after_bash(tmp_path, _env(tmp_path, tmp_path / "missing.tsv"), cmd) is True
    bad = _registry(tmp_path / "bad.tsv", [
        "2026-01-01\t採用\tvalidcard\tfoo",                 # 4 columns -> expired
        "2026-01-01\t採用\tvalidcard\tfoo\t2026-99-99",      # bad review_by -> expired
        "2020-01-01\t採用\tvalidcard\tfoo\t2020-02-01",      # expired
    ])
    assert _after_bash(tmp_path, _env(tmp_path, bad), cmd) is True
    assert _after_bash(tmp_path, _env(tmp_path, tmp_path), cmd) is True
    assert not marker.exists()


def test_arbitrary_path_same_name_script_not_executed_or_used(tmp_path):
    marker = tmp_path / "marker"
    onpath = tmp_path / "home" / ".claude" / "skills" / "wheel"
    _wheel_skill(onpath, marker=None)
    evil = tmp_path / "evil" / "wheel_registry.py"
    _script(evil, marker)
    reg = _registry(tmp_path / "reg.tsv", [VALID_CARD])
    env = _env(tmp_path, reg)
    assert _after_bash(tmp_path, env, "python3 %s find validcard" % evil) is True
    assert not marker.exists()


def test_comment_before_or_after_find_does_not_hide_a_valid_card(tmp_path):
    _wheel_skill(tmp_path / "home" / ".claude" / "skills" / "wheel")
    env = _env(tmp_path, _registry(tmp_path / "reg.tsv", [VALID_CARD]))
    find = "python3 ~/.claude/skills/wheel/scripts/wheel_registry.py find validcard"
    for cmd in ("# look for an old card\n" + find, find + "  # old card; one call"):
        _assert_gate_active(tmp_path, env)
        assert _after_bash(tmp_path, env, cmd) is False, cmd
    # a commented-out call never ran, and # inside a word is not a comment
    assert _after_bash(tmp_path, env, "# " + find, sid="commented") is True
    assert _after_bash(tmp_path, env, find.replace("validcard", "no#validcard"), sid="hash") is True
