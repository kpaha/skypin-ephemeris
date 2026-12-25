#!/usr/bin/env python3
"""Fly great-circle routes through the reference visibility model and print a timeline.

    python3 -I simulate.py [OUT_DIR] [--lang en] [--every 5] [--route FRA-JFK --time ...]

Default: the three stage-1 runs (AMS→LHR and FRA→JFK by day, FRA→JFK by night) at cruise
10 500 m, 850 km/h, ticks of 1 min; climb and descent skipped: the first and last
min(150 km, 15 % of the route) (--skip overrides). "Under us" goes through the hysteresis of
read_sights.UnderTracker; a raw flip that the tracker suppressed is marked "(raw: …)". Writes
OUT_DIR/sim-<route>-<time>.txt and prints the summaries and performance numbers.
"""
import argparse
import collections
import datetime
import os
import statistics
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geo  # noqa: E402
from read_sights import (Sights, TYPE_KEYS, T_COUNTRY, T_REGION, soon, top_per_side,  # noqa: E402
                         visible_now, horizon_km, HAZE_KM, UnderTracker)

AIRPORTS = {"AMS": (52.3086, 4.7639), "LHR": (51.4700, -0.4543),
            "FRA": (50.0333, 8.5706), "JFK": (40.6398, -73.7789)}
RUNS = [("AMS-LHR", "2026-06-15T10:00", 1), ("FRA-JFK", "2026-06-15T10:00", 5),
        ("FRA-JFK", "2026-12-15T22:00", 5)]
ALT_M, SPEED_KMH, TICK_MIN = 10500.0, 850.0, 1.0
SKIP_MAX_KM, SKIP_SHARE = 150.0, 0.15
SKIP_KM = None                 # --skip: fixed km instead of min(SKIP_MAX_KM, SKIP_SHARE · route)


def route_ticks(a, b, dep):
    (la1, lo1), (la2, lo2) = AIRPORTS[a], AIRPORTS[b]
    total = geo.haversine_km(la1, lo1, la2, lo2)
    step = SPEED_KMH * TICK_MIN / 60
    skip = SKIP_KM if SKIP_KM is not None else min(SKIP_MAX_KM, SKIP_SHARE * total)
    s = skip
    out = []
    while s <= total - skip:
        lat, lon = geo.gc_interpolate(la1, lo1, la2, lo2, s / total)
        track = geo.bearing_deg(lat, lon, la2, lo2)
        t = dep + datetime.timedelta(hours=s / SPEED_KMH)
        out.append((s, lat, lon, track, t))
        s += step
    return total, skip, out


def run(sg, name, when, every, lang, out_dir):
    a, b = name.split("-")
    dep = datetime.datetime.fromisoformat(when)
    total, skip, ticks = route_ticks(a, b, dep)
    lines = [f"# {a}→{b} great circle {total:.0f} km, departure {when} UTC, cruise {ALT_M:.0f} m, "
             f"{SPEED_KMH:.0f} km/h, ticks {len(ticks)} × {TICK_MIN:g} min "
             f"(first/last {skip:.0f} km skipped); labels: {lang}", ""]
    nm = lambda i: sg.label(i, lang)  # noqa: E731
    tracker = UnderTracker(sg)
    suppressed = 0
    side_sum = {"left": 0.0, "right": 0.0}
    per_obj = {"left": collections.defaultdict(lambda: [0.0, 0, None]),
               "right": collections.defaultdict(lambda: [0.0, 0, None])}
    perf_now, perf_soon, n_pts, n_objs = [], [], [], []
    prev_country = None
    rng = min(horizon_km(ALT_M), HAZE_KM)
    for k, (s, lat, lon, track, t) in enumerate(ticks):
        t0 = time.perf_counter()
        pts = sg.candidates(lat, lon, rng + 30)
        raw_under = sg.under(lat, lon)
        under = tracker.update(lat, lon, raw_under)
        uset = {i for i, _ in under}
        raw_country = next((i for i, c in raw_under if c == T_COUNTRY), None)
        vis = visible_now(sg, lat, lon, ALT_M, track, t, "any", points=pts, under=uset)
        perf_now.append(time.perf_counter() - t0)
        n_pts.append(len(pts))
        n_objs.append(len({p[2] for p in pts}))
        top = top_per_side(vis)
        for sd in ("left", "right"):
            for v in top[sd]:
                side_sum[sd] += v["score"]
                po = per_obj[sd][v["obj"]]
                po[0] += v["score"]
                po[1] += 1
                po[2] = po[2] or (t - dep)
        country = next((i for i, c in under if c == T_COUNTRY), None)
        crossing = country != prev_country and k > 0
        raw_flip = raw_country != country
        suppressed += raw_flip
        if k % every == 0 or crossing or raw_flip:
            t1 = time.perf_counter()
            sn = soon(sg, lat, lon, ALT_M, track, SPEED_KMH, t, "any", now=vis)
            perf_soon.append(time.perf_counter() - t1)
            u = " / ".join(nm(i) for i, c in sorted(under, key=lambda x: x[1]) if c in (T_COUNTRY, T_REGION)) or \
                " / ".join(nm(i) for i, c in under) or "—"
            extra = [nm(i) for i, c in under if c not in (T_COUNTRY, T_REGION)]
            if extra and any(c in (T_COUNTRY, T_REGION) for _, c in under):
                u += " (" + ", ".join(extra) + ")"
            mins = (t - dep).total_seconds() / 60
            rawtxt = ""
            if raw_flip:
                rawtxt = "   (raw: " + (" / ".join(nm(i) for i, c in raw_under if c in (T_COUNTRY, T_REGION))
                                         or " / ".join(nm(i) for i, c in raw_under) or "—") + ")"
            lines.append(f"{int(mins // 60)}:{int(mins % 60):02d} {lat:6.2f},{lon:7.2f} "
                         f"hdg {track:3.0f}  under: {u}" + ("   ← border" if crossing else "") + rawtxt)
            for sd in ("left", "right"):
                now_s = ", ".join(f"{nm(v['obj'])} ({TYPE_KEYS[sg.objects[v['obj']][0]]}, "
                                  f"{v['clock']}h {v['dist_km']:.0f}km)" for v in top[sd]) or "—"
                soon_s = ", ".join(f"{nm(v['obj'])} {v['minutes']}′" for v in sn[sd][:3]) or "—"
                lines.append(f"      {sd[0].upper()} now: {now_s}")
                lines.append(f"        soon: {soon_s}")
        prev_country = country
    lines += ["", f"Under us: {suppressed} ticks where the raw country differed from the stable one "
                  f"(hysteresis held it)", f"Which side: left {side_sum['left']:.0f}, right {side_sum['right']:.0f} "
              f"(sum of top-5 scores over {len(ticks)} ticks)"]
    for sd in ("left", "right"):
        best = sorted(per_obj[sd].items(), key=lambda x: -x[1][0])[:10]
        lines.append(f"  {sd}: " + ", ".join(
            f"{nm(i)} ({TYPE_KEYS[sg.objects[i][0]]}, {v[1]} min)" for i, v in best))
    ms = lambda xs: f"median {1000 * statistics.median(xs):.1f} ms, max {1000 * max(xs):.1f} ms" if xs else "-"  # noqa: E731
    lines += ["", f"Perf: candidate points per tick median {statistics.median(n_pts):.0f}, "
              f"max {max(n_pts)}; candidate objects median {statistics.median(n_objs):.0f}, "
              f"max {max(n_objs)}; now: {ms(perf_now)}; soon (30 projections): {ms(perf_soon)}"]
    text = "\n".join(lines) + "\n"
    fn = os.path.join(out_dir, f"sim-{name}-{when[:10]}-{when[11:13]}"
                            f"{'' if SKIP_KM is None else f'-skip{SKIP_KM:g}'}.txt")
    with open(fn, "w") as f:
        f.write(text)
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "raw", "out"))
    ap.add_argument("--lang", default="en")
    ap.add_argument("--route")
    ap.add_argument("--time")
    ap.add_argument("--every", type=int)
    ap.add_argument("--skip", type=float, help="km skipped after departure / before arrival")
    a = ap.parse_args()
    global SKIP_KM
    if a.skip is not None:
        SKIP_KM = a.skip
    t0 = time.time()
    sg = Sights(a.out, langs=(a.lang,))
    print(f"loaded in {time.time() - t0:.1f} s; densest grid cell: "
          f"{max(sg.grid[i + 1] - sg.grid[i] for i in range(len(sg.grid) - 1))} points")
    runs = [(a.route, a.time, a.every or 5)] if a.route else RUNS
    for name, when, every in runs:
        print(run(sg, name, when, a.every or every, a.lang, a.out))


if __name__ == "__main__":
    main()
