#!/usr/bin/env python3
"""Isolated integration checks for install.sh; no Codex settings are touched."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("genie-execute", "genie-explain", "genie-humanizer", "wheel")
WINDOWS = os.name == "nt"
BASH = shutil.which("bash") or "bash"  # a bare "bash" resolves to the WSL launcher on Windows


def is_link(path):
    """A symlink, or on Windows the junction install.sh falls back to."""
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def state_header(key):
    """How install.sh spells a [hooks.state.<key>] header (single-quoted for Windows paths)."""
    return "[hooks.state.%s]" % ("'%s'" % key if "\\" in key and "'" not in key else json.dumps(key))


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="genie install test ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        shim = self.bin / "python3"
        shim.write_text(
            f"#!{Path(sys.executable).as_posix()}\n"
            "import os, subprocess, sys\n"
            "if sys.argv[1:3] == ['-c', 'import numpy']:\n"
            "    sys.exit(1 if os.getenv('GENIE_TEST_NO_NUMPY') else 0)\n"
            "if sys.argv[1:] and sys.argv[1].endswith('router/test_router.py'):\n"
            "    print('router self-check: PASS')\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(subprocess.call("  # os.execv does not wait for the child on Windows
            "[os.environ['GENIE_TEST_REAL_PYTHON'], *sys.argv[1:]]))\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)

    def make_repo(self, parent, with_wheel=True):
        repo = parent / "genie-harness"
        (repo / "router" / "model").mkdir(parents=True)
        (repo / "skills").mkdir()
        for name in SKILLS:
            if name == "wheel" and not with_wheel:
                continue
            (repo / "skills" / name).mkdir()
        shutil.copy2(ROOT / "install.sh", repo / "install.sh")
        shutil.copy2(ROOT / "update.sh", repo / "update.sh")
        shutil.copy2(ROOT / "AGENTS.md", repo / "AGENTS.md")
        shutil.copy2(ROOT / "router" / "agents_block.py", repo / "router" / "agents_block.py")
        (repo / "router" / "model" / "vocab.json").touch()
        return repo

    def run_install(self, repo, home, codex, *, no_numpy=False, script="install.sh", args=()):
        env = os.environ.copy()
        env.update({
            "HOME": str(home),
            "USERPROFILE": str(home),  # Windows resolves ~ from USERPROFILE
            "CODEX_HOME": str(codex),
            "GENIE_TEST_REAL_PYTHON": sys.executable,
            "PATH": f"{self.bin}{os.pathsep}{env['PATH']}",
            "GENIE_TTY": "/nonexistent/tty",
        })
        if no_numpy:
            env["GENIE_TEST_NO_NUMPY"] = "1"
        else:
            env.pop("GENIE_TEST_NO_NUMPY", None)
        return subprocess.run(
            [BASH, str(repo / script), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
        )

    def prepare_get(self):
        source = self.make_repo(self.root / "source")
        shutil.copy2(ROOT / "get.sh", source / "get.sh")
        git = self.bin / "git"
        git.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = clone ]; then\n'
            '  eval dest=\\${$#}\n'
            f'  cp -R {shlex.quote(str(source))} "$dest"\n'
            '  mkdir -p "$dest/.git"\n'
            'elif [ "$3" = rev-parse ]; then echo same-commit; fi\n',
            encoding="utf-8",
        )
        git.chmod(0o755)
        home = self.root / "home"
        codex = self.root / "custom codex"
        home.mkdir()
        codex.mkdir()
        return source, home, codex

    def assert_genie_hooks(self, codex):
        data = json.loads((codex / "hooks.json").read_text(encoding="utf-8"))
        commands = [h["command"] for entries in data["hooks"].values()
                    for entry in entries for h in entry["hooks"]]
        for script in ("genie_router.py", "guard_dangerous.py", "wheel_gate.py", "delegate_gate.py"):
            self.assertTrue(any(script in cmd for cmd in commands),
                            f"missing {script}: {commands}")

    def test_get_retries_failed_install_after_json_is_fixed(self):
        source, home, codex = self.prepare_get()
        hooks = codex / "hooks.json"
        hooks.write_text("{broken", encoding="utf-8")
        first = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertNotEqual(first.returncode, 0, first.stdout)
        self.assertIn("JSONDecodeError", first.stdout)
        marker = codex / ".genie-install-revision"
        self.assertEqual(marker.read_text().strip(), "installing")
        hooks.write_text('{"hooks": {}}', encoding="utf-8")
        retry = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertEqual(retry.returncode, 0, retry.stdout)
        self.assert_genie_hooks(codex)
        self.assertEqual(marker.read_text().strip(), "same-commit")

    def test_get_latest_repairs_missing_hooks_and_rejects_broken_json(self):
        source, home, codex = self.prepare_get()
        first = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assert_genie_hooks(codex)
        hooks = codex / "hooks.json"
        hooks.unlink()
        repaired = self.run_install(source, home, codex, no_numpy=True,
                                    script="get.sh", args=("codex",))
        self.assertEqual(repaired.returncode, 0, repaired.stdout)
        self.assert_genie_hooks(codex)
        data = json.loads(hooks.read_text(encoding="utf-8"))
        for entry in data["hooks"]["PreToolUse"]:
            entry["hooks"] = [h for h in entry["hooks"] if "wheel_gate.py" not in h["command"]]
        hooks.write_text(json.dumps(data), encoding="utf-8")
        partial = self.run_install(source, home, codex, no_numpy=True,
                                   script="get.sh", args=("codex",))
        self.assertEqual(partial.returncode, 0, partial.stdout)
        self.assert_genie_hooks(codex)
        data = json.loads(hooks.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"] = [
            entry for entry in data["hooks"]["PreToolUse"] if entry.get("matcher") != "spawn_agent"
        ]
        hooks.write_text(json.dumps(data), encoding="utf-8")
        repaired_delegate = self.run_install(source, home, codex, no_numpy=True,
                                             script="get.sh", args=("codex",))
        self.assertEqual(repaired_delegate.returncode, 0, repaired_delegate.stdout)
        self.assert_delegate_hook(home / "genie-harness", codex)
        hooks.write_text("{broken", encoding="utf-8")
        broken = self.run_install(source, home, codex, no_numpy=True,
                                  script="get.sh", args=("codex",))
        self.assertNotEqual(broken.returncode, 0, broken.stdout)
        self.assertNotIn("Genie (Codex) already latest", broken.stdout)

    def test_get_healthy_latest_does_not_run_installer(self):
        source, home, codex = self.prepare_get()
        first = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assert_genie_hooks(codex)
        (home / "genie-harness" / "install.sh").write_text(
            "echo 'installer must not run'\nexit 99\n", encoding="utf-8")
        retry = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertEqual(retry.returncode, 0, retry.stdout)
        self.assertIn("Genie (Codex) already latest", retry.stdout)
        marker = codex / ".genie-install-revision"
        marker.unlink()  # Legacy installs have hooks but no completion marker.
        legacy = self.run_install(source, home, codex, no_numpy=True,
                                  script="get.sh", args=("codex",))
        self.assertEqual(legacy.returncode, 0, legacy.stdout)
        self.assertIn("Genie (Codex) already latest", legacy.stdout)
        marker.write_text("old-commit\n", encoding="utf-8")
        stale = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertEqual(stale.returncode, 99, stale.stdout)
        self.assertNotIn("Genie (Codex) already latest", stale.stdout)

    def test_get_retries_when_hooks_were_written_but_smoke_test_failed(self):
        source, home, codex = self.prepare_get()
        (source / "router" / "guard_dangerous.py").write_text("", encoding="utf-8")
        first = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertNotEqual(first.returncode, 0, first.stdout)
        self.assertIn("guard smoke test: FAILED", first.stdout)
        self.assert_genie_hooks(codex)
        marker = codex / ".genie-install-revision"
        self.assertEqual(marker.read_text().strip(), "installing")
        (home / "genie-harness" / "router" / "guard_dangerous.py").unlink()
        retry = self.run_install(source, home, codex, no_numpy=True,
                                 script="get.sh", args=("codex",))
        self.assertEqual(retry.returncode, 0, retry.stdout)
        self.assertEqual(marker.read_text().strip(), "same-commit")

    def expected_hook(self, repo, matcher=None, script="genie_router.py", event="user_prompt_submit"):
        command = " ".join((
            shlex.quote(sys.executable),
            shlex.quote(str(repo / "router" / script)),
        ))
        if WINDOWS:  # Codex runs hooks through cmd.exe there: double quotes, also around & and the like
            command = " ".join(a if re.fullmatch(r"[\w.:\\/-]+", a) else '"%s"' % a
                               for a in (sys.executable, os.path.normpath(repo / "router" / script)))
        identity = {
            "event_name": event,
            "hooks": [{
                "type": "command",
                "command": command,
                "timeout": 5,
                "async": False,
            }],
        }
        if matcher is not None:
            identity["matcher"] = matcher
        digest = "sha256:" + hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return command, digest

    def assert_delegate_hook(self, repo, codex):
        hooks = codex / "hooks.json"
        registrations = json.loads(hooks.read_text())["hooks"]["PreToolUse"]
        command, digest = self.expected_hook(repo, "spawn_agent", "delegate_gate.py", "pre_tool_use")
        matches = [(i, j, entry.get("matcher")) for i, entry in enumerate(registrations)
                   for j, hook in enumerate(entry["hooks"]) if hook["command"] == command]
        self.assertEqual(len(matches), 1, matches)
        i, j, matcher = matches[0]
        self.assertEqual(matcher, "spawn_agent")
        config = (codex / "config.toml").read_text()
        self.assertIn('%s\ntrusted_hash = "%s"' %
                      (state_header(f"{hooks}:pre_tool_use:{i}:{j}"), digest), config)

    def test_wheel_repoints_to_upstream_when_repo_has_no_skills_wheel(self):
        # The real repo dropped skills/wheel (cc6954a); a skills/* glob never saw
        # wheel, so the old link into genie-harness/skills/wheel stayed dead.
        repo = self.make_repo(self.root / "real-layout", with_wheel=False)
        home, codex = self.root / "home", self.root / "codex"
        upstream = home / "dev" / "wheel" / "skills" / "wheel"
        upstream.mkdir(parents=True)
        (upstream / "SKILL.md").write_text("---\nname: wheel\n---\n", encoding="utf-8")
        skill_root = home / ".agents" / "skills"
        skill_root.mkdir(parents=True)
        codex.mkdir()
        os.symlink(repo / "skills" / "wheel", skill_root / "wheel",
                   target_is_directory=True)  # dangling: the wheel clone is missing

        result = self.run_install(repo, home, codex)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(os.path.samefile(skill_root / "wheel", upstream), os.readlink(skill_root / "wheel"))
        self.assertTrue((skill_root / "wheel" / "SKILL.md").exists())

    def test_smoke_tests_do_not_create_user_genie_state(self):
        repo = self.make_repo(self.root / "smoke-isolation")
        (repo / "router" / "guard_dangerous.py").write_text(
            "import json, os\n"
            "if os.environ.get('GENIE_GATE_LOG') != '0':\n"
            " p = os.path.expanduser(os.environ.get('GENIE_GATE_LOG') or '~/.genie/gates.jsonl')\n"
            " os.makedirs(os.path.dirname(p), exist_ok=True); open(p, 'w').write('{}')\n"
            "print(json.dumps({'permissionDecision': 'deny'}))\n",
            encoding="utf-8")
        (repo / "router" / "genie_router.py").write_text(
            "import os\n"
            "def put(path):\n"
            " os.makedirs(os.path.dirname(path), exist_ok=True); open(path, 'w').write('{}')\n"
            "put(os.environ.get('GENIE_PREFS') or os.path.expanduser('~/.genie/prefs.json'))\n"
            "if os.environ.get('GENIE_LOG') != '0':\n"
            " put(os.environ.get('GENIE_LOG') or os.path.expanduser('~/.genie/route.log'))\n"
            "os.makedirs(os.environ.get('GENIE_STATE_DIR') or os.path.expanduser('~/.genie/state'), exist_ok=True)\n"
            "print('genie: intent=execute_request\\ngenie-explain')\n",
            encoding="utf-8")
        home, codex = self.root / "home", self.root / "codex"
        home.mkdir()
        codex.mkdir()

        result = self.run_install(repo, home, codex)

        self.assertEqual(result.returncode, 0, result.stdout)
        for smoke in ("guard smoke test: PASS", "router smoke test: PASS", "prefs smoke test: PASS"):
            self.assertIn(smoke, result.stdout)
        genie = home / ".genie"
        for leaked in ("prefs.json", "route.log", "gates.jsonl", "state"):
            self.assertFalse((genie / leaked).exists(), f"installer smoke leaked {leaked}")

    def test_no_numpy_installs_anyway_and_prints_usable_user_install_command(self):
        # numpy is optional: the router falls back to keywords, so a user who
        # never installs Python packages still gets every hook.
        repo = self.make_repo(self.root / "pep668")
        (repo / "router" / "model" / "vocab.json").unlink()  # setup_model.py must not run
        home, codex = self.root / "home", self.root / "codex"
        home.mkdir()
        codex.mkdir()

        result = self.run_install(repo, home, codex, no_numpy=True)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(
            "python3 -m pip install --user --break-system-packages numpy",
            result.stdout,
        )
        self.assertNotIn("router self-check: PASS", result.stdout)
        self.assertTrue((codex / "hooks.json").exists())

    def test_reinstall_preserves_backups_and_refreshes_moved_hook(self):
        repo_parent = self.root / "checkout with spaces"
        repo = self.make_repo(repo_parent)
        home, codex = self.root / "home", self.root / "codex"
        skill_root = home / ".agents" / "skills"
        skill_root.mkdir(parents=True)
        codex.mkdir()

        existing_skill = skill_root / "genie-explain"
        existing_skill.mkdir()
        (existing_skill / "user-file").write_text("keep me", encoding="utf-8")
        hooks = {
            "hooks": {"UserPromptSubmit": [{"hooks": [
                {"type": "command", "command": "python3 /tools/other.py", "timeout": 5},
                {
                    "type": "command",
                    "command": "python3 /old/genie-harness/router/genie_router.py",
                    "timeout": 5,
                },
            ]}]}
        }
        (codex / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
        (codex / "config.toml").write_text(
            f'[other]\nkeep = true\n\n'
            f'[hooks.state."{codex / "hooks.json"}:user_prompt_submit:0:0"]\n'
            'trusted_hash = "sha256:stale"\n',
            encoding="utf-8",
        )
        (codex / "AGENTS.md").write_text("original agents\n", encoding="utf-8")
        originals = {
            name: (codex / name).read_bytes()
            for name in ("hooks.json", "config.toml", "AGENTS.md")
        }

        first = self.run_install(repo, home, codex)
        self.assertEqual(first.returncode, 0, first.stdout)
        backup_skill = skill_root / "genie-explain.bak-genie"
        self.assertEqual((backup_skill / "user-file").read_text(), "keep me")
        self.assertTrue(is_link(skill_root / "genie-explain"))

        repo_moved = self.root / "moved checkout with spaces" / "genie-harness"
        repo_moved.parent.mkdir()
        repo.rename(repo_moved)
        second = self.run_install(repo_moved, home, codex)
        self.assertEqual(second.returncode, 0, second.stdout)

        current = json.loads((codex / "hooks.json").read_text())
        registrations = current["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(registrations), 1)
        self.assertEqual(registrations[0]["hooks"][0]["command"], "python3 /tools/other.py")
        hook = next(
            hook
            for registration in registrations
            for hook in registration["hooks"]
            if "genie_router.py" in hook["command"]
        )
        command, digest = self.expected_hook(repo_moved)
        self.assertEqual(hook["command"], command)
        config = (codex / "config.toml").read_text()
        self.assertIn(digest, config)
        self.assertIn(f'{codex / "hooks.json"}:user_prompt_submit:0:1', config)
        for name in SKILLS:
            link = skill_root / name
            self.assertTrue(is_link(link), name)
            self.assertTrue(
                os.path.realpath(link).startswith(os.path.realpath(repo_moved / "skills") + os.sep),
                f"{name}: real={os.path.realpath(link)} link={os.readlink(link)} expected={repo_moved / 'skills'}",
            )
        for name, contents in originals.items():
            self.assertEqual((codex / f"{name}.bak-genie").read_bytes(), contents, name)

    def test_existing_backup_collision_aborts_before_installing_any_skill(self):
        repo = self.make_repo(self.root / "collision")
        home, codex = self.root / "home", self.root / "codex"
        skill_root = home / ".agents" / "skills"
        (skill_root / "genie-humanizer").mkdir(parents=True)
        (skill_root / "genie-humanizer.bak-genie").write_text("older backup")
        codex.mkdir()

        result = self.run_install(repo, home, codex)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup already exists", result.stdout)
        self.assertFalse((skill_root / "genie-execute").exists())
        self.assertTrue((skill_root / "genie-humanizer").is_dir())
        self.assertFalse((codex / "hooks.json").exists())

    def test_config_backup_collision_aborts_before_changing_hooks(self):
        repo = self.make_repo(self.root / "config-collision")
        home, codex = self.root / "home", self.root / "codex"
        home.mkdir()
        codex.mkdir()
        hooks = codex / "hooks.json"
        hooks.write_text('{"hooks": {}}\n', encoding="utf-8")
        original_hooks = hooks.read_bytes()
        (codex / "config.toml").write_text("[other]\nkeep = true\n", encoding="utf-8")
        (codex / "config.toml.bak-genie").write_text("older backup", encoding="utf-8")

        result = self.run_install(repo, home, codex)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup already exists", result.stdout)
        self.assertEqual(hooks.read_bytes(), original_hooks)

    def test_update_pulls_then_reruns_install_in_update_mode(self):
        origin = self.make_repo(self.root / "origin")
        home, codex = self.root / "home", self.root / "codex"
        home.mkdir()
        codex.mkdir()
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q", "-b", "main", str(origin)], check=True)
        subprocess.run([*git, "-C", str(origin), "add", "-A"], check=True)
        subprocess.run([*git, "-C", str(origin), "commit", "-qm", "v1"], check=True)
        clone = self.root / "clone" / "genie-harness"
        subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)

        first = self.run_install(clone, home, codex)
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assertIn("fresh install", first.stdout)
        self.assert_delegate_hook(clone, codex)

        hooks = codex / "hooks.json"
        data = json.loads(hooks.read_text())
        data["hooks"]["PreToolUse"] = [
            entry for entry in data["hooks"]["PreToolUse"] if entry.get("matcher") != "spawn_agent"
        ]
        hooks.write_text(json.dumps(data), encoding="utf-8")

        (origin / "NEW").write_text("v2", encoding="utf-8")
        subprocess.run([*git, "-C", str(origin), "add", "-A"], check=True)
        subprocess.run([*git, "-C", str(origin), "commit", "-qm", "v2"], check=True)

        second = self.run_install(clone, home, codex, script="update.sh")
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertTrue((clone / "NEW").exists(), "update.sh did not pull")
        self.assertIn("update mode", second.stdout)
        self.assert_delegate_hook(clone, codex)


if __name__ == "__main__":
    unittest.main()
