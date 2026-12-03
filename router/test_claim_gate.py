#!/usr/bin/env python3
"""Exercise the registered Claude Stop command with a synthetic transcript."""
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_claim_check import git

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "claude/hooks.json").read_text(encoding="utf-8"))
SETTINGS = ("GENIE_CLAIM_GATE", "GENIE_REPLY_MAX_CHARS",
            "GENIE_REPLY_MAX_LINES", "GENIE_REPLY_MAX_LIST_ITEMS")
GOOD = "https://github.com/royalskynet/genie-harness/issues/49"
BAD = GOOD + "9"


def user(content):
    return {"type": "user", "message": {"content": content}}


def result(content, **kwargs):
    return user([{"type": "tool_result", "content": content, **kwargs}])


class ClaimGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        git(temp.name, "init", "-q")
        (self.repo / "dir").mkdir()
        (self.repo / "dir/file.py").touch()
        git(temp.name, "add", "dir/file.py")
        git(temp.name, "commit", "-qm", "fixture")
        self.sha = git(temp.name, "rev-parse", "HEAD")
        self.transcript = self.repo / "turn.jsonl"
        self.transcript.write_text("\n".join(map(json.dumps, [
            user("An older request"),
            result(BAD),
            user("Check this turn"),
            result([{"type": "text", "text": GOOD + " and remote beef1234."}]),
            result(BAD, is_error=True),
            {"type": "assistant", "message": {"content": BAD}},
        ])), encoding="utf-8")

    def run_hook(self, reply, *, payload=None, **settings):
        commands = [h["command"] for entry in CONFIG["hooks"]["Stop"]
                    for h in entry["hooks"] if "/router/claim_gate.py" in h.get("command", "")]
        self.assertEqual(len(commands), 1, "claim gate must be registered once under Stop")
        env = {k: v for k, v in os.environ.items() if k not in SETTINGS}
        env.update(settings)
        data = {"cwd": str(self.repo), "transcript_path": str(self.transcript),
                "last_assistant_message": reply, **(payload or {})}
        command = shlex.split(commands[0].replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT)))
        p = subprocess.run(command, input=json.dumps(data), env=env, cwd=ROOT,
                           capture_output=True, text=True, timeout=5)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        if not p.stdout:
            return ""
        verdict = json.loads(p.stdout)
        self.assertEqual(verdict["decision"], "block")
        return verdict["reason"]

    def test_verified_references_pass(self):
        reply = f"見 [來源]({GOOD})。commit {self.sha[:12]}、beef1234；檔案 dir/file.py。"
        self.assertEqual(self.run_hook(reply, GENIE_CLAIM_GATE="1"), "")

    def test_unverified_references_need_one_revision(self):
        reply = f"See {BAD}, d00d1234 and dir/missing.py."
        reason = self.run_hook(reply, GENIE_CLAIM_GATE="1")
        for claim in (BAD, "d00d1234", "dir/missing.py", "unverified"):
            self.assertIn(claim, reason)
        self.assertEqual(self.run_hook(reply, GENIE_CLAIM_GATE="1",
                                      payload={"stop_hook_active": True}), "")
        self.assertEqual(self.run_hook(reply), "")

    def test_user_supplied_url_is_evidence(self):
        self.transcript.write_text(json.dumps(user(f"Check {BAD}.")), encoding="utf-8")
        self.assertEqual(self.run_hook(BAD, GENIE_CLAIM_GATE="1"), "")

    def test_length_limits_are_optional_and_independent(self):
        reply = "- 中文\n2. ok"
        self.assertEqual(self.run_hook(reply, GENIE_REPLY_MAX_CHARS=str(len(reply)),
                                      GENIE_REPLY_MAX_LINES="2",
                                      GENIE_REPLY_MAX_LIST_ITEMS="2"), "")
        reason = self.run_hook(reply, GENIE_REPLY_MAX_CHARS="1",
                               GENIE_REPLY_MAX_LINES="1",
                               GENIE_REPLY_MAX_LIST_ITEMS="1")
        for unit in ("characters", "lines", "list items"):
            self.assertIn(unit, reason)
        self.assertEqual(self.run_hook(reply, GENIE_REPLY_MAX_CHARS="invalid",
                                      GENIE_REPLY_MAX_LINES="0"), "")
        self.assertEqual(self.run_hook(reply, GENIE_REPLY_MAX_LINES="1",
                                      payload={"stop_hook_active": True}), "")

    def test_missing_transcript_does_not_block_claims_or_disable_length(self):
        self.transcript.unlink()
        self.assertEqual(self.run_hook(BAD, GENIE_CLAIM_GATE="1"), "")
        self.assertIn("characters", self.run_hook(BAD, GENIE_CLAIM_GATE="1",
                                                  GENIE_REPLY_MAX_CHARS="1"))


if __name__ == "__main__":
    unittest.main()
