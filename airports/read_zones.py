#!/usr/bin/env python3
"""Reference reader of the two files; the Kotlin reader (android/core/sights) mirrors it.

    python3 -I read_zones.py OUT 52.31 4.76       # the zone at a point
    python3 -I read_zones.py OUT EHAM             # the zone of an airport
"""
import bisect
import gzip
import math
import os
import struct
import sys

MAGIC = b"SKYZ"
FORMAT = 1


def nautical(lon):
    """At sea outside every zone: 15 degrees wide, the middle one centred on Greenwich."""
    h = math.floor((lon + 7.5) / 15)
    return "Etc/GMT" if h == 0 else f"Etc/GMT{-h:+d}"


class ZoneMap:
    def __init__(self, raw):
        magic, version, self.n, zones, runs = raw[:4], *struct.unpack_from("<BBHI", raw, 4)
        if magic != MAGIC or version != FORMAT or not self.n:
            raise ValueError("not a zone map of this format")
        self.width, self.height = 360 * self.n, 180 * self.n
        at = 12
        self.zones = []
        for _ in range(zones):
            pair = []
            for _ in range(2):
                pair.append(raw[at + 1:at + 1 + raw[at]].decode("ascii"))
                at += 1 + raw[at]
            self.zones.append(tuple(pair))
        counts = struct.unpack_from(f"<{self.height}H", raw, at)
        at += 2 * self.height
        if sum(counts) != runs or min(counts) < 1:
            raise ValueError("bad row lengths")
        values = struct.unpack_from(f"<{runs}H", raw, at)
        at += 2 * runs
        if max(values) > zones:
            raise ValueError("bad zone number")
        coded = runs - self.height
        if len(raw) != at + 2 * coded:
            raise ValueError("bad length")
        self.values, self.ends = [], []
        prev_v, prev_e = (), []
        k = v0 = 0
        for count in counts:
            v = values[v0:v0 + count]
            v0 += count
            ends = []
            start = j = 0
            for i in range(count - 1):
                while j < len(prev_e) and prev_e[j] <= start:
                    j += 1
                d = raw[at + k] << 8 | raw[at + coded + k]
                k += 1
                at_border = next((prev_e[q] for q in range(j, len(prev_e) - 1) if prev_v[q] == v[i] and prev_v[q + 1] == v[i + 1]), start)
                end = at_border + (-(d + 1) // 2 if d & 1 else d // 2)
                if not start < end < self.width:
                    raise ValueError("bad border")
                ends.append(end)
                start = end
            ends.append(self.width)
            self.values.append(v)
            self.ends.append(ends)
            prev_v, prev_e = v, ends

    @classmethod
    def open(cls, path):
        with gzip.open(path) as f:
            return cls(f.read())

    def number(self, lat, lon):
        """0 = outside every zone, else index in [zones] + 1."""
        r = min(max(int(math.floor((lat + 90) * self.n)), 0), self.height - 1)
        c = min(max(int(math.floor(((lon + 180) % 360) * self.n)), 0), self.width - 1)
        return self.values[r][bisect.bisect_right(self.ends[r], c)]

    def at(self, lat, lon):
        """The id at a point: a zone, or the nautical one at sea."""
        v = self.number(lat, lon)
        return self.zones[v - 1][0] if v else nautical((lon + 180) % 360 - 180)


def read_airports(path):
    """{ident: (zone, substitute)}"""
    out = {}
    with open(path, encoding="ascii") as f:
        for line in f:
            zone, substitute, idents = line.rstrip("\n").split("\t")
            for i in idents.split(" "):
                if i in out:
                    raise ValueError(f"{i} twice")
                out[i] = (zone, substitute)
    return out


if __name__ == "__main__":
    if len(sys.argv) == 4:
        print(ZoneMap.open(os.path.join(sys.argv[1], "zone-map.skyz")).at(float(sys.argv[2]), float(sys.argv[3])))
    elif len(sys.argv) == 3:
        print(*read_airports(os.path.join(sys.argv[1], "airport-zones.tsv"))[sys.argv[2]])
    else:
        sys.exit(__doc__)
