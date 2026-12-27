#!/usr/bin/env python3
"""python3 -I test_flights.py — unit tests on invented traces, routes and day lists; no downloads needed."""
import collections
import contextlib
import datetime
import gzip
import io
import json
import os
import random
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build as B  # noqa: E402
import check_out  # noqa: E402
import common as C  # noqa: E402
import fetch  # noqa: E402
import make_golden  # noqa: E402
import observe as O  # noqa: E402
import read_flights as R  # noqa: E402

DAY = datetime.date(2026, 7, 1)         # a Wednesday
ZERO = (DAY - datetime.date(1970, 1, 1)).days * 1440
A = {a.code: a for a in (
    C.Airport("AAAA", 50.0, 0.0, 0, "AAA", 0), C.Airport("BBBB", 50.0, 10.0, 1000, "BBB", 0),
    C.Airport("CCCC", 50.0, 20.0, 0, "CCC", 0), C.Airport("DDDD", 0.0, 60.0, 0, "DDD", 0),
    C.Airport("MILB", 50.0, 10.15, 1000, "", 3))}
ZONES = {"AAAA": "Europe/London", "BBBB": "Europe/Berlin", "CCCC": "Europe/Warsaw", "DDDD": "Asia/Dubai", "MILB": "Europe/Berlin"}


def airline(icao, iata="", positioning="", charter=""):
    return C.Airline(icao, iata, icao + " Air", C.pattern(positioning), C.pattern(charter))


AIRLINES = {x.icao: x for x in (airline("XAA", "XA", "^9\\d\\d\\d$"), airline("XBB", "XS"), airline("XCC", "XS"), airline("XJJ", "XJ", "", ".*"))}
BY_IATA = {"XA": ["XAA"], "XS": ["XBB", "XCC"], "XJ": ["XJJ"], "N1": ["XAA"]}


def fly(a, b, start, callsign, minutes=60, ground=True, skip=lambda t: False, step=20):
    """Trace rows of a flight from a to b (degrees, feet) that takes off at `start` seconds."""
    (la, lo, ea), (lb, lob, eb) = a, b
    rows = []
    if ground:
        rows += [[start - s, la, lo, "ground", 10, 90, 0, None, {"flight": callsign}, "adsb_icao"] for s in (300, 60, 5)]
    for t in range(0, minutes * 60 + 1, step):
        x = t / (minutes * 60)
        alt = min(ea + t / 60 * 1800, eb + (minutes * 60 - t) / 60 * 1500, 35000)
        rows.append([start + t, la + (lb - la) * x, lo + (lob - lo) * x, round(alt), 400, 90, 0, None,
                     {"flight": callsign + " "} if t % 100 == 0 else None, "adsb_icao"])
    if ground:
        rows += [[start + minutes * 60 + s, lb, lob, "ground", 10, 90, 0, None, None, "adsb_icao"] for s in (5, 60, 300)]
    return [r for r in rows if not skip(r[0]) and 0 <= r[0] < 86400]


def spot(code):
    return A[code].lat, A[code].lon, A[code].elevation


def seen(rows, routes=None, **doc):
    count = collections.Counter()
    out = O.observe({"icao": "abc123", "r": "G-ABCD", "dbFlags": 0, "trace": rows, **doc}, O.Index(A), AIRLINES, BY_IATA, routes or {}, count)
    return out, count


class Callsigns(unittest.TestCase):
    def test_normalise(self):
        for given, want in {
                "XAA1200": ("XAA", "1200"), "XAA0001 ": ("XAA", "1"), "XAA0000": ("XAA", "0"), "XAA00AB": ("XAA", "0AB"),
                "XA1234": ("XAA", "1234"), "XAA8QA": ("XAA", "8QA"), "XAA12345": None, "XAA1ABC": None, "XAAB12": None,
                "XS12": None, "QQQ12": None, "": None, "XAA": None, "N123AB": None, "XAA12-": None}.items():
            self.assertEqual(C.normalise(given, AIRLINES, BY_IATA), want, given)

    def test_number_order(self):
        self.assertEqual(sorted(["10", "9", "9A", "100", "8QA", "8"], key=C.number_key), ["8", "8QA", "9", "9A", "10", "100"])


class Observe(unittest.TestCase):
    def test_flight(self):
        out, count = seen(fly(spot("AAAA"), spot("BBBB"), 36000, "XAA012"))
        self.assertEqual(out, [("XAA12", "AAAA", "BBBB", 600, 660, "", "")])
        self.assertNotIn("abc123", str(out) + str(count))

    def test_two_flights_with_a_stop(self):
        rows = fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12") + fly(spot("BBBB"), spot("CCCC"), 43200, "XAA13")
        self.assertEqual([r[:5] for r in seen(rows)[0]], [("XAA12", "AAAA", "BBBB", 600, 660), ("XAA13", "BBBB", "CCCC", 720, 780)])

    def test_stop_without_ground_positions(self):
        rows = fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12", ground=False) + fly(spot("BBBB"), spot("CCCC"), 43200, "XAA12", ground=False)
        self.assertEqual([r[1:5] for r in seen(rows)[0]], [("AAAA", "BBBB", 600, 660), ("BBBB", "CCCC", 720, 780)])

    def test_low_position_gives_the_time(self):
        rows = fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12", ground=False, skip=lambda t: t < 36100 or t > 39500)
        out = seen(rows)[0]
        self.assertEqual(out[0][1:3], ("AAAA", "BBBB"))
        self.assertLessEqual(abs(out[0][3] - 600), 1)
        self.assertLessEqual(abs(out[0][4] - 660), 3)

    def test_unknown_end(self):
        out, count = seen(fly(spot("AAAA"), spot("DDDD"), 36000, "XAA12", 400, skip=lambda t: t > 48000))
        self.assertEqual(out[0][:3] + out[0][5:6], ("XAA12", "AAAA", "", ""))
        self.assertRegex(out[0][6], r"^\d+\.\d,\d+\.\d$")
        self.assertEqual(count["flights: only departure"], 1)

    def test_lost_on_the_way_then_on_the_ground(self):
        out = seen(fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12", skip=lambda t: 37800 < t < 39900))[0]
        self.assertEqual((out[0][1], out[0][2], out[0][5]), ("AAAA", "BBBB", "t"))

    def test_midnight(self):
        out, count = seen(fly(spot("AAAA"), spot("BBBB"), 85000, "XAA12"))
        self.assertEqual((out[0][:3], count["flights: in the air at 24:00 UTC"]), (("XAA12", "AAAA", ""), 1))
        out, count = seen(fly(spot("AAAA"), spot("BBBB"), -1800, "XAA12"))
        self.assertEqual((out[0][:3], count["flights: in the air at 00:00 UTC"]), (("XAA12", "", "BBBB"), 1))

    def test_low_over_an_airport_in_descent_is_no_departure(self):
        rows = fly(spot("AAAA"), spot("CCCC"), 36000, "XAA12", ground=False, skip=lambda t: t < 39520)
        self.assertEqual([r for r in seen(rows + [[39640, 50.0, 19.99, 500, 100, 90, 0, None, None, "adsb_icao"]])[0] if r[1]], [])

    def test_air_base_next_door(self):
        index = O.Index(A)
        self.assertEqual(index.low(50.0, 10.13, 2000, True).code, "BBBB")
        self.assertEqual(index.low(50.0, 10.13, 2000, True, ("MILB",)).code, "MILB")
        self.assertEqual(index.ground(50.0, 10.15).code, "MILB")
        self.assertIsNone(index.low(50.0, 5.0, 2000, True))

    def test_left_out(self):
        good = fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12")
        self.assertEqual(seen(good, dbFlags=1)[0], [])
        self.assertEqual(seen(fly(spot("AAAA"), spot("BBBB"), 36000, "GABCD"))[0], [])
        self.assertEqual(seen(good, r="XAA-12")[0], [])
        self.assertEqual(seen(fly(spot("AAAA"), (50.0, 0.001, 0), 36000, "XAA12"))[1]["flights: back to the same airport"], 1)

    def test_noise(self):
        rows = fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12")
        i = len(rows) // 2
        rows.insert(i, [rows[i][0] - 1, -40.0, 100.0, 35000, 400, 90, 0, None, None, "adsb_icao"])      # a jump
        rows.insert(i, [rows[i][0] - 2, rows[i][1], rows[i][2], "ground", 0, 0, 0, None, None, "adsb_icao"])
        rows.insert(i, [rows[i][0] - 3, None, None, None, None, None, 0, None, None, "adsb_icao"])
        self.assertEqual([r[:5] for r in seen(rows)[0]], [("XAA12", "AAAA", "BBBB", 600, 660)])

    def test_archive(self):
        def pack(docs):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as t:
                for i, d in enumerate(docs):
                    data = gzip.compress(d if isinstance(d, bytes) else json.dumps(d).encode())
                    info = tarfile.TarInfo(f"./traces/{i:02x}/trace_full_{i:06x}.json")
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
            return buf.getvalue()
        start = ZERO * 60
        doc = {"icao": "abc123", "r": "G-ABCD", "timestamp": float(start), "trace": fly(spot("AAAA"), spot("BBBB"), 36000, "XAA12")}
        data = pack([doc, {**doc, "timestamp": start - 86400}, b'{"flight":"XAA12', b"{}", {**doc, "trace": [], "x": {"flight": "XAA1"}, "dbFlags": 1}])
        with tempfile.TemporaryDirectory() as tmp:
            for n, part in (("a", data[:5000]), ("b", data[5000:])):
                with open(os.path.join(tmp, n), "wb") as f:
                    f.write(part)
            stream = io.BufferedReader(O.Parts([os.path.join(tmp, "a"), os.path.join(tmp, "b")]))
            with mock.patch.object(O.os, "nice"):
                O.init(A, AIRLINES, BY_IATA, {}, start)
            got = [O.work(b) for b in O.traces(stream)]
            self.assertEqual([len(r) for r, _ in got], [1, 0, 0, 0, 0])
            self.assertEqual(sum((c for _, c in got), collections.Counter())["aircraft: unreadable"], 1)
            path = os.path.join(tmp, "days", "2026-07-01.tsv.gz")
            O.write_day(path, DAY, got[0][0] + [("XAA1", "", "", 1, 2, "", "1.0,2.0"), ("XAA2", "AAAA", "", 5, 9, "", "1.0,-2.0")])
            day, rows = B.read_day(path)
            self.assertEqual((day, rows), (DAY, [("XAA", "12", "AAAA", "BBBB", ZERO + 600, ZERO + 660, "", None),
                                                 ("XAA", "2", "AAAA", None, ZERO + 5, ZERO + 9, "", (1.0, -2.0))]))
        with self.assertRaises(tarfile.ReadError):
            list(O.traces(io.BytesIO(data[:700])))


def day_rows(*items, day=0):
    """(callsign number, dep, arr, off, on[, est, spot]) of XAA, times in minutes of the day."""
    z = ZERO + day * 1440
    return DAY + datetime.timedelta(days=day), [("XAA", i[0], i[1], i[2], z + i[3], z + i[4], i[5] if len(i) > 5 else "",
                                                 i[6] if len(i) > 6 else None) for i in items]


def built(days, routes, until=None):
    count = collections.Counter()
    out = B.build(days, AIRLINES, {"XAA": routes}, A, ZONES, until or max(d for d, _ in days), count)
    return [("-".join(r), t) for _, r, t in out.get("XAA", [])], count


class Build(unittest.TestCase):
    def test_local_time_and_days(self):
        got, _ = built([day_rows(("1", "AAAA", "BBBB", 1410, 1480)), day_rows(("1", "AAAA", "BBBB", 1420, 1500), day=1)], {})
        self.assertEqual(got, [("AAAA-BBBB", "0030,70,45,2,20260703")])         # 23:30 UTC is 00:30 of the next day

    def test_median_around_midnight(self):
        self.assertEqual(B.median_clock([1430, 1439, 5]), 1439)
        self.assertEqual(B.median_clock([5, 10, 1435]), 5)
        self.assertEqual([len(c) for c in B.clusters([(1430, 0), (5, 1), (600, 2), (610, 3)])], [2, 2])

    def test_table_only(self):
        got, _ = built([day_rows()], {"5": ("AAAA", "BBBB", "CCCC")})
        self.assertEqual(got, [("AAAA-BBBB-CCCC", "-;-")])

    def test_observed_beats_the_table(self):
        one = [day_rows(("1", "AAAA", "CCCC", 600, 700))]
        self.assertEqual([r for r, _ in built(one, {"1": ("AAAA", "BBBB")})[0]], ["AAAA-CCCC", "AAAA-BBBB"])
        three = [day_rows(("1", "AAAA", "CCCC", 600, 700), day=i) for i in range(3)]
        self.assertEqual([r for r, _ in built(three, {"1": ("AAAA", "BBBB")})[0]], ["AAAA-CCCC"])

    def test_recent_first(self):
        old = [day_rows(("1", "AAAA", "BBBB", 600, 700), day=i) for i in range(12)]
        new = [day_rows(("1", "AAAA", "CCCC", 600, 700), day=i) for i in range(20, 28)]
        self.assertEqual([r for r, _ in built(old + new, {})[0]], ["AAAA-CCCC", "AAAA-BBBB"])
        self.assertEqual([r for r, _ in built(old + new, {}, DAY + datetime.timedelta(days=45))[0]], ["AAAA-CCCC"])      # window

    def test_diversion_is_dropped(self):
        days = [day_rows(("1", "AAAA", "BBBB", 600, 700), day=i) for i in range(6)] + [day_rows(("1", "AAAA", "CCCC", 600, 720), day=6)]
        self.assertEqual(built(days, {})[0], [("AAAA-BBBB", "1100,100," + days_text(6) + ",6,20260706")])

    def test_two_times_on_other_days(self):
        days = [day_rows(("1", "AAAA", "BBBB", 600 if i % 2 else 1000, 700 if i % 2 else 1100), day=i) for i in range(7)]
        got = [t for _, t in built(days, {})[0]]
        self.assertEqual(sorted(got), ["1100,100,146,3,20260706", "1740,100,2357,4,20260707"])

    def test_delays_are_no_second_time(self):
        days = [day_rows(("1", "AAAA", "BBBB", 600, 700), day=i) for i in range(14)]
        days[3] = day_rows(("1", "AAAA", "BBBB", 900, 1000), day=3)
        days[5] = day_rows(("1", "AAAA", "BBBB", 910, 1010), day=5)
        got = built(days, {})[0]
        self.assertEqual([t[:4] for _, t in got], ["1100"])

    def test_chain(self):
        days = [day_rows(("1", "AAAA", "BBBB", 600, 700), ("1", "BBBB", "CCCC", 760, 850), day=i) for i in range(2)]
        self.assertEqual(built(days, {})[0], [("AAAA-BBBB-CCCC", "1100,100,34,2,20260702;1440,90,34,2,20260702")])

    def test_part_of_the_table_route(self):
        got = built([day_rows(("1", "BBBB", "CCCC", 760, 850))], {"1": ("AAAA", "BBBB", "CCCC")})[0]
        self.assertEqual(got, [("AAAA-BBBB-CCCC", "-;1440,90,3,1,20260701")])
        busy = [("9", "AAAA", "CCCC", 60 * i, 60 * i + 110) for i in range(4)]
        days = [day_rows(("1", "BBBB", "CCCC", 760, 850), *busy, *[("8", "BBBB", "AAAA", 60 * i, 60 * i + 50) for i in range(4)], day=i) for i in range(5)]
        self.assertIn(("BBBB-CCCC", "1440,90," + days_text(5) + ",5,20260705"), built(days, {"1": ("AAAA", "BBBB", "CCCC")})[0])

    def test_impossible_speed(self):
        rows = day_rows(("1", "AAAA", "CCCC", 600, 640), ("1", "AAAA", "CCCC", 605, 700), ("2", "AAAA", "CCCC", 600, 640))
        got, count = built([rows], {})
        self.assertEqual(got, [("AAAA-CCCC", "1105,95,3,1,20260701")])     # 1430 km: not in 40 minutes
        self.assertEqual(count["dropped: impossible duration"], 2)

    def test_midnight_halves(self):
        tail = ("1", "AAAA", None, 1400, 1439, "", (50.0, 5.0))
        head = ("1", None, "BBBB", 0, 30, "", (50.0, 5.2))
        got, count = built([day_rows(tail), day_rows(head, day=1)], {})
        self.assertEqual((got, count["halves joined"]), ([("AAAA-BBBB", "0020,70,4,1,20260702")], 1))
        far = ("1", None, "BBBB", 700, 730, "", (50.0, 5.2))                     # twelve hours for 14 km
        self.assertEqual(built([day_rows(tail), day_rows(far, day=1)], {})[1]["halves joined"], 0)

    def test_filled_from_the_table(self):
        tail = ("1", "AAAA", None, 600, 630, "", (50.0, 5.0))
        got, count = built([day_rows(tail)], {"1": ("AAAA", "BBBB")})
        self.assertEqual(got, [("AAAA-BBBB", "1100,65,3,1,20260701")])
        away = ("1", "AAAA", None, 600, 630, "", (30.0, -20.0))
        self.assertEqual(built([day_rows(away)], {"1": ("AAAA", "BBBB")})[1]["not on the table's route"], 1)
        self.assertEqual(built([day_rows(tail)], {})[0], [])

    def test_sharp_times_win(self):
        days = [day_rows(("1", "AAAA", "BBBB", 600, 700)), day_rows(("1", "AAAA", "BBBB", 640, 710, "f"), day=1), day_rows(("1", "AAAA", "BBBB", 645, 710, "f"), day=2)]
        self.assertEqual(built(days, {})[0][0][1], "1100,100,345,3,20260703")

    def test_not_for_passengers(self):
        day = DAY, [("XJJ", "5", "AAAA", "BBBB", ZERO + 600, ZERO + 700, "", None), ("XAA", "9001", "AAAA", "BBBB", ZERO + 600, ZERO + 700, "", None)]
        got = B.build([day], AIRLINES, {}, A, ZONES, DAY, collections.Counter())
        self.assertEqual(got, {})
        self.assertIn("XJJ", B.build([day], AIRLINES, {"XJJ": {"5": ("AAAA", "BBBB")}}, A, ZONES, DAY, collections.Counter()))

    def test_deterministic(self):
        rnd = random.Random(1)
        items = [(str(rnd.randrange(1, 40)), *rnd.sample(["AAAA", "BBBB", "CCCC"], 2), t, t + rnd.randrange(50, 120)) for t in range(0, 1300, 2)]
        days = [day_rows(*items, day=i) for i in range(3)]
        first = built(days, {})[0]
        for _, v in days:
            rnd.shuffle(v)
        rnd.shuffle(days)
        self.assertEqual(built(days, {})[0], first)


def days_text(n):
    return "".join(map(str, sorted((DAY + datetime.timedelta(days=i)).isoweekday() for i in range(n))))


class Standing(unittest.TestCase):
    def test_read(self):
        files = {
            "airlines/schema-01/airlines.csv": "Code,Name,ICAO,IATA,PositioningFlightPattern,CharterFlightPattern\n"
                                               "XAA,\"Ex, Air\",XAA,XA,9\\d\\d\\d,(\nXA,Old,,XA,,\nXJJ,Jets,XJJ,,,.*\n",
            "airports/schema-01/B/BB.csv": "Code,Name,ICAO,IATA,Location,CountryISO2,Latitude,Longitude,AltitudeFeet\n"
                                           "BOLD,Old name,BOLD,BBB,x,XX,50.01,10.0,1\nBFAR,Far,BFAR,BBB,x,XX,52,10,1\n",
            "routes/schema-01/X/XAA-all.csv": "Callsign,Code,Number,AirlineCode,AirportCodes\nXAA1,XAA,1,XAA,AAAA-BOLD\n"
                                              "XAA2,XAA,2,XAA,AAAA-AAAA\nXAA3,XAA,3,XAA,AAAA-BFAR\nXAA9001,XAA,9001,XAA,AAAA-CCCC\n"
                                              "XAA4,XAA,4,XAA,AAAA\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.tar.gz")
            with tarfile.open(path, "w:gz") as t:
                for n, text in files.items():
                    data = b"\xef\xbb\xbf" + text.encode()
                    info = tarfile.TarInfo("standing-data-main/" + n)
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
                    os.makedirs(os.path.dirname(os.path.join(tmp, "d", n)), exist_ok=True)
                    with open(os.path.join(tmp, "d", n), "wb") as f:
                        f.write(data)
            for p in (path, os.path.join(tmp, "d")):
                airlines, by_iata = C.read_airlines(p)
                self.assertEqual((sorted(airlines), by_iata, airlines["XAA"].name), (["XAA", "XJJ"], {"XA": ["XAA"]}, "Ex, Air"))
                self.assertEqual(airlines["XAA"].charter, (None, False))                 # a broken pattern
                self.assertEqual(C.read_routes(p, airlines, A), {"XAA": {"1": ("AAAA", "BBBB")}})


class Files(unittest.TestCase):
    def test_sold_as(self):
        for c, codes in C.SOLD_AS.items():
            self.assertIsInstance(codes, tuple)
            self.assertTrue(C.CODE.fullmatch(c) and codes and all(C.IATA.fullmatch(i) for i in codes), c)
        with tempfile.TemporaryDirectory() as tmp:
            airlines = {"GAP": AIRLINES["XAA"]._replace(iata="2P", name="PAL Express")}
            B.write(tmp, airlines, {"GAP": [("2038", ("RPVE", "RPLL"), "-")]}, DAY)
            with open(os.path.join(tmp, "v1", "airlines.tsv"), encoding="utf-8") as f:
                rows = [x.rstrip("\n") for x in f if x[0] != "#"]
            self.assertEqual(rows, ["2P\tGAP\tPAL Express", "PR\tGAP\tPAL Express"])

    def out(self, tmp, name, days, routes):
        files = B.build(days, AIRLINES, {"XAA": routes}, A, ZONES, DAY, collections.Counter())
        B.write(os.path.join(tmp, name), AIRLINES, files, DAY)
        return os.path.join(tmp, name, "v1")

    def test_written_and_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            routes = {n: ("AAAA", "BBBB") for n in ("10", "9", "8QA", "8", "0")}
            v1 = self.out(tmp, "a", [day_rows(("9", "AAAA", "BBBB", 600, 700))], routes)
            faults = []
            files, airlines = check_out.load(v1, faults.append, A)
            self.assertEqual((faults, airlines), ([], [("XA", "XAA", "XAA Air")]))
            self.assertEqual(list(files["XAA"]), ["0", "8", "8QA", "9", "10"])
            self.assertEqual(R.find(v1, "XA", "0009")[0][1].legs[0], R.Leg(660, 100, "3", 1, "20260701"))
            with open(os.path.join(v1, "airlines.tsv"), "a", encoding="utf-8") as f:
                f.write("xa\tXBB\tBad code\n")
            check_out.load(v1, faults.append, A)
            self.assertEqual(faults, ["airlines.tsv: 1 bad lines"])
            os.remove(os.path.join(v1, "airlines.tsv"))
            B.save(os.path.join(v1, "airlines.tsv"), ["XA\tXAA\tXAA Air"])
            path = os.path.join(v1, "XAA.tsv")
            with open(path, encoding="utf-8") as f:
                good = f.read()
            for bad in ("9\tAAAA-BBBB\n", "11\tAAAA-QQQQ\t-\n", "11\tAAAA-BBBB\t1100,10,3,1,20260701\n", "1\tAAAA-BBBB\t-\n",
                        "11\tAAAA-BBBB\t-\n11\tAAAA-BBBB\t-\n", "011\tAAAA-BBBB\t-\n", "11\tAAAA-BBBB\t1100,100,31,1,20260701\n"):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(good + bad)
                faults = []
                check_out.load(v1, faults.append, A)
                self.assertEqual(len(faults), 1, bad)

    def test_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            table = {str(n): ("AAAA", "BBBB") for n in range(1, 101)}
            day = [day_rows(("9", "AAAA", "BBBB", 600, 700))]
            old = self.out(tmp, "old", day, table)
            airports, zones = os.path.join(tmp, "a.csv"), os.path.join(tmp, "z.tsv")
            with open(airports, "w") as f:
                f.write("ident,type,latitude_deg,longitude_deg,elevation_ft,scheduled_service,icao_code,iata_code\n")
                f.writelines(f"{x.code},large_airport,{x.lat},{x.lon},{x.elevation},yes,{x.code},{x.iata}\n" for x in A.values())
            with open(zones, "w") as f:
                f.write("Etc/UTC\t\t" + " ".join(sorted(A)) + "\n")

            def gate(folder, *args):
                argv = ["check_out.py", folder, "--airports", airports, "--zones", zones, "--today", "2026-07-03", *args]
                with mock.patch.object(sys, "argv", argv), mock.patch.object(check_out, "AIRLINES", {"XAA": "XA"}), \
                        mock.patch.object(check_out, "KNOWN", []), mock.patch.object(check_out, "MIN_KNOWN", 0), contextlib.redirect_stdout(io.StringIO()) as f:
                    return check_out.main(), f.getvalue()
            self.assertEqual(gate(old, "--prev", old)[0], 0)
            self.assertIn("at least 500000 expected", gate(old)[1])                          # the first edition
            self.assertIn("newest observation", gate(old, "--prev", old, "--today", "2026-08-01")[1])
            self.assertIn("numbers: 50, was 100", gate(self.out(tmp, "few", day, dict(list(table.items())[:50])), "--prev", old)[1])
            other = self.out(tmp, "other", day, {n: ("AAAA", "CCCC") if int(n) > 80 else r for n, r in table.items()})
            self.assertIn("20 of 100 numbers", gate(other, "--prev", old)[1])
            self.assertEqual(gate(other, "--prev", old)[0], 1)
            self.assertEqual(gate(other, "--prev", old, "--max-changed", "0.3")[0], 0)
            os.remove(os.path.join(other, "XAA.tsv"))
            self.assertEqual(gate(other, "--prev", old)[0], 1)

    def test_golden(self):
        with contextlib.redirect_stdout(io.StringIO()) as f, tempfile.TemporaryDirectory() as tmp, mock.patch.object(make_golden, "HERE", tmp):
            make_golden.main()
            names = sorted(os.listdir(os.path.join(tmp, "golden")))
            for n in names:
                with open(os.path.join(tmp, "golden", n), encoding="utf-8") as x, open(os.path.join(HERE, "golden", n), encoding="utf-8") as y:
                    self.assertEqual(x.read(), y.read(), n)
        self.assertEqual(len([x for x in f.getvalue().split("\n") if x.startswith("ZQ\t7\t")]), 2)


class Fetch(unittest.TestCase):
    def test_parts(self):
        tag = fetch.tag_of(datetime.date(2027, 1, 2), "prod")
        self.assertEqual(tag, "v2027.01.02-planes-readsb-prod-0")
        asset = lambda end, size=2_000_000_000, **more: {"name": tag + ".tar" + end, "size": size, "digest": "sha256:" + "0" * 64, **more}     # noqa: E731
        self.assertEqual([p[0][-2:] for p in fetch.parts_of({"assets": [asset(".ab"), asset(".aa"), {"name": "x"}]}, tag)], ["aa", "ab"])
        self.assertEqual(fetch.parts_of({"assets": [asset(".ab")] + [asset(".ac")]}, tag), [])      # a part is missing
        self.assertEqual(fetch.parts_of({"assets": [asset(".aa", 1000)]}, tag), [])
        with self.assertRaises(ValueError):
            fetch.parts_of({"assets": [asset(".aa", digest=None)]}, tag)

    def test_resume(self):
        data = bytes(range(256)) * 20
        calls = []

        class Answer(io.BytesIO):
            status = 206

        def get(url, headers=None):
            at = int((headers or {}).get("Range", "bytes=0-")[6:-1])
            calls.append(at)
            return Answer(data[at:at + 3000])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fetch, "get", get), mock.patch.object(fetch.time, "sleep"):
            path = os.path.join(tmp, "x")
            sha = fetch.hashlib.sha256(data).hexdigest()
            fetch.download("u", path, len(data), sha)
            with open(path, "rb") as f:
                self.assertEqual((f.read(), calls), (data, [0, 3000]))
            fetch.download("u", path, len(data), sha)
            self.assertEqual(len(calls), 2)
            with self.assertRaises(ValueError):
                fetch.download("u", os.path.join(tmp, "y"), len(data), "0" * 64)


if __name__ == "__main__":
    unittest.main()
