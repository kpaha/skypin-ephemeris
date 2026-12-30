# Routes by flight number: files (format 1)

Small text files, one per airline, on the branch `flights` of `kpaha/skypin-ephemeris`, read as
`https://raw.githubusercontent.com/kpaha/skypin-ephemeris/flights/v1/<file>`. The app downloads only
`airlines.tsv` and the file of the airline asked for; the flight number itself is never sent.

All files: UTF-8, `\n`, tab-separated, no header, lines that start with `#` are comments. Unknown
further columns are ignored. A reader skips a line it cannot read.

## `airlines.tsv`

`IATA` `ICAO` `name` — sorted by IATA, then the airline with more numbers first. One IATA code may
belong to several airlines: then all their files are candidates. An airline whose tickets carry
other codes is listed once more under each of them (easyJet Europe under EC and U2, PAL Express under 2P
and PR). IATA may be empty. Only airlines that have a file are listed.

## `<ICAO>.tsv` (three capital letters)

`number` `route` `times`

- `number`: as in the callsign without the airline's code and leading zeros: `117`, `8QA`.
- `route`: ICAO airport codes joined by `-` in flying order, two or more: `EGLL-KJFK`.
- `times`: one entry per leg, joined by `;`, each `HHMM,minutes,days,count,last`, or `-` for a leg never observed:
  - `HHMM`: usual local time of day of the **take-off** at the leg's departure airport (median around the
    clock); the ticket's time is earlier by the taxiing;
  - `minutes`: usual time in the air;
  - `days`: local weekdays it was seen on, `1` Monday … `7` Sunday, e.g. `135`;
  - `count`: flights observed; `last`: the last one's local date `YYYYMMDD`.
- A number may have several lines (another route, or another time on other days): most likely first.

Sorted by number (digits as a number, then the letters), then by likelihood.

## Exact rules for a reader

Reference: `read_flights.py`; files with every case and the expected answers: `golden/`. A pattern must
match the whole field. A line that breaks a rule is skipped, the rest of the file is used; a line needs
at least the fields named here, further ones are ignored.

`airlines.tsv`: IATA is empty or `[A-Z0-9]{2}`; ICAO is `[A-Z]{3}`; the name is any text.

`<ICAO>.tsv`:

- `number`: `\d{1,4}`, `\d{1,3}[A-Z]` or `\d{1,2}[A-Z]{2}` (at most four characters). A typed number is brought
  to this form first: leading zeros go, but a digit stays in front (`007` → `7`, `000` → `0`, `00AB` → `0AB`).
- `route`: two or more airports `[A-Z][A-Z0-9]{3}`.
- `times`: exactly one entry per leg, `-` or five fields:
  `HHMM` 0000 … 2359; `minutes` 1 … 9999 and `count` from 1, without leading zeros; `days` one or more
  of `1` … `7`, ascending, none twice; `last` a date `YYYYMMDD` of the years 20xx.
- The lines of a number stand together, but a reader need not rely on the order of the numbers.

## Sources and licences

- Routes: Virtual Radar Server standing data, CC0.
- Times and observed routes: adsb.lol daily archives, ODbL 1.0; the files here are a derived database
  under ODbL 1.0. The app names both.
