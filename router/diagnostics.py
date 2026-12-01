"""Bounded, payload-free fail-open diagnostics; never part of hook output."""
import fcntl
import json
import os
from pathlib import Path
import time

INTERVAL = 300
MAX_BYTES = 32768
MAX_KEYS = 48


def record(hook, stage, error):
    """Count failures; publish a summary at most once per key per five minutes.

    ponytail: bounded local counters, not a telemetry service. Lock contention
    drops diagnostics rather than delaying a hook. No messages or input stored.
    """
    try:
        target = os.environ.get('GENIE_DIAGNOSTICS')
        if target == '0':
            return
        path = Path(target).expanduser() if target else Path.home() / '.genie' / 'diagnostics.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+', encoding='utf-8') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                data = json.loads(stream.read(MAX_BYTES + 1))
                if not isinstance(data, dict) or len(data) > MAX_KEYS:
                    data = {}
            except (ValueError, TypeError):
                data = {}
            version = json.loads((Path(__file__).resolve().parents[1] / '.claude-plugin/plugin.json').read_text())['version']
            # Only trusted call-site labels and exception class names; never str(error).
            key = '|'.join((hook[:40], stage[:40], type(error).__name__[:80], str(version)[:40]))
            now = time.time()
            item = data.get(key, {})
            if not isinstance(item, dict):
                item = {}
            count = min(int(item.get('count', 0)) + 1, 2**63 - 1)
            last = float(item.get('reported_at', 0))
            published = int(item.get('reported_count', 0))
            if now - last >= INTERVAL or now < last:
                last, published = now, count
                event = dict(hook=hook[:40], stage=stage[:40],
                             exception_type=type(error).__name__[:80],
                             version=str(version)[:40], count=count, time=now)
                log = path.with_suffix('.log')
                line = json.dumps(event) + '\n'
                if log.exists() and log.stat().st_size + len(line.encode()) > MAX_BYTES:
                    os.replace(log, str(log) + '.1')
                log_fd = os.open(str(log), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(log_fd, 'w', encoding='utf-8') as output:
                    output.write(line)
            if key not in data and len(data) >= MAX_KEYS:
                del data[next(iter(data))]
            data[key] = dict(count=count, reported_at=last, reported_count=published)
            payload = json.dumps(data, sort_keys=True)
            if len(payload.encode()) > MAX_BYTES:
                data = {key: data[key]}
                payload = json.dumps(data)
            stream.seek(0)
            stream.write(payload)
            stream.truncate()
    except Exception:
        pass
