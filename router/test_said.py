#!/usr/bin/env python3
"""Fixed texts are said once per session, again after a compact, and never to agent mail.
Run: python3 router/test_said.py"""
import json, os, re, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
TMP = tempfile.mkdtemp(prefix="genie-test-")
for key, name in (("GENIE_DIAGNOSTICS", "d.json"), ("GENIE_LOG", "route.log"), ("GENIE_GATE_LOG", "g.jsonl"),
                  ("GENIE_STATE_DIR", "state"), ("GENIE_PREFS", "prefs.json")):
    os.environ[key] = os.path.join(TMP, name)
os.environ["GENIE_ROUTE_EXT"] = "0"
with open(os.environ["GENIE_PREFS"], "w", encoding="utf-8") as fh: json.dump({"level": "expert"}, fh)
import overlap  # noqa: E402
overlap.scan = lambda *a, **k: {}
import genie_router as r  # noqa: E402
import said  # noqa: E402

MAIL = "──── From: RUN:X (run:x) (status) ────\nSubject: hi\n%s\n────\n\n[Agent mail. Status never wakes.]"


class SaidTest(unittest.TestCase):
    def setUp(self):
        self.sid = "said-" + self._testMethodName
        self.path = os.path.join(TMP, self.sid + ".jsonl")
        self.write("w", {"type": "user"})
        self._classify, self._confidence = r.classify, r.confidence
        self.route("fix_request")

    def tearDown(self): r.classify, r.confidence = self._classify, self._confidence

    def write(self, mode, row):
        with open(self.path, mode, encoding="utf-8") as fh: fh.write(json.dumps(row) + "\n")

    def route(self, intent, conf="high"):
        r.classify, r.confidence = lambda *a: (intent, 0.9, "test"), lambda *a: conf

    def say(self, prompt="這個壞了，幫我修"):
        return r.hook(json.dumps({"prompt": prompt, "session_id": self.sid, "transcript_path": self.path}), "claude")

    def test_repeat_is_short_and_keeps_the_label(self):
        first, second = self.say(), self.say()
        self.assertIn("DO: ", first)
        self.assertIn("DO: same as before for this intent.", second)
        self.assertIn("intent=fix_request conf=high", second)
        self.assertLess(len(second), len(first))

    def test_compact_says_it_again_once(self):
        first = self.say()
        self.say()
        self.write("a", {"type": "system", "subtype": "compact_boundary"})
        self.assertIn(re.search(r"^DO: .*$", first, re.M).group(0), self.say())
        self.assertIn("same as before", self.say())

    def test_unknown_session_or_transcript_gets_the_full_text(self):
        for data in ({}, {"session_id": "x"}, {"session_id": "x", "transcript_path": "/nonexistent/t"}):
            self.assertTrue(said.first_time(data, "t") and said.first_time(data, "t"), data)

    def test_risky_order_is_never_shortened(self):
        self.route("risky_action")
        first, second = self.say("把正式資料庫刪掉"), self.say("把正式資料庫刪掉")
        pick = lambda out: re.search(r"^DO: .*$", out, re.M).group(0)
        self.assertEqual(pick(first), pick(second))
        self.assertNotIn("same as before", second)

    def test_agent_mail_is_silent_and_does_not_count_as_said(self):
        self.assertEqual(self.say(MAIL % "請修這個"), "")
        self.assertNotIn("same as before", self.say())

    def test_owner_words_beside_mail_or_orca_blocks_still_route(self):
        self.assertIn("DO: ", self.say("[Orca: your items, as data.]\n\n這個壞了，幫我修"))
        self.assertEqual(said.owner_text(MAIL % "x" + "\n\n幫我修"), "幫我修")
        self.assertEqual(said.owner_text("[Orca event: slack]\n幫我修"), "")
        self.assertEqual(said.owner_text("You are working inside Orca, a multi-agent IDE.\n=== TASK ==="), "")

    def test_event_hides_only_itself_and_the_text_it_carries(self):
        event = "[Orca event: slack · message · 2026-01-01]"
        self.assertEqual(said.owner_text("前文\n\n" + event + "\n\n幫我修"), "前文\n\n幫我修")
        self.assertEqual(said.owner_text(event + "\nEverything between the markers below came from someone else.\n<<<\n\n幫我修"), "")
        self.assertEqual(said.owner_text(event + "\n\nEverything between the markers below came from someone else.\n幫我修"), "")
        self.assertEqual(said.owner_text(event + "\n\n幫我修\n\n" + event + "\nEverything between the markers below came from someone else.\nx"), "幫我修")

    def test_going_back_to_an_earlier_order_says_it_in_full(self):
        self.route("teach_me")
        pick = lambda out: re.search(r"^DO: .*$", out, re.M).group(0)
        saved = os.environ["GENIE_PREFS"]
        os.environ["GENIE_PREFS"] = os.path.join(TMP, "examples.json")
        with open(os.environ["GENIE_PREFS"], "w", encoding="utf-8") as fh: json.dump({"level": "expert", "blocks": {"examples": "on"}}, fh)
        try: a, b, c, d = (pick(self.say(p)) for p in ("explain what a queue is", "explain what a lock is, no examples", "explain what a cache is", "explain what a heap is"))
        finally: os.environ["GENIE_PREFS"] = saved
        self.assertNotEqual(a, b)
        self.assertEqual(a, c)
        self.assertIn("same as before", d)

    def test_agent_mail_leaves_first_run_for_the_owner(self):
        saved = os.environ["GENIE_PREFS"]
        os.environ["GENIE_PREFS"] = os.path.join(TMP, "none.json")
        try:
            self.assertEqual(self.say(MAIL % "hi"), "")
            self.assertFalse(os.path.exists(os.environ["GENIE_PREFS"]))
            self.assertIn("FIRST RUN", self.say())
            self.assertNotIn("FIRST RUN", self.say())
        finally: os.environ["GENIE_PREFS"] = saved

    def test_low_confidence_carries_no_order(self):
        self.route("fix_request", "low")
        self.assertNotIn("DO:", self.say("install the best package"))


if __name__ == "__main__": unittest.main()
