"""Time zone polygons of timezone-boundary-builder: reader and exact point-in-polygon by scan lines.

Coordinates are integers, 1e-6 of a degree (all the source has), so the answers do not depend on
rounding. A whole feature (all its polygons, holes included) is one even-odd test: along a parallel
the borders of a zone are crossed at sorted longitudes, and the zone lies between every 1st and 2nd.
"""
import bisect
import json
import math
import zipfile
from array import array

U = 1_000_000                       # units per degree
MEMBER_LIMIT = 1_000_000_000        # a combined.json larger than this is not what we expect


class Zone:
    """One time zone: [tzid] and its closed rings, each a pair of int arrays (lon, lat)."""
    __slots__ = ("tzid", "rings", "box", "area")

    def __init__(self, tzid, rings):
        self.tzid = tzid
        self.rings = rings
        self.box = (min(min(x) for x, _ in rings), min(min(y) for _, y in rings),
                    max(max(x) for x, _ in rings), max(max(y) for _, y in rings))
        self.area = None            # of the grid cells, set by whoever needs it


def features(text):
    """The features of a FeatureCollection one by one: the whole file parsed at once needs gigabytes."""
    mark = '{"type":"Feature",'
    at = text.find(mark)
    if at < 0:
        raise ValueError("no features")
    while at >= 0:
        nxt = text.find(mark, at + 1)
        end = nxt if nxt >= 0 else text.rfind("]")
        yield json.loads(text[at:end].rstrip().rstrip(","))
        at = nxt


def zone_of(feature):
    g = feature["geometry"]
    polys = {"Polygon": lambda c: [c], "MultiPolygon": lambda c: c}[g["type"]](g["coordinates"])
    rings = []
    for poly in polys:
        for ring in poly:
            if len(ring) < 4 or ring[0] != ring[-1]:
                raise ValueError(f"{feature['properties']['tzid']}: open or empty ring")
            rings.append((array("i", [round(p[0] * U) for p in ring]),
                          array("i", [round(p[1] * U) for p in ring])))
    return Zone(feature["properties"]["tzid"], rings)


def load(path):
    """Zones of a release archive (read in place) or of a plain GeoJSON file, sorted by id."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            infos = [i for i in z.infolist() if i.filename.endswith("json")]
            if len(infos) != 1 or infos[0].file_size > MEMBER_LIMIT:
                raise ValueError(f"{path}: expected one GeoJSON file, found {[i.filename for i in infos]}")
            text = z.read(infos[0]).decode("utf-8")
    else:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    zones = [zone_of(f) for f in features(text)]
    zones.sort(key=lambda z: z.tzid)
    ids = [z.tzid for z in zones]
    if len(set(ids)) != len(ids):
        raise ValueError("repeated zone ids")
    return zones


def crossings(zone, lats):
    """{i: sorted longitudes (float) where the borders of [zone] cross the parallel lats[i]}; lats ascending.

    An edge covers its lower end and not its upper one, so a vertex exactly on a parallel counts once.
    """
    out = {}
    find = bisect.bisect_left
    if not lats or zone.box[3] < lats[0] or zone.box[1] > lats[-1]:
        return out
    for xs, ys in zone.rings:
        rows = [find(lats, y) for y in ys]
        prev = rows[0]
        for i in range(1, len(rows)):
            row = rows[i]
            if row != prev:
                x0, y0, x1, y1 = xs[i - 1], ys[i - 1], xs[i], ys[i]
                slope = (x1 - x0) / (y1 - y0)
                for r in range(min(prev, row), max(prev, row)):
                    out.setdefault(r, []).append(x0 + (lats[r] - y0) * slope)
                prev = row
    for v in out.values():
        v.sort()
    return out


def locate(zones, points):
    """For each (lon, lat) in units: the list of zones it lies in, as indexes into [zones], ascending."""
    order = sorted(range(len(points)), key=lambda i: points[i][1])
    lats = sorted({p[1] for p in points})
    first = {}
    for i in order:
        first.setdefault(points[i][1], []).append(i)
    found = [[] for _ in points]
    for n, z in enumerate(zones):
        for r, xs in crossings(z, lats).items():
            for i in first[lats[r]]:
                if bisect.bisect_right(xs, points[i][0]) & 1:
                    found[i].append(n)
    return found


AREA_STEP = U // 20                 # parallels every 0.05 degrees


def set_areas(zones):
    """Relative areas (degrees of longitude x cos latitude), enough to tell the larger of two zones."""
    lats = list(range(-90 * U + AREA_STEP // 2, 90 * U, AREA_STEP))
    for z in zones:
        z.area = sum(math.cos(math.radians(lats[r] / U)) * sum(b - a for a, b in zip(xs[::2], xs[1::2]))
                     for r, xs in crossings(z, lats).items())


def precedence(zones):
    """Where polygons overlap the zone with the larger area counts, an equal area by id.

    [i] of the answer: the rank of zones[i], the highest wins.
    """
    order = sorted(range(len(zones)), key=lambda i: (zones[i].area, zones[i].tzid))
    rank = [0] * len(zones)
    for r, i in enumerate(order):
        rank[i] = r
    return rank


def interior_point(zone):
    """A point (lon, lat) well inside the zone: the middle of its longest stretch on a few parallels
    through its tallest ring (small islands may lie far apart, with nothing between them)."""
    ys = max((y for _, y in zone.rings), key=lambda y: max(y) - min(y))
    lo, hi = min(ys), max(ys)
    lats = sorted({lo + (hi - lo) * k // 16 for k in range(1, 16)})
    best = None
    for r, xs in crossings(zone, lats).items():
        for a, b in zip(xs[::2], xs[1::2]):
            if best is None or b - a > best[0]:
                best = (b - a, round((a + b) / 2), lats[r])
    if best is None:
        raise ValueError(f"{zone.tzid}: no interior")
    return best[1], best[2]


def nearest(zones, lon, lat, limit_km):
    """(index, km) of the zone whose border is closest to the point, or None beyond [limit_km]."""
    ky = 111.195 / U
    kx = ky * max(math.cos(math.radians(lat / U)), 0.01)
    dy, dx = limit_km / ky, limit_km / kx
    best = None
    for n, z in enumerate(zones):
        if z.box[1] > lat + dy or z.box[3] < lat - dy:
            continue
        for shift in (0, 360 * U, -360 * U):        # across the antimeridian
            px = lon + shift
            if z.box[0] > px + dx or z.box[2] < px - dx:
                continue
            for xs, ys in z.rings:
                for i in range(1, len(xs)):
                    if (ys[i] > lat + dy and ys[i - 1] > lat + dy) or (ys[i] < lat - dy and ys[i - 1] < lat - dy):
                        continue
                    d = _segment_km((xs[i - 1] - px) * kx, (ys[i - 1] - lat) * ky, (xs[i] - px) * kx, (ys[i] - lat) * ky)
                    if d <= limit_km and (best is None or d < best[1]):
                        best = (n, d)
    return best


def _segment_km(ax, ay, bx, by):
    """Distance from the origin to a segment."""
    dx, dy = bx - ax, by - ay
    q = dx * dx + dy * dy
    t = 0.0 if q == 0 else min(1.0, max(0.0, -(ax * dx + ay * dy) / q))
    return math.hypot(ax + t * dx, ay + t * dy)
