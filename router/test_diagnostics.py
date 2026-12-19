"""Diagnostics must never change hook decisions or disclose payloads."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import gate_common as d

ROOT = Path(__file__).resolve().parent


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'diagnostics.json'
        self.env = patch.dict(os.environ, {'GENIE_DIAGNOSTICS': str(self.path)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def records(self):
        return [json.loads(line) for line in self.path.with_suffix('.log').read_text().splitlines()]

    def test_throttle_count_and_privacy(self):
        with patch.object(d.time, 'time', return_value=1000):
            for _ in range(10):
                d.diag_record('hook', 'parse', ValueError('PRIVATE_PAYLOAD'))
        self.assertEqual(len(self.records()), 1)
        with patch.object(d.time, 'time', return_value=1301):
            d.diag_record('hook', 'parse', ValueError('PRIVATE_PAYLOAD'))
        self.assertEqual(self.records()[-1]['count'], 11)
        self.assertEqual(self.records()[-1]['exception_type'], 'ValueError')
        self.assertTrue(self.records()[-1]['version'])
        for p in Path(self.tmp.name).iterdir():
            self.assertNotIn('PRIVATE_PAYLOAD', p.read_text())

    def test_bounded_keys_and_rotation(self):
        with patch.object(d, 'MAX_BYTES', 1024), patch.object(d, 'MAX_KEYS', 3):
            for i in range(100):
                d.diag_record('hook', str(i), OSError())
        self.assertLessEqual(len(json.loads(self.path.read_text())), 3)
        for path in Path(self.tmp.name).iterdir():
            self.assertLessEqual(path.stat().st_size, 1024)
        self.assertLessEqual(len(list(Path(self.tmp.name).iterdir())), 3)

    def test_corrupt_state_and_lock_contention(self):
        self.path.write_text('bad json')
        d.diag_record('hook', 'parse', ValueError())
        self.assertEqual(len(self.records()), 1)
        import fcntl
        with self.path.open() as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = self.path.read_bytes()
            d.diag_record('hook', 'parse', ValueError())
            self.assertEqual(self.path.read_bytes(), before)

    def test_diagnostic_write_failure_is_silent(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(d.os, 'open', side_effect=PermissionError('PRIVATE')):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                d.diag_record('hook', 'parse', ValueError())
        self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))

    def test_bad_json_and_unwritable_directory_fail_open(self):
        blocked = Path(self.tmp.name) / 'not-a-directory'
        blocked.write_text('file')
        for destination in (self.path, blocked / 'diagnostics.json'):
            for script in ('genie_router.py', 'guard_dangerous.py', 'wheel_gate.py'):
                env = dict(os.environ, HOME=self.tmp.name, GENIE_DIAGNOSTICS=str(destination),
                           GENIE_STATE_DIR=str(Path(self.tmp.name) / 'state'), GENIE_LOG='0')
                run = subprocess.run([sys.executable, str(ROOT / script)], input='{broken',
                                     capture_output=True, text=True, env=env, timeout=10)
                self.assertEqual((run.returncode, run.stdout), (0, ''), (script, run.stderr))
        hooks = {row['hook'] for row in self.records()}
        self.assertTrue({'genie_router', 'guard_dangerous', 'wheel_gate'} <= hooks)

    def test_state_permission_error_keeps_gate_open(self):
        import wheel_gate
        original_stat = os.stat

        def stat_for_gate(path, *args, **kwargs):
            if os.fspath(path) == '/blocked/gate':
                raise PermissionError()
            return original_stat(path, *args, **kwargs)

        with patch.object(wheel_gate, 'gate_path', return_value='/blocked/gate'), \
             patch.object(wheel_gate.os, 'stat', side_effect=stat_for_gate), \
             patch.object(wheel_gate, 'mark_seen'), patch.object(wheel_gate, 'fresh', return_value=False):
            self.assertEqual(wheel_gate.hook(json.dumps(dict(tool_name='Write', tool_input={'file_path': '/new.py'}))), '')
        self.assertEqual(self.records()[-1]['exception_type'], 'PermissionError')


if __name__ == "__main__":
    unittest.main()
