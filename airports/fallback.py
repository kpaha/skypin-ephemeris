"""Substitute ids for phones whose own time zone data is older than a zone.

The app asks the phone's tz database for the rules of an id. An id that entered the tz database after
the oldest supported Android (8.0, tzdata 2017b) may be unknown there, so such a zone carries a second
id which every phone knows. `established.txt` lists the ids that need no substitute.
"""
import datetime
import math
import os
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))

# New names of old zones: the old name has the same history on an old phone.
RENAMED = {
    "America/Nuuk": "America/Godthab",
    "Europe/Kyiv": "Europe/Kiev",
    "Pacific/Kanton": "Pacific/Enderbury",
}
YEARS = 3


def established():
    with open(os.path.join(HERE, "established.txt"), encoding="ascii") as f:
        return {s.strip() for s in f if s.strip() and not s.startswith("#")}


def offsets(tzid, first_year):
    """The zone's UTC offsets at every noon UTC of [YEARS] years: equal for zones with the same clocks."""
    tz = zoneinfo.ZoneInfo(tzid)
    day = datetime.datetime(first_year, 1, 1, 12, tzinfo=datetime.timezone.utc)
    return tuple(int((day + datetime.timedelta(d)).astimezone(tz).utcoffset().total_seconds())
                 for d in range(365 * YEARS))


def _km(a, b):
    (lon1, lat1), (lon2, lat2) = [(math.radians(x), math.radians(y)) for x, y in (a, b)]
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(min(1.0, math.sqrt(h)))


def substitutes(points, first_year, known=None):
    """{id: substitute or ""} for the ids of [points] ({id: (lon, lat) inside it, degrees}).

    A renamed zone gets its old name; another new one the closest established zone with the same clocks
    in [YEARS] years from [first_year]; "" when there is none.
    """
    known = established() if known is None else known
    out = {}
    for tzid in points:
        if tzid in known:
            out[tzid] = ""
        elif tzid in RENAMED:
            out[tzid] = RENAMED[tzid]
        else:
            mine = offsets(tzid, first_year)
            same = [t for t in points if t in known and offsets(t, first_year) == mine]
            out[tzid] = min(same, key=lambda t: (_km(points[tzid], points[t]), t), default="")
    return out
