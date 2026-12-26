#!/usr/bin/env python3
"""Release gate for a convert.py output folder: exit 0 only if it is safe to publish.

    python3 -I check_out.py OUT [--prev PREV_MANIFEST] [--min-ratio 0.8] [--floor 25000]
                                [--max-base 6000000] [--max-names 3000000]

Checks (every failure is listed, exit 1 if any):
  - manifest.json parses, has the current format version, the expected language list in order,
    exactly one base file and one names-<lang>.bin.gz per language, nothing else;
  - every listed file is on disk with the listed size and sha256 and decompresses to raw_bytes;
  - the files load with the reference reader (read_sights.Sights: magic, version, record sizes,
    section offsets, grid, every names file has the base's object count) and the counts in the
    header match the manifest;
  - the outlines ("shapes" in the manifest, not in "files"): size and sha256, the reader accepts
    them for this very base file, every shape decodes, France, the Nile and Lake Baikal have one;
  - size budget (android/PLAN.md §19: base 3–6 MB, a language 2–3 MB, gzip): base <= --max-base,
    every names file <= --max-names;
  - object count >= --min-ratio x the previous release's count (--prev, a manifest.json), or
    >= --floor when there is no previous release;
  - smoke test: Paris lies under France, and something is visible from 10.5 km over the
    southern North Sea (the AMS -> LHR demo route) by day.
Python 3 standard library only.
"""
import argparse
import datetime
import gzip
import hashlib
import json
import math
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402
import read_sights as rs  # noqa: E402
import shapes  # noqa: E402

BASE = "sights-base.bin.gz"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--prev", help="manifest.json of the published release (absent: --floor)")
    ap.add_argument("--min-ratio", type=float, default=0.8)
    ap.add_argument("--floor", type=int, default=25000)
    ap.add_argument("--max-base", type=int, default=6_000_000)
    ap.add_argument("--max-names", type=int, default=3_000_000)
    ap.add_argument("--max-shapes", type=int, default=3_500_000)
    a = ap.parse_args()
    errors = []
    over_budget = []

    def fail(msg):
        errors.append(msg)
        print("FAIL", msg, flush=True)

    try:
        with open(os.path.join(a.out, "manifest.json")) as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        print(f"ERROR: manifest.json: {e}", file=sys.stderr)
        return 1

    # ---- manifest ----------------------------------------------------------------------------
    langs = [lang for lang, _, _ in convert.APP_LANGS]
    if m.get("format") != convert.VERSION:
        fail(f"format {m.get('format')!r}, expected {convert.VERSION}")
    if m.get("languages") != langs:
        fail(f"languages {m.get('languages')!r}, expected {langs}")
    for k in ("generated", "licence", "sources", "objects", "points", "polygons", "files"):
        if k not in m:
            fail(f"manifest has no {k!r}")
    files = m.get("files") or []
    names = [e.get("name") for e in files]
    expected = [BASE] + [f"names-{lang}.bin.gz" for lang in langs]
    if sorted(names) != sorted(expected):
        fail(f"files {sorted(set(names) ^ set(expected))} missing or unexpected")
    for e in files:
        n = e.get("name", "?")
        kind = "base" if n == BASE else "names"
        if e.get("kind") != kind or (kind == "names" and n != f"names-{e.get('lang')}.bin.gz"):
            fail(f"{n}: kind/lang {e.get('kind')!r}/{e.get('lang')!r} do not match the name")
        p = os.path.join(a.out, os.path.basename(n))
        if not os.path.isfile(p):
            fail(f"{n}: not on disk")
            continue
        with open(p, "rb") as f:
            data = f.read()
        if len(data) != e.get("bytes"):
            fail(f"{n}: {len(data)} bytes on disk, manifest says {e.get('bytes')}")
        if hashlib.sha256(data).hexdigest() != e.get("sha256"):
            fail(f"{n}: sha256 does not match the manifest")
        try:
            raw = len(gzip.decompress(data))
        except (OSError, EOFError) as x:
            fail(f"{n}: not a valid gzip file ({x})")
            continue
        if raw != e.get("raw_bytes"):
            fail(f"{n}: {raw} bytes decompressed, manifest says {e.get('raw_bytes')}")
        limit = a.max_base if kind == "base" else a.max_names
        if len(data) > limit:
            fail(f"{n}: {len(data)} bytes gzip, over the budget of {limit}")
            over_budget.append(n)
    if len(errors) > len(over_budget):     # broken files: the reader below would only repeat these
        return report(errors)

    # ---- reader ------------------------------------------------------------------------------
    try:
        s = rs.Sights(a.out, langs=tuple(langs))
    except (OSError, ValueError, EOFError) as e:
        fail(f"reference reader rejects the files: {e}")
        return report(errors)
    for k, v in (("objects", s.n_objects), ("points", s.n_points), ("polygons", len(s.poly_dir))):
        if m.get(k) != v:
            fail(f"{k}: header {v}, manifest {m.get(k)}")

    # ---- outlines ----------------------------------------------------------------------------
    e = m.get("shapes") or {}
    try:
        if e.get("name") != convert.SHAPES_FILE or e.get("format") != shapes.VERSION:
            raise ValueError(f"manifest entry {e!r}")
        with open(os.path.join(a.out, convert.SHAPES_FILE), "rb") as f:
            data = f.read()
        if len(data) != e.get("bytes") or hashlib.sha256(data).hexdigest() != e.get("sha256"):
            raise ValueError("size or sha256 does not match the manifest")
        with gzip.open(os.path.join(a.out, BASE)) as f:
            base = f.read()
        raw = gzip.decompress(data)
        sh = shapes.Shapes(raw, base)
        if (sh.objects, sh.count, len(raw)) != (s.n_objects, e.get("count"), e.get("raw_bytes")):
            raise ValueError("counts do not match the base file or the manifest")
        if len(data) > a.max_shapes:
            raise ValueError(f"{len(data)} bytes gzip, over the budget of {a.max_shapes}")
        for i in sh.index:
            la0, lo0, la1, lo1 = (g := sh.get(i))["frame"]
            if not g["parts"] or g["parts"][0][0] == shapes.HOLE or la0 > la1 or lo0 > lo1 or \
                    not (-90 <= la0 and la1 <= 90 and -180.001 <= lo0 and lo1 <= 540):
                raise ValueError(f"bad shape of object {i}")
        for q in (142, 3392, 5513):
            if not any(s.obj(i)["qid"] in (q, f"Q{q}") for i in sh.index):
                raise ValueError(f"no shape for Q{q}")
        print(f"ok   {sh.count} outlines, {len(data)} bytes (budget {a.max_shapes})")
    except (OSError, EOFError, ValueError, IndexError) as x:
        fail(f"{convert.SHAPES_FILE}: {x}")

    # ---- object count against the previous release -------------------------------------------
    prev = None
    if a.prev:
        try:
            with open(a.prev) as f:
                prev = json.load(f)
            if not isinstance(prev.get("objects"), int) or prev["objects"] <= 0:
                print(f"previous manifest has no object count, using the floor {a.floor}")
                prev = None
        except (OSError, ValueError) as e:
            print(f"previous manifest unreadable ({e}), using the floor {a.floor}")
            prev = None
    if prev:
        need = math.ceil(a.min_ratio * prev["objects"])
        why = (f"{a.min_ratio:.0%} of the previous release ({prev['objects']} objects, "
               f"generated {prev.get('generated')}, Wikidata {prev.get('sources', {}).get('wikidata')})")
    else:
        need, why = a.floor, "the floor for a first release"
    if s.n_objects < need:
        fail(f"only {s.n_objects} objects, at least {need} needed ({why})")
    else:
        print(f"ok   {s.n_objects} objects >= {need} ({why})")

    # ---- smoke test --------------------------------------------------------------------------
    under = [s.name(i, "en")[0] for i, c in s.under(48.8566, 2.3522)]
    if "France" not in under:
        fail(f"Paris is not under France: {under}")
    vis = rs.visible_now(s, 51.9, 2.5, 10500, 250, datetime.datetime(2026, 6, 15, 10, 0))
    if not vis:
        fail("nothing visible over the southern North Sea (51.9 N 2.5 E, 10.5 km, track 250)")
    else:
        top = sorted(vis, key=lambda v: -v["score"])[:3]
        print(f"ok   under Paris: {under}; visible at 51.9 N 2.5 E: {len(vis)}, top "
              f"{[s.label(v['obj']) for v in top]}")
    base = next(e for e in files if e["name"] == BASE)
    big = max((e for e in files if e["kind"] == "names"), key=lambda e: e["bytes"])
    print(f"ok   base {base['bytes']} bytes (budget {a.max_base}), largest names file "
          f"{big['name']} {big['bytes']} bytes (budget {a.max_names}), {len(files)} files")
    return report(errors)


def report(errors):
    sys.stdout.flush()
    if errors:
        print(f"ERROR: {len(errors)} check(s) failed, not publishing:", file=sys.stderr)
        for e in errors:
            print("  - " + e, file=sys.stderr)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
