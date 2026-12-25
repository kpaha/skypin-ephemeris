#!/usr/bin/env python3
"""Download raw Wikidata (CC0) answers for the sight types via the public SPARQL endpoint.

    python3 -I fetch_wikidata.py [--date YYYY-MM-DD] [--types a,b] [--steps classes,items,labels]
                                 [--force] [--pause 2]

Steps (in order, each re-runnable; finished files are skipped unless --force):
  classes  subclass tree of each type's root classes with direct-instance counts
           -> raw/wikidata/<date>/classes-<type>.json.gz            (queries/_classes*.rq)
  items    one query per type (queries/<type>.rq), one row per item: sitelinks, matched classes,
           all P625 coordinates, P17 countries, numeric attributes (SI-normalised, best rank)
           -> raw/wikidata/<date>/<type>.json.gz, or <type>-q<lo>-<hi>.json.gz when split
  labels   labels + descriptions in the app languages for every fetched QID, in QID batches
           -> raw/wikidata/<date>/labels-<firstQID>-<lastQID>.tsv.gz   (queries/_labels.rq)

All responses are stored exactly as returned (gzip). Every file is recorded in raw/MANIFEST.json
(query name, date, bytes, sha256, rows). The split log is in MANIFEST "wikidata"/<date>/"splits".

Politeness: one request at a time, --pause seconds between requests, 429 honours Retry-After,
5xx/network errors back off exponentially. A query that hits the 60 s WDQS limit is not repeated
as is: its QID range is bisected and both halves are queried (logged).
Never uses P3896 geoshapes / Commons map data (OSM-derived) or Wikipedia text.
"""
import argparse
import gzip
import json
import os
import re
import sys
import time
import urllib.parse

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (HERE, MANIFEST, RAW, HttpError, http_retry, load_manifest, log,  # noqa: E402
                    update_manifest)

ENDPOINT = "https://query.wikidata.org/sparql"
QUERIES = os.path.join(HERE, "queries")
QID_MAX = 1 << 28           # QID range for splitting: [0, 268 435 456)
MIN_RANGE = 1 << 12         # do not split below 4096 QIDs
# Big types start from these QID ranges instead of the whole range (saves the timeouts that the
# bisection would otherwise spend getting there; the names match what bisection produces).
# Most old, well-linked items are below Q16.7M; bot imports cluster in Q16.7M-Q33.5M.
PRESPLIT = [(0, 1 << 24), (1 << 24, 1 << 25), (1 << 25, 1 << 26), (1 << 26, 1 << 27),
            (1 << 27, QID_MAX)]
LABEL_BATCH = 4000

# App languages (18) plus variants checked for coverage and "mul" (language-independent label).
LANGS = ["en", "ru", "de", "es", "fr", "it", "pt", "pt-br", "pl", "tr", "uk", "ar", "hi", "id",
         "ja", "ko", "kk", "kk-cyrl", "vi", "zh", "zh-hans", "zh-cn", "mul"]

# type -> roots (P279* expanded), excluded subtrees (fetched as their own type).
# QIDs verified with wbgetentities on 2026-12-24.
TYPES = {
    # Query anchored on P1082 >= 10000, not on classes; scanning all population values is slow,
    # so the type is fetched in population ranges from the start.
    "settlement":     dict(roots=["Q486972"], count=False, parts=[
        (f"pop{lo}-{hi or 'max'}",
         f"FILTER(?popf >= {lo}{f' && ?popf < {hi}' if hi else ''})")
        for lo, hi in [(10000, 12500), (12500, 15000), (15000, 20000), (20000, 30000),
                       (30000, 50000), (50000, 100000), (100000, None)]]),
    "mountain":       dict(roots=["Q8502"], presplit=True, exclude=["Q8072"]),
    "peak":           dict(roots=["Q207326", "Q54050"], exclude=["Q8502", "Q25391", "Q819511"]),
    "volcano":        dict(roots=["Q8072"]),
    "mountain_range": dict(roots=["Q46831"]),
    "lake":           dict(roots=["Q23397"], presplit=True, exclude=["Q131681", "Q188025", "Q935277", "Q3497768"]),
    "reservoir":      dict(roots=["Q131681"]),
    "salt_flat":      dict(roots=["Q188025", "Q935277", "Q3497768"]),
    "glacier":        dict(roots=["Q35666"]),
    "island":         dict(roots=["Q23442"], presplit=True),
    "island_group":   dict(roots=["Q1402592", "Q33837"]),
    "peninsula":      dict(roots=["Q34763"], exclude=["Q191992"]),        # capes: own type
    "cape":           dict(roots=["Q191992"]),
    "desert":         dict(roots=["Q8514"]),
    "plateau":        dict(roots=["Q75520"], exclude=["Q18389975"]),      # "flat": in plain
    "plain":          dict(roots=["Q160091"]),
    "valley":         dict(roots=["Q39816"], presplit=True, exclude=["Q150784", "Q187971"]),  # canyon; wadi: river
    "canyon":         dict(roots=["Q150784"]),
    "river":          dict(roots=["Q4022"], presplit=True),
    "waterfall":      dict(roots=["Q34038"]),
    "bay":            dict(roots=["Q39594"],
                           exclude=["Q44782", "Q283202", "Q721207", "Q10952797"]),  # ports, harbours
    "strait":         dict(roots=["Q37901"]),
    "sea":            dict(roots=["Q165", "Q9430"]),
    "dam":            dict(roots=["Q12323"], presplit=True),
    "bridge":         dict(roots=["Q12280"], presplit=True),
    "mine":           dict(roots=["Q113681824", "Q188040"]),
    "impact_crater":  dict(roots=["Q55818"]),
    "unesco":         dict(roots=None),                       # anchored on P1435 = Q9259
    "national_park":  dict(roots=["Q46169"]),
}


class QueryTimeout(Exception):
    pass


def is_timeout_body(text):
    return "TimeoutException" in text or "timeout" in text.lower()[:2000] and "query" in text.lower()


def sparql(query, accept="application/sparql-results+json"):
    """POST one query. Returns raw bytes. Raises QueryTimeout on the 60 s limit."""
    data = urllib.parse.urlencode({"query": query}).encode()
    hdr = {"Accept": accept, "Content-Type": "application/x-www-form-urlencoded"}
    try:
        body, _ = http_retry(ENDPOINT, data=data, headers=hdr, timeout=100, tries=5,
                             no_retry=lambda e: e.code == 599 or (e.code == 500 and is_timeout_body(e.body)))
    except HttpError as e:
        if e.code == 500 and is_timeout_body(e.body):
            raise QueryTimeout(e.body[:200])
        if e.code == 599:
            raise QueryTimeout(e.body)
        if e.code in (502, 504):
            raise QueryTimeout(f"HTTP {e.code}")
        raise
    except TimeoutError:
        raise QueryTimeout("client timeout")
    # WDQS may stream a partial 200 answer and append the exception text at the end.
    tail = body[-3000:].decode("utf-8", "replace")
    if "TimeoutException" in tail or "SPARQL-QUERY:" in tail:
        raise QueryTimeout("truncated 200 answer")
    if accept.endswith("json"):
        try:
            json.loads(body)
        except ValueError:
            raise QueryTimeout("answer is not valid JSON (truncated)")
    return body


def render(name, **subst):
    with open(os.path.join(QUERIES, name + ".rq")) as f:
        q = f.read()
    for k, v in subst.items():
        q = q.replace("{{" + k + "}}", v)
    left = re.findall(r"\{\{\w+\}\}", q)
    if left:
        raise ValueError(f"{name}: unfilled placeholders {left}")
    return q


def save(path, body, **fields):
    tmp = path + ".part"
    with gzip.open(tmp, "wb", compresslevel=6) as f:
        f.write(body)
    os.replace(tmp, path)
    return update_manifest(path, source="wikidata", endpoint=ENDPOINT, licence="CC0", **fields)


def rows_json(body):
    return len(json.loads(body)["results"]["bindings"])


def read_json_gz(path):
    with gzip.open(path, "rb") as f:
        return json.load(f)


class Run:
    def __init__(self, date, force, pause):
        self.date = date
        self.force = force
        self.pause = pause
        self.dir = os.path.join(RAW, "wikidata", date)
        os.makedirs(self.dir, exist_ok=True)
        self.splits = []
        self.failed = []
        self.requests = 0

    def note(self, kind, entry):
        """Record a split or failure in MANIFEST.json right away (survives an interrupted run)."""
        (self.splits if kind == "splits" else self.failed).append(entry)
        m = load_manifest()
        m.setdefault("wikidata", {}).setdefault(self.date, {}).setdefault(kind, []).append(entry)
        with open(MANIFEST, "w") as f:
            json.dump(m, f, indent=1, ensure_ascii=False, sort_keys=True)

    def wait(self):
        if self.requests:
            time.sleep(self.pause)
        self.requests += 1

    # ---- classes -------------------------------------------------------------------------
    def classes(self, t):
        cfg = TYPES[t]
        if not cfg["roots"]:
            return
        path = os.path.join(self.dir, f"classes-{t}.json.gz")
        if os.path.exists(path) and not self.force:
            return
        # One property path per root joined by UNION: a VALUES ?root list makes WDQS walk the
        # path from the unbound side and time out.
        def paths(qids):
            return " UNION ".join(f"{{ ?cls wdt:P279* wd:{q} . }}" for q in qids)
        roots = paths(cfg["roots"])
        excl = f"MINUS {{ {paths(cfg['exclude'])} }}" if cfg.get("exclude") else ""
        name = "_classes" if cfg.get("count", True) else "_classes_nocount"
        self.wait()
        t0 = time.time()
        try:
            body = sparql(render(name, ROOTS=roots, EXCLUDE=excl))
        except QueryTimeout as e:
            log(f"classes {t}: timeout with counts ({e}); retrying without counts")
            self.note("splits", {"query": f"classes-{t}", "why": "timeout: dropped instance counts"})
            name = "_classes_nocount"
            self.wait()
            body = sparql(render(name, ROOTS=roots, EXCLUDE=excl))
        e = save(path, body, query=name, type=t, date=self.date, rows=rows_json(body),
                 seconds=round(time.time() - t0, 1))
        log(f"classes {t}: {e['rows']} classes, {time.time() - t0:.1f}s")

    def class_values(self, t):
        data = read_json_gz(os.path.join(self.dir, f"classes-{t}.json.gz"))
        out = []
        for b in data["results"]["bindings"]:
            if "n" in b and int(b["n"]["value"]) == 0:
                continue
            out.append("wd:" + b["cls"]["value"].rsplit("/", 1)[1])
        return " ".join(sorted(set(out)))

    # ---- items ---------------------------------------------------------------------------
    # A type is fetched as one or more "parts": its configured value-range parts (or the whole
    # type), each bisected by QID range when it hits the timeout. File names:
    #   <type>.json.gz, <type>-<part>.json.gz, <type>[-<part>]-q<lo>-<hi>.json.gz
    def type_files(self, t):
        pat = re.compile(rf"^{t}(?:-(?!q\d)([a-z0-9_.+-]+?))?(?:-q(\d+)-(\d+))?\.json\.gz$")
        res = {}
        for f in os.listdir(self.dir):
            m = pat.match(f)
            if m:
                lo, hi = (int(m.group(2)), int(m.group(3))) if m.group(2) else (0, QID_MAX)
                res[(m.group(1) or "", lo, hi)] = f
        return res

    def items(self, t):
        cfg = TYPES[t]
        if self.force:
            for f in self.type_files(t).values():
                os.remove(os.path.join(self.dir, f))
        classes = self.class_values(t) if cfg["roots"] and t != "settlement" else ""
        ranges = PRESPLIT if cfg.get("presplit") else [(0, QID_MAX)]
        for label, flt in cfg.get("parts", [("", "")]):
            for lo, hi in ranges:
                self._range(t, classes, label, flt, lo, hi)

    def _range(self, t, classes, label, flt, lo, hi):
        existing = self.type_files(t)
        if (label, lo, hi) in existing:
            return
        whole = lo == 0 and hi == QID_MAX
        if any(lb == label and lo <= a and b <= hi and (a, b) != (lo, hi)
               for lb, a, b in existing):
            self._split(t, classes, label, flt, lo, hi, "resume: finer parts already present")
            return
        part = flt
        if not whole:
            part += (f' FILTER(xsd:integer(STRAFTER(STR(?item), "entity/Q")) >= {lo} && '
                     f'xsd:integer(STRAFTER(STR(?item), "entity/Q")) < {hi})')
        q = render(t, CLASSES=classes, PART=part.strip())
        name = t + (f"-{label}" if label else "") + ("" if whole else f"-q{lo}-{hi}")
        self.wait()
        t0 = time.time()
        try:
            body = sparql(q)
        except QueryTimeout as e:
            log(f"{name}: timeout after {time.time() - t0:.0f}s ({str(e)[:60]})")
            time.sleep(10)
            if hi - lo <= MIN_RANGE:
                self.note("failed", {"query": name, "error": str(e)[:200]})
                return
            self._split(t, classes, label, flt, lo, hi, "timeout")
            return
        e = save(os.path.join(self.dir, name + ".json.gz"), body, query=t, type=t,
                 date=self.date, part=label or None, part_filter=flt or None,
                 qid_range=None if whole else [lo, hi], rows=rows_json(body),
                 seconds=round(time.time() - t0, 1))
        log(f"{name}: {e['rows']} rows, {e['bytes']} bytes gz, {time.time() - t0:.1f}s")

    def _split(self, t, classes, label, flt, lo, hi, why):
        mid = (lo + hi) // 2
        if why == "timeout":
            self.note("splits", {"query": t, "part": label or None, "range": [lo, hi],
                                 "into": [[lo, mid], [mid, hi]], "why": why})
        log(f"{t}{'-' + label if label else ''}: split QIDs [{lo},{hi}) at Q{mid} ({why})")
        self._range(t, classes, label, flt, lo, mid)
        self._range(t, classes, label, flt, mid, hi)

    # ---- labels --------------------------------------------------------------------------
    def all_qids(self):
        qids = set()
        for t in TYPES:
            for f in self.type_files(t).values():
                for b in read_json_gz(os.path.join(self.dir, f))["results"]["bindings"]:
                    qids.add(int(b["item"]["value"].rsplit("/Q", 1)[1]))
        return sorted(qids)

    def labels(self):
        qids = self.all_qids()
        log(f"labels: {len(qids)} distinct items")
        have = [f for f in os.listdir(self.dir) if f.startswith("labels-")]
        if self.force:
            for f in have:
                os.remove(os.path.join(self.dir, f))
            have = []
        covered = []
        for f in have:
            m = re.match(r"labels-Q(\d+)-Q(\d+)\.tsv\.gz$", f)
            if m:
                covered.append((int(m.group(1)), int(m.group(2))))
        langs = ", ".join(f'"{x}"' for x in LANGS)
        todo = [q for q in qids if not any(a <= q <= b for a, b in covered)]
        i, size = 0, LABEL_BATCH
        while i < len(todo):
            batch = todo[i:i + size]
            q = render("_labels", ITEMS=" ".join(f"wd:Q{x}" for x in batch), LANGS=langs)
            self.wait()
            t0 = time.time()
            try:
                body = sparql(q, accept="text/tab-separated-values")
            except QueryTimeout as e:
                log(f"labels batch of {len(batch)} timed out ({e}); halving")
                self.note("splits", {"query": "_labels", "batch": len(batch), "why": "timeout"})
                time.sleep(10)
                if size <= 50:
                    self.note("failed", {"query": "_labels", "first": batch[0], "error": str(e)[:200]})
                    i += len(batch)
                    continue
                size //= 2
                continue
            name = f"labels-Q{batch[0]}-Q{batch[-1]}.tsv.gz"
            rows = body.count(b"\n") - 1
            save(os.path.join(self.dir, name), body, query="_labels", date=self.date,
                 items=len(batch), rows=rows, seconds=round(time.time() - t0, 1))
            log(f"labels {i + len(batch)}/{len(todo)}: {rows} rows, {time.time() - t0:.1f}s")
            i += len(batch)
            size = LABEL_BATCH

    def finish(self, t_start):
        m = load_manifest()
        w = m.setdefault("wikidata", {}).setdefault(self.date, {})
        w.setdefault("runs", []).append({"seconds": round(time.time() - t_start),
                                         "requests": self.requests,
                                         "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                   time.gmtime())})
        w["languages"] = LANGS
        with open(MANIFEST, "w") as f:
            json.dump(m, f, indent=1, ensure_ascii=False, sort_keys=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d", time.gmtime()),
                    help="run folder under raw/wikidata (reuse to resume)")
    ap.add_argument("--types", help="comma-separated subset of: " + ",".join(TYPES))
    ap.add_argument("--steps", default="classes,items,labels")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--pause", type=float, default=2.0)
    args = ap.parse_args()
    types = args.types.split(",") if args.types else list(TYPES)
    for t in types:
        if t not in TYPES:
            raise SystemExit(f"unknown type {t}")
    steps = args.steps.split(",")
    run = Run(args.date, args.force, args.pause)
    t0 = time.time()
    try:
        if "classes" in steps:
            for t in types:
                run.classes(t)
        if "items" in steps:
            for t in types:
                run.items(t)
        if "labels" in steps:
            run.labels()
    finally:
        run.finish(t0)
    log(f"done in {time.time() - t0:.0f}s, {run.requests} requests, {len(run.splits)} splits, "
        f"{len(run.failed)} failed")
    if run.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
