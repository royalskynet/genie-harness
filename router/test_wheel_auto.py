#!/usr/bin/env python3
"""Messages where the owner used to type /wheel by hand must get the WHEEL line without it."""
import json, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["GENIE_STATE_DIR"] = tempfile.mkdtemp()
os.environ["GENIE_ROUTE_EXT"] = "0"
import genie_router as g
CASES = [
    ("fix all", "fix"), ("更新後時常斷線 思考完也沒有把回答秀出來", "fix"), ("解決遇到的問題", "fix"),
    ("決定", "decide"), ("不能以日為單位 評估合理頻率", "decide"),
    ("健檢開場載入，走按需調用最瘦身極致", "design"), ("參考成熟設計來優化", "design"),
    ("同類龍頭大概多少行", "research"), ("所以派工其他模型本來就是失敗率很高的？", "research"),
    ("/wheel 這個", "decide"),
    ("依建議", ""), ("全部擇優merge", ""), ("commit push", ""), ("修好了嗎", ""), ("/wheel off", ""),
    ("決定那些部分都刪除", ""), ("看一下 `fix all` 這個字串", ""), ("打開 src/fix.py", ""),
]
def main():
    bad = [(t, want, g.wheel_mode(t)) for t, want in CASES if g.wheel_mode(t) != want]
    assert not bad, bad
    assert g.wheel_mode("fix all", "risky_action") == ""
    g.wheel_ref = lambda res, host, cwd=None: "/wheel"
    tr = os.path.join(os.environ["GENIE_STATE_DIR"], "t.jsonl"); open(tr, "w").close()
    say = lambda t: g.hook(json.dumps({"prompt": t, "session_id": "wheel-auto", "transcript_path": tr}), "claude")
    first, second = say("解決遇到的問題"), say("解決遇到的問題")
    assert "WHEEL (auto, fix)" in first and "wheel_community.py" in first, first
    assert "WHEEL (auto, fix)" in second and "wheel_community.py" not in second, second
    assert "WHEEL (auto" not in say("commit push")
    g.wheel_ref = lambda res, host, cwd=None: ""
    assert "WHEEL (auto" not in say("解決遇到的問題"), "no wheel installed: no line"
    print("PASS  wheel_auto: %d messages, once-per-session rule, no wheel" % len(CASES))
if __name__ == "__main__": main()
