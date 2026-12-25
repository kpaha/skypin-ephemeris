"""Geometry helpers for the sights converter and the reference reader. Standard library only.

- Natural Earth readers: shapefile .shp geometry and .dbf attributes straight from the zip.
- Spherical helpers: distance, bearing, destination, great-circle interpolation.
- Polygon/line measures on the sphere (sinusoidal projection, equal-area), point sampling
  of contours, interior grids (scanline, even-odd over all rings) and lines,
  Douglas-Peucker simplification, varint coding for the polygons section.
"""
import array
import math
import struct
import sys
import zipfile

R_KM = 6371.0088            # mean Earth radius
KM_PER_DEG = math.pi * R_KM / 180.0


# ---- Natural Earth (shapefile in a zip) ------------------------------------------------------
def read_dbf(data):
    """dBASE III table -> (field names lower-case, list of dict records). Deleted rows skipped."""
    n, hlen, rlen = struct.unpack("<IHH", data[4:12])
    fields, off = [], 32
    while data[off] != 0x0D:
        name = data[off:off + 11].split(b"\0")[0].decode("ascii")
        fields.append((name.lower(), data[off + 16]))
        off += 32
    recs = []
    for i in range(n):
        r = data[hlen + i * rlen: hlen + (i + 1) * rlen]
        pos, rec = 1, {}
        for name, ln in fields:
            rec[name] = r[pos:pos + ln].decode("utf-8", "replace").strip(" \x00")
            pos += ln
        rec["_deleted"] = r[:1] == b"*"
        recs.append(rec)
    return [f[0] for f in fields], recs


def read_shp(data):
    """ESRI .shp -> list (one per record, in file order) of geometries:
    None (null shape), ("point", lon, lat), ("line", [parts]), ("polygon", [rings]);
    a part/ring is a list of (lon, lat). Z/M values are ignored."""
    out = []
    off = 100
    end = struct.unpack(">i", data[24:28])[0] * 2
    big = sys.byteorder == "big"
    while off + 8 <= end:
        _, clen = struct.unpack(">ii", data[off:off + 8])
        rec = data[off + 8: off + 8 + clen * 2]
        off += 8 + clen * 2
        st = struct.unpack("<i", rec[:4])[0]
        if st == 0:
            out.append(None)
        elif st in (1, 11, 21):
            x, y = struct.unpack("<dd", rec[4:20])
            out.append(("point", x, y))
        elif st in (3, 5, 13, 15, 23, 25):
            nparts, npts = struct.unpack("<ii", rec[36:44])
            parts = list(struct.unpack(f"<{nparts}i", rec[44:44 + 4 * nparts])) + [npts]
            a = array.array("d")
            p0 = 44 + 4 * nparts
            a.frombytes(rec[p0:p0 + 16 * npts])
            if big:
                a.byteswap()
            pts = list(zip(a[0::2], a[1::2]))
            geo = [pts[parts[i]:parts[i + 1]] for i in range(nparts)]
            out.append(("polygon" if st in (5, 15, 25) else "line", geo))
        elif st in (8, 18, 28):           # multipoint: keep as list of points
            npts = struct.unpack("<i", rec[36:40])[0]
            a = array.array("d")
            a.frombytes(rec[40:40 + 16 * npts])
            if big:
                a.byteswap()
            out.append(("multipoint", list(zip(a[0::2], a[1::2]))))
        else:
            raise ValueError(f"unsupported shape type {st}")
    return out


def read_layer(zip_path):
    """(fields, [(record, geometry)]) of the single layer in a Natural Earth zip."""
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        shp = next(n for n in names if n.endswith(".shp"))
        dbf = next(n for n in names if n.endswith(".dbf"))
        fields, recs = read_dbf(zf.read(dbf))
        geoms = read_shp(zf.read(shp))
    if len(geoms) != len(recs):
        raise ValueError(f"{zip_path}: {len(geoms)} shapes vs {len(recs)} records")
    return fields, [(r, g) for r, g in zip(recs, geoms) if not r["_deleted"]]


# ---- sphere ----------------------------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_KM * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360.0


def destination(lat, lon, bearing, dist_km):
    d = dist_km / R_KM
    b = math.radians(bearing)
    p1 = math.radians(lat)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = math.radians(lon) + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                                        math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0


def gc_interpolate(lat1, lon1, lat2, lon2, f):
    """Point at fraction f along the great circle from 1 to 2."""
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    d = haversine_km(lat1, lon1, lat2, lon2) / R_KM
    if d == 0:
        return lat1, lon1
    a = math.sin((1 - f) * d) / math.sin(d)
    b = math.sin(f * d) / math.sin(d)
    x = a * math.cos(p1) * math.cos(l1) + b * math.cos(p2) * math.cos(l2)
    y = a * math.cos(p1) * math.sin(l1) + b * math.cos(p2) * math.sin(l2)
    z = a * math.sin(p1) + b * math.sin(p2)
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


# ---- planar measures (sinusoidal projection around the ring's own meridian) -----------------
def _proj(ring, lon0):
    out = []
    for lon, lat in ring:
        dl = lon - lon0
        if dl > 180:
            dl -= 360
        elif dl < -180:
            dl += 360
        out.append((dl * KM_PER_DEG * math.cos(math.radians(lat)), lat * KM_PER_DEG))
    return out


def ring_area_km2(ring):
    """Absolute area of one ring, km² (sinusoidal projection is equal-area)."""
    if len(ring) < 3:
        return 0.0
    lon0 = sum(p[0] for p in ring) / len(ring)
    pts = _proj(ring, lon0)
    s = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i - 1]
        x2, y2 = pts[i]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def polygon_area_km2(rings):
    """Area with even-odd semantics approximated as: outer rings minus holes. Shapefile outer
    rings are clockwise, holes counter-clockwise; we use orientation to sign them."""
    total = 0.0
    for ring in rings:
        if len(ring) < 3:
            continue
        lon0 = sum(p[0] for p in ring) / len(ring)
        pts = _proj(ring, lon0)
        s = 0.0
        for i in range(len(pts)):
            x1, y1 = pts[i - 1]
            x2, y2 = pts[i]
            s += x1 * y2 - x2 * y1
        total += -s / 2.0          # clockwise (outer) -> positive
    return abs(total)


def seg_km(lon1, lat1, lon2, lat2):
    """Short-segment distance (equirectangular), km."""
    dl = lon2 - lon1
    if dl > 180:
        dl -= 360
    elif dl < -180:
        dl += 360
    x = dl * math.cos(math.radians((lat1 + lat2) / 2))
    return KM_PER_DEG * math.hypot(x, lat2 - lat1)


def path_length_km(path):
    return sum(seg_km(*path[i - 1], *path[i]) for i in range(1, len(path)))


# ---- sampling -------------------------------------------------------------------------------
def sample_path(path, step_km, closed=False, phase=0.5):
    """Points every step_km along a polyline (or ring). The first point sits at phase*step from
    the start, so a short path still yields its middle point. Returns [(lon, lat)]."""
    pts = list(path) + ([path[0]] if closed and path and path[0] != path[-1] else [])
    if len(pts) == 1:
        return [pts[0]]
    total = path_length_km(pts)
    if total == 0:
        return [pts[0]]
    if total < step_km:
        targets = [total / 2]
    else:
        n = int(total / step_km)
        lead = (total - n * step_km) / 2 if not closed else 0
        targets = [lead + (i + phase) * step_km for i in range(n)]
        targets = [t for t in targets if t <= total]
    out = []
    acc = 0.0
    ti = 0
    for i in range(1, len(pts)):
        (x1, y1), (x2, y2) = pts[i - 1], pts[i]
        L = seg_km(x1, y1, x2, y2)
        while ti < len(targets) and targets[ti] <= acc + L:
            f = (targets[ti] - acc) / L if L else 0
            dx = x2 - x1
            if dx > 180:
                dx -= 360
            elif dx < -180:
                dx += 360
            lon = x1 + dx * f
            lon = (lon + 540) % 360 - 180
            out.append((lon, y1 + (y2 - y1) * f))
            ti += 1
        acc += L
    return out


def interior_grid(rings, step_km, lat_offset=0.5):
    """Grid points inside the polygon (even-odd over all rings) at step_km spacing: rows every
    step_km of latitude, along each row every step_km of longitude (scaled by cos(lat)). Rows sit
    at half-step offsets so a polygon narrower than a step still gets its middle row. Rings that
    cross the antimeridian are not expected (Natural Earth splits them)."""
    lats = [p[1] for r in rings for p in r]
    if not lats:
        return []
    lat_min, lat_max = min(lats), max(lats)
    dlat = step_km / KM_PER_DEG
    edges = []
    for r in rings:
        for i in range(len(r)):
            (x1, y1), (x2, y2) = r[i - 1], r[i]
            if y1 != y2:
                edges.append((x1, y1, x2, y2) if y1 < y2 else (x2, y2, x1, y1))
    edges.sort(key=lambda e: e[1])
    out = []
    lat = lat_min + dlat * lat_offset
    if lat > lat_max:
        lat = (lat_min + lat_max) / 2
    while lat <= lat_max:
        xs = []
        for e in edges:
            if e[1] > lat:
                break
            if e[1] <= lat < e[3]:
                xs.append(e[0] + (lat - e[1]) * (e[2] - e[0]) / (e[3] - e[1]))
        xs.sort()
        coslat = max(0.01, math.cos(math.radians(lat)))
        dlon = step_km / (KM_PER_DEG * coslat)
        for k in range(0, len(xs) - 1, 2):
            a, b = xs[k], xs[k + 1]
            # global lon lattice so neighbouring intervals/rows line up
            x = math.ceil((a / dlon) - 0.5) * dlon + dlon * 0.5
            if x > b and b - a > 0:
                out.append(((a + b) / 2, lat))       # interval narrower than a step: its middle
                continue
            while x <= b:
                out.append((x, lat))
                x += dlon
        lat += dlat
    return out


def point_in_rings(lon, lat, rings):
    """Even-odd point-in-polygon over all rings."""
    inside = False
    for r in rings:
        n = len(r)
        j = n - 1
        for i in range(n):
            xi, yi = r[i]
            xj, yj = r[j]
            if (yi > lat) != (yj > lat):
                if lon < xi + (lat - yi) * (xj - xi) / (yj - yi):
                    inside = not inside
            j = i
    return inside


def centroid(rings):
    """Area-weighted centroid of the largest ring (good enough for a label point); falls back to
    the vertex mean."""
    best = max(rings, key=lambda r: ring_area_km2(r)) if rings else []
    if len(best) < 3:
        pts = [p for r in rings for p in r]
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    a = cx = cy = 0.0
    for i in range(len(best)):
        x1, y1 = best[i - 1]
        x2, y2 = best[i]
        c = x1 * y2 - x2 * y1
        a += c
        cx += (x1 + x2) * c
        cy += (y1 + y2) * c
    if abs(a) < 1e-12:
        return best[0]
    return cx / (3 * a), cy / (3 * a)


# ---- simplification -------------------------------------------------------------------------
def simplify(path, tol_km, closed=True):
    """Douglas-Peucker in a local equirectangular plane (km). Closed rings keep >= 4 points
    (first == last not required on input; output is open, i.e. without the repeated vertex)."""
    pts = list(path)
    if closed and len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    n = len(pts)
    if n <= (3 if closed else 2):
        return pts
    lat0 = sum(p[1] for p in pts) / n
    c = math.cos(math.radians(lat0)) * KM_PER_DEG
    xy = [(p[0] * c, p[1] * KM_PER_DEG) for p in pts]
    keep = bytearray(n)
    if closed:
        # split the ring at the vertex farthest from the first one
        far = max(range(n), key=lambda i: (xy[i][0] - xy[0][0]) ** 2 + (xy[i][1] - xy[0][1]) ** 2)
        segs = [(0, far), (far, n)]
        xy.append(xy[0])
        keep = bytearray(n + 1)
        keep[0] = keep[far] = keep[n] = 1
    else:
        segs = [(0, n - 1)]
        keep[0] = keep[n - 1] = 1
    tol2 = tol_km * tol_km
    stack = segs
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        ax, ay = xy[a]
        bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            if L2 == 0:
                d2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = ((px - ax) * dx + (py - ay) * dy) / L2
                t = 0 if t < 0 else 1 if t > 1 else t
                d2 = (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2
            if d2 > best:
                best, bi = d2, i
        if best > tol2:
            keep[bi] = 1
            stack.append((a, bi))
            stack.append((bi, b))
    out = [pts[i] for i in range(n) if keep[i]]
    return out


# ---- varint ---------------------------------------------------------------------------------
def zigzag(v):
    return (v << 1) ^ (v >> 63)


def unzigzag(u):
    return (u >> 1) ^ -(u & 1)


def put_varint(buf, u):
    while u >= 0x80:
        buf.append((u & 0x7F) | 0x80)
        u >>= 7
    buf.append(u)


def get_varint(data, off):
    shift = u = 0
    while True:
        b = data[off]
        off += 1
        u |= (b & 0x7F) << shift
        if b < 0x80:
            return u, off
        shift += 7
