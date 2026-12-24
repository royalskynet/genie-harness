import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class GateLoggingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = Path(directory.name)
        self.log = tmp / "gate.jsonl"
        self.transcript = tmp / "transcript.jsonl"
        self.env = dict(
            os.environ, HOME=str(tmp), USERPROFILE=str(tmp), GENIE_STATE_DIR=str(tmp / "state"),
            GENIE_PREFS=str(tmp / "prefs.json"), GENIE_GATE_LOG=str(self.log),
            GENIE_DECIDE_LOG="0", GENIE_ALLOW_DANGEROUS="", GENIE_GUARD_ALLOW="",
            GENIE_DONE_GATE="", GENIE_BIG_OUTPUT_LINES="1", GENIE_BIG_OUTPUT_SHADOW="0",
            GENIE_DELEGATE_GATE="1", GENIE_WHEEL_GATE="1", GENIE_DIAGNOSTICS="0",
        )

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def invoke(self, script, payload, *args):
        proc = subprocess.run(
            [sys.executable, str(HERE / (script + ".py"))] + list(args),
            input=payload if isinstance(payload, str) else json.dumps(payload),
            env=self.env, capture_output=True, text=True, check=True,
        )
        return proc.stdout

    def assert_event(self, script, gate, payload, result="not_gated", kind=None, *args):
        before = self.rows()
        out = self.invoke(script, payload, *args)
        rows = self.rows()
        self.assertEqual(rows[:-1], before)
        self.assertEqual(len(rows), len(before) + 1)
        row = rows[-1]
        self.assertEqual((row["gate"], row["result"], row.get("kind")), (gate, result, kind))
        self.assertLessEqual(set(row), {"ts", "gate", "result", "kind", "session_id", "tool", "mode"})
        self.assertNotIn("private-sample", json.dumps(row))
        return out

    def test_each_gate_logs_normal_and_malformed_invocations_once(self):
        scripts = {
            "guard_dangerous": "guard_dangerous", "big_output_gate": "big_output", "fail_streak": "fail_streak",
            "decide_gate": "decide", "wheel_gate": "wheel", "delegate_gate": "delegate",
        }
        normal = {"tool_name": "Bash", "tool_input": {"command": "echo /private-sample"},
                  "session_id": "s1", "hook_event_name": "PostToolUse", "tool_response": "ok"}
        for script, gate in scripts.items():
            with self.subTest(gate=gate):
                self.assert_event(script, gate, normal)
                kind = None if gate == "wheel" else "fail_open"
                self.assertEqual(self.assert_event(script, gate, "{", kind=kind), "")


    def test_stop_dispatcher_logs_each_rule_once(self):
        normal = {"tool_name": "Bash", "tool_input": {"command": "echo /private-sample"},
                  "session_id": "s1", "hook_event_name": "PostToolUse", "tool_response": "ok"}
        before = self.rows()
        self.invoke("stop_gate", normal)
        rows = self.rows()[len(before):]
        self.assertEqual([(r["gate"], r["result"], r.get("kind")) for r in rows],
                         [("done", "not_gated", None), ("blame", "not_gated", None),
                          ("tone", "not_gated", None)])
        before = self.rows()
        self.assertEqual(self.invoke("stop_gate", "{"), "")
        rows = self.rows()[len(before):]
        self.assertEqual([(r["gate"], r["result"], r.get("kind")) for r in rows],
                         [("done", "not_gated", "fail_open"), ("blame", "not_gated", "fail_open"),
                          ("tone", "not_gated", "fail_open")])

    def test_active_decisions_are_labeled_without_recording_payloads(self):
        self.transcript.write_text("\n".join(json.dumps(row) for row in (
            {"type": "user", "message": {"content": "private-sample"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/private-sample.py"}}]}},
        )))
        self.assert_event("stop_gate", "done", {"transcript_path": str(self.transcript)}, "not_gated", "reminded", "--only", "done")
        self.assert_event("stop_gate", "done", {"transcript_path": str(self.transcript),
                                                "session_id": "s1"}, "not_gated", "deferred", "--only", "done")
        self.assert_event("stop_gate", "blame", {
            "last_assistant_message": "It failed because of a timeout. private-sample"}, "not_gated", "reminded", "--only", "blame")
        self.assert_event("stop_gate", "tone", {
            "session_id": "s1", "last_assistant_message":
            "這次改了設定檔，測試全部通過，下一步是合併分支。說白了，就是快取沒清。private-sample",
        }, "not_gated", "deferred", "--only", "tone")
        self.assert_event("big_output_gate", "big_output", {"tool_response": "x\nprivate-sample"},
                          kind="warning")
        self.assert_event("guard_dangerous", "guard_dangerous", {
            "tool_name": "Read", "tool_input": {"file_path": "/private-sample/.env"}}, "deny")
        ask = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [
            {"question": "Force push to main? private-sample",
             "options": [{"label": "Yes"}, {"label": "No"}]},
        ]}}
        self.assert_event("decide_gate", "decide", ask, "deny", "lint")
        self.assertEqual(self.rows()[-1]["mode"], "remind")
        ask["tool_input"]["questions"] = []
        self.assert_event("decide_gate", "decide", ask)
        failure = {"tool_name": "Bash", "tool_input": {"command": "npm run build"},
                   "session_id": "s1", "hook_event_name": "PostToolUseFailure",
                   "error": "Exit code 1: /private-sample"}
        self.assert_event("fail_streak", "fail_streak", failure)
        self.assert_event("fail_streak", "fail_streak", failure, kind="warning")

    def test_unwritable_log_preserves_gate_decision(self):
        self.log.mkdir()
        out = self.invoke("stop_gate", {"last_assistant_message": "It failed because of a timeout."}, "--only", "blame")
        self.assertIn("alternative cause", json.loads(out)["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main()
