import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STATS = os.path.join(HERE, "gate_stats.py")


def test_gate_stats_golden(tmp_path):
    rows = [
        {"ts": "t", "gate": "wheel", "result": "deny", "session_id": "s1"},
        {"ts": "t", "gate": "wheel", "result": "pass_after_lookup", "session_id": "s1"},
        {"ts": "t", "gate": "wheel", "result": "deny", "session_id": "s2"},
        {"ts": "t", "gate": "wheel", "result": "deny", "session_id": "s2"},
        {"ts": "t", "gate": "wheel", "result": "opened_after_max", "session_id": "s2"},
        {"ts": "t", "gate": "wheel", "result": "not_gated", "session_id": "s3"},
        {"ts": "t", "gate": "delegate", "result": "deny", "session_id": "s9"},
    ]
    path = tmp_path / "gates.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    p = subprocess.run([sys.executable, STATS, str(path)], capture_output=True, text=True)
    assert p.returncode == 0
    assert p.stdout == (
        "gate\tevents\tdeny\tpass_after_lookup\topened_after_max\tnot_gated\tlookup_after_deny\tescape_share\n"
        "delegate\t1\t1\t0\t0\t0\t0/1 (0%)\t0%\n"
        "wheel\t6\t3\t1\t1\t1\t1/2 (50%)\t33%\n"
    )


if __name__ == "__main__":
    import pathlib
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        test_gate_stats_golden(pathlib.Path(d))
    print("PASS  gate_stats golden")
