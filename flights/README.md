# Flights mirror (route and usual times by flight number)

«BA117» → London – New York, usual take-off time and minutes in the air, so that the route and the
departure need not be typed. Files and format: `FORMAT.md`. The app downloads the list of airlines and
one airline's file; the number itself is never sent.

## Sources and licences

| Source | What | Licence |
|---|---|---|
| [vradarserver/standing-data](https://github.com/vradarserver/standing-data) | routes of 632,618 callsigns, airlines | CC0 1.0 |
| [adsblol/globe_history_YYYY](https://github.com/adsblol/globe_history_2026) | everything adsb.lol received on a day, ~2.8 GB, there at ~03:30 UTC of the next one | ODbL 1.0 |
| `airports.csv` of the app, release `airports` | the airports the app knows, their time zones | public domain; ODbL 1.0 (OpenStreetMap) |

What is made here is under ODbL 1.0; the app names adsb.lol and Virtual Radar Server.
No aircraft addresses or registrations are in any output, day lists included.

## Run

    python3 -I test_flights.py
    python3 -I fetch.py standing --dir work/raw                 # 6 MB
    python3 -I fetch.py day 2026-12-24 --dir work/raw           # 2.8 GB, checked by sha256
    python3 -I observe.py --day 2026-12-24 --standing work/raw/standing-data.tar.gz \
        --out work/days/2026-12-24.tsv.gz work/raw/v2026.12.24-*.tar.a?
    python3 -I build.py --standing work/raw/standing-data.tar.gz --days work/days --out out
    python3 -I check_out.py out/v1
    python3 -I read_flights.py out/v1 BA 117

Python 3 standard library only. A day takes 1–1.5 min with 4 processes, `build.py` 10 s. The archive is
read as a stream and never unpacked. `raw/`, `work/`, `out/`, `days/` are not in git.

## Files

- `fetch.py` — downloads. `observe.py` — one day → day list (~0.9 MB). `build.py` — day lists + table → `v1/`.
- `common.py` — callsigns, airports, the standing data. `read_flights.py` — reference reader.
- `check_out.py` — release gates. `flights.sh` — `days` / `build` / `publish`.
- `measure.py` — the numbers below. `make_golden.py` → `golden/`: small files for the app's tests. ZZC and
  ZZD in its `airlines.tsv` have no file on purpose: a published list never does that, a reader must cope.
- `.github/workflows/flights.yml` — source copy of the workflow of the mirror repository.

## Rules

**Take-off and landing** (`observe.py`). A ground position within 6 km of an airport less than 3 min away
in time: exact. Else the first (last) airborne position lower than 4000 ft over an airport and, by the
usual glide, at a fitting distance; the missing bit is computed from the height. Else, the ground seen
long before or after and at most 800 km away: airport known, time estimated (marked). An airport without
scheduled flights is taken only if there is no other; an airport of the table's route has some credit,
except against a ground position. A gap in which the aircraft must have landed (too slow, another
callsign) divides two flights. Military aircraft and callsigns that are the registration are left out.

**Unknown ends** (`build.py`). A flight over 00:00 UTC is in two day lists; the halves are joined by
callsign if time and distance fit. What is still open is filled from the table if the aircraft was lost or
found on the way between the two airports; else dropped. Day lists keep the open ends, so a better table
or the next day's list helps later editions.

**Several legs**: flights of one number that follow each other within 15 min – 6 h. A part of a longer
route counts for that route, unless it is clearly flown alone.

**Lines of a number**: an observation counts half after 10 days; most weight first. The same route has a
second line if the times are more than 2.5 h apart and it is another schedule (other weekdays, before or
after a change, or nearly as many flights), not a delay. A single other route among many is a diversion
and dropped. The table's route is listed after observed ones, and not at all once 3 flights contradict it.

**Left out**: airports the app does not know, the same airport twice in a row, numbers that match the
airline's positioning or charter pattern. The pattern `.*` says nothing about a number: the table's
entries stay, observations add no numbers to such an airline (air forces, business jets). Airlines with
neither an IATA code nor an entry in the table are left out too (police, schools).

## Quality (one day, 2026-12-24)

44,153 aircraft, 96,290 flights with an airline's callsign; both ends seen: 46,497, one end: 37,862, none:
11,475. In the table: 43,404 of the 46,497 (93 %), the same leg there: 38,514 of these (89 %). Many of the
others are numbers US airlines now use for another route. 71,445 flights are used in the files.

Of the flights of airlines with an IATA code, 78 % have a number that is found by typing IATA code +
number: 83 % fly under a callsign of digits only, and 94 % of those are in the table. **The rest cannot be
found**: the callsign (`BAW8QA`) is not on the ticket. American, Singapore, ANA: ~99 %; British Airways
53 %, Lufthansa 42 %, Air France 41 %, KLM 45 %, Turkish 27 %, Air India 24 %, Ryanair 9 %, easyJet 2 %.
Found does not mean right: see the 89 %. That digits in a callsign equal the ticket's number is assumed.

1529 airlines, 12.2 MB in all; median file 0.8 KB, 95 % under 35 KB, Ryanair 859 KB (290 KB with gzip).

## Weekly edition (GitHub Actions)

Published in `kpaha/skypin-ephemeris` (scripts under `flights/`):

- release `flights-days`: a day list for each of the last 28 days, `all.txt` (log);
- branch `flights`: `v1/`, one commit without history, replaced by force-push of that branch only.

`flights.sh days` makes the lists that are missing, newest first, at most 14 per run (one day on disk at a
time), each uploaded at once: a cut run continues in the next. The first run thus covers 14 days, the next
ones fill up to 28. A day without a usable archive is skipped and tried again while it is in the window;
the staging server's archive is taken if prod's is missing. Three failures: the run stops.

Gates (`check_out.py`): every line valid and sorted, airports known, durations possible, sizes, newest
observation at most 10 days old, large airlines and most of 9 known flights present; against the published
edition at least 90 % of airlines, numbers and observed lines, at most 10 % of the numbers with another
first route. A failed gate keeps the published edition.

Deploying the source copy (by hand, from a clone of `kpaha/skypin-ephemeris`):

    rsync -a --delete --exclude raw/ --exclude work/ --exclude out/ --exclude days/ --exclude .github/ \
          --exclude __pycache__/ --exclude .gitignore <skypin>/backend/flights-mirror/ flights/
    cp <skypin>/android/core/data/src/main/assets/airports/airports.csv flights/airports.csv
    mkdir -p .github/workflows
    cp <skypin>/backend/flights-mirror/.github/workflows/flights.yml .github/workflows/flights.yml
    printf 'work/\nout/\nraw/\ndays/\nairport-zones.tsv\n' > flights/.gitignore
    git add flights .github/workflows/flights.yml && git commit -m "Flights: routes by number" && git push

The push starts the first run (14 days, 40 GB from GitHub to GitHub, one connection). Copy `airports.csv`
again whenever the app's one changes. adsb.lol starts a new repository every year; `fetch.py` takes the
year from the date.
