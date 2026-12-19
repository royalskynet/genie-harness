#!/usr/bin/env python3
"""Self-check for claim_check.py extraction and verification helpers."""
import os
import subprocess
import tempfile

import stop_gate as claim_check

HERE = os.path.dirname(os.path.abspath(__file__))


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    p = subprocess.run(["git", "-C", repo] + list(args),
                       capture_output=True, text=True, env=env, timeout=20)
    assert p.returncode == 0, (args, p.stderr)
    return p.stdout.strip()


def missing(text, repo):
    shas, paths = claim_check.extract(text)
    return (["sha " + s for s in shas if not claim_check.check_sha(repo, s)] +
            ["path " + p for p in paths if not claim_check.check_path(repo, p)])


def main():
    fails = []
    repo = tempfile.mkdtemp(prefix="cc-")
    git(repo, "init", "-q")
    os.makedirs(os.path.join(repo, "dir"))
    with open(os.path.join(repo, "dir", "f.txt"), "w") as fh:
        fh.write("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    sha = git(repo, "rev-parse", "HEAD")

    def check(want_missing, text, where=repo, label=""):
        got = missing(text, where)
        if sorted(got) != sorted(want_missing):
            fails.append("%s: want %s, got %s" % (label, want_missing, got))

    check([], "committed as %s, done." % sha, label="real sha")
    check(["sha 1234abc9"], "committed as 1234abc9.", label="invented sha")
    check([], "see dir/f.txt for details", label="existing path")
    check(["path dir/nope.py"], "see dir/nope.py for details", label="missing path")
    check([], "per https://github.com/a/b/commit/1234abc9 and deadbeef", label="URL and hex word")
    check(["sha f00dbabe1"], "per https://github.com/a/b/commit/1234abc9, also bogus f00dbabe1",
          label="non-URL sha")
    check([], "no claims here, issue 1234567 is a number", label="claim-free")
    check(["sha bcd1234ef", "path router/fake9.py"],
          "fixed in router/fake9.py at bcd1234ef", tempfile.mkdtemp(prefix="cc-empty-"),
          label="empty repo")
    check([], "see dir/f.txt.", label="path at sentence end")
    check(["path dir/nope.py"], "fixed in dir/nope.py.", label="missing sentence-end path")
    check([], "use pass/fail. and/or. done", label="slash prose")

    if fails:
        print("FAIL (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        raise SystemExit(1)
    print("PASS  extraction and verification: real/invented shas, paths, URLs, sentence punctuation")


if __name__ == "__main__":
    main()
