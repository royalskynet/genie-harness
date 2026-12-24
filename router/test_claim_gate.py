#!/usr/bin/env python3
"""Exercise the registered Claude Stop command with a synthetic transcript."""
import json
import os
import subprocess
import sys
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
                    for h in entry["hooks"] if "/router/stop_gate.py" in h.get("command", "")]
        self.assertEqual(len(commands), 1, "Stop dispatcher must be registered once under Stop")
        env = {k: v for k, v in os.environ.items() if k not in SETTINGS}
        env.update(settings)
        data = {"cwd": str(self.repo), "transcript_path": str(self.transcript),
                "last_assistant_message": reply, **(payload or {})}
        # The registered command is the shared dispatcher; these cases isolate
        # claim's own opt-in rules through the dispatcher selector.
        command = [os.environ.get("PYTHON", sys.executable), str(ROOT / "router" / "stop_gate.py"), "--only", "claim"]
        p = subprocess.run(command, input=json.dumps(data), env=env, cwd=ROOT,
                           capture_output=True, text=True, timeout=5)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        if not p.stdout:
            return ""
        verdict = json.loads(p.stdout)
        self.assertNotIn("decision", verdict)
        return verdict["hookSpecificOutput"]["additionalContext"]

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

    def test_url_keeps_parentheses_but_not_surrounding_punctuation(self):
        root = "https://en.wikipedia.org/wiki/Python_"
        cited = root + "(programming_language)"
        other = root + "(mythology)"
        self.transcript.write_text(json.dumps(user(f"Check {cited}.")), encoding="utf-8")
        self.assertEqual(self.run_hook(f"參考：{cited}、其他說明。", GENIE_CLAIM_GATE="1"), "")
        self.assertEqual(self.run_hook(f"見[來源]({cited})。", GENIE_CLAIM_GATE="1"), "")
        self.assertIn(other, self.run_hook(f"見[來源]({other})。", GENIE_CLAIM_GATE="1"))

    def test_url_does_not_hide_an_adjacent_path(self):
        reply = f"見[來源]({GOOD})，`dir/missing.py` 已更新。"
        self.assertIn("dir/missing.py", self.run_hook(reply, GENIE_CLAIM_GATE="1"))

    def test_slash_command_is_not_a_file_claim(self):
        self.assertEqual(self.run_hook("Use `/goal` to stay on track.", GENIE_CLAIM_GATE="1"), "")
        # C:/... on Windows, where replies quote paths with "/"; realpath expands 8.3 names like RUNNER~1
        path = (Path(os.path.realpath(self.repo)) / "missing").as_posix()
        self.assertIn(path, self.run_hook(f"Wrote {path}.", GENIE_CLAIM_GATE="1"))
        root_dir = "/" + self.repo.name + "-not-created"
        self.assertIn(root_dir, self.run_hook(f"Wrote `{root_dir}/`.",
                                            GENIE_CLAIM_GATE="1"))

    def test_backticked_paths_keep_spaces(self):
        folder = self.repo / "dir/My Project"
        folder.mkdir()
        (folder / "main file.py").touch()
        for path in ("dir/My Project/main file.py", str(folder / "main file.py")):
            with self.subTest(path=path):
                self.assertEqual(self.run_hook(f"Updated `{path}`.", GENIE_CLAIM_GATE="1"), "")
        missing = "dir/My Project/missing file.py"
        self.assertIn(missing, self.run_hook(f"Wrote `{missing}`.", GENIE_CLAIM_GATE="1"))

    def test_path_between_inline_code_spans_does_not_include_prose(self):
        reply = "Run `ls` then check dir/file.py before `pwd`."
        self.assertEqual(self.run_hook(reply, GENIE_CLAIM_GATE="1"), "")
        expected = "could not be verified: dir/missing.py."
        self.assertIn(expected, self.run_hook(reply.replace("file.py", "missing.py"),
                                              GENIE_CLAIM_GATE="1"))

    def test_url_keeps_bracketed_query_keys_and_ipv6_hosts(self):
        for cited, other in (
            ("https://example.com/search?a[0]=1", "https://example.com/search?a[0]=2"),
            ("http://[::1]/x", "http://[::2]/x"),
        ):
            with self.subTest(cited=cited):
                self.transcript.write_text(json.dumps(user(f"Check {cited}.")), encoding="utf-8")
                self.assertEqual(self.run_hook(f"[Link]({cited})", GENIE_CLAIM_GATE="1"), "")
                self.assertIn(other, self.run_hook(f"[Link]({other})", GENIE_CLAIM_GATE="1"))

    def test_url_keeps_internal_apostrophes_but_not_surrounding_quotes(self):
        cited = "https://example.com/Team's/Plan.docx"
        self.transcript.write_text(json.dumps(user(f"Check '{cited}'.")), encoding="utf-8")
        self.assertEqual(self.run_hook(f"[Plan]({cited})", GENIE_CLAIM_GATE="1"), "")
        other = cited.replace("Plan", "Other")
        self.assertIn(other, self.run_hook(f"[Plan]({other})", GENIE_CLAIM_GATE="1"))

    def test_url_stops_at_single_quote_before_self_closing_tag(self):
        cited = "https://x.com/a"
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write("\n" + json.dumps(result(f"<link href='{cited}'/>")))
        self.assertEqual(self.run_hook(f"See {cited}.", GENIE_CLAIM_GATE="1"), "")

    def test_url_stops_before_markdown_footnote_reference(self):
        cited = "https://x.com/a"
        self.transcript.write_text(json.dumps(user(f"See {cited}.")), encoding="utf-8")
        self.assertEqual(self.run_hook(f"Source: {cited}[^1]", GENIE_CLAIM_GATE="1"), "")
        self.assertIn("could not be verified: https://x.com/b.",
                      self.run_hook("Source: https://x.com/b[^note]", GENIE_CLAIM_GATE="1"))

    def test_remote_abbreviation_requires_matching_evidence(self):
        short = "beef1234"
        full = short + "c1d2e3f4a5b6c7d8e9f0123456789012"
        commit_url = "https://github.com/org/demo/commit/" + full
        reply = f"Fixed by commit {short}."
        for output in (full, commit_url + "?tab=diff"):
            with self.subTest(output=output):
                self.transcript.write_text("\n".join(map(json.dumps, [
                    user("Find the remote fix"), result(output),
                ])), encoding="utf-8")
                self.assertEqual(self.run_hook(reply, GENIE_CLAIM_GATE="1"), "")
        for output in (full + " " + full[:-1] + "3",
                       "https://github.com/org/demo/tree/" + full):
            with self.subTest(output=output):
                self.transcript.write_text("\n".join(map(json.dumps, [
                    user("Find the remote fix"), result(output),
                ])), encoding="utf-8")
                self.assertIn(short, self.run_hook(reply, GENIE_CLAIM_GATE="1"))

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

    def test_list_limit_does_not_count_bullets_inside_code_fences(self):
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                reply = f"{fence}diff\n- old\n+ new\n{fence}\n- real item"
                self.assertEqual(self.run_hook(reply, GENIE_REPLY_MAX_LIST_ITEMS="1"), "")
                self.assertIn("2 list items", self.run_hook(reply + "\n- another item",
                                                           GENIE_REPLY_MAX_LIST_ITEMS="1"))

    def test_list_limit_counts_items_after_a_fence_opened_by_an_item(self):
        reply = "- ```sh\n  - not a list item\n  ```\n- Next step\n- Final step"
        self.assertEqual(self.run_hook(reply, GENIE_REPLY_MAX_LIST_ITEMS="3"), "")
        self.assertIn("3 list items", self.run_hook(reply, GENIE_REPLY_MAX_LIST_ITEMS="1"))

    def test_list_limit_counts_nested_items_after_inline_code(self):
        reply = "- ```inline example```\n  - Nested step\n- Final step"
        self.assertIn("3 list items", self.run_hook(reply, GENIE_REPLY_MAX_LIST_ITEMS="2"))


if __name__ == "__main__":
    unittest.main()
