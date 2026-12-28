"""The local allow list (~/.genie/guard-allow.json) opens one rule for literal commands, and fails closed."""
import json
import os
import subprocess
import sys

import pytest

GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard_dangerous.py")
CMD = "sudo example-tool --refresh"
GOOD = json.dumps({"sudo-privileged": [CMD]})
posix = pytest.mark.skipif(not hasattr(os, "getuid"), reason="ownership cannot be checked, the list stays empty")


@pytest.fixture
def guard(tmp_path):
    (tmp_path / ".genie").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GENIE_")}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path))

    class Guard:
        path = tmp_path / ".genie" / "guard-allow.json"

        def write(self, text, mode=0o600):
            self.path.write_text(text, encoding="utf-8")
            self.path.chmod(mode)

        def denied(self, command=CMD, tool="Bash", **tool_input):
            tool_input = tool_input or {"command": command}
            p = subprocess.run([sys.executable, GUARD], input=json.dumps({"tool_name": tool, "tool_input": tool_input}),
                               capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(tmp_path), timeout=20)
            assert p.returncode == 0, p.stderr
            return bool(p.stdout) and json.loads(p.stdout)["hookSpecificOutput"].get("permissionDecision") == "deny"
    return Guard()


@posix
def test_literal_match_passes(guard):
    guard.write(GOOD)
    assert not guard.denied()
    assert not guard.denied("  " + CMD + "\n")


@pytest.mark.parametrize("command", [
    CMD + " --all", CMD[:-1], CMD.replace(" --", "  --"), CMD.upper(), CMD + "; id", CMD + " && id", CMD + "\nid",
    CMD + "$(id)", CMD + " # x", "env X=1 " + CMD, "bash -c '" + CMD + "'", "sudo true"])
def test_anything_else_is_denied(guard, command):
    guard.write(GOOD)
    assert guard.denied(command)


@pytest.mark.parametrize("entry", ["sudo example-tool *", "sudo example-tool", "sudo .*", "*", ""])
def test_no_wildcard_prefix_or_regex(guard, entry):
    guard.write(json.dumps({"sudo-privileged": [entry]}))
    assert guard.denied()


def test_missing_file(guard):
    assert guard.denied()


@pytest.mark.parametrize("text", [
    "", "not json", "null", "[]", json.dumps([CMD]), json.dumps({"sudo-privileged": CMD}),
    json.dumps({"sudo-privileged": {CMD: True}}), json.dumps({"sudo-privileged": [CMD, 1]}),
    json.dumps({"sudo-privileged": [[CMD]]}), json.dumps({"other-rule": [CMD]}), "[" * 100000])
def test_malformed_file(guard, text):
    guard.write(text)
    assert guard.denied()


def test_undecodable_or_not_a_file(guard):
    guard.path.write_bytes(b"\xff\xfe\x00")
    assert guard.denied()
    guard.path.unlink()
    guard.path.mkdir()
    assert guard.denied()


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666, 0o000])
def test_loose_or_unreadable_permissions(guard, mode):
    if mode == 0 and hasattr(os, "getuid") and os.getuid() == 0:
        pytest.skip("root reads everything")
    guard.write(GOOD, mode)
    assert guard.denied()


@posix
def test_foreign_owner(guard, monkeypatch):
    import guard_dangerous
    guard.write(GOOD)
    monkeypatch.setenv("HOME", str(guard.path.parent.parent))
    assert guard_dangerous._local_admin_allow() == {CMD}
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    assert guard_dangerous._local_admin_allow() == frozenset()


@posix
def test_symlink_and_fifo(guard):
    real = guard.path.with_name("real.json")
    real.write_text(GOOD, encoding="utf-8")
    real.chmod(0o600)
    guard.path.symlink_to(real)
    assert guard.denied()
    guard.path.unlink()
    os.mkfifo(str(guard.path), 0o600)
    assert guard.denied()


def test_other_rules_still_apply(guard):
    cmds = ["sudo rm -rf /usr/lib", "sudo cat .env", "sudo npm publish", "git push --force origin main"]
    guard.write(json.dumps({"sudo-privileged": cmds}))
    for cmd in cmds:
        assert guard.denied(cmd), cmd


def test_only_the_bash_tool(guard):
    guard.write(GOOD)
    assert guard.denied(tool="Other")
    assert guard.denied(tool="Write", file_path="setup.sh", content=CMD + "\n")


def test_agent_cannot_write_the_list(guard):
    for path in (str(guard.path), "~/.genie/guard-allow.json", "~/.genie/Guard-Allow.json"):
        assert guard.denied(tool="Write", file_path=path, content="{}"), path
        assert guard.denied(tool="Edit", file_path=path, new_string="{}"), path
    f = "~/.genie/guard-allow.json"
    for cmd in ("echo '{}' > " + f, "echo '{}' >>\"$HOME/.genie/guard-allow.json\"", "cd ~/.genie && echo x >guard-allow.json",
                "echo x | tee " + f, "cp a.json " + f, "cp a.json " + f + " 2>/dev/null", "cp a.json " + f + " && ls", "rsync a.json " + f, "mv a.json " + f, "ln -s a.json " + f, "sed -i '' s/a/b/ " + f,
                "chmod 600 " + f, "F=" + f + "; echo x > $F", "python3 -c \"open('" + f + "', 'w').write('x')\"",
                "python3 - <<'EOF'\nopen('" + f + "', 'w')\nEOF", "cat > " + f + " <<'EOF'\n{}\nEOF",
                "*** Begin Patch\n*** Update File: " + f + "\n*** End Patch"):
        assert guard.denied(cmd), cmd


def test_reading_or_naming_the_list_is_fine(guard):
    for cmd in ("cp ~/.genie/guard-allow.json ./guard-allow.backup.json", "cp ~/.genie/guard-allow.json /tmp/",
                "cat ~/.genie/guard-allow.json", "ls -l ~/.genie/guard-allow.json 2>/dev/null",
                "sed -n 1,5p ~/.genie/guard-allow.json", "git commit -m 'docs: explain guard-allow.json'"):
        assert not guard.denied(cmd), cmd
    assert not guard.denied(tool="Write", file_path="README.md", content="edit ~/.genie/guard-allow.json yourself")
    assert not guard.denied(tool="Read", file_path=str(guard.path))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
