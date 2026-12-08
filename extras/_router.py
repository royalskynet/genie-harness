"""Import side effect: put ../router on sys.path so extras can reuse defer, gate_log, prefs, done_gate."""
import os
import sys

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "router"))
