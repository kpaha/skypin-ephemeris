#!/usr/bin/env python3
"""Download one day of adsb.lol traces, or the VRS standing data.

    python3 -I fetch.py day 2026-12-24 --dir work/raw      the parts of the tar, one path per line on stdout
    python3 -I fetch.py standing --dir work/raw            the repository as standing-data.tar.gz, its path

Exit code 3: there is no usable archive of that day (not published yet, or an outage): try another day.
The archive is ~2.8 GB in two parts, from the release vYYYY.MM.DD-planes-readsb-prod-0 of
adsblol/globe_history_YYYY; without it, or if it is much too small, the one of the staging server, as
its README advises. Every part is checked against the size and sha256 GitHub reports. One connection at
a time, an interrupted part is resumed, a finished one is kept. Nothing is unpacked.
Python 3 standard library only. GH_TOKEN, if set, goes to api.github.com only (rate limits of shared runners).
"""
import argparse
import datetime
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "flights-build/0.1 (data build script)"
API = "https://api.github.com/repos/adsblol/globe_history_{year}/releases/tags/{tag}"
URL = "https://github.com/adsblol/globe_history_{year}/releases/download/{tag}/{name}"
STANDING = "https://codeload.github.com/vradarserver/standing-data/tar.gz/refs/heads/main"
SERVERS = ("prod", "staging")
MIN_DAY, MAX_DAY = 1_500_000_000, 8_000_000_000
MAX_STANDING = 100_000_000
TRIES = 6


def get(url, headers=None):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})}), timeout=60)


def tag_of(day, server):
    return f"v{day:%Y.%m.%d}-planes-readsb-{server}-0"


def parts_of(answer, tag):
    """[(name, bytes, sha256)] from the API's JSON, in order; [] if the release has no usable archive."""
    parts = []
    for a in answer.get("assets", []):
        if re.fullmatch(re.escape(tag) + r"\.tar(\.a[a-z])?", a["name"]) and a.get("state", "uploaded") == "uploaded":
            m = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
            if not m:
                raise ValueError(f"{a['name']}: no sha256 digest")
            parts.append((a["name"], int(a["size"]), m[1]))
    parts.sort()
    letters = [n[-1] for n, _, _ in parts]
    if len(parts) > 1 and letters != [chr(ord("a") + i) for i in range(len(parts))]:
        return []                                       # still being uploaded
    return parts if MIN_DAY <= sum(p[1] for p in parts) <= MAX_DAY else []


def find(day):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    for server in SERVERS:
        tag = tag_of(day, server)
        try:
            with get(API.format(year=day.year, tag=tag), headers) as r:
                parts = parts_of(json.load(r), tag)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            parts = []
        if parts:
            return tag, parts
        print(f"{tag}: no usable archive", file=sys.stderr)
    return None, []


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url, path, size, sha):
    """With resume: a broken connection continues where it stopped."""
    if os.path.exists(path) and os.path.getsize(path) == size and sha256_file(path) == sha:
        return
    part = path + ".part"
    for attempt in range(TRIES):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have > size:
            os.remove(part)
            have = 0
        if have == size:
            break
        try:
            with get(url, {"Range": f"bytes={have}-"} if have else {}) as r, open(part, "ab" if have and r.status == 206 else "wb") as f:
                at = f.tell()
                for block in iter(lambda: r.read(1 << 20), b""):
                    at += len(block)
                    if at > size:
                        raise ValueError(f"{url}: larger than {size} bytes")
                    f.write(block)
        except (OSError, http.client.HTTPException) as e:   # URLError and timeouts are OSError
            print(f"{url}: {type(e).__name__}: {e}", file=sys.stderr)
        if (os.path.getsize(part) if os.path.exists(part) else 0) < size:
            time.sleep(20 * (attempt + 1))
    if not os.path.exists(part) or os.path.getsize(part) != size or sha256_file(part) != sha:
        if os.path.exists(part):
            os.remove(part)
        raise ValueError(f"{url}: incomplete or another sha256")
    os.replace(part, path)


def standing(path):
    """The tarball GitHub makes of the main branch has no published sum: gzip's own check and the gates must do."""
    with get(STANDING) as r, open(path + ".part", "wb") as f:
        size = 0
        for block in iter(lambda: r.read(1 << 20), b""):
            size += len(block)
            if size > MAX_STANDING:
                raise ValueError(f"{STANDING}: larger than {MAX_STANDING} bytes")
            f.write(block)
    os.replace(path + ".part", path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("day", "standing"))
    ap.add_argument("day", nargs="?", type=datetime.date.fromisoformat)
    ap.add_argument("--dir", default="work/raw")
    a = ap.parse_args()
    if (a.what == "day") != (a.day is not None):
        ap.error("day needs a date, standing none")
    os.makedirs(a.dir, exist_ok=True)
    if a.what == "standing":
        path = os.path.join(a.dir, "standing-data.tar.gz")
        standing(path)
        print(path)
        return 0
    tag, parts = find(a.day)
    if not parts:
        return 3
    for name, size, sha in parts:
        path = os.path.join(a.dir, name)
        print(f"{name}: {size} bytes", file=sys.stderr, flush=True)
        download(URL.format(year=a.day.year, tag=tag, name=name), path, size, sha)
        print(path, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
