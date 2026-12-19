import os, tempfile

def pytest_configure(config):
    """Keep test traffic (deliberate exceptions, fake prompts, gate events) out of the user's real ~/.genie."""
    tmp = tempfile.mkdtemp(prefix="genie-test-")
    for key, name in (("GENIE_DIAGNOSTICS", "diagnostics.json"), ("GENIE_LOG", "route.log"), ("GENIE_GATE_LOG", "gates.jsonl")):
        os.environ.setdefault(key, os.path.join(tmp, name))
