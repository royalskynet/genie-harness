import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import genie_router

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(HERE, "genie_router.py")


def route(prompt, tmp_path, sid="clarify"):
    env = dict(os.environ, GENIE_STATE_DIR=str(tmp_path / "state"),
               GENIE_PREFS=str(tmp_path / "none.json"),
               GENIE_GATE_LOG=str(tmp_path / "gates.jsonl"))
    payload = {"prompt": prompt, "session_id": sid}
    p = subprocess.run([sys.executable, ROUTER, "--host", "claude"], input=json.dumps(payload),
                       text=True, capture_output=True, env=env)
    assert p.returncode == 0
    return p.stdout


def test_ambiguous_do_prioritizes_constraints(tmp_path):
    out = route("我想做那個東西", tmp_path)
    if "intent=ambiguous_request" in out and "DO:" in out:
        assert "limiting constraint" in out


def test_continue_after_ambiguous_lists_assumptions(tmp_path):
    sid = "cont-test"
    first = route("我想做那個東西", tmp_path, sid)
    if "intent=ambiguous_request" not in first:
        return
    second = route("好", tmp_path, sid)
    if "intent=continue" in second and "DO:" in second:
        assert "ASSUMPTIONS list" in second


class ClarificationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = Path(directory.name)
        self.log = tmp / "gates.jsonl"
        env = patch.dict(os.environ, {
            "GENIE_STATE_DIR": str(tmp / "state"),
            "GENIE_PREFS": str(tmp / "prefs.json"),
            "GENIE_GATE_LOG": str(self.log),
            "GENIE_LOG": "0",
        })
        env.start()
        self.addCleanup(env.stop)
        ext = patch.object(genie_router, "rx", None)
        ext.start()
        self.addCleanup(ext.stop)

    def route(self, prompt, intent, *, sid="session", conf="high"):
        with patch.object(genie_router, "classify", return_value=(intent, 0.5, "embedding")), \
                patch.object(genie_router, "confidence", return_value=conf):
            return genie_router.hook(json.dumps({"session_id": sid, "prompt": prompt}), "claude")

    def test_research_override_still_asks_constraint_first(self):
        out = self.route("幫我做一個網站", "ambiguous_request")
        line = next(line for line in out.splitlines() if line.startswith("DO:"))
        self.assertIn("Ask ONE question", line)
        self.assertIn("limiting constraint", line)
        self.assertIn("who will see the result", line)
        self.assertLess(line.index("limiting constraint"), line.index("/wheel"))
        self.assertIn("Use Quick for that check", line)

    def test_assumptions_only_follow_the_immediately_preceding_ambiguous_turn(self):
        self.route("我想做那個東西", "ambiguous_request")
        self.assertNotIn("ASSUMPTIONS list", self.route("好", "continue", sid="other"))
        self.assertIn("ASSUMPTIONS list", self.route("好", "continue"))
        self.assertNotIn("ASSUMPTIONS list", self.route("好", "continue"))
        self.route("我想做那個東西", "ambiguous_request")
        self.route("解釋一下", "teach_me")
        self.assertNotIn("ASSUMPTIONS list", self.route("好", "continue"))

    def test_spec_gap_is_shadow_only_and_requires_both_cues_missing(self):
        for intent in ("build_request", "execute_request"):
            prompt = "Run it"
            out = self.route(prompt, intent)
            with patch.dict(os.environ, {"GENIE_GATE_LOG": "0"}):
                without_logging = self.route(prompt, intent)
            self.assertEqual(out.splitlines()[:2], without_logging.splitlines()[:2])
            self.assertIn("intent=" + intent, out)
        self.route("Run it", "teach_me")
        self.route("Run it", "ambiguous_request")
        self.route("Install left-pad", "execute_request")
        self.route("Build a website", "build_request")
        self.route("Build an invoice exporter", "build_request")
        self.route("Do it until the tests pass", "execute_request")
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        gaps = [event for event in events if event["gate"] == "clarify"]
        self.assertEqual([(row["result"], row["kind"]) for row in gaps],
                         [("spec_gap", "would_be_ambiguous")] * 2)
        self.assertTrue(all(set(row) == {"ts", "gate", "result", "kind"} for row in gaps))

    def test_low_confidence_wheel_order_requires_build_or_selection_keyword(self):
        for prompt in ("install the best package for this", "選哪個"):
            low = self.route(prompt, "execute_request", conf="low")
            self.assertIn("conf=low", low)
            self.assertIn("DO: Run the wheel skill (/wheel) (Quick)", low)
            self.assertNotIn("not an order", low)
        self.assertNotIn("DO:", self.route("有建議嗎", "build_request", conf="low"))

    def test_low_confidence_explanations_do_not_order_wheel(self):
        for prompt, intent in (("什麼是 npm install？", "teach_me"),
                               ("explain how pip install works", "teach_me"),
                               ("I don't understand npm install", "user_confused")):
            with self.subTest(prompt=prompt):
                self.assertNotIn("DO:", self.route(prompt, intent, conf="low"))


if __name__ == "__main__":
    unittest.main()
