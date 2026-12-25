#!/usr/bin/env python3
"""Download the time zone polygons of a timezone-boundary-builder release.

    python3 -I fetch.py [--latest] [--raw raw]     prints "<release> <path>" on the last line

Default: the pinned release below. --latest asks the GitHub API for the newest one; its archive is
checked against the sha256 digest GitHub reports for the asset (no digest: an error). An archive that
is already there with the right sha256 is not downloaded again. Nothing is unpacked.
Python 3 standard library only. The User-Agent is deliberately generic; GH_TOKEN, if set, is sent to
api.github.com only (rate limits on shared CI runners).
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = "evansiroky/timezone-boundary-builder"
ASSET = "timezones.geojson.zip"             # land and coastal waters, every zone of the tz database
PINNED = ("2026f", "2d160501c844d382233f30b0cd0db2533fe17f93a118a3d38959fe73e3ac20c3")
API = f"https://api.github.com/repos/{REPO}/releases/latest"
URL = f"https://github.com/{REPO}/releases/download/%s/{ASSET}"
USER_AGENT = "airport-zones/0.1 (data build script)"
MAX_BYTES = 200_000_000


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    return urllib.request.urlopen(req, timeout=60)


def parse_latest(answer):
    """(release, sha256) from the API's JSON."""
    tag = answer["tag_name"]
    if not re.fullmatch(r"\d{4}[a-z]{1,2}", tag):
        raise ValueError(f"unexpected release name {tag!r}")
    assets = [a for a in answer["assets"] if a["name"] == ASSET]
    if len(assets) != 1:
        raise ValueError(f"release {tag} has no {ASSET}")
    digest = assets[0].get("digest") or ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError(f"release {tag}: no sha256 digest for {ASSET}")
    return tag, digest[len("sha256:"):]


def latest():
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    with get(API, headers) as r:
        return parse_latest(json.load(r))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url, path, sha):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + ".part"
    h, size = hashlib.sha256(), 0
    with get(url) as r, open(part, "wb") as f:
        for block in iter(lambda: r.read(1 << 20), b""):
            size += len(block)
            if size > MAX_BYTES:
                raise ValueError(f"{url}: larger than {MAX_BYTES} bytes")
            h.update(block)
            f.write(block)
    if h.hexdigest() != sha:
        os.remove(part)
        raise ValueError(f"{url}: sha256 {h.hexdigest()}, expected {sha}")
    os.replace(part, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--raw", default=os.path.join(HERE, "raw"))
    a = ap.parse_args()
    release, sha = latest() if a.latest else PINNED
    path = os.path.join(a.raw, release, ASSET)
    if os.path.exists(path) and sha256_file(path) == sha:
        print(f"{path}: already there, sha256 ok", file=sys.stderr)
    else:
        print(f"downloading {URL % release}", file=sys.stderr, flush=True)
        download(URL % release, path, sha)
    print(release, path)


if __name__ == "__main__":
    main()
