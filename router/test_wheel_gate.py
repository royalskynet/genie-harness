#!/usr/bin/env python3
"""Self-check for the wheel gate. Run: python3 router/test_wheel_gate.py

Two halves, both load-bearing:
  * MUST BLOCK -- a gate that lets the first new file through is the rule we
    already had, which route.log shows never fired.
  * MUST PASS  -- a gate that blocks ordinary work gets switched off by hand
    within a day, and then there is no gate at all. Edits to existing files,
    notes, un-armed sessions, stale flags and the third attempt all go through.

Run as a subprocess: the real contract is stdin -> stdout -> exit code.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "wheel_gate.py")
sys.path.insert(0, HERE)
import wheel_gate  # noqa: E402  (same dir, used for open_gate/gate_path)

# Tests must not depend on whether this machine happens to have ~/dev/wheel.
WHEEL_UP = tempfile.mkdtemp(prefix="genie-wheel-up-")
_skill = os.path.join(WHEEL_UP, "skills", "wheel")
os.makedirs(os.path.join(_skill, "scripts"))
open(os.path.join(_skill, "SKILL.md"), "w").close()
open(os.path.join(_skill, "scripts", "wheel_registry.py"), "w").close()


DEFAULT_HOME = tempfile.mkdtemp(prefix="genie-wheel-home-")


def minimal_env(state_dir, env_extra=None):
    extra = dict(env_extra or {})
    home = str(extra.get("HOME") or DEFAULT_HOME)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "LANG": os.environ.get("LANG", "C.UTF-8"),
           "HOME": home,
           "USERPROFILE": home,  # Windows resolves ~ from USERPROFILE
           "CLAUDE_CONFIG_DIR": os.path.join(home, ".claude"),
           "CODEX_HOME": os.path.join(home, ".codex"),
           "GENIE_STATE_DIR": state_dir,
           "GENIE_PREFS": os.path.join(state_dir, "no-prefs.json"),  # defaults: research on
           "GENIE_WHEEL_UPSTREAM": WHEEL_UP}
    env.update(extra)
    return env


def run(payload, state_dir, env_extra=None):
    """-> (parsed stdout or None, exit code)."""
    env = minimal_env(state_dir, env_extra)
    p = subprocess.run([sys.executable, GATE], input=json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=20)
    out = p.stdout.strip()
    return (json.loads(out) if out else None), p.returncode


def call(tool, inp, sid="s1"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool,
            "tool_input": inp, "session_id": sid}


def reminded(res):
    out = (res or {}).get("hookSpecificOutput", {})
    assert "permissionDecision" not in out, "a process gate must never decide"
    return out.get("additionalContext", "").startswith("Reminder only")


def arm(state_dir, sid="s1"):
    os.environ["GENIE_STATE_DIR"] = state_dir
    wheel_gate.open_gate(sid)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    with tempfile.TemporaryDirectory() as td:
        new_file = os.path.join(td, "thing.py")
        existing = os.path.join(td, "already.py")
        with open(existing, "w") as f:
            f.write("x = 1\n")

        # ── un-armed session: the first new file blocks once, then never again ──
        state = os.path.join(td, "s_unarmed")
        r1, rc = run(call("Write", {"file_path": new_file}), state)
        r2, _ = run(call("Write", {"file_path": new_file}), state)
        check("un-armed: first new file blocks once", reminded(r1) and rc == 0)
        check("un-armed: second attempt passes", not reminded(r2))
        state = os.path.join(td, "s_unarmed_looked")
        run(call("Bash", {"command": "grep -iF x ~/.wheel/registry.tsv"}), state)
        res, _ = run(call("Write", {"file_path": new_file}), state)
        check("un-armed after reading registry.tsv directly must still block", reminded(res))
        res, _ = run(call("Write", {"file_path": new_file}), os.path.join(td, "s_first_off"),
                     {"GENIE_WHEEL_FIRST": "0"})
        check("GENIE_WHEEL_FIRST=0 turns off the un-armed block", not reminded(res))
        off = os.path.join(td, "prefs-off.json")
        with open(off, "w") as f:
            json.dump({"blocks": {"research": "off"}}, f)
        res, _ = run(call("Write", {"file_path": new_file}), os.path.join(td, "s_research_off"),
                     {"GENIE_PREFS": off})
        check("research=off turns off the un-armed block", not reminded(res))
        # research pinned off but handed to wheel (Genie's own skill) = wheel is on
        handed = os.path.join(td, "prefs-handed.json")
        with open(handed, "w") as f:
            json.dump({"blocks": {"research": "off"}, "owners": {"research": "wheel"}}, f)
        skill = os.path.join(td, "wheel-up", "skills", "wheel", "SKILL.md")
        os.makedirs(os.path.dirname(skill))
        open(skill, "w").close()
        res, _ = run(call("Write", {"file_path": new_file}), os.path.join(td, "s_handed"),
                     {"GENIE_PREFS": handed, "GENIE_WHEEL_UPSTREAM": os.path.join(td, "wheel-up")})
        check("research handed to installed wheel keeps the un-armed block", reminded(res))
        res, _ = run(call("Write", {"file_path": new_file}), os.path.join(td, "s_handed_gone"),
                     {"GENIE_PREFS": handed, "GENIE_WHEEL_UPSTREAM": os.path.join(td, "nowhere")})
        check("research handed to a missing wheel counts as off", not reminded(res))
        res, _ = run(call("ExitPlanMode", {"plan": "x"}), os.path.join(td, "s_unarmed_plan"))
        check("un-armed ExitPlanMode must not block", not reminded(res))

        # ── other ways to create a file (armed) ──
        def armed_denies(name, tool, inp, cwd=""):
            st = os.path.join(td, "s_" + name)
            arm(st)
            payload = call(tool, inp)
            payload["cwd"] = cwd
            res, _ = run(payload, st)
            return reminded(res)
        check("apply_patch Add File must block",
              armed_denies("ap_add", "apply_patch", {"command": "*** Begin Patch\n*** Add File: %s\n+x\n*** End Patch" % new_file}))
        check("apply_patch Update File must not block",
              not armed_denies("ap_upd", "apply_patch", {"command": "*** Begin Patch\n*** Update File: %s\n@@\n-x\n+y\n*** End Patch" % existing}))
        check("heredoc into a new file must block",
              armed_denies("hd_new", "Bash", {"command": "cat > %s <<'EOF'\nprint(1)\nEOF" % new_file}))
        check("relative heredoc path resolves against cwd",
              armed_denies("hd_rel", "Bash", {"command": "tee thing.py <<EOF\nx\nEOF"}, td))
        check("heredoc into an existing file must not block",
              not armed_denies("hd_old", "Bash", {"command": "cat > already.py <<EOF\nx\nEOF"}, td))
        check("'>' inside a heredoc body must not block",
              not armed_denies("hd_body", "Bash", {"command": "git commit -F - <<'EOF'\nfix\n\nCo-Authored-By: X <x@y.com>\nEOF"}, td))
        check("log redirect sharing a line with a commit heredoc must not block",
              not armed_denies("hd_log", "Bash", {"command": "node t >%s 2>&1; git commit -q -m \"$(cat <<'EOF'\nmsg\nEOF\n)\"" % new_file}))
        check("plain redirect (no heredoc) must not block",
              not armed_denies("redir", "Bash", {"command": "echo x > %s 2>&1" % new_file}))
        check("new test file must not block",
              not armed_denies("testf", "Write", {"file_path": os.path.join(td, "tests", "test_x.py")}))

        # ── MUST BLOCK ──
        state = os.path.join(td, "s_armed")
        arm(state)
        res, _ = run(call("Write", {"file_path": new_file}), state)
        check("armed + new file must block", reminded(res))
        arm(state + "2")
        res, _ = run(call("ExitPlanMode", {"plan": "do it"}), state + "2")
        check("armed + ExitPlanMode must block", reminded(res))

        # ── MUST PASS: surgical and doc work ──
        state = os.path.join(td, "s_pass")
        arm(state)
        res, _ = run(call("Write", {"file_path": existing}), state)
        check("existing file must not block", not reminded(res))
        res, _ = run(call("Edit", {"file_path": new_file}), state)
        check("Edit must not block", not reminded(res))
        res, _ = run(call("Write", {"file_path": os.path.join(td, "notes.md")}), state)
        check("new .md must not block", not reminded(res))

        # ── ds-claude work order: skipped only while ds-claude is installed ──
        order = os.path.join(td, "repo", "task", "verify.sh")
        home = os.path.join(td, "home")
        state = os.path.join(td, "s_ds_absent")
        arm(state)
        res, _ = run(call("Write", {"file_path": order}), state, {"HOME": home})
        check("task/verify.sh without ds-claude must block", reminded(res))
        os.makedirs(os.path.join(home, ".claude", "skills", "ds-claude"))
        open(os.path.join(home, ".claude", "skills", "ds-claude", "SKILL.md"), "w").close()
        state = os.path.join(td, "s_ds_present")
        arm(state)
        res, _ = run(call("Write", {"file_path": order}), state, {"HOME": home})
        check("task/verify.sh with ds-claude must not block", not reminded(res))
        res, _ = run(call("Write", {"file_path": new_file}), state, {"HOME": home})
        check("ds-claude installed still gates other new files", reminded(res))

        # ── o work order: only files directly inside a ticket, only while the o skill is installed ──
        ticket = os.path.join(td, ".local", "share", "o", "tickets", "fix-x")
        for name, path, skill, want in (
                ("o ticket without the o skill must block", os.path.join(ticket, "verify.sh"), False, True),
                ("o ticket with the o skill must not block", os.path.join(ticket, "verify.sh"), True, False),
                ("o ticket path with a ./ part must not block", os.path.join(ticket, ".", "verify.sh"), True, False),
                ("o ticket path that climbs out must block", os.path.join(ticket, "..", "..", "x.py"), True, True),
                ("a repo below an o ticket must block", os.path.join(ticket, "repo", "tool.py"), True, True),
                ("o skill installed still gates other new files", new_file, True, True)):
            if skill:
                os.makedirs(os.path.join(home, ".claude", "skills", "o"), exist_ok=True)
                open(os.path.join(home, ".claude", "skills", "o", "SKILL.md"), "w").close()
            state = os.path.join(td, "s_o_" + name.replace(" ", "_"))
            arm(state)
            res, _ = run(call("Write", {"file_path": path}), state, {"HOME": home})
            check(name, reminded(res) == want)

        # ── where a heredoc writes, when the path is in a variable or the heredoc sits inside another body ──
        spaced = os.path.join(td, "Application Support").replace(os.sep, "/")
        for name, cmd, want in (
                ("variable that holds a new .md passes", 'S="%s/spec.md"\ncat > "$S" <<\'E\'\nx\nE' % spaced, False),
                ("variable that holds a new .py blocks", 'S="%s/tool.py"\ncat > "$S" <<\'E\'\nx\nE' % spaced, True),
                ("variable set twice blocks", 'S=a.md\nS=b.py\ncat > "$S" <<\'E\'\nx\nE', True),
                ("suffix glued after a quoted variable blocks", 'S=n.md\nO="$S".py\ncat > "$O" <<\'E\'\nx\nE', True),
                ("variable from a command blocks", 'S=$(pick)\ncat > "$S" <<\'E\'\nx\nE', True),
                ("heredoc quoted inside a notes body passes", "cat > n.md <<'E'\ncat > tool.py <<'P'\nx\nP\nE", False),
                ("heredoc inside a body fed to bash blocks", "bash <<'E'\ncat > tool.py <<'P'\nx\nP\nE", True),
                ("heredoc inside a body sent to a remote runner blocks", "m2run -s <<'E'\ncat > tool.py <<'P'\nx\nP\nE", True),
                ("heredoc inside a body piped onward blocks", "cat <<'E' | m2run\ncat > tool.py <<'P'\nx\nP\nE", True),
                ("runner after a cat on the same line blocks", "cat a.md && m2run <<'E'\ncat > tool.py <<'P'\nx\nP\nE", True),
                ("heredoc quoted inside a body tee writes passes", "tee n.md <<'E'\ncat > tool.py <<'P'\nx\nP\nE", False),
                ("new file after an empty body with the same tag blocks", "cat > n.md <<'E'\nE\ncat > tool.py <<'E'\nx\nE", True),
                ("new file after a notes body blocks", "cat > n.md <<'E'\nx\nE\ncat > tool.py <<'P'\nx\nP", True)):
            state = os.path.join(td, "s_var_" + name.replace(" ", "_"))
            arm(state)
            res, _ = run(call("Bash", {"command": cmd}), state)
            check(name, reminded(res) == want)

        # ── the search itself clears the gate only when registry data has a valid hit ──
        lookup_home = os.path.join(td, "lookup-home")
        upstream = os.path.join(lookup_home, "dev", "wheel")
        cli = os.path.join(upstream, "skills", "wheel", "scripts", "wheel_registry.py")
        os.makedirs(os.path.dirname(cli))
        open(os.path.join(os.path.dirname(os.path.dirname(cli)), "SKILL.md"), "w").close()
        with open(cli, "w") as f:
            f.write("import sys\n"
                    "a = sys.argv[1:]\n"
                    "kw = ' '.join(a[1:])\n"
                    "if a[:1] == ['find'] and 'validcard' in kw: print('[有效] 2026-01-01 card')\n"
                    "elif a[:1] == ['find'] and 'oldcard' in kw: print('[過期] 2020-01-01 card')\n"
                    "elif a[:1] == ['find'] and 'boom' in kw: print('[有效] x'); sys.exit(1)\n"
                    "elif a[:1] == ['find']: print('無舊卡')\n")
        community = os.path.join(upstream, "scripts", "wheel_community.py")
        os.makedirs(os.path.dirname(community), exist_ok=True)
        open(community, "w").close()
        lookup_reg = os.path.join(td, "lookup-registry.tsv")
        with open(lookup_reg, "w") as f:
            f.write("2026-01-01\t採用\tvalidcard\tfoo\t2099-01-01\n"
                    "2020-01-01\t採用\toldcard\tfoo\t2020-02-01\n")
        lookup_env = {"HOME": lookup_home, "GENIE_WHEEL_UPSTREAM": "", "WHEEL_REGISTRY": lookup_reg}
        rpath = "~/dev/wheel/skills/wheel/scripts/wheel_registry.py"

        def lookup_run(command, sid, env=None):
            st = os.path.join(td, "s_" + sid)
            use_env = env or lookup_env
            guard_st = st + "-guard"
            arm(guard_st)
            guard_res, _ = run(call("Write", {"file_path": new_file}), guard_st, use_env)
            check("lookup environment has an active gate before running a command", reminded(guard_res))
            arm(st)
            run(call("Bash", {"command": command}), st, use_env)
            res, _ = run(call("Write", {"file_path": new_file}), st, use_env)
            return not reminded(res)

        check("registry find with [有效] clears the gate",
              lookup_run("python3 %s find validcard" % rpath, "lookup_valid"))
        for i, path in enumerate(("$HOME/dev/wheel/skills/wheel/scripts/wheel_registry.py",
                                  '"${HOME}/dev/wheel/skills/wheel/scripts/wheel_registry.py"')):
            check("find via " + path + " with [有效] clears the gate",
                  lookup_run("python3 " + path + " find validcard", "expanded_valid_%d" % i))
        check("find with [過期] must not clear the gate",
              not lookup_run("python3 %s find oldcard" % rpath, "lookup_old"))
        check("find with 無舊卡 must not clear the gate",
              not lookup_run("python3 %s find nothinghere" % rpath, "lookup_none"))
        check("find exiting nonzero must not clear the gate",
              not lookup_run("python3 %s find boom" % rpath, "lookup_err"))
        check("wheel_registry.py force status must not clear the gate",
              not lookup_run("python3 %s force status" % rpath, "lookup_force"))
        check("wheel_registry.py audit/check must not clear the gate",
              not lookup_run("python3 %s audit" % rpath, "lookup_audit")
              and not lookup_run("python3 %s check" % rpath, "lookup_check"))
        check("direct registry.tsv read must not clear the gate",
              not lookup_run("tail -5 ~/.wheel/registry.tsv", "lookup_tail")
              and not lookup_run("grep -iF x .wheel/registry.tsv", "lookup_grep")
              and not lookup_run("cat ~/.wheel/registry.tsv", "lookup_cat"))
        check("echoing wheel_community.py must not clear the gate",
              not lookup_run("echo %s" % community.replace(os.sep, "/"), "lookup_echo_comm")
              and not lookup_run("echo python3 %s find validcard" % rpath, "lookup_echo_reg"))
        check("nonexistent wheel_community.py must not clear the gate",
              not lookup_run("python3 /tmp/nope/wheel_community.py x", "lookup_missing_comm"))
        check("executing existing wheel_community.py clears the gate",
              lookup_run("python3 %s 'sqlite lock'" % community.replace(os.sep, "/"), "lookup_comm"))  # shell commands use "/"
        check("wheel_registry.py add (existing) clears the gate",
              lookup_run("python3 %s add --quick 採用 p c 30" % rpath, "lookup_add"))
        check("wheel_registry.py add with nonexistent path must not clear the gate",
              not lookup_run("python3 /tmp/nope/wheel_registry.py add --quick x", "lookup_add_missing"))

        # find reads registry data directly and never executes the named script
        slow_up = os.path.join(td, "slow-wheel")
        slow_cli = os.path.join(slow_up, "skills", "wheel", "scripts", "wheel_registry.py")
        slow_marker = os.path.join(slow_up, "ran.marker")
        os.makedirs(os.path.dirname(slow_cli))
        open(os.path.join(os.path.dirname(os.path.dirname(slow_cli)), "SKILL.md"), "w").close()
        with open(slow_cli, "w") as f:
            f.write("import time\nopen(%r, 'w').write('ran')\ntime.sleep(5)\nprint('[有效] late')\n" % slow_marker)
        t_start = __import__("time").time()
        slow_cleared = lookup_run("python3 %s find validcard" % slow_cli.replace(os.sep, "/"), "lookup_slow",
                                  {"GENIE_WHEEL_UPSTREAM": slow_up, "HOME": td, "WHEEL_REGISTRY": lookup_reg})
        slow_elapsed = __import__("time").time() - t_start
        check("find reads registry data, does not execute the wheel script",
              slow_cleared and slow_elapsed < 2.0 and not os.path.exists(slow_marker))

        os.unlink(cli)
        state = os.path.join(td, "s_missing_lookup")
        arm(state)
        run(call("Bash", {"command": "python3 %s find validcard" % rpath}), state, lookup_env)
        res, _ = run(call("Write", {"file_path": new_file}), state, lookup_env)
        check("a missing registry script must not clear the gate", reminded(res))
        reason = (res or {}).get("hookSpecificOutput", {}).get("additionalContext", "")
        check("without the CLI the deny message points to the wheel skill",
              "Run the wheel skill (/wheel Quick)" in reason and "wheel_registry.py" not in reason
              and "[有效]" in reason)

        state = os.path.join(td, "s_skill")
        arm(state)
        run(call("Skill", {"skill": "wheel", "args": "Quick"}), state)
        res, _ = run(call("Write", {"file_path": new_file}), state)
        check("running the wheel skill clears the gate", not reminded(res))

        # A lookalike command must NOT count as having searched.
        state = os.path.join(td, "s_fake")
        arm(state)
        run(call("Bash", {"command": "echo I already know the wheel answer"}), state)
        res, _ = run(call("Write", {"file_path": new_file}), state)
        check("talking about wheel does not clear the gate", reminded(res))

        # ── armed: reminds once, then stays quiet ──
        state = os.path.join(td, "s_valve")
        arm(state)
        r1, _ = run(call("Write", {"file_path": new_file}), state)
        r2, _ = run(call("Write", {"file_path": new_file}), state)
        r3, _ = run(call("Write", {"file_path": new_file}), state)
        check("armed: remind once, then silent",
              reminded(r1) and not reminded(r2) and not reminded(r3))

        # ── wheel absent: the whole gate is silent, even when armed ──
        state = os.path.join(td, "s_no_wheel")
        arm(state)
        absent_home = os.path.join(td, "no-wheel-home")
        res, _ = run(call("Write", {"file_path": new_file}), state,
                     {"HOME": absent_home, "GENIE_WHEEL_UPSTREAM": os.path.join(td, "nowhere")})
        check("wheel absent: armed gate exits silently", res is None)

        # ── project-local wheel counts for the hook cwd ──
        project = os.path.join(td, "project-wheel")
        os.makedirs(os.path.join(project, ".claude", "skills", "wheel"))
        open(os.path.join(project, ".claude", "skills", "wheel", "SKILL.md"), "w").close()
        state = os.path.join(td, "s_project_wheel")
        arm(state)
        payload = call("Write", {"file_path": new_file})
        payload["cwd"] = project
        res, _ = run(payload, state,
                     {"HOME": absent_home, "GENIE_WHEEL_UPSTREAM": os.path.join(td, "nowhere"),
                      "CLAUDE_PLUGIN_ROOT": os.path.join(td, "plugin")})
        check("Claude project-local wheel arms the gate", reminded(res))

        # ── a read-only /tmp script run by the same command is a question, not a build ──
        tmp = "/tmp/genie-wheel-%d" % os.getpid()
        scan = "cat > %s.py <<'EOF'\nprint(len(open('x').read()))\nEOF\n" % tmp
        for name, cmd, want in (
                ("scratch scan passes", scan + "python3 %s.py" % tmp, False),
                ("reading a file whose name starts like a mode passes",
                 scan.replace("open('x').read()", "Image.open('a.png').size + open(join(d, 'x.txt')).read()") + "python3 %s.py" % tmp, False),
                ("scratch scan next to find -exec stat passes", scan + "python3 %s.py; find . -exec stat {} +" % tmp, False),
                ("scratch script that calls exec() is a new file", scan.replace("print(", "exec(") + "python3 %s.py" % tmp, True),
                ("scratch scan run by an absolute interpreter path passes", scan + "/usr/bin/python3 %s.py" % tmp, False),
                ("scratch script left unrun is a new file", scan, True),
                ("scratch script copied out is a new file", scan + "python3 %s.py && cp %s.py tool.py" % (tmp, tmp), True),
                ("scratch script that writes is a new file", scan.replace("print(", "open('t.py','w').write(") + "python3 %s.py" % tmp, True),
                ("scratch script using Path.open('w') is a new file",
                 scan.replace("print(len(open('x').read()))", "print(1, file=Path('t.json').open('w'))") + "python3 %s.py" % tmp, True),
                ("scratch script using open(x, '+w') is a new file",
                 scan.replace("print(len(open('x').read()))", "print(1, file=open('t.json', '+w'))") + "python3 %s.py" % tmp, True),
                ("script outside /tmp is a new file", scan.replace(tmp, os.path.join(td, "tool")) + "python3 tool.py", True)):
            state = os.path.join(td, "s_scratch_" + name.replace(" ", "_").replace("/", "_"))
            arm(state)
            res, _ = run(call("Bash", {"command": cmd}), state)
            check(name, reminded(res) == want)

        # ── kill switch ──
        state = os.path.join(td, "s_off")
        arm(state)
        res, _ = run(call("Write", {"file_path": new_file}), state,
                     {"GENIE_WHEEL_GATE": "0"})
        check("GENIE_WHEEL_GATE=0 disables the gate", not reminded(res))

        # ── stale flag (resumed session) ──
        state = os.path.join(td, "s_stale")
        arm(state)
        path = wheel_gate.gate_path("s1")
        os.utime(path, (0, 0))
        res, _ = run(call("Write", {"file_path": new_file}), state)
        check("flag older than 6h is stale", not reminded(res))

        # ── fail open on garbage ──
        env = minimal_env(state)
        p = subprocess.run([sys.executable, GATE], input="not json",
                           capture_output=True, text=True, env=env, timeout=20)
        check("unparseable stdin fails open", p.returncode == 0 and not p.stdout.strip())

    if fails:
        print("FAIL (%d):" % len(fails))
        for f in fails:
            print("  - " + f)
        return 1
    print("wheel gate self-check: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
