"""Shared by the scripts here: callsigns, the airports the app knows, the VRS standing data, distances.

Python 3 standard library only. Everything read here is untrusted: it is parsed, never executed.
"""
import collections
import csv
import io
import math
import os
import re
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.normpath(os.path.join(HERE, "../../android"))
MAX_CSV = 50_000_000

CODE = re.compile(r"[A-Z]{3}")
NUMBER = re.compile(r"\d{1,4}|\d{1,3}[A-Z]|\d{1,2}[A-Z]{2}")
AIRPORT = re.compile(r"[A-Z][A-Z0-9]{3}")
IATA = re.compile(r"[A-Z][A-Z0-9]|[0-9][A-Z]")
CALLSIGN = re.compile(r"([A-Z]{2,3}|[A-Z][0-9]|[0-9][A-Z])(\d[A-Z0-9]*)")
US_REGISTRATION = re.compile(r"N[1-9]\d{0,4}[A-Z]{0,2}")


# ---- distances -------------------------------------------------------------------------------------

# Airlines that fly under the ticket codes of others: listed a second time under each of these. The app shows
# the airline that was seen flying the number most often first, so a wrong guess comes last.
SOLD_AS = {
    "EJU": ("U2",), "EZS": ("U2",),                                    # easyJet Europe, Switzerland
    "GAP": ("PR",),                                                    # PAL Express
    "KLC": ("KL",), "HOP": ("AF",), "CFE": ("BA",), "ANE": ("IB",), "IBS": ("IB",),
    "NSZ": ("DY",), "SDM": ("SU",),                                    # Norwegian Air Sweden, Rossiya
    "AKX": ("NH",), "SRQ": ("5J",),                                    # ANA Wings, Cebgo
    "JZA": ("AC",), "WEN": ("WS",), "QXE": ("AS",), "SLI": ("AM",), "ACN": ("AD",),
    "SKW": ("AA", "AS", "DL", "UA"), "RPA": ("AA", "DL", "UA"),        # SkyWest, Republic
    "ENY": ("AA",), "PDT": ("AA",), "JIA": ("AA",), "AWI": ("AA",),
    "ASH": ("UA",), "GJS": ("UA",), "UCA": ("UA",), "EDV": ("DL",),
    "TAM": ("LA",), "LPE": ("LA",), "LXP": ("LA",), "LNE": ("LA",), "ARE": ("LA",),      # LATAM
    "TAI": ("AV",), "LRC": ("AV",),                                    # Avianca
}


def km(lat1, lon1, lat2, lon2):
    p, q = math.radians(lat1), math.radians(lat2)
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742.02 * math.asin(min(1.0, math.sqrt(h)))


# ---- airports --------------------------------------------------------------------------------------

Airport = collections.namedtuple("Airport", "code lat lon elevation iata rank")   # rank 0 = best known


def default_airports():
    """airports.csv: a copy here, the one of airports/ in the mirror repository, or the app's."""
    for p in ("airports.csv", "../airports/airports.csv"):
        if os.path.exists(os.path.join(HERE, p)):
            return os.path.normpath(os.path.join(HERE, p))
    return os.path.join(APP, "core/data/src/main/assets/airports/airports.csv")


def default_zones():
    here = os.path.join(HERE, "airport-zones.tsv")      # flights.sh downloads the release "airports"
    return here if os.path.exists(here) else os.path.join(APP, "app/src/main/assets/zones/airport-zones.tsv")


def read_airports(path):
    """({code: Airport}, {code: ident}); the code is the app's rule: icao_code, else an ident of four letters.

    An airport without one (530 small fields) cannot be named in a route and is left out.
    """
    airports, idents = {}, {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            code = r["icao_code"] or (r["ident"] if re.fullmatch(r"[A-Z]{4}", r["ident"]) else "")
            if not AIRPORT.fullmatch(code) or code in airports and r["ident"] != code:
                continue
            rank = (r["type"] != "large_airport") + 2 * (r["scheduled_service"] != "yes")
            airports[code] = Airport(code, float(r["latitude_deg"]), float(r["longitude_deg"]),
                                     float(r["elevation_ft"] or 0), r["iata_code"], rank)
            idents[code] = r["ident"]
    return airports, idents


def read_zones(path, idents):
    """{airport code: zone id} from airport-zones.tsv (airports-mirror/FORMAT.md)."""
    by_ident = {}
    with open(path, encoding="ascii") as f:
        for line in f:
            zone, _, ids = line.rstrip("\n").split("\t")
            for i in ids.split(" "):
                by_ident[i] = zone
    return {code: by_ident[i] for code, i in idents.items() if i in by_ident}


# ---- callsigns -------------------------------------------------------------------------------------

Airline = collections.namedtuple("Airline", "icao iata name positioning charter")


def normalise(callsign, airlines, by_iata):
    """(ICAO code, number) as in routes/schema-01/README.md of the standing data, or None.

    None too for a code no airline has, for one that can only be a registration, and for an IATA code
    that several airlines share: a guess would put the flight into the wrong airline's file.
    """
    s = callsign.strip().upper()
    m = CALLSIGN.fullmatch(s)
    if not m:
        return None
    code, number = m.groups()
    if len(code) == 2:
        owners = by_iata.get(code, ())
        if len(owners) != 1 or US_REGISTRATION.fullmatch(s):
            return None
        code = owners[0]
    elif code not in airlines:
        return None
    number = number.lstrip("0")
    if not number[:1].isdigit():
        number = "0" + number
    return (code, number) if NUMBER.fullmatch(number) else None


def number_key(number):
    digits = re.match(r"\d+", number)[0]
    return int(digits), number[len(digits):]


# ---- the standing data -----------------------------------------------------------------------------

def standing_files(path, prefix):
    """(name, text) of the CSV files under prefix, from an unpacked copy or the .tar.gz of the repository."""
    if os.path.isdir(path):
        for folder, folders, files in os.walk(os.path.join(path, prefix)):
            folders.sort()
            for n in sorted(files):
                if n.endswith(".csv"):
                    with open(os.path.join(folder, n), encoding="utf-8-sig", newline="") as f:
                        yield n, f.read()
        return
    with tarfile.open(path, "r:gz") as t:       # read member by member, nothing is unpacked to disk
        for m in t:
            inside = m.name.split("/", 1)[-1]
            if m.isreg() and m.name.endswith(".csv") and inside.startswith(prefix + "/") and m.size < MAX_CSV:
                yield m.name.rsplit("/", 1)[-1], t.extractfile(m).read().decode("utf-8-sig")


def rows(text):
    return csv.DictReader(io.StringIO(text, newline=""))


def pattern(text):
    """(compiled or None, True if it says "every flight of this airline")."""
    if text == ".*":
        return None, True
    try:
        return (re.compile(text) if text else None), False
    except re.error:
        return None, False


def read_airlines(path):
    """({ICAO: Airline}, {IATA: [ICAO, ...]}) of the airlines with a three-letter code."""
    airlines, by_iata = {}, collections.defaultdict(list)
    for _, text in standing_files(path, "airlines/schema-01"):
        for r in rows(text):
            if CODE.fullmatch(r["ICAO"] or "") and r["Code"] == r["ICAO"]:
                iata = r["IATA"] if IATA.fullmatch(r["IATA"] or "") else ""
                airlines[r["ICAO"]] = Airline(r["ICAO"], iata, " ".join(r["Name"].split()),
                                              pattern(r["PositioningFlightPattern"]), pattern(r["CharterFlightPattern"]))
                if iata:
                    by_iata[iata].append(r["ICAO"])
    return airlines, dict(by_iata)


def read_routes(path, airlines, airports, count=None):
    """{ICAO: {number: (airport, ...)}}: the usable entries of the table; count gets why others are dropped."""
    count = collections.Counter() if count is None else count
    alias = aliases(path, airports)
    out = collections.defaultdict(dict)
    for _, text in standing_files(path, "routes/schema-01"):
        for r in rows(text):
            count["table"] += 1
            code, number = r["Code"], r["Number"]
            route = tuple(alias.get(a, a) for a in r["AirportCodes"].split("-"))
            if code not in airlines or not NUMBER.fullmatch(number):
                count["table: no such airline or number"] += 1
            elif len(route) < 2 or any(a == b for a, b in zip(route, route[1:])):
                count["table: same airport twice in a row"] += 1
            elif not all(a in airports for a in route):
                count["table: airport unknown to the app"] += 1
            elif is_positioning(airlines[code], number) or is_charter(airlines[code], number):
                count["table: positioning or charter number"] += 1
            else:
                out[code][number] = route
                count["table: used"] += 1
    return dict(out)


def is_positioning(airline, number):
    return bool(airline.positioning[0] and airline.positioning[0].search(number))


def is_charter(airline, number):
    return bool(airline.charter[0] and airline.charter[0].search(number))


def aliases(path, airports):
    """{code only the standing data uses: the app's code}: the same IATA code within 5 km (a renamed airport)."""
    by_iata = {a.iata: a for a in airports.values() if a.iata}
    out = {}
    for _, text in standing_files(path, "airports/schema-01"):
        for r in rows(text):
            a = by_iata.get(r["IATA"] or "")
            if a and r["Code"] not in airports:
                try:
                    if km(a.lat, a.lon, float(r["Latitude"]), float(r["Longitude"])) < 5:
                        out[r["Code"]] = a.code
                except ValueError:
                    pass
    return out


def plausible(a, b, minutes):
    """May a flight between two airports take so long? 1200 km/h over the ground is the fastest jet stream."""
    return km(a.lat, a.lon, b.lat, b.lon) / 20 - 5 <= minutes <= 1200
