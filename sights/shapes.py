"""Outlines of the sights objects for the object card's small map -> sights-shapes.bin
(FORMAT.md "Shapes file"). Used by convert.py. Standard library only.

The base file keeps what the visibility model needs (sampled points, coarse "under us" polygons).
This file keeps what a picture needs: the real Natural Earth shape of every object that has one,
simplified for the size it is drawn at. The card shows the whole object, so the tolerance is a
fixed part of the card, not a fixed number of km: Boracay and Russia get the same detail on screen.

- `collect` gives each object its parts: (kind, [(lon, lat)]) with outer rings, each followed by
  its holes, or open lines. Shapes cut at the antimeridian are put together again (longitudes then
  run past 180).
- `finer_shapes` swaps the rough hand-drawn outline of an island or an archipelago for its coast.
- `find_shapes` looks for the shape of Wikidata-only islands, lakes and glaciers in the layers
  that carry no names (land, minor islands, unnamed lakes): the polygon under the point, if its
  area agrees with the item's.
- `shapes_bytes` / `Shapes` write and read the file.
"""
import bisect
import collections
import math
import os
import struct
import zlib

import geo

MAGIC = b"SKYO"
VERSION = 1
HEADER = struct.Struct(">4sHHIIIIIIII")   # 40 bytes
HEADER_BYTES = 40
DIR = struct.Struct(">IiiiiI")            # object, frame latMin lonMin latMax lonMax (1e-5°), offset
UNIT_DEG = 1e-5                           # vertices are in UNIT_DEG · 2^unitExp

LINE, OUTER, HOLE = 0, 1, 2
SEAM_NEAR = 0.03               # °: a cut edge this close to the antimeridian lies on it

# The card's map, dp, without the padding round the object, and the allowed deviation on it.
CARD_W, CARD_H = 312.0, 152.0
TOLERANCE_DP = 0.5
SMALL_PART_DP = 1.5            # smaller rings and lines are left out ...
DOT_SPACING_DP = 4.0           # ... except scattered small islands: one per this distance stays
MERC_MAX_LAT = 85.0

# Frame of a country, region or archipelago: its main part, not Guiana and Reunion with France.
FRAME_TYPES = {"country", "region", "island_group"}
MARINE = {"ocean", "sea", "bay", "strait"}
FRAME_GAP = 0.5                # a part joins when it lies within this share of the frame's size
FRAME_MIN_SHARE = 0.5          # a scattered state (Kiribati): less than this inside, show it all

# finer_shapes: the hand-drawn outlines of islands, archipelagos and ice caps in the regions layer
# give way to the coastline (ice) inside them, when that is about the same area.
REGIONS = "ne_10m_geography_regions_polys"
FINER_LAYERS = {"island": ["ne_10m_land", "ne_10m_minor_islands"],
                "island_group": ["ne_10m_land", "ne_10m_minor_islands"],
                "glacier": ["ne_10m_glaciated_areas"]}
FINER_RATIO = {"island": (0.5, 1.6), "glacier": (0.5, 1.6), "island_group": (0.02, 1.6)}

# find_shapes: area of the polygon against the item's own area.
AREA_RATIO = (0.4, 2.5)
NO_AREA_MAX_KM2 = 5000.0       # item without an area: only a polygon up to this size
NEAR_KM = 2.0                  # the item's point may lie this far off the shore (area known)
FIND_LAYERS = {
    "island": ["ne_10m_land", "ne_10m_minor_islands"],
    "lake": ["ne_10m_lakes", "ne_10m_lakes_europe", "ne_10m_lakes_north_america",
             "ne_10m_lakes_australia"],
    "glacier": ["ne_10m_glaciated_areas"],
}
FIND_LAYERS["reservoir"] = FIND_LAYERS["lake"]
FIND_LAYERS["salt_lake"] = FIND_LAYERS["lake"] + ["ne_10m_playas"]


# ---- the plane of the card (Web Mercator, degrees) ------------------------------------------
def merc_y(lat):
    lat = max(-MERC_MAX_LAT, min(MERC_MAX_LAT, lat))
    return math.degrees(math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


def bbox(paths):
    xs = [p[0] for r in paths for p in r]
    ys = [p[1] for r in paths for p in r]
    return min(xs), min(ys), max(xs), max(ys)


def dp_degrees(box):
    """Mercator degrees per dp when lon/lat [box] is fitted into the card."""
    w, h = box[2] - box[0], merc_y(box[3]) - merc_y(box[1])
    return max(w / CARD_W, h / CARD_H, 1e-7)


def signed_area(ring):
    """Twice the signed area in degrees: negative = clockwise (a shapefile outer ring)."""
    s = 0.0
    for i in range(len(ring)):
        s += ring[i - 1][0] * ring[i][1] - ring[i][0] * ring[i - 1][1]
    return s


def simplify(path, tol, closed):
    """Douglas-Peucker in the Mercator plane; an open list of the kept (lon, lat)."""
    pts = [p for i, p in enumerate(path) if i == 0 or p != path[i - 1]]
    if closed and len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    n = len(pts)
    if n <= (3 if closed else 2):
        return pts
    xy = [(p[0], merc_y(p[1])) for p in pts]
    if closed:
        far = max(range(n), key=lambda i: (xy[i][0] - xy[0][0]) ** 2 + (xy[i][1] - xy[0][1]) ** 2)
        xy.append(xy[0])
        stack = [(0, far), (far, n)]
    else:
        stack = [(0, n - 1)]
    keep = bytearray(n + 1)
    for a, b in stack:
        keep[a] = keep[b] = 1
    tol2 = tol * tol
    while stack:
        a, b = stack.pop()
        ax, ay = xy[a]
        dx, dy = xy[b][0] - ax, xy[b][1] - ay
        l2 = dx * dx + dy * dy
        best, bi = tol2, -1
        for i in range(a + 1, b):
            px, py = xy[i][0] - ax, xy[i][1] - ay
            t = max(0.0, min(1.0, (px * dx + py * dy) / l2)) if l2 else 0.0
            d2 = (px - t * dx) ** 2 + (py - t * dy) ** 2
            if d2 > best:
                best, bi = d2, i
        if bi >= 0:
            keep[bi] = 1
            stack += [(a, bi), (bi, b)]
    return [pts[i] for i in range(n) if keep[i]]


# ---- putting shapes together ----------------------------------------------------------------
def unwrap(paths):
    """Longitudes of a shape cut at ±180° made continuous (going past 180) when that is narrower;
    (paths, whether anything moved)."""
    spans = sorted((min(p[0] for p in r), max(p[0] for p in r)) for r in paths)
    lo, hi = spans[0][0], max(s[1] for s in spans)
    gap, cut, reach = 360.0 - (hi - lo), None, spans[0][1]
    for a, b in spans[1:]:
        if a - reach > gap:
            gap, cut = a - reach, a
        reach = max(reach, b)
    if cut is None:
        return paths, False
    return [r if min(p[0] for p in r) >= cut else [(x + 360.0, y) for x, y in r] for r in paths], True


def _to_seam(ring, seam):
    """Edges that run along the meridian [seam] at the ring's end, up to SEAM_NEAR off it, moved
    onto it: Natural Earth cuts some hand-drawn regions (the Aleutians) at 179.99°."""
    west = sum(p[0] for p in ring) < seam * len(ring)
    end = max(p[0] for p in ring) if west else min(p[0] for p in ring)
    off = abs(end - seam)
    if not 0 < off <= SEAM_NEAR:
        return ring
    move = set()
    for p, q in zip(ring, ring[1:] + ring[:1]):
        if abs(p[0] - end) <= 1e-3 and abs(q[0] - end) <= 1e-3 and abs(p[1] - q[1]) >= 10 * off:
            move |= {p, q}
    return [(seam, p[1]) if p in move else p for p in ring]


def stitch(rings, seam=180.0, eps=2e-4, match=0.02):
    """Joins rings cut along the meridian [seam]: the edges on it go, the open ends meet their
    counterparts across: at latitudes within [match]°, or, where the two halves were drawn apart
    (Queen Maud Mountains), when the edges on both sides overlap by half of the shorter one. A
    ring without a counterpart stays as it is."""
    def on(p):
        return abs(p[0] - seam) < eps
    out, chains = [], []      # chain: (points, numbers of the rings, cut before its start, after its end)
    for no, ring in enumerate(rings):
        r = _to_seam(ring[:-1] if ring[0] == ring[-1] else list(ring), seam)
        n = len(r)
        cut = [i for i in range(n) if on(r[i]) and on(r[(i + 1) % n])]
        if not cut:
            out.append(ring)
            continue
        west = sum(p[0] for p in r) < seam * n
        mine = []
        for i, j in zip(cut, cut[1:] + cut[:1]):
            chain = [r[(i + 1 + m) % n] for m in range((j - i - 1) % n + 1)]
            if not all(on(p) for p in chain):
                mine.append(chain)
        for k, chain in enumerate(mine):        # the seam runs from one chain's end to the next's start
            before, after = (tuple(sorted((a[-1][1], b[0][1]))) for a, b in (
                (mine[k - 1], chain), (chain, mine[(k + 1) % len(mine)])))
            chains.append((chain, {no}, (west, *before), (west, *after)))

    def across(a, b):
        return a[0] != b[0] and min(a[2], b[2]) - max(a[1], b[1]) >= 0.5 * min(a[2] - a[1], b[2] - b[1]) > 0
    alone, joined = set(), []
    while chains:
        c, src, start, stop = chains.pop()
        while True:
            end = c[-1][1]
            ends = [(abs(c[0][1] - end), -1, start)] + \
                [(abs(d[0][0][1] - end), k, d[2]) for k, d in enumerate(chains)]
            off, k, _ = min((e for e in ends if e[0] <= match or across(stop, e[2])), default=(0, None, 0))
            if k is None:
                alone |= src
                break
            if k < 0:
                # ends that do not meet are joined straight, not by a step along the seam
                joined.append((c[1:] if off > 0.02 and len(c) > 3 else c, src))
                break
            d, more, _, stop = chains.pop(k)
            c, src = c + d[1:], src | more
    # a ring with an end that found nothing: it and everything joined to it go back
    changed = True
    while changed:
        bad = [j for j in joined if j[1] & alone]
        changed = bool(bad)
        for j in bad:
            joined.remove(j)
            alone |= j[1]
    return out + [rings[i] for i in sorted(alone)] + [c for c, _ in joined]


def dissolve(rings):
    """Joins rings that share edges (the North and South Pacific along the equator)."""
    def key(p):
        return round(p[0], 4), round(p[1], 4)
    edges, at = [], {}
    for no, ring in enumerate(rings):
        r = [p for i, p in enumerate(ring) if key(p) != key(ring[i - 1])]
        for i in range(len(r)):
            at[(key(r[i - 1]), key(r[i]))] = no
            edges.append((r[i - 1], r[i], no))
    shared = [no for a, b, no in edges if at.get((key(b), key(a)), no) != no]
    if not shared:
        return rings
    shared = set(shared)
    todo = {}
    for a, b, no in edges:
        if no in shared and at.get((key(b), key(a)), no) == no:
            todo.setdefault(key(a), []).append((a, b))
    out = [r for no, r in enumerate(rings) if no not in shared]
    while todo:
        start = next(iter(todo))
        path, k = [], start
        while k in todo:
            a, b = todo[k].pop()
            if not todo[k]:
                del todo[k]
            path.append(a)
            k = key(b)
            if k == start:
                break
        if k != start:                          # does not close: leave the shape alone
            return rings
        if len(path) >= 3:
            out.append(path)
    return out


def _inside_share(ring, outer, k=12):
    pts = ring[::max(1, len(ring) // k)]
    return sum(geo.point_in_rings(x, y, [outer]) for x, y in pts) / len(pts)


def _overlaps(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def area_parts(rings, marine=False):
    """Outer rings, largest first, each followed by its holes. A ring that repeats another one
    (the same lake in two layers) is dropped. [marine]: the two sides of the date line and of the
    equator are cut at slightly different places there."""
    rings = [r for r in rings if len(r) >= 3]
    if not rings:
        return []
    rings, moved = unwrap(rings)
    if marine:
        rings = dissolve(rings)
    if moved:
        rings = stitch(rings, match=1.1 if marine else 0.02)
    outers = [r for r in rings if signed_area(r) < 0]
    holes = [r for r in rings if signed_area(r) > 0]
    if not outers:
        outers, holes = holes, []
    outers.sort(key=lambda r: (-geo.ring_area_km2(r), r[0]))
    holes.sort(key=lambda r: (-geo.ring_area_km2(r), r[0]))
    hb = [bbox([h]) for h in holes]
    kept = []                                   # (ring, box, holes)
    for r in outers:
        box = bbox([r])
        dup = False
        for q, qb, qh in kept:
            if _overlaps(box, qb) and _inside_share(r, q) >= 0.5 and \
                    not any(_inside_share(r, h) >= 0.5 for h in qh):
                dup = True
                break
        if dup:
            continue
        mine = [h for h, b in zip(holes, hb) if _overlaps(box, b) and _inside_share(h, r) >= 0.5]
        kept.append((r, box, mine))
    out, used = [], set()
    for r, _, mine in reversed(kept):           # the smallest outer takes the hole
        own = [h for h in mine if id(h) not in used]
        used.update(id(h) for h in own)
        out.append([(OUTER, r)] + [(HOLE, h) for h in own])
    return [p for group in reversed(out) for p in group]


def line_parts(parts, near_deg):
    """Lines joined at common ends, longest first; a line that runs along an already kept one
    (the same river in the world and a regional layer) is dropped."""
    parts, _ = unwrap([p for p in parts if len(p) >= 2])
    uniq, seen = [], set()
    for p in sorted(parts, key=lambda p: (-geo.path_length_km(p), p[0])):
        k = min(tuple(p), tuple(reversed(p)))
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    cells = collections.defaultdict(list)       # near_deg cells -> segments of kept lines
    kept = []

    def near(x, y):
        for sx in (-1, 0, 1):
            for sy in (-1, 0, 1):
                for x1, y1, x2, y2 in cells.get((math.floor(x / near_deg) + sx, math.floor(y / near_deg) + sy), ()):
                    dx, dy = x2 - x1, y2 - y1
                    l2 = dx * dx + dy * dy
                    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / l2)) if l2 else 0.0
                    if (x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2 <= near_deg * near_deg:
                        return True
        return False
    for p in uniq:
        inner = p[1:-1] or [((p[0][0] + p[1][0]) / 2, (p[0][1] + p[1][1]) / 2)]
        if kept and sum(near(x, y) for x, y in inner) >= 0.9 * len(inner):
            continue
        kept.append(p)
        for (x1, y1), (x2, y2) in zip(p, p[1:]):
            m = max(1, math.ceil(max(abs(x2 - x1), abs(y2 - y1)) / near_deg))
            for c in {(math.floor((x1 + (x2 - x1) * i / m) / near_deg), math.floor((y1 + (y2 - y1) * i / m) / near_deg)) for i in range(m + 1)}:
                cells[c].append((x1, y1, x2, y2))

    def key(p):
        return round(p[0], 4), round(p[1], 4)
    ends = collections.defaultdict(list)
    for i, p in enumerate(kept):
        ends[key(p[0])].append(i)
        ends[key(p[-1])].append(i)
    done, out = set(), []
    for i in range(len(kept)):
        if i in done:
            continue
        done.add(i)
        chain = list(kept[i])
        for _ in (0, 1):                        # forwards, then backwards; not past a fork
            while True:
                at = ends[key(chain[-1])]
                nxt = [k for k in at if k not in done]
                if len(at) != 2 or not nxt:
                    break
                q = kept[nxt[0]]
                done.add(nxt[0])
                chain += (q if key(q[0]) == key(chain[-1]) else q[::-1])[1:]
            chain.reverse()
        out.append(chain)
    out.sort(key=lambda p: (-geo.path_length_km(p), p[0]))
    return [(LINE, p) for p in out]


def frame_of(parts, main_only):
    """lon/lat box the card shows: everything, or with [main_only] its main part."""
    paths = [p for k, p in parts if k != HOLE]
    if not main_only or len(paths) == 1:
        return bbox(paths)
    areas = [geo.ring_area_km2(p) for p in paths]
    boxes = [bbox([p]) for p in paths]

    def m(b):
        return b[0], merc_y(b[1]), b[2], merc_y(b[3])
    box, inside, todo, grew = boxes[0], areas[0], list(range(1, len(paths))), True
    while grew:
        grew, rest = False, []
        for k in todo:
            f, g = m(box), m(boxes[k])
            gap = max(g[0] - f[2], f[0] - g[2], g[1] - f[3], f[1] - g[3])
            if gap <= FRAME_GAP * max(f[2] - f[0], f[3] - f[1]):
                b = boxes[k]
                box = (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
                inside, grew = inside + areas[k], True
            else:
                rest.append(k)
        todo = rest
    return box if inside >= FRAME_MIN_SHARE * sum(areas) else bbox(paths)


def collect(o):
    """(parts, frame) of an object at full detail, None if it has no shape."""
    if "parts" in o.extra:
        paths, _ = unwrap([p for p in o.extra["parts"] if len(p) >= 2])
        if not paths:
            return None
        parts = line_parts(paths, max(2 * TOLERANCE_DP * dp_degrees(bbox(paths)), 0.004))
    else:
        parts = area_parts(o.extra.get("shape") or o.extra.get("rings") or o.rings or [], o.key in MARINE)
    if not parts:
        return None
    return parts, frame_of(parts, o.key in FRAME_TYPES)


def reduce(parts, frame):
    """The parts at the card's detail."""
    dp = dp_degrees(frame)
    tol, small = TOLERANCE_DP * dp, SMALL_PART_DP * dp
    out, dots, skip = [], set(), False
    for n, (kind, path) in enumerate(parts):
        if kind == HOLE and skip:
            continue
        b = bbox([path])
        size = max(b[2] - b[0], merc_y(b[3]) - merc_y(b[1]))
        tiny = size < small and n > 0
        if kind != HOLE:
            skip = False
        if tiny:
            if kind != OUTER:
                continue
            skip = True
            c = (math.floor(b[0] / (DOT_SPACING_DP * dp)), math.floor(merc_y(b[1]) / (DOT_SPACING_DP * dp)))
            if c in dots:
                continue
            dots.add(c)
        s = simplify(path, tol, kind != LINE)
        if kind != LINE and len(s) < 3:
            if kind == HOLE:
                continue
            s = [(b[0], b[1]), (b[0], b[3]), (b[2], b[3]), (b[2], b[1])]     # a dot: its box
        out.append((kind, s))
    return out, tol


# ---- shapes for Wikidata-only objects -------------------------------------------------------
class Polygons:
    """Outer rings (with their holes) of a layer, cut ones joined, found by box."""

    def __init__(self, layer):
        self.layer, self.cache = layer, {}

    def get(self, name):
        if name not in self.cache:
            polys, cut = [], []
            for rec, g in self.layer(name):
                if g is None or g[0] != "polygon":
                    continue
                rings = [r for r in g[1] if len(r) >= 3]
                holes = [r for r in rings if signed_area(r) > 0]
                for r in rings:
                    if signed_area(r) >= 0:
                        continue
                    if max(p[0] for p in r) - min(p[0] for p in r) > 359:      # Antarctica
                        polys.append((bbox([r]), r, holes))
                    elif max(p[0] for p in r) > 179.999:
                        cut.append(r)
                    elif min(p[0] for p in r) < -179.999:
                        cut.append([(x + 360.0, y) for x, y in r])
                    else:
                        polys.append((bbox([r]), r, holes))
            polys += [(bbox([r]), r, []) for r in (stitch(cut) if cut else [])]
            polys.sort(key=lambda p: p[0])
            self.cache[name] = polys
        return self.cache[name]

    def near(self, name, box):
        """(number, box, ring, holes, shift) of the polygons whose box meets [box]; the ring's
        longitudes are [shift] degrees more than the box's."""
        for k, (b, r, holes) in enumerate(self.get(name)):
            for shift in (0.0, 360.0):
                if b[0] <= box[2] + shift and box[0] + shift <= b[2] and b[1] <= box[3] and box[1] <= b[3]:
                    yield k, b, r, holes, shift


def with_holes(ring, box, holes):
    return [ring] + [h for h in holes if _overlaps(bbox([h]), box) and _inside_share(h, ring) >= 0.5]


def _same_box(a, b, shift, share=0.6):
    """The boxes (a is [shift] degrees further east) overlap by [share] of their union."""
    w = min(a[2] - shift, b[2]) - max(a[0] - shift, b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return False
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h
    return w * h >= share * union


def _share_in(blob, ring, shift):
    pts = [p for q in blob for p in q[::max(1, len(q) // 40)]]
    return sum(geo.point_in_rings(x + shift, y, [ring]) for x, y in pts) / len(pts)


def finer_shapes(polygons, objects, stats):
    """Sets extra["shape"] of objects from the regions layer (FINER_LAYERS)."""
    found = collections.Counter()
    for o in objects:
        if o.src != REGIONS or o.key not in FINER_LAYERS or not o.extra.get("rings"):
            continue
        blob, _ = unwrap([r for r in o.extra["rings"] if len(r) >= 3])
        box = bbox(blob)
        size, shape = sum(geo.ring_area_km2(r) for r in blob), []
        total = 0.0
        for name in FINER_LAYERS[o.key]:
            for _, b, r, holes, shift in polygons.near(name, box):
                pts = r[::max(1, len(r) // 40)]
                hit = sum(any(geo.point_in_rings(x - shift, y, [q]) for q in blob) for x, y in pts)
                # the rough line runs on either side of the coast: the same box counts too
                if hit >= 0.5 * len(pts) or _same_box(b, box, shift) or \
                        (o.key != "island_group" and _share_in(blob, r, shift) >= 0.4):
                    shape += with_holes(r, b, holes)
                    total += geo.ring_area_km2(r)
        lo, hi = FINER_RATIO[o.key]
        if shape and lo * size <= total <= hi * size:
            o.extra["shape"] = shape
            found[o.key] += 1
    stats["shapes_finer"] = dict(found)


def find_shapes(polygons, objects, stats):
    """Sets extra["shape"] of point objects (FIND_LAYERS types) that lie on a nameless polygon.
    """
    used_boxes = {tuple(round(v, 3) for v in bbox([r])) for o in objects
                  for r in (o.extra.get("rings") or ()) if len(r) >= 3}
    claims = collections.defaultdict(list)
    for o in objects:
        if o.key not in FIND_LAYERS or len(o.points) != 1 or o.extra.get("rings"):
            continue
        lat, lon = o.points[0][0], o.points[0][1]
        want = o.value
        for name in FIND_LAYERS[o.key]:
            for k, b, r, holes, shift in polygons.near(name, (lon - 0.05, lat - 0.03, lon + 0.05, lat + 0.03)):
                if o.key != "island" and tuple(round(v, 3) for v in b) in used_boxes:
                    continue
                inside = geo.point_in_rings(lon + shift, lat, [r])
                area = geo.ring_area_km2(r)
                if want:
                    ratio = area / want
                    if not AREA_RATIO[0] <= ratio <= AREA_RATIO[1]:
                        continue
                    if not inside and min(_edge_km(lat, lon + shift, r)) > NEAR_KM:
                        continue
                    score = (abs(math.log(ratio)) + (0 if inside else 1), )
                elif inside and area <= NO_AREA_MAX_KM2:
                    score = (5.0,)
                else:
                    continue
                claims[(name, k)].append((score, o.qid or "", o, with_holes(r, b, holes)))
    found, taken = collections.Counter(), {}
    for key in sorted(claims):                  # one polygon, one object
        score, _, o, shape = min(claims[key], key=lambda c: c[:2])
        if id(o) not in taken or score < taken[id(o)]:
            found[o.key] += id(o) not in taken
            taken[id(o)] = score
            o.extra["shape"] = shape
    stats["shapes_found_by_position"] = dict(found)


def _edge_km(lat, lon, ring):
    kx = geo.KM_PER_DEG * math.cos(math.radians(lat))
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        ax, ay, bx, by = (x1 - lon) * kx, (y1 - lat) * geo.KM_PER_DEG, (x2 - lon) * kx, (y2 - lat) * geo.KM_PER_DEG
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, -(ax * dx + ay * dy) / l2)) if l2 else 0.0
        yield math.hypot(ax + t * dx, ay + t * dy)


# ---- file -----------------------------------------------------------------------------------
def shapes_bytes(objects, base, created):
    """(file, info) for the objects in base-file order; [base] is the raw base file it belongs to."""
    dirs, data, per_type, n_parts, n_vert = [], bytearray(), {}, 0, 0
    for idx, o in enumerate(objects):
        t = per_type.setdefault(o.key, {"line": 0, "area": 0, "point": 0})
        full = collect(o)
        if full is None:
            t["point"] += 1
            continue
        parts, tol = reduce(*full)
        t["line" if parts[0][0] == LINE else "area"] += 1
        # the unit is at most a third of the tolerance: rounding stays below it
        exp = max(0, min(20, math.floor(math.log2(max(tol / 3 / UNIT_DEG, 1)))))
        unit = UNIT_DEG * (1 << exp)
        coded = []
        for kind, path in parts:
            q = []
            for x, y in path:
                v = (round(x / unit), round(y / unit))
                if not q or v != q[-1]:
                    q.append(v)
            if kind != LINE and len(q) > 1 and q[0] == q[-1]:
                q.pop()
            if len(q) < (2 if kind == LINE else 3):
                if kind != OUTER:
                    continue
                x, y = q[0]
                q = [(x, y), (x, y + 1), (x + 1, y + 1), (x + 1, y)]
            coded.append((kind, q))
        off = len(data)
        data.append(exp)
        geo.put_varint(data, len(coded))
        px = py = 0
        for kind, q in coded:
            geo.put_varint(data, len(q) << 2 | kind)
            for x, y in q:
                geo.put_varint(data, geo.zigzag(x - px))
                geo.put_varint(data, geo.zigzag(y - py))
                px, py = x, y
            n_vert += len(q)
        n_parts += len(coded)
        x0, y0, x1, y1 = full[1]
        dirs.append(DIR.pack(idx, *(round(v * 1e5) for v in (y0, x0, y1, x1)), off))
    o_dir, o_data = HEADER_BYTES, HEADER_BYTES + DIR.size * len(dirs)
    hdr = HEADER.pack(MAGIC, VERSION, DIR.size, created, len(objects), zlib.crc32(base), len(dirs),
                      o_dir, o_data, len(data), 0)
    info = {"shapes": len(dirs), "parts": n_parts, "vertices": n_vert, "per_type": per_type}
    return hdr + b"".join(dirs) + bytes(data), info


class Shapes:
    """Reference reader."""

    def __init__(self, raw, base=None):
        if len(raw) < HEADER_BYTES:
            raise ValueError("shapes: shorter than the header")
        magic, ver, rec, self.created, self.objects, self.base_crc, self.count, o_dir, o_data, n, _ = \
            HEADER.unpack_from(raw)
        if magic != MAGIC or ver != VERSION or rec != DIR.size:
            raise ValueError("shapes: not a shapes file of version 1")
        if o_dir != HEADER_BYTES or o_data != o_dir + rec * self.count or o_data + n != len(raw):
            raise ValueError("shapes: size mismatch")
        if base is not None and (zlib.crc32(base) != self.base_crc):
            raise ValueError("shapes: belongs to another base file")
        self.raw, self.o_data = raw, o_data
        self.dir = [DIR.unpack_from(raw, o_dir + rec * k) for k in range(self.count)]
        self.index = [d[0] for d in self.dir]
        if any(a >= b for a, b in zip(self.index, self.index[1:])) or (self.index and self.index[-1] >= self.objects):
            raise ValueError("shapes: directory out of order")

    def get(self, obj):
        """{"frame": (latMin, lonMin, latMax, lonMax), "parts": [(kind, [(lon, lat)])]} or None."""
        k = bisect.bisect_left(self.index, obj)
        if k == self.count or self.index[k] != obj:
            return None
        d = self.dir[k]
        off = self.o_data + d[5]
        unit = UNIT_DEG * (1 << self.raw[off])
        n, off = geo.get_varint(self.raw, off + 1)
        parts, x, y = [], 0, 0
        for _ in range(n):
            h, off = geo.get_varint(self.raw, off)
            path = []
            for _ in range(h >> 2):
                u, off = geo.get_varint(self.raw, off)
                v, off = geo.get_varint(self.raw, off)
                x += geo.unzigzag(u)
                y += geo.unzigzag(v)
                path.append((x * unit, y * unit))
            parts.append((h & 3, path))
        return {"frame": tuple(v / 1e5 for v in d[1:5]), "parts": parts}
