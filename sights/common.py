"""Shared helpers for the sights mirror scripts: HTTP with retries, hashing, MANIFEST.json.

Python 3 standard library only. The User-Agent is deliberately generic (no person, e-mail,
app name or URL).
"""
import email.utils
import gzip
import hashlib
from http.client import IncompleteRead
import json
import os
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "sights-data-prototype/0.1 (offline research script)"
HERE = os.path.dirname(os.path.abspath(__file__))
# Raw data folder; SIGHTS_RAW points the scripts at another one (sights.sh: work dir in CI).
RAW = os.environ.get("SIGHTS_RAW") or os.path.join(HERE, "raw")
MANIFEST = os.path.join(RAW, "MANIFEST.json")


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, file=sys.stderr, flush=True)


class HttpError(Exception):
    def __init__(self, code, body, retry_after=None):
        super().__init__(f"HTTP {code}: {body[:300]!r}")
        self.code = code
        self.body = body
        self.retry_after = retry_after


def _retry_after(headers):
    v = headers.get("Retry-After") if headers else None
    if not v:
        return None
    try:
        return max(0, int(v))
    except ValueError:
        t = email.utils.parsedate_to_datetime(v)
        return max(0, int(t.timestamp() - time.time())) if t else None


def http(url, data=None, headers=None, timeout=120, method=None):
    """One request. Returns (bytes, response headers). Raises HttpError on HTTP errors."""
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body, r.headers
    except IncompleteRead as e:
        # WDQS sometimes cuts a long streamed answer (server-side limit hit mid-stream).
        raise HttpError(599, f"incomplete read ({len(e.partial)} bytes)")
    except urllib.error.HTTPError as e:
        body = e.read()
        if e.headers.get("Content-Encoding") == "gzip":
            try:
                body = gzip.decompress(body)
            except OSError:
                pass
        raise HttpError(e.code, body.decode("utf-8", "replace"), _retry_after(e.headers))


def http_retry(url, data=None, headers=None, timeout=120, tries=5, method=None,
               no_retry=lambda e: False):
    """http() with exponential backoff on network errors, 429 and 5xx; honours Retry-After.
    no_retry(HttpError) -> True stops retrying for that error (e.g. a query timeout that needs
    splitting instead of repeating)."""
    delay = 10
    for attempt in range(1, tries + 1):
        try:
            return http(url, data, headers, timeout, method)
        except HttpError as e:
            if no_retry(e) or (e.code < 500 and e.code != 429) or attempt == tries:
                raise
            wait = e.retry_after if e.retry_after is not None else delay
            if e.code == 429:
                wait = max(wait, 60)
            log(f"HTTP {e.code}, retry {attempt}/{tries - 1} in {wait}s")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if attempt == tries:
                raise
            wait = delay
            log(f"network error {e!r}, retry {attempt}/{tries - 1} in {wait}s")
        time.sleep(wait)
        delay = min(delay * 2, 300)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest():
    if os.path.exists(MANIFEST):
        with open(MANIFEST) as f:
            return json.load(f)
    return {"files": {}}


def update_manifest(path, **fields):
    """Record one raw file in raw/MANIFEST.json (keyed by path relative to raw/)."""
    m = load_manifest()
    rel = os.path.relpath(path, RAW)
    entry = {"file": rel, "bytes": os.path.getsize(path), "sha256": sha256_file(path)}
    entry.update(fields)
    m["files"][rel] = entry
    tmp = MANIFEST + ".tmp"
    with open(tmp, "w") as f:
        json.dump(m, f, indent=1, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, MANIFEST)
    return entry
