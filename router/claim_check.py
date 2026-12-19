#!/usr/bin/env python3
import os
import re
import subprocess
SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b")
URL_CHAR = r"""(?:[^\s<>()\[\]`"'“”‘’，。、！？；]|'(?!/>)(?=[\w/%~+@=]))"""
URL_RE = re.compile(r"[a-zA-Z][\w+.-]*://(?:%s|\(%s+\)|\[(?!\^)%s*\])+"
                    % (URL_CHAR, URL_CHAR, URL_CHAR))
BARE_PATH_RE = re.compile(r"[\w.~+-]*/[\w./+-]*")
PATH_LITERAL_RE = re.compile(r"[\w.~+ -]*/[\w./+ -]*")
PATH_TOKEN_RE = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)(?P<code>[^\n]*?)(?<!`)(?P=ticks)(?!`)|(?P<path>%s)"
    % BARE_PATH_RE.pattern)
SLASH_COMMAND_RE = re.compile(r"/[\w-]+")
def path_tokens(text):
    for m in PATH_TOKEN_RE.finditer(text):
        code = m.group("code")
        if code is None:
            yield m.group("path")
        elif PATH_LITERAL_RE.fullmatch(code):
            yield code
        else:
            yield from BARE_PATH_RE.findall(code)
def extract(text):
    body = URL_RE.sub(" ", text)
    shas, seen_sha = [], set()
    for m in SHA_RE.finditer(body):
        tok = m.group(0)
        if not any(c.isdigit() for c in tok):
            continue  # all-letter hex word (deadbeef, facade): prose, not a sha
        if len(tok) < 40 and tok.isdigit():
            continue  # pure digits: a number, not a sha
        if tok not in seen_sha:
            seen_sha.add(tok)
            shas.append(tok)
    paths, seen_path = [], set()
    for tok in path_tokens(body):
        if "://" in tok or tok.startswith(("www.", "ftp.")):
            continue  # URL, not a path claim
        has_trailing_slash = tok.rstrip(".").endswith("/")
        tok = tok.rstrip("/.")
        if not has_trailing_slash and SLASH_COMMAND_RE.fullmatch(tok):
            continue  # ambiguous bare /name (e.g. /goal), not evidence of a file claim
        if not (tok.startswith(("/", "~/", "./", "../")) or "." in tok):
            continue  # bare a/b with no anchor or extension: not a path claim
        if tok and tok not in seen_path:
            seen_path.add(tok)
            paths.append(tok)
    return shas, paths
def check_sha(repo, sha, *, strict=False):
    try:
        p = subprocess.run(
            ["git", "-C", repo, "cat-file", "-e", "%s^{commit}" % sha],
            capture_output=True, timeout=1 if strict else 10,
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1"))
        return p.returncode == 0
    except Exception:
        if strict:
            raise
        return False
def check_path(repo, tok):
    p = os.path.expanduser(tok)
    if not os.path.isabs(p):
        p = os.path.join(repo, p)
    return os.path.exists(p)
