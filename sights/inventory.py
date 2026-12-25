#!/usr/bin/env python3
"""Describe the raw downloads: counts, attribute coverage, quantiles, label coverage, joins.

    python3 -I inventory.py [--ne 5.1.2] [--wd YYYY-MM-DD] [--out raw/INVENTORY.md]

Reads the archives in place (shapefile .dbf straight from the zip, nothing unpacked) and the
gzip SPARQL answers. Writes Markdown to stdout and to --out.
"""
import argparse
import collections
import glob
import gzip
import json
import os
import re
import struct
import sys
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import RAW, load_manifest  # noqa: E402

APP_LANGS = ["en", "ru", "de", "es", "fr", "it", "pt", "pl", "tr", "uk", "ar", "hi", "id", "ja",
             "ko", "kk", "vi", "zh"]
LANG_ALIASES = {"pt": ["pt", "pt-br"], "zh": ["zh", "zh-hans", "zh-cn"], "kk": ["kk", "kk-cyrl"]}
UNITS = {"P2046": ("km²", 1e-6), "P2053": ("km²", 1e-6), "P2043": ("km", 1e-3),
         "P1082": ("", 1), "P2044": ("m", 1), "P2660": ("m", 1), "P2048": ("m", 1),
         "P2386": ("km", 1e-3), "P2787": ("m", 1), "P2225": ("m³/s", 1), "P4511": ("m", 1),
         "P2049": ("m", 1)}
# Values outside these bounds (SI units) are flagged as doubtful.
ABSURD = {"P2044": (-500, 8849), "P2660": (0, 8849), "P1082": (0, 4e7), "P2043": (0, 7.1e6),
          "P2048": (0, 1000), "P2386": (0, 3e5), "P2787": (0, 2100)}


def q(vals, p):
    if not vals:
        return None
    k = (len(vals) - 1) * p
    i = int(k)
    return vals[i] if i + 1 >= len(vals) else vals[i] + (vals[i + 1] - vals[i]) * (k - i)


def fmt(x):
    if x is None:
        return "–"
    a = abs(x)
    if a >= 1e6:
        return f"{x / 1e6:.3g}M"
    if a >= 1e4:
        return f"{x / 1e3:.3g}k"
    if a >= 100 or x == int(x):
        return f"{x:.0f}"
    return f"{x:.3g}"


# Type-specific bounds (SI units) on top of ABSURD.
ABSURD_T = {("lake", "P2046"): (0, 4e11), ("reservoir", "P2046"): (0, 1e11),
            ("island", "P2046"): (0, 2.2e12), ("river", "P2043"): (0, 7.1e6),
            ("glacier", "P2046"): (0, 1.4e13), ("mountain", "P2044"): (0, 8849),
            ("volcano", "P2044"): (-6000, 7000), ("waterfall", "P2048"): (0, 1000)}


def pct(a, b):
    return f"{100 * a / b:.0f}%" if b else "–"


def size(n):
    return f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{n / 1e3:.0f} kB"


# ---- Natural Earth ---------------------------------------------------------------------------
def read_dbf(data):
    n, hlen, rlen = struct.unpack("<IHH", data[4:12])
    fields, off = [], 32
    while data[off] != 0x0D:
        name = data[off:off + 11].split(b"\0")[0].decode("ascii")
        fields.append((name, data[off + 16]))
        off += 32
    recs = []
    for i in range(n):
        r = data[hlen + i * rlen: hlen + (i + 1) * rlen]
        if r[:1] == b"*":
            continue
        pos, rec = 1, {}
        for name, ln in fields:
            rec[name.lower()] = r[pos:pos + ln].decode("utf-8", "replace").strip(" \x00")
            pos += ln
        recs.append(rec)
    return [f[0].lower() for f in fields], recs


def ne_section(version, wd_qids, wd_types):
    out = [f"## Natural Earth {version}", "",
           "Source: `https://naciscdn.org/naturalearth/" + version + "/…` (public domain). "
           "Names: languages from our 18 that have a `name_xx` field (filled %); "
           "`wikidataid` filled % and % of those found among the fetched Wikidata items.", "",
           "| layer | zip | features | name fields (of our 18) | wikidataid | → fetched WD | rank fields |",
           "|---|---|---|---|---|---|---|"]
    joins = []
    m = load_manifest()["files"]
    for z in sorted(glob.glob(os.path.join(RAW, "naturalearth", version, "*.zip"))):
        name = os.path.basename(z)[:-4]
        with zipfile.ZipFile(z) as zf:
            dbf = [n for n in zf.namelist() if n.endswith(".dbf")]
            if not dbf:
                continue
            fields, recs = read_dbf(zf.read(dbf[0]))
        n = len(recs)
        langs = []
        for lg in APP_LANGS:
            cands = [f"name_{lg}"] + (["name_zht"] if lg == "zh" else [])
            have = [c for c in cands if c in fields]
            if have:
                filled = sum(1 for r in recs if r.get(have[0]))
                langs.append(f"{lg} {pct(filled, n)}")
        wid = "wikidataid" if "wikidataid" in fields else None
        if wid:
            ids = [r[wid] for r in recs if r[wid]]
            found = [i for i in ids if i in wd_qids]
            wcell, jcell = pct(len(ids), n), pct(len(found), len(ids))
            tc = collections.Counter(t for i in found for t in wd_types.get(i, ()))
            joins.append((name, len(ids), len(found), tc.most_common(4)))
        else:
            wcell = jcell = "no field"
        ranks = []
        for f in ("scalerank", "labelrank", "min_zoom", "min_label", "rank_max", "featurecla"):
            if f in fields:
                vals = [r[f] for r in recs if r[f] != ""]
                if f == "featurecla":
                    c = collections.Counter(vals)
                    ranks.append("classes: " + ", ".join(f"{k} {v}" for k, v in c.most_common(4))
                                 + (f" (+{len(c) - 4})" if len(c) > 4 else ""))
                else:
                    try:
                        nums = sorted(float(v) for v in vals)
                        ranks.append(f"{f} {fmt(nums[0])}–{fmt(nums[-1])}")
                    except ValueError:
                        pass
        rel = os.path.relpath(z, RAW)
        out.append(f"| {name} | {size(m.get(rel, {}).get('bytes', os.path.getsize(z)))} | {n} | "
                   f"{', '.join(langs) or '–'} | {wcell} | {jcell} | {'; '.join(ranks)} |")
    out += ["", "Join detail (NE wikidataid → our Wikidata types, top 4):", "",
            "| layer | with id | found | found in types |", "|---|---|---|---|"]
    for name, a, b, tc in joins:
        out.append(f"| {name} | {a} | {b} ({pct(b, a)}) | "
                   + ", ".join(f"{t} {c}" for t, c in tc) + " |")
    return out


# ---- Wikidata --------------------------------------------------------------------------------
def load_items(d):
    from fetch_wikidata import TYPES
    types = collections.defaultdict(dict)
    for p in sorted(glob.glob(os.path.join(d, "*.json.gz"))):
        f = os.path.basename(p)
        if f.startswith(("classes-", "labels-")):
            continue
        # file = <type>[-<part>][-q<lo>-<hi>].json.gz; all parts of a type are merged by QID
        t = max((k for k in TYPES if f == k + ".json.gz" or f.startswith(k + "-")), key=len)
        with gzip.open(p) as fh:
            for b in json.load(fh)["results"]["bindings"]:
                qid = b["item"]["value"].rsplit("/", 1)[1]
                types[t][qid] = {k: v["value"] for k, v in b.items()}
    return types


def load_labels(d):
    lab = collections.defaultdict(set)
    desc = collections.defaultdict(set)
    rx = re.compile(r'@([A-Za-z-]+)$')
    for p in sorted(glob.glob(os.path.join(d, "labels-*.tsv.gz"))):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            next(fh)
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 3:
                    continue
                qid = parts[0].rsplit("/", 1)[1].rstrip(">")
                if parts[1]:
                    m = rx.search(parts[1])
                    if m:
                        lab[qid].add(m.group(1).lower())
                if parts[2]:
                    m = rx.search(parts[2])
                    if m:
                        desc[qid].add(m.group(1).lower())
    return lab, desc


def nums(s):
    out = []
    for v in (s or "").split("|"):
        try:
            out.append(float(v))
        except ValueError:
            pass
    return out


def class_labels(d):
    names = {}
    for p in glob.glob(os.path.join(d, "classes-*.json.gz")):
        with gzip.open(p) as fh:
            for b in json.load(fh)["results"]["bindings"]:
                names[b["cls"]["value"].rsplit("/", 1)[1]] = b.get("label", {}).get("value", "")
    return names


def settlement_classes(d):
    p = os.path.join(d, "classes-settlement.json.gz")
    if not os.path.exists(p):
        return set()
    with gzip.open(p) as fh:
        return {b["cls"]["value"].rsplit("/", 1)[1] for b in json.load(fh)["results"]["bindings"]}


def wd_section(date, types, lab, desc, cnames=None, settle=None):
    cnames = cnames or {}
    out = [f"## Wikidata ({date})", "",
           "Counts per type. *coords* = has any P625; *earth* = has an Earth coordinate "
           "(WKT without a globe IRI); *multi* = more than one P625 value; *P17* = has a country.",
           "", "| type | items | coords | earth | multi | P17 | sitelinks p50 / p90 / p99 / max | "
           "≥3 sl | top matched classes |", "|---|---|---|---|---|---|---|---|---|"]
    attr_rows, lang_rows, junk = [], [], []
    for t in sorted(types):
        items = types[t]
        n = len(items)
        coords = earth = multi = ctry = 0
        for it in items.values():
            cs = [c for c in it.get("coords", "").split("|") if c]
            coords += bool(cs)
            earth += any(c.startswith("Point(") for c in cs)
            multi += len(cs) > 1
            ctry += bool(it.get("countries"))
        sl = sorted(int(it["sitelinks"]) for it in items.values())
        cls = collections.Counter(c for it in items.values()
                                  for c in it.get("classes", "").split("|") if c)
        out.append(f"| {t} | {n} | {pct(coords, n)} | {pct(earth, n)} | {multi} | {pct(ctry, n)} | "
                   f"{fmt(q(sl, .5))} / {fmt(q(sl, .9))} / {fmt(q(sl, .99))} / {fmt(sl[-1] if sl else None)} | "
                   f"{pct(sum(1 for s in sl if s >= 3), n)} | "
                   + ", ".join(f"{cnames.get(c) or c} {k}" for c, k in cls.most_common(3)) + " |")
        if t == "settlement" and settle:
            ins = sum(1 for it in items.values() if set(it.get("classes", "").split("|")) & settle)
            junk.append(f"settlement: {ins} of {n} items ({pct(ins, n)}) have a P31 in the "
                        f"human-settlement tree; the rest are admin units, countries, etc.")
        keys = {k for it in items.values() for k in it}
        for key in sorted(k for k in keys if k.endswith("s")
                          and k[:-1].startswith("P") and k[1:-1].isdigit()):
            p = key[:-1]
            if p == "P757":   # World Heritage Site id: an identifier, not a quantity
                ids = {v for it in items.values() for v in it.get(key, "").split("|") if v}
                filled = sum(1 for it in items.values() if it.get(key))
                junk.append(f"unesco: {filled} items carry P757 (site id), {len(ids)} distinct "
                            f"site ids; the other items are components or related places")
                continue
            unit, mul = UNITS.get(p, ("", 1))
            per = [max(nums(it.get(key))) for it in items.values() if nums(it.get(key))]
            many = sum(1 for it in items.values() if len(nums(it.get(key))) > 1)
            per.sort()
            lo, hi = ABSURD_T.get((t, p), ABSURD.get(p, (None, None)))
            bad = [] if lo is None else [x for x in per if x < lo or x > hi]
            if bad:
                ex = sorted(((max(nums(it.get(key))), qid) for qid, it in items.items()
                             if nums(it.get(key)) and not lo <= max(nums(it.get(key))) <= hi),
                            reverse=True)[:3]
                junk.append(f"{t}.{p}: {len(bad)} values outside [{fmt(lo * mul)}, {fmt(hi * mul)}] {unit}"
                            f" (e.g. {', '.join(f'{qq} {fmt(v * mul)}' for v, qq in ex)})")
            zeros = sum(1 for x in per if x == 0)
            if zeros and p != "P2044":
                junk.append(f"{t}.{p}: {zeros} items with value 0")
            pv = [x * mul for x in per]
            attr_rows.append(f"| {t} | {p} {unit} | {pct(len(per), n)} | {many} | "
                             f"{fmt(q(pv, .1))} | {fmt(q(pv, .5))} | {fmt(q(pv, .9))} | "
                             f"{fmt(q(pv, .99))} | {fmt(pv[-1] if pv else None)} |")
        cells = []
        for lg in APP_LANGS:
            al = LANG_ALIASES.get(lg, [lg])
            nl = sum(1 for qid in items if lab.get(qid, set()) & set(al))
            nd = sum(1 for qid in items if desc.get(qid, set()) & set(al))
            cells.append(f"{100 * nl / n:.0f}/{100 * nd / n:.0f}" if n else "–")
        mul_only = sum(1 for qid in items if lab.get(qid) == {"mul"})
        none = sum(1 for qid in items if not lab.get(qid))
        lang_rows.append(f"| {t} | " + " | ".join(cells) + f" | {pct(mul_only, n)} | {pct(none, n)} |")
    out += ["", "### Numeric attributes", "",
            "Per item the largest best-rank value (SI-normalised, shown in the unit given). "
            "*multi* = items with more than one distinct value.", "",
            "| type | attribute | filled | multi | p10 | p50 | p90 | p99 | max |",
            "|---|---|---|---|---|---|---|---|---|"] + attr_rows
    out += ["", "### Labels / descriptions per language (% items with label / % with description)", "",
            "pt = pt or pt-br; zh = zh, zh-hans or zh-cn; kk = kk or kk-cyrl. "
            "*mul only* = the only label in our languages is the language-independent `mul`; "
            "*no label* = no label in any of our languages nor `mul` (only other languages).", "",
            "| type | " + " | ".join(APP_LANGS) + " | mul only | no label |",
            "|---|" + "---|" * (len(APP_LANGS) + 2)] + lang_rows
    # variant detail over all items
    allq = set().union(*[set(v) for v in types.values()]) if types else set()
    var = collections.Counter(l for qid in allq for l in lab.get(qid, ()))
    vard = collections.Counter(l for qid in allq for l in desc.get(qid, ()))
    out += ["", "Language-variant detail over all distinct items "
            f"({len(allq)}): labels / descriptions — "
            + ", ".join(f"{v} {var[v]}/{vard[v]}" for v in
                        ["pt", "pt-br", "zh", "zh-hans", "zh-cn", "kk", "kk-cyrl", "mul"])]
    # overlaps
    ov = []
    names = sorted(types)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            c = len(set(types[a]) & set(types[b]))
            if c:
                ov.append((c, a, b))
    ov.sort(reverse=True)
    out += ["", "### Items in more than one type (top 15 pairs)", "",
            ", ".join(f"{a}∩{b} {c}" for c, a, b in ov[:15]) or "none"]
    out += ["", "### Doubtful values", ""] + ([f"- {j}" for j in junk] or ["none flagged"])
    return out


def totals_section(ne, wd, d):
    m = load_manifest()
    files = m["files"]
    groups = collections.defaultdict(lambda: [0, 0, 0])
    for rel, e in files.items():
        if rel.startswith("naturalearth/"):
            g = "Natural Earth zips"
        elif rel.startswith(f"wikidata/{wd}/classes-"):
            g = "Wikidata class trees"
        elif rel.startswith(f"wikidata/{wd}/labels-"):
            g = "Wikidata labels (TSV)"
        elif rel.startswith(f"wikidata/{wd}/"):
            g = "Wikidata items (JSON)"
        else:
            continue
        groups[g][0] += 1
        groups[g][1] += e["bytes"]
        p = os.path.join(RAW, rel)
        if rel.endswith(".gz") and os.path.exists(p):
            with gzip.open(p) as fh:
                while True:
                    c = fh.read(1 << 22)
                    if not c:
                        break
                    groups[g][2] += len(c)
        else:
            groups[g][2] += e["bytes"]
    out = ["## Totals and run", "", "| group | files | on disk | uncompressed |", "|---|---|---|---|"]
    tot = [0, 0, 0]
    for g, (n, b, u) in sorted(groups.items()):
        out.append(f"| {g} | {n} | {size(b)} | {size(u)} |")
        tot = [tot[0] + n, tot[1] + b, tot[2] + u]
    out.append(f"| total | {tot[0]} | {size(tot[1])} | {size(tot[2])} |")
    w = m.get("wikidata", {}).get(wd, {})
    secs = collections.Counter()
    for e in files.values():
        if e.get("source") == "wikidata" and e.get("date") == wd:
            secs["classes" if e["file"].split("/")[-1].startswith("classes-") else
                 "labels" if e["file"].split("/")[-1].startswith("labels-") else "items"] += e.get("seconds", 0)
    out += ["", "Wikidata query time of the stored answers (excludes timeouts and pauses): "
            + ", ".join(f"{k} {v / 60:.0f} min" for k, v in secs.items()), ""]
    sp = [x for x in w.get("splits", []) if x.get("why", "").startswith("timeout")]
    out.append(f"Timeouts handled by splitting: {len(sp)}")
    for x in sp:
        out.append(f"- {x.get('query')}{'-' + x['part'] if x.get('part') else ''}"
                   f" {x.get('range', '')} {x.get('why')}")
    out.append(f"Failed queries: {len(w.get('failed', []))}")
    for x in w.get("failed", []):
        out.append(f"- {x}")
    miss = m.get("naturalearth", {}).get(ne, {}).get("missing", [])
    out.append(f"Natural Earth layers missing in {ne}: {', '.join(miss) or 'none'}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ne", default="5.1.2")
    ap.add_argument("--wd")
    ap.add_argument("--out", default=os.path.join(RAW, "INVENTORY.md"))
    args = ap.parse_args()
    wd = args.wd or sorted(os.listdir(os.path.join(RAW, "wikidata")))[-1]
    d = os.path.join(RAW, "wikidata", wd)
    types = load_items(d)
    lab, desc = load_labels(d)
    qtypes = collections.defaultdict(list)
    for t, items in types.items():
        for qid in items:
            qtypes[qid].append(t)
    lines = ["# Raw data inventory", ""]
    lines += ne_section(args.ne, set(qtypes), qtypes) + [""]
    lines += wd_section(wd, types, lab, desc, class_labels(d), settlement_classes(d))
    lines += [""] + totals_section(args.ne, wd, d)
    text = "\n".join(lines) + "\n"
    with open(args.out, "w") as f:
        f.write(text)
    print(text)


if __name__ == "__main__":
    main()
