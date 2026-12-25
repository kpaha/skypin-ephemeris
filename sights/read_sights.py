#!/usr/bin/env python3
"""Reference reader and visibility model for SkyPin sights files (FORMAT.md).

This file is the reference for the Kotlin core (core/sights): the reader, the visibility model of
android/PLAN.md §19 and the ranking. Python 3 standard library only.

    read_sights.py OUT_DIR --info
    read_sights.py OUT_DIR --object N [--lang ru]
    read_sights.py OUT_DIR --at LAT LON [--alt 10500] [--track 270] [--speed 850]
                   [--time 2026-06-15T10:00] [--side any|left|right] [--lang en]
"""
import argparse
import datetime
import gzip
import math
import os
import struct
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geo  # noqa: E402

HEADER = struct.Struct(">4sHHHHIIIIIIIIII")
HEADER_BYTES = 64
OBJECT = struct.Struct(">BBBBBBHH")
POINT = struct.Struct(">HHI")                   # lat, lon offsets in the cell (1/65536°), obj << 8 | kind
POINT_FRAC = 65536.0
POLY_DIR = struct.Struct(">IiiiiI")
NAMES_HEADER = struct.Struct(">4sHHI8s")
GRID_CELLS = 180 * 360
POLY_QUANT = 1e-3

F_NIGHT, F_UNESCO, F_AREA, F_LINE, F_CAPITAL, F_POLYGON, F_UPRIGHT, F_APPROX = (1 << i for i in range(8))
K_SINGLE, K_CONTOUR, K_INTERIOR, K_LINE = 0, 1, 2, 3
K_ANCHOR = 0x80
F2_UNNAMED, F2_QID_APPROX = 1, 2
# type codes the reader needs to know (FORMAT.md); unknown codes are skipped
T_COUNTRY, T_REGION, T_OCEAN, T_SEA, T_BAY, T_STRAIT = 1, 2, 3, 4, 5, 6
T_CITY = 10
T_MOUNTAIN, T_VOLCANO = 20, 21
KNOWN_TYPES = {1, 2, 3, 4, 5, 6, 10, 20, 21, 22, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35,
               36, 37, 38, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49}
TYPE_KEYS = {1: "country", 2: "region", 3: "ocean", 4: "sea", 5: "bay", 6: "strait", 10: "city",
             20: "mountain", 21: "volcano", 22: "range", 24: "plateau", 25: "plain", 26: "valley",
             27: "canyon", 28: "desert", 29: "glacier", 30: "island", 31: "island_group",
             32: "peninsula", 33: "cape", 34: "lake", 35: "reservoir", 36: "salt_lake",
             37: "river", 38: "waterfall", 40: "dam", 41: "bridge", 42: "mine", 43: "crater",
             44: "national_park", 45: "heritage", 46: "region_natural", 47: "delta",
             48: "wetland", 49: "canal"}


def dec_value(v):
    if v == 0:
        return None
    m = 10 ** (((v & 0x7FFF) - 1) / 2048) - 1
    return -m if v & 0x8000 else m


def dec_radius(v):
    return 0.0 if v == 0 else 0.05 * 2 ** (v / 16)


class Sights:
    """Whole files in memory (the phone mmaps the decompressed files instead)."""

    def __init__(self, out_dir, langs=("en",)):
        with gzip.open(os.path.join(out_dir, "sights-base.bin.gz")) as f:
            self.data = f.read()
        (magic, self.version, ob, pb, self.flags, self.n_objects, self.n_points, self.o_objects,
         self.o_grid, self.o_points, self.o_poly, self.poly_bytes, self.created,
         self.n_poly, self.o_qids) = HEADER.unpack_from(self.data)
        if magic != b"SKYS" or self.version != 2 or ob != OBJECT.size or pb != POINT.size:
            raise ValueError("not a SkyPin sights base file v2")
        if self.o_poly + self.poly_bytes != self.o_qids or \
                self.o_qids + 4 * self.n_objects != len(self.data):
            raise ValueError("size mismatch")
        self.grid = struct.unpack_from(f">{GRID_CELLS + 1}I", self.data, self.o_grid)
        if self.grid[-1] != self.n_points:
            raise ValueError("grid index does not match point count")
        # objects decoded once (10 B each; the phone reads them in place)
        self.objects = [OBJECT.unpack_from(self.data, self.o_objects + i * OBJECT.size)
                        for i in range(self.n_objects)]
        n = struct.unpack_from(">I", self.data, self.o_poly)[0]
        self.poly_dir = [POLY_DIR.unpack_from(self.data, self.o_poly + 4 + i * POLY_DIR.size)
                         for i in range(n)]
        self.poly_data = self.o_poly + 4 + n * POLY_DIR.size
        self._rings = {}
        self.names = {}
        for lang in set(langs) | {"en"}:
            self.load_names(out_dir, lang)

    # ---- names ---------------------------------------------------------------------------
    def load_names(self, out_dir, lang):
        p = os.path.join(out_dir, f"names-{lang}.bin.gz")
        with gzip.open(p) as f:
            d = f.read()
        magic, ver, _, count, _ = NAMES_HEADER.unpack_from(d)
        if magic != b"SKYN" or ver != 2 or count != self.n_objects:
            raise ValueError(f"{p}: not a names file for this base")
        lens = struct.unpack_from(f">{count}H", d, NAMES_HEADER.size)
        offs = [0] * (count + 1)
        for i, n in enumerate(lens):
            offs[i + 1] = offs[i] + n
        blob = NAMES_HEADER.size + 2 * count
        if blob + offs[-1] != len(d):
            raise ValueError(f"{p}: size mismatch")
        self.names[lang] = (d, blob, offs)

    def name(self, i, lang="en"):
        """(label, description) with fallback to the English file (which already falls back to
        the local/international name). An object with flags2 & F2_UNNAMED has no name in any
        file: label "" — the app shows the type name ("Glacier") instead."""
        label = desc = ""
        if self.objects[i][5] & F2_UNNAMED:
            return "", ""
        for lg in ([lang, "en"] if lang != "en" else ["en"]):
            if lg not in self.names:
                continue
            d, blob, offs = self.names[lg]
            e = d[blob + offs[i]: blob + offs[i + 1]].decode("utf-8")
            lab, _, de = e.partition("\x1f")
            label = label or lab
            desc = desc or de
        return label, desc

    # ---- objects / points ----------------------------------------------------------------
    def label(self, i, lang="en"):
        """Display label: the name, or "<type>" for unnamed objects."""
        return self.name(i, lang)[0] or f"<{TYPE_KEYS.get(self.objects[i][0], '?')}>"

    def qid(self, i):
        """(Wikidata QID or None, approximate?) — approximate: matched by name / position."""
        q = struct.unpack_from(">I", self.data, self.o_qids + 4 * i)[0]
        return (f"Q{q}" if q else None), bool(self.objects[i][5] & F2_QID_APPROX)

    def obj(self, i):
        code, flags, prom, rad, step, flags2, v1, v2 = self.objects[i]
        q, approx = self.qid(i)
        return {"index": i, "code": code, "type": TYPE_KEYS.get(code, str(code)), "flags": flags,
                "flags2": flags2, "qid": q, "qid_approx": approx,
                "prominence": prom, "sitelinks": round(10 ** (prom / 64) - 1),
                "radius_km": dec_radius(rad), "step_km": step / 4, "value": dec_value(v1),
                "value2": dec_value(v2)}

    def cell_points(self, cell):
        a, b = self.grid[cell], self.grid[cell + 1]
        base = self.o_points
        lat0, lon0 = cell // 360 - 90, cell % 360 - 180
        for k in range(a, b):
            fl, fo, ok = POINT.unpack_from(self.data, base + 8 * k)
            yield lat0 + fl / POINT_FRAC, lon0 + fo / POINT_FRAC, ok >> 8, ok & 0xFF

    def cells_around(self, lat, lon, range_km):
        dlat = range_km / geo.KM_PER_DEG
        la0 = max(-90, math.floor(lat - dlat))
        la1 = min(89, math.floor(lat + dlat))
        cl = max(0.01, min(math.cos(math.radians(min(89.9, abs(lat) + dlat))), 1))
        dlon = range_km / (geo.KM_PER_DEG * cl)
        if dlon >= 180:
            lons = range(-180, 180)
        else:
            lons = [((x + 180) % 360) - 180 for x in range(math.floor(lon - dlon), math.floor(lon + dlon) + 1)]
        for r in range(la0, la1 + 1):
            for c in lons:
                yield (r + 90) * 360 + (c + 180)

    def candidates(self, lat, lon, range_km):
        out = []
        for c in self.cells_around(lat, lon, range_km):
            out.extend(self.cell_points(c))
        return out

    # ---- polygons ------------------------------------------------------------------------
    def rings(self, k):
        if k in self._rings:
            return self._rings[k]
        off = self.poly_data + self.poly_dir[k][5]
        n, off = geo.get_varint(self.data, off)
        rings = []
        x = y = 0
        for _ in range(n):
            m, off = geo.get_varint(self.data, off)
            r = []
            for _ in range(m):
                dx, off = geo.get_varint(self.data, off)
                dy, off = geo.get_varint(self.data, off)
                x += geo.unzigzag(dx)
                y += geo.unzigzag(dy)
                r.append((x * POLY_QUANT, y * POLY_QUANT))
            rings.append(r)
        self._rings[k] = rings
        return rings

    def poly_index(self, obj):
        """POLYGONS directory index of an object (None if it has no polygon)."""
        if not hasattr(self, "_poly_of"):
            self._poly_of = {d[0]: k for k, d in enumerate(self.poly_dir)}
        return self._poly_of.get(obj)

    def boundary_km(self, k, lat, lon, limit=1e9):
        """Distance (km) from the point to the nearest edge of polygon k; rings whose bounding
        box is further than limit are skipped (the result is then >= limit)."""
        kx = geo.KM_PER_DEG * math.cos(math.radians(lat))
        ky = geo.KM_PER_DEG
        best = limit
        for r in self.rings(k):
            xs = [(p[0] - lon) * kx for p in r]
            ys = [(p[1] - lat) * ky for p in r]
            if min(xs) > best or max(xs) < -best or min(ys) > best or max(ys) < -best:
                continue
            n = len(r)
            for i in range(n):
                x1, y1, x2, y2 = xs[i - 1], ys[i - 1], xs[i], ys[i]
                dx, dy = x2 - x1, y2 - y1
                L = dx * dx + dy * dy
                u = 0.0 if L == 0 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / L))
                d = math.hypot(x1 + u * dx, y1 + u * dy)
                if d < best:
                    best = d
        return best

    def under(self, lat, lon):
        """Objects whose polygon contains the point: [(object index, code)]."""
        la, lo = round(lat * 1e5), round(lon * 1e5)
        out = []
        for k, (obj, a, b, c, d, _) in enumerate(self.poly_dir):
            if a <= la <= c and b <= lo <= d and geo.point_in_rings(lon, lat, self.rings(k)):
                out.append((obj, self.objects[obj][0]))
        return out


# =============================================================================================
# visibility model (PLAN.md §19) — the reference for the Kotlin core
# =============================================================================================
HAZE_KM = 150.0                 # never further than this
WINDOW_REL = (30.0, 150.0)      # window sector, degrees off the track on the passenger's side
DEPRESSION = (2.0, 60.0)        # degrees below the local horizontal (curvature included)
MIN_ANGULAR_DEG = 0.3           # an object smaller than this is not listed
NIGHT_SUN_DEG = -6.0            # sun below this at the object: only night-visible objects
CENTRE_REL, CENTRE_DEP = 90.0, 15.0     # "centre of the window"
CENTRE_SIGMA_REL, CENTRE_SIGMA_DEP = 50.0, 20.0
TOP_NOW = TOP_SOON = 5
# Score weight per type: water bodies are big, flat and featureless from above; near a coast a
# sea would otherwise fill the list (North Sea, English Channel...) and push land objects out.
# 0.35 tuned on the stage-1 routes: a sea stays first only when it is right below the window and
# the land in view is far or small (Gulf of St Lawrence off Newfoundland, Bay of Fundy).
MARINE_WEIGHT = 0.35
TYPE_WEIGHT = {T_OCEAN: MARINE_WEIGHT, T_SEA: MARINE_WEIGHT, T_BAY: MARINE_WEIGHT,
               T_STRAIT: MARINE_WEIGHT}
# By day a city is a grey patch with little contrast: not listed when its nearest edge is further
# than this (km). At night (lights) the general haze limit applies.
CITY_DAY_REACH_KM = 100.0
SOON_MINUTES = range(1, 31)     # projection along the great circle, every minute up to 30 min
SOON_MIN_LEAD = 5               # "soon" lists things appearing in 5..30 min


def horizon_km(h_m):
    return math.sqrt(2 * geo.R_KM * max(h_m, 0) / 1000.0)


def depression_deg(d_km, h_m, target_m=0.0):
    """Angle below the observer's local horizontal to a target at surface distance d_km, the
    observer h_m and the target target_m above the sea (spherical Earth)."""
    th = d_km / geo.R_KM
    ro = geo.R_KM + h_m / 1000.0
    rt = geo.R_KM + target_m / 1000.0
    horiz = rt * math.sin(th)
    drop = ro - rt * math.cos(th)
    return math.degrees(math.atan2(drop, horiz))


def sun_elevation_deg(lat, lon, t):
    """Solar elevation (NOAA low-precision formulas, ±0.5°)."""
    doy = t.timetuple().tm_yday
    hour = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    eot = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    tst = hour * 60 + eot + 4 * lon
    ha = math.radians(tst / 4 - 180)
    la = math.radians(lat)
    cz = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1, min(1, cz))))


def clock(rel):
    """Relative bearing -> clock direction (12 = ahead, 3 = right, 9 = left)."""
    c = round(rel / 30) % 12
    return 12 if c == 0 else c


def side_of(rel):
    if WINDOW_REL[0] <= rel <= WINDOW_REL[1]:
        return "right"
    if 360 - WINDOW_REL[1] <= rel <= 360 - WINDOW_REL[0]:
        return "left"
    return None


def visible_now(s, lat, lon, alt_m, track, t, side="any", points=None, under=None):
    """Objects visible from the window now: list of dicts sorted by score (both sides when
    side == "any"). points: candidate points (from Sights.candidates) to reuse. Objects whose
    polygon is under the aircraft (seas, huge regions) are left to the "under us" line.

    Single points are disks of the object's radius: the part of the disk inside the window
    sector and the depression band is what is seen. Sampled objects (contour, interior, line
    points) are aggregated over their visible points, each point standing for half a step."""
    rng = min(horizon_km(alt_m), HAZE_KM)
    if points is None:
        points = s.candidates(lat, lon, rng + 30)
    if under is None:
        under = {i for i, _ in s.under(lat, lon)}
    sides = ("left", "right") if side == "any" else (side,)
    agg = {}
    out = []
    for plat, plon, oi, kind in points:
        code, flags, prom, rad, step, _, v1, _ = s.objects[oi]
        if code not in KNOWN_TYPES or oi in under:
            continue
        target_m = max(0.0, dec_value(v1) or 0.0) if code in (T_MOUNTAIN, T_VOLCANO) else 0.0
        reach = min(HAZE_KM, horizon_km(alt_m) + horizon_km(target_m))
        d = geo.haversine_km(lat, lon, plat, plon)
        rel = (geo.bearing_deg(lat, lon, plat, plon) - track) % 360
        if kind & 3 == K_SINGLE:
            r = dec_radius(rad)
            if d - r > reach:
                continue
            for sd in sides:
                v = _single(sd, d, r, rel, alt_m, target_m, reach, flags)
                if v is not None:
                    v.update(obj=oi, side=sd, pt=(plat, plon), n=1)
                    out.append(v)
            continue
        if d > reach or d < 0.05:
            continue
        sd = side_of(rel)
        if sd is None or sd not in sides:
            continue
        dep = depression_deg(d, alt_m, target_m)
        if not DEPRESSION[0] <= dep <= DEPRESSION[1]:
            continue
        a = agg.get((oi, sd))
        rr = rel if sd == "right" else 360 - rel      # mirror the left side onto 30..150
        if a is None:
            agg[(oi, sd)] = a = {"rmin": rr, "rmax": rr, "dmin": dep, "dmax": dep, "near": d,
                                 "near_dep": dep, "pt": (plat, plon), "n": 0}
        a["n"] += 1
        a["rmin"] = min(a["rmin"], rr)
        a["rmax"] = max(a["rmax"], rr)
        a["dmin"] = min(a["dmin"], dep)
        a["dmax"] = max(a["dmax"], dep)
        if d < a["near"]:
            a["near"], a["near_dep"], a["pt"] = d, dep, (plat, plon)
    for (oi, sd), a in agg.items():
        flags, step = s.objects[oi][1], s.objects[oi][4]
        fp = math.degrees(2 * math.atan2(step / 8.0, a["near"]))     # half a step each side
        fp_dep = fp if flags & F_UPRIGHT else fp * math.sin(math.radians(a["near_dep"]))
        out.append({"obj": oi, "side": sd, "ext_rel": min(120.0, a["rmax"] - a["rmin"] + fp),
                    "ext_dep": min(58.0, a["dmax"] - a["dmin"] + fp_dep),
                    "mid_rel": (a["rmin"] + a["rmax"]) / 2, "mid_dep": (a["dmin"] + a["dmax"]) / 2,
                    "near": a["near"], "pt": a["pt"], "n": a["n"]})
    res = []
    for v in out:
        oi, sd = v["obj"], v["side"]
        code, flags, prom = s.objects[oi][0], s.objects[oi][1], s.objects[oi][2]
        ang = math.sqrt(v["ext_rel"] * v["ext_dep"])
        if ang < MIN_ANGULAR_DEG:
            continue
        night = sun_elevation_deg(v["pt"][0], v["pt"][1], t) < NIGHT_SUN_DEG
        if night and not flags & F_NIGHT:
            continue
        if code == T_CITY and not night and v["near"] > CITY_DAY_REACH_KM:
            continue
        w = math.exp(-0.5 * (((v["mid_rel"] - CENTRE_REL) / CENTRE_SIGMA_REL) ** 2
                             + ((v["mid_dep"] - CENTRE_DEP) / CENTRE_SIGMA_DEP) ** 2))
        score = (0.5 + prom / 64.0) * math.sqrt(ang) * w * TYPE_WEIGHT.get(code, 1.0)
        rel_true = v["mid_rel"] if sd == "right" else 360 - v["mid_rel"]
        res.append({"obj": oi, "side": sd, "score": score, "angular_deg": ang,
                    "dist_km": v["near"], "clock": clock(rel_true), "rel": rel_true,
                    "points": v["n"], "night": night})
    res.sort(key=lambda x: -x["score"])
    # one entry per object and side (an object may have both single and sampled points)
    seen, uniq = set(), []
    for v in res:
        if (v["obj"], v["side"]) not in seen:
            seen.add((v["obj"], v["side"]))
            uniq.append(v)
    return uniq


def _single(sd, d, r, rel, alt_m, target_m, reach, flags):
    """Visible part of a disk of radius r (km) whose centre is d km away at relative bearing
    rel, seen from one side's window. Returns extents (mirrored onto 30..150°) or None."""
    if d > r:
        half = math.degrees(math.asin(min(1.0, r / d)))
        lo, hi = rel - half, rel + half
        near = d - r
    else:                       # the aircraft is above the object: it surrounds the window
        lo, hi = 0.0, 360.0
        near = 0.0
    a0, a1 = WINDOW_REL if sd == "right" else (360 - WINDOW_REL[1], 360 - WINDOW_REL[0])
    best = None
    for shift in (-360.0, 0.0, 360.0):
        x0, x1 = max(lo + shift, a0), min(hi + shift, a1)
        if x1 > x0 or (x1 == x0 and r == 0):
            best = (x0, x1)
            break
    if best is None:
        return None
    far = min(d + r, reach)
    near_c = max(near, 0.05)
    if near_c > far:
        return None
    dep_near = depression_deg(near_c, alt_m, target_m)
    dep_far = depression_deg(far, alt_m, target_m)
    if flags & F_UPRIGHT:       # a summit: seen at the depression of its centre, as tall as wide
        dep_c = depression_deg(max(d, 0.05), alt_m, target_m)
        if not DEPRESSION[0] <= dep_c <= DEPRESSION[1]:
            return None
        ext_dep = math.degrees(math.atan2(r / 2, max(d, 0.1)))
        mid_dep = dep_c
    else:
        hi_dep, lo_dep = min(DEPRESSION[1], dep_near), max(DEPRESSION[0], dep_far)
        if hi_dep < lo_dep:
            return None
        ext_dep = hi_dep - lo_dep
        mid_dep = (hi_dep + lo_dep) / 2
    x0, x1 = best
    if sd == "left":
        x0, x1 = 360 - x1, 360 - x0
    return {"ext_rel": min(120.0, x1 - x0), "ext_dep": min(58.0, ext_dep),
            "mid_rel": (x0 + x1) / 2, "mid_dep": mid_dep, "near": near}


# "Under us" hysteresis: along a coast or a border the raw point-in-polygon answer flips back and
# forth (bays, simplified edges). The shown set of polygons changes as a whole (country, region
# and sea switch together, no empty or double answer at a border) to the current raw set only
# when the change is clear: the raw answer has differed from the shown one without a break over
# UNDER_HOLD_KM of flight, or the aircraft is at least UNDER_MARGIN_KM from the edge of every
# polygon that enters or leaves. Independent of the
# tick rate (per second or per minute); the first fix is taken as is.
UNDER_MARGIN_KM = 5.0
UNDER_HOLD_KM = 25.0


class UnderTracker:
    def __init__(self, s, margin_km=UNDER_MARGIN_KM, hold_km=UNDER_HOLD_KM):
        self.s = s
        self.margin_km, self.hold_km = margin_km, hold_km
        self.shown = None          # {object index: type code}
        self.since = None          # odometer (km) when the raw answer started to differ
        self.odo = 0.0
        self.last = None

    def update(self, lat, lon, raw=None):
        """Feed a position; returns the stable "under us" list [(object index, code)]."""
        if self.last is not None:
            self.odo += geo.haversine_km(self.last[0], self.last[1], lat, lon)
        self.last = (lat, lon)
        raw = dict(self.s.under(lat, lon) if raw is None else raw)
        key = frozenset(raw)
        if self.shown is None or key == frozenset(self.shown):
            self.shown, self.since = raw, None
            return sorted(self.shown.items())
        if self.since is None:
            self.since = self.odo
        clear = self.odo - self.since >= self.hold_km
        if not clear:
            clear = True
            for obj in key ^ frozenset(self.shown):
                k = self.s.poly_index(obj)
                if k is not None and self.s.boundary_km(k, lat, lon, self.margin_km) < self.margin_km:
                    clear = False
                    break
        if clear:
            self.shown, self.since = raw, None
        return sorted(self.shown.items())


def top_per_side(vis, n=TOP_NOW):
    res = {"left": [], "right": []}
    for v in vis:
        if len(res[v["side"]]) < n:
            res[v["side"]].append(v)
    return res


def soon(s, lat, lon, alt_m, track, speed_kmh, t, side="any", now=None, minutes=SOON_MINUTES):
    """Objects not visible now that appear within the next minutes when flying on along the
    great circle: [{obj, side, minutes, score}] by score at first appearance, per side."""
    if now is None:
        now = visible_now(s, lat, lon, alt_m, track, t, side)
    seen = {(v["obj"], v["side"]) for v in now}
    under_now = {i for i, _ in s.under(lat, lon)}
    seen |= {(i, sd) for i in under_now for sd in ("left", "right")}
    rng = min(horizon_km(alt_m), HAZE_KM)
    # one candidate fetch for the whole corridor
    far = speed_kmh * max(minutes) / 60.0
    mlat, mlon = geo.destination(lat, lon, track, far / 2)
    pts = s.candidates(mlat, mlon, far / 2 + rng + 30)
    found = {}
    for m in minutes:
        dist = speed_kmh * m / 60.0
        plat, plon = geo.destination(lat, lon, track, dist)
        ptrack = (geo.bearing_deg(plat, plon, lat, lon) + 180) % 360
        tt = t + datetime.timedelta(minutes=m)
        near = [p for p in pts if abs(p[0] - plat) < 2.5 and
                geo.haversine_km(plat, plon, p[0], p[1]) <= rng + 5]
        for v in visible_now(s, plat, plon, alt_m, ptrack, tt, side, points=near):
            k = (v["obj"], v["side"])
            if k in seen or k in found:
                continue
            if m >= SOON_MIN_LEAD:
                found[k] = dict(v, minutes=m)
            else:
                seen.add(k)      # appears in < 5 min: about to be "now", not "soon"
    res = sorted(found.values(), key=lambda x: -x["score"])
    return top_per_side(res, TOP_SOON)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--info", action="store_true")
    ap.add_argument("--object", type=int)
    ap.add_argument("--at", nargs=2, type=float)
    ap.add_argument("--alt", type=float, default=10500)
    ap.add_argument("--track", type=float, default=0)
    ap.add_argument("--speed", type=float, default=850)
    ap.add_argument("--time", default="2026-06-15T10:00")
    ap.add_argument("--side", default="any")
    ap.add_argument("--lang", default="en")
    a = ap.parse_args()
    s = Sights(a.out, langs=(a.lang,))
    if a.info:
        print(f"objects {s.n_objects}, points {s.n_points}, polygons {len(s.poly_dir)}, "
              f"created {s.created}")
    if a.object is not None:
        print(s.obj(a.object), s.name(a.object, a.lang))
    if a.at:
        lat, lon = a.at
        t = datetime.datetime.fromisoformat(a.time)
        print("under:", [(TYPE_KEYS.get(c), s.name(i, a.lang)[0]) for i, c in s.under(lat, lon)])
        now = visible_now(s, lat, lon, a.alt, a.track, t, a.side)
        for sd, lst in top_per_side(now).items():
            for v in lst:
                print(f"now {sd:5} {s.name(v['obj'], a.lang)[0]:30} {s.obj(v['obj'])['type']:12} "
                      f"{v['clock']:2} o'clock {v['dist_km']:5.0f} km  {v['angular_deg']:5.1f}°  "
                      f"score {v['score']:.2f}")
        for sd, lst in soon(s, lat, lon, a.alt, a.track, a.speed, t, a.side, now).items():
            for v in lst:
                print(f"soon {sd:5} in {v['minutes']:2} min {s.name(v['obj'], a.lang)[0]:30} "
                      f"{s.obj(v['obj'])['type']}")


if __name__ == "__main__":
    main()
