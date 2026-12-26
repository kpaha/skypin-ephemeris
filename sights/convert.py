#!/usr/bin/env python3
"""Convert raw Natural Earth + Wikidata into the SkyPin sights files (FORMAT.md).

    python3 -I convert.py [--ne 5.1.2] [--wd YYYY-MM-DD] [--out raw/out] [--date YYYY-MM-DD]

Output (all gzip) in --out:
  sights-base.bin.gz          OBJECTS + POINTS (1° grid) + POLYGONS (countries, admin-1, seas)
  names-<lang>.bin.gz         label + short description per object, one file per app language
  manifest.json               sizes, sha256, counts, stats
  report-objects.tsv.gz       one row per selected object (for eyeballing the lists)
  stats.json                  counts per type before/after filtering, name coverage, sizes

Geometry comes only from Natural Earth; Wikidata gives names, descriptions, sitelinks,
attributes and point coordinates (never geoshapes). Python 3 standard library only.
All thresholds are in the tables in the "TABLES" section below.
"""
import argparse
import collections
import datetime
import glob
import gzip
import hashlib
import json
import math
import os
import re
import statistics
import struct
import sys
import time
import unicodedata

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import geo  # noqa: E402
import shapes  # noqa: E402

RAW = os.environ.get("SIGHTS_RAW") or os.path.join(HERE, "raw")   # as in common.py

# =============================================================================================
# TABLES — type codes, thresholds, sampling. Codes are stable: never renumber, only append.
# =============================================================================================

# code: (key, what). Names of types are app strings, not data. FORMAT.md repeats this table.
TYPES = {
    1: ("country", "country (polygon only)"),
    2: ("region", "admin-1 region: state, province (polygon only)"),
    3: ("ocean", "ocean (polygon only)"),
    4: ("sea", "sea"),
    5: ("bay", "bay, gulf, fjord, lagoon, inlet, river estuary"),
    6: ("strait", "strait, channel, sound"),
    10: ("city", "city, town (night-visible)"),
    20: ("mountain", "mountain, peak, hill, spot elevation"),
    21: ("volcano", "volcano"),
    22: ("range", "mountain range, highland"),
    24: ("plateau", "plateau, mesa"),
    25: ("plain", "plain, lowland, basin, depression, tundra"),
    26: ("valley", "valley"),
    27: ("canyon", "canyon, gorge"),
    28: ("desert", "desert, erg"),
    29: ("glacier", "glacier, ice cap, ice sheet, ice shelf"),
    30: ("island", "island"),
    31: ("island_group", "island group, archipelago"),
    32: ("peninsula", "peninsula"),
    33: ("cape", "cape, headland"),
    34: ("lake", "lake"),
    35: ("reservoir", "reservoir"),
    36: ("salt_lake", "salt lake, salt flat, playa, dry lake"),
    37: ("river", "river"),
    38: ("waterfall", "waterfall"),
    40: ("dam", "dam"),
    41: ("bridge", "bridge"),
    42: ("mine", "open-pit mine, quarry"),
    43: ("crater", "impact crater"),
    44: ("national_park", "national park"),
    45: ("heritage", "UNESCO World Heritage site (when no other type fits)"),
    46: ("region_natural", "natural region: coast, isthmus, foothills, named area"),
    47: ("delta", "river delta"),
    48: ("wetland", "wetland"),
    49: ("canal", "canal"),
}
CODE = {v[0]: k for k, v in TYPES.items()}

# Object flags (u8)
F_NIGHT, F_UNESCO, F_AREA, F_LINE, F_CAPITAL, F_POLYGON, F_UPRIGHT, F_APPROX = (1 << i for i in range(8))

# Natural Earth's "Admin-0 capital alt" mixes second capitals by law with former capitals and seats of government
# (The Hague, Kyoto, Lagos, Tel Aviv): only the former are called a capital.
SECOND_CAPITALS = {"Dodoma", "Lobamba", "Porto-Novo", "Sri Jayawardenepura Kotte"}


def is_capital(featurecla: str, name: str | None) -> bool:
    return featurecla == "Admin-0 capital" or (featurecla == "Admin-0 capital alt" and name in SECOND_CAPITALS)


# Object flags2 (u8, the former reserved byte; v2)
F2_UNNAMED = 1                 # no name in any language: the app labels it with its type name
F2_QID_APPROX = 2              # the QID was matched by name / position, not given by the source
# Point kinds (u8, low 2 bits) + anchor bit (the object's label point)
K_SINGLE, K_CONTOUR, K_INTERIOR, K_LINE = 0, 1, 2, 3
K_ANCHOR = 0x80

# Wikidata type priority: an item fetched under several types becomes the first type (in this
# order) whose rule it passes. Items joined to a Natural Earth shape take the NE class instead.
PRIORITY = ["settlement", "volcano", "mountain", "peak", "impact_crater", "glacier",
            "salt_flat", "reservoir", "lake", "waterfall", "dam", "bridge", "mine", "river",
            "sea", "strait", "bay", "island", "island_group", "cape", "peninsula",
            "mountain_range", "plateau", "canyon", "valley", "desert", "plain", "national_park",
            "unesco"]

# Wikidata-only items (no Natural Earth shape) become single points. Keep an item if
#   sitelinks >= sl_any, or any alternative (property, min value in SI units, min sitelinks)
#   holds. Values are the largest best-rank value after the junk bounds below.
# radius: how the visible size of the point is derived (see point_radius_km).
#  type            code             alternatives (prop, min SI, min sitelinks)            sl_any radius
WD_RULES = {
    "settlement":    ("city",         [("P1082", 50_000, 5), ("P1082", 20_000, 40)],      None, "city"),
    "volcano":       ("volcano",      [("P2044", 1500, 5), ("P2660", 500, 3)],            20,   "relief"),
    "mountain":      ("mountain",     [("P2660", 1000, 2), ("P2044", 4000, 5),
                                       ("P2044", 2500, 15)],                              30,   "relief"),
    "peak":          ("mountain",     [("P2660", 1000, 2), ("P2044", 4000, 8)],           40,   "relief"),
    "impact_crater": ("crater",       [("P2386", 3_000, 8)],                              15,   "diameter"),
    "glacier":       ("glacier",      [("P2046", 30e6, 3)],                               25,   "area"),
    "salt_flat":     ("salt_lake",    [("P2046", 50e6, 2)],                               30,   "area"),
    "reservoir":     ("reservoir",    [("P2046", 20e6, 2)],                               None, "area"),
    "lake":          ("lake",         [("P2046", 20e6, 2)],                               None, "area"),
    "waterfall":     ("waterfall",    [("P2048", 300, 5)],                                30,   "height"),
    "dam":           ("dam",          [("P2048", 150, 5), ("P2043", 3_000, 10)],          40,   "length"),
    "bridge":        ("bridge",       [("P2043", 5_000, 5), ("P2787", 1_000, 5)],         60,   "length"),
    "mine":          ("mine",         [("P2046", 10e6, 5)],                               25,   "area"),
    "river":         None,            # rivers only with a Natural Earth line
    "sea":           None,            # seas only with a Natural Earth polygon
    "strait":        ("strait",       [("P2043", 20_000, 5)],                             25,   "length"),
    "bay":           ("bay",          [("P2046", 200e6, 3)],                              30,   "area"),
    "island":        ("island",       [("P2046", 50e6, 3), ("P2046", 20e6, 10)],          40,   "area"),
    "island_group":  ("island_group", [("P2046", 200e6, 3)],                              30,   "area"),
    "cape":          ("cape",         [],                                                 25,   "fixed"),
    "peninsula":     ("peninsula",    [("P2046", 500e6, 3)],                              30,   "area"),
    "mountain_range":("range",        [("P2043", 100_000, 5), ("P2046", 2000e6, 5)],      40,   "length"),
    "plateau":       ("plateau",      [("P2046", 2000e6, 5)],                             40,   "area"),
    "canyon":        ("canyon",       [("P2043", 30_000, 5), ("P4511", 1000, 5)],         30,   "length"),
    "valley":        ("valley",       [("P2043", 100_000, 8)],                            50,   "length"),
    "desert":        ("desert",       [("P2046", 5000e6, 3)],                             30,   "area"),
    "plain":         ("plain",        [("P2046", 5000e6, 5)],                             40,   "area"),
    "national_park": ("national_park",[("P2046", 1000e6, 15)],                            40,   "area"),
    "unesco":        ("heritage",     [("P2046", 20e6, 15)],                              None, "area"),
}

# Default visible radius (km) of a point object when its size is unknown or the rule is "fixed".
DEFAULT_RADIUS_KM = {
    "city": 2.5, "mountain": 1.5, "volcano": 2.0, "crater": 1.0, "glacier": 2.0,
    "salt_lake": 5.0, "reservoir": 3.0, "lake": 3.0, "waterfall": 0.5, "dam": 0.3,
    "bridge": 0.5, "mine": 1.5, "strait": 5.0, "bay": 5.0, "island": 3.0, "island_group": 15.0,
    "cape": 1.0, "peninsula": 8.0, "range": 25.0, "plateau": 25.0, "canyon": 5.0,
    "valley": 5.0, "desert": 50.0, "plain": 30.0, "national_park": 8.0, "heritage": 0.5,
}
POINT_RADIUS_MAX_KM = 100.0    # a Wikidata-only point is never a bigger disk than this
UPRIGHT = {"mountain", "volcano", "range", "waterfall", "dam", "canyon"}   # no foreshortening
# Urban radius from the city's own population (Wikidata P1082 of the city item, else NE pop_min,
# else NE pop_max; never the metro population): built-up area = pop / density, where density
# grows slowly with population (urban scaling: area ~ pop^0.85): 2500/km² up to 100 000 people,
# ~4900/km² at 9 M (London -> 24 km, Paris 2.1 M -> 13 km, a town of 50 000 -> 2.5 km).
CITY_DENSITY = 2500.0
CITY_DENSITY_EXP = 0.15
CITY_RADIUS_KM = (1.0, 40.0)

# Junk bounds (SI units): values outside are treated as missing; a relief item whose elevation is
# above Everest is dropped (other planets, typos).
BOUNDS = {"P2044": (-500, 8849), "P2660": (1, 8849), "P1082": (1, 4e7), "P2043": (1, 7.1e6),
          "P2046": (1, 2.2e12), "P2048": (1, 1000), "P2386": (1, 3e5), "P2787": (1, 2100),
          "P4511": (1, 11_100), "P2049": (1, 1e7)}
MAX_ELEVATION = 8849

# Matched classes that make an item junk (underwater, other planets, former, artificial bits).
JUNK_CLASSES = {
    "Q503269", "Q151957", "Q47781032", "Q429088",            # seamount, guyot, group, mons
    "Q674775", "Q193457", "Q842928",                          # submarine / mud / sand volcano
    "Q963729", "Q1068071", "Q1348589",                        # submarine canyon, chasma, lunar crater
    "Q28337", "Q184358", "Q34198935", "Q11292", "Q55471305", "Q985843", "Q7578997",  # shoals, reefs
    "Q52103661", "Q47781632", "Q505963", "Q10460934", "Q23581538",  # former island, undersea hill...
    "Q3391469", "Q180874", "Q3290341", "Q11802343", "Q20018921",    # planitia, mare, historic ocean
    "Q2249285", "Q55436365", "Q47486890", "Q1048337", "Q27067659",  # vallis, undersea valley, former
    "Q140463560", "Q118256174", "Q12053053", "Q139765196", "Q120885659", "Q11486300",
    "Q15942175", "Q3368238",
    "Q1066997", "Q105190", "Q1417573", "Q1702137", "Q114308753", "Q19312245", "Q11424044",
    "Q2297860", "Q16655575", "Q55809999", "Q10505824", "Q101216902", "Q11789888",  # weirs, levees
}
# Wikidata-only points whose English label says "underwater" are dropped too (seamount chains,
# reefs that are typed as something else, e.g. a UNESCO site).
JUNK_NAME = re.compile(r"seamount|\breefs?\b|\bshoals?$|\bbank$", re.I)
# A protected area that Wikidata also types as an island, island group, peninsula or glacier (a
# P31 quirk: "Dunes of Texel National Park" is an island, El Cocuy National Park a glacier) is
# not that feature. For items whose English (or "mul") label says so, PROTECTED_FIRST is tried
# before PRIORITY and PROTECTED_SKIP_TYPES are never used; an item that passes no other rule is
# dropped. Canyons, bays and lakes too small for the national_park rule keep their type: there
# the park is the feature (Samariá Gorge National Park).
PROTECTED_LABEL = re.compile(r"\b(national ?park|nationaal park|nationalpark|parque nacional|"
                             r"parc national|parco nazionale|park narodowy|nature reserve|"
                             r"natuurreservaat|nature park|naturpark|wildlife refuge)\b", re.I)
PROTECTED_FIRST = ["national_park"]
PROTECTED_SKIP_TYPES = {"island", "island_group", "peninsula", "glacier"}
# Small Wikidata islands / peninsulas inside a city disk (Isle of Dogs and Kowloon are city
# districts, Elephantine and Île Saint-Louis river islands, Odaiba a waterfront): a point of a
# landmass type whose area is unknown or below SMALL_LANDMASS_IN_CITY_KM2 that lies inside the
# urban disk of a city is dropped unless it has SMALL_LANDMASS_MIN_SITELINKS (the city is what
# is seen). Small islands in open water stay (a 2 km² island in the sea is a sight nearby).
SMALL_LANDMASS_TYPES = {"island", "island_group", "peninsula"}
SMALL_LANDMASS_IN_CITY_KM2 = 20.0
SMALL_LANDMASS_MIN_SITELINKS = 60
# settlement: an item must have a P31 in the human-settlement tree whose label is not junk.
SETTLEMENT_BAD_LABEL = re.compile(r"former|submerged|proposed|planned|abandoned|historic|ghost|"
                                  r"deserted|ruin|neighbo|district|quarter|block|borough|ward|"
                                  r"metropol|urban area|agglomerat|conurbation|arrondissement|"
                                  r"upazila|tehsil|taluk|subdistrict|township|county|ancient|"
                                  r"archaeolog",
                                  re.I)

# Natural Earth layers -> (code or None to drop) by featurecla; min size of the shape.
# "named": keep only if a name is known (NE name or joined Wikidata label).
NE_POLY_LAYERS = {
    "ne_10m_geography_regions_polys": {
        "Island": "island", "Island group": "island_group", "Range/mtn": "range",
        "Plateau": "plateau", "Desert": "desert", "Plain": "plain", "Lowland": "plain",
        "Basin": "plain", "Depression": "plain", "Tundra": "plain", "Valley": "valley",
        "Gorge": "canyon", "Pen/cape": "peninsula", "Peninsula": "peninsula", "Lake": "lake",
        "Delta": "delta", "Wetlands": "wetland", "Coast": "region_natural",
        "Isthmus": "region_natural", "Foothills": "region_natural", "Geoarea": "region_natural",
        "Continent": None, "Dragons-be-here": None},
    "ne_10m_geography_marine_polys": {
        "ocean": "ocean", "sea": "sea", "gulf": "bay", "bay": "bay", "fjord": "bay",
        "lagoon": "bay", "inlet": "bay", "river": "bay", "strait": "strait",
        "channel": "strait", "sound": "strait", "generic": None, "reef": None},
    "ne_10m_lakes": {"Lake": "lake", "Reservoir": "reservoir", "Alkaline Lake": "salt_lake"},
    "ne_10m_lakes_europe": {"Lake": "lake", "Reservoir": "reservoir", "Alkaline Lake": "salt_lake"},
    "ne_10m_lakes_north_america": {"Lake": "lake", "Reservoir": "reservoir",
                                   "Alkaline Lake": "salt_lake"},
    "ne_10m_lakes_australia": {"Lake": "lake", "Reservoir": "reservoir",
                               "Alkaline Lake": "salt_lake", "Lake (Intermittent)": "lake"},
    "ne_10m_playas": {"Playa": "salt_lake"},
    "ne_10m_glaciated_areas": {"Glaciated areas": "glacier"},
    "ne_10m_antarctic_ice_shelves_polys": {"Antarctic Ice Shelf": "glacier"},
}
LAKE_KEYS = {"lake", "reservoir", "salt_lake"}
NE_MIN_AREA_KM2 = {"lake": 20, "reservoir": 20, "salt_lake": 50, "glacier": 30,
                   "island": 20, "default": 0}
# Regional NE lake layers (Europe, North America, Australia) without a Wikidata item: their
# names are often damaged, keep only big ones.
NE_REGIONAL_NO_QID_MIN_KM2 = 100
# NE glaciated areas without any name are kept as unnamed objects (F2_UNNAMED, labelled
# "Glacier" by the app) from this size on: a big ice field is a sight even without a name.
UNNAMED_GLACIER_MIN_KM2 = 500
UNNAMED_SITELINKS = 3          # prominence of an unnamed object (not its NE scalerank)
# A NE glaciated area without a name takes the name of a Wikidata glacier whose point lies
# inside it only if that glacier is at least this share of the area (or, area unknown, has at
# least GLACIER_JOIN_MIN_SITELINKS) — otherwise an ice field would be named after one tongue.
# A NE region polygon of these classes whose Wikidata item is a glacier (and not of the NE
# class's own Wikidata type) is a glacier: NE class -> Wikidata type that keeps the NE class.
RETYPE_AS_GLACIER = {"range": "mountain_range", "plateau": "plateau"}
GLACIER_JOIN_MIN_SHARE = 0.3
GLACIER_JOIN_MIN_SITELINKS = 8
# Natural Earth records with one QID or one name in one layer are parts of one feature only when
# they lie close together: no further apart than JOIN_GAP_KM or, for big shapes (the Great Rift
# Valley, an ocean), JOIN_GAP_SHARE of the sum of their sizes (square roots of the areas). Closer
# than that, but further than JOIN_NEAR_KM, they still are two features when
#  - both have a Wikidata item of their own, or
#  - the part at the shared item's position has the item's area by itself (JOIN_WHOLE_RATIO):
#    Natural Earth gives Lake Maggiore the item of Lake Como.
# Of two features with one QID the one at the item's position keeps it; the other one takes the
# Wikidata item of its kind that lies inside it and has its area (JOIN_AREA_RATIO), else an item
# with its name inside it, else it stays without an item.
JOIN_GAP_KM = 50.0
JOIN_GAP_SHARE = 0.5
JOIN_NEAR_KM = 25.0
JOIN_WHOLE_RATIO = (0.8, 1.25)
JOIN_AREA_RATIO = (0.5, 2.0)
_LAKES = {"lake", "reservoir", "salt_flat"}
JOIN_WD_TYPES = {"lake": _LAKES, "reservoir": _LAKES, "salt_lake": _LAKES, "island": {"island"},
                 "island_group": {"island_group"}, "glacier": {"glacier"}}
# "Alkaline Lake" of Natural Earth is "salt_lake" unless Wikidata says the lake is fresh (class or
# a description in any app language) and says nowhere that it is salt.
FRESH_CLASSES = {"Q3505788"}
SALT_CLASSES = {"Q188025", "Q2912558", "Q11349558", "Q55470156", "Q935277", "Q126371293"}
FRESH_TEXT = re.compile(r"fresh ?water|süß?wasser|suesswasser|пресн|прісн|agua dulce|eau douce|"
                        r"acqua dolce|água doce|słodkow|tatlı su|air tawar|nước ngọt|тұщы|淡水|담수|"
                        r"عذب|मीठ", re.I)
SALT_TEXT = re.compile(r"\bsal(t|in|ad|gad|é)|brackish|alkalin|\bsoda|salz|brack|sol[eé]|сол[её]н|"
                       r"солон|соляно|содов|słon|\btuz|asin\b|nước mặn|тұзды|咸|鹹|塩|염호|소금|"
                       r"مالح|खार", re.I)
# A "hole" of a lake that touches its shore (POLDER_PINCH_KM) and is cut off only by channels
# narrower than POLDER_CHANNEL_SHARE of the lake's size (square root of its area) along at least
# POLDER_MIN_THIN of its own shore is land beside the lake, not an island in it: the channels go
# (Flevoland and the IJsselmeer). Real ring lakes (Manicouagan) and big islands are far from this.
POLDER_MIN_SHARE = 0.1         # hole / outer ring, areas
POLDER_PINCH_KM = 0.5
POLDER_CHANNEL_SHARE = 0.1
POLDER_MIN_THIN = 0.5
NE_LINE_LAYERS = ["ne_10m_rivers_lake_centerlines_scale_rank", "ne_10m_rivers_europe",
                  "ne_10m_rivers_north_america", "ne_10m_rivers_australia"]
RIVER_CLASSES = {"River": "river", "Lake Centerline": "river", "River (Intermittent)": "river",
                 "Intermittent River": "river", "Canal": "canal"}
RIVER_MIN_KM = {"global": 50, "regional": 150}     # merged length of a named river's lines
NE_POINT_LAYERS = {
    "ne_10m_geography_regions_elevation_points": {
        "mountain": "mountain", "spot elevation": "mountain", "depression": "plain",
        "plateau": "plateau", "cape": "cape", "pass": None},
    "ne_10m_geography_regions_points": {
        "cape": "cape", "island": "island", "waterfall": "waterfall", "plain": "plain",
        "island group": "island_group", "pole": None},
}
PLACES = "ne_10m_populated_places"
PLACE_DROP = {"Scientific station", "Meteorological Station", "Historic place"}
# Cities: a city whose point lies within CITY_DEDUPE_FRACTION of the urban radius of a better
# known city (more sitelinks) is dropped when it is a Wikidata-only point or has less than
# CITY_DEDUPE_POP_RATIO of that city's population (arrondissements, metro areas, suburbs).
CITY_DEDUPE_FRACTION = 0.7
CITY_DEDUPE_POP_RATIO = 0.3
# NE features without a usable wikidataid are joined to a Wikidata item with the same English
# label lying inside the polygon (±0.3°) or within this distance of the NE point.
NAME_JOIN_KM = 30
# Final duplicate check: objects (other than polygon-only ones) with the same English name
# within max(DUP_KM, sum of radii) of each other are one thing; the one with a shape (then more
# sitelinks) is kept. Cities are compared only with cities, the rest only with the rest.
DUP_KM = 25
# Same thing under different names (Snowdonia / Eryri National Park, Vatnajökull / Vatnajökull
# National Park, Lake District / Lake District National Park): two objects are one when
#  - their types are compatible: a protected area (OVERLAP_PROTECTED) with a protected area or a
#    natural feature (OVERLAP_NATURAL), or a Natural Earth shape without a Wikidata item and a
#    Wikidata point of the same type (the shape then takes the QID, marked approximate);
#  - their footprints coincide: radii within OVERLAP_RATIO of each other, centres closer than
#    OVERLAP_CENTRE × the larger radius, the smaller centre inside the larger polygon if any
#    (shape + point of the same type: the point inside the shape or within its radius);
#  - their names agree: the whole *name key* of one (its English label without designation
#    words — national park, reserve, heritage… — and without generic geographic words — mount,
#    lake, island…; when nothing is left, the label without designation words, "Grand Canyon")
#    is among the words of some label of the other (any app language, NE name fields: Wikidata
#    labels act as aliases, "Eryri" is the Spanish/French label of Snowdonia). One shared word is
#    not enough ("Tajik National Academy of Sciences Range" / Pamir National Park, "Taman
#    Nasional Laponia" / "Taman Nasional Sarek");
#  - a protected area and a landmass (OVERLAP_LANDMASS: island, island group, peninsula) only
#    when the protected area's whole key is among the landmass's names, i.e. it is named after
#    the island (Siberut National Park, Isle Royale, Rakiura National Park / Stewart
#    Island/Rakiura): a site on an island is not the island (Laurisilva of Madeira, the Amami
#    heritage site, Dunes of Texel National Park);
#  - a NE shape and a Wikidata point of the same type (the point inside the shape): one shared
#    name word is enough (Tiligul Liman / Tylihul Estuary).
# Pairs with the same name key both ways go first (Shantar Islands National Park -> Shantar
# Islands rather than Bolshoy Shantar), then the closer ones.
# Shape + point pairs are merged first, so the shape carries the point's QID and position into
# the merges with protected areas (Jostedalsbreen + Jostedal Glacier + Jostedalsbreen NP).
# The one with a shape (then more sitelinks) is kept; it takes the UNESCO flag, the larger disk
# (point objects) and the specific type when it was only "heritage". No chains through a dropped
# object: each merge is checked on its own pair.
OVERLAP_PROTECTED = {"national_park", "heritage"}
OVERLAP_NATURAL = {"range", "glacier", "plateau", "canyon", "valley", "desert", "plain",
                   "region_natural", "wetland", "delta", "island", "island_group", "lake",
                   "volcano", "salt_lake"}
OVERLAP_LANDMASS = {"island", "island_group", "peninsula"}
OVERLAP_RATIO = 0.3
OVERLAP_CENTRE = 0.5
# Designation words (protected areas, in the app languages after norm_name) and filler words:
# never part of a name key.
OVERLAP_DESIGNATION = set("""
national nationalpark nationalparks nationale nationaal nationaux nazionale nacional nacionales
narodowy narodni nasional milli ulusal parki park parks parc parque parco parcul taman vuon quoc
reserve reserva riserva reservat rezerwat naturale nature natural naturpark naturreservat
natuurreservaat protected protegida protegido area areas conservation world heritage site sites
unesco biosphere wilderness koruma alani alanı khu bao ton
with della delle dello degli from their
""".split())
# Generic geographic words: part of a name key only when nothing else is left.
OVERLAP_GENERIC = set("""
marine forest forests mount mountain mountains monts montes monti montagne montagnes montanas
gebirge gory pegunungan range ranges sierra cordillera massif glacier glaciers glaciar
ghiacciaio gletscher lodowiec buzul icefield ice cap lake lakes lago laghi lacs lacul jezioro
danau gola valley valle vallee canyon canon gorge desert desierto deserto plateau meseta
altopiano hochebene island islands isla islas isle iles ilha ilhas isola isole insel inseln
wyspa wyspy pulau adasi region regional upper lower north south east west northern southern
eastern western great grand greater little lesser saint sankt santa santo sainte
""".split())

# Equivalent sitelinks of a Natural Earth feature without a Wikidata item, by scalerank.
SCALERANK_SITELINKS = [300, 200, 120, 80, 50, 30, 20, 12, 8, 5, 3, 2, 1, 1, 1]
# ... capped for physical features (not countries, regions, cities): a NE scalerank 0 ice shelf
# or lake centreline without a Wikidata item is no Mont Blanc (Abbott Ice Shelf, Rennick
# Glacier, McLeod Bay had 300). Glaciers and ice shelves (mostly Antarctic, many unvisited
# names) lower still.
NO_QID_MAX_SITELINKS = {"glacier": 20, "default": 30}
NO_QID_UNCAPPED = {"country", "region", "city"}

# Polygons section ("what is under us"): which NE layers, simplification tolerance (km), rings
# below POLY_MIN_RING_KM2 are dropped (small islands do not matter for "under us").
POLY_SOURCES = [("ne_10m_admin_0_countries", "country", 2.0),
                ("ne_10m_admin_1_states_provinces", "region", 3.0),
                ("ne_10m_geography_marine_polys", None, 2.0)]   # code from NE_POLY_LAYERS
# Admin-1 is "meaningful" only where its units are regions, not boroughs: a country's admin-1
# polygons are all dropped when the median unit is smaller than this (UK: 232 units, median
# 288 km² — London boroughs, metropolitan districts; also Slovenia, Latvia, North Macedonia,
# Malta and small island states). Whole countries, so "under us" never shows a patchwork.
ADMIN1_MIN_MEDIAN_KM2 = 500
# Where admin-1 is dropped as too fine, NE map units (admin_0_map_units) fill the gap when the
# country has at least two and they are not fine themselves (median >= ADMIN1_MIN_MEDIAN_KM2;
# not the atolls of US Minor Outlying Islands, Antigua / Barbuda, Cocos / Christmas): United Kingdom -> England, Scotland, Wales, Northern Ireland (type
# "region"; names from the NE name_xx fields, QID from NE wikidataid). Elsewhere map units are
# not used: they are either the whole country, overseas parts that admin-1 already has (French
# Guiana, Azores, Svalbard) or a level above admin-1 (Belgian regions over provinces, Vojvodina,
# Iraqi Kurdistan, Zanzibar), which would make "under us" three names deep.
MAP_UNITS = "ne_10m_admin_0_map_units"
MAP_UNITS_MIN_PER_COUNTRY = 2
MEGA_POLY_TOL_KM = 3.0         # mega areas (below) also go to the polygons section
POLY_MIN_RING_KM2 = 10.0
POLY_QUANT = 1e-3              # polygon vertices in units of 1e-3° (zigzag varint deltas)

# Point sampling of areas and lines (km).
STEP_AREA_DIVISOR = 8          # contour step = sqrt(area) / 8 ...
STEP_MIN_KM, STEP_MAX_KM = 4.0, 25.0   # ... clamped to this range
INTERIOR_STEP_FACTOR = 1.5     # interior grid step = contour step * this ...
INTERIOR_MAX_POINTS = 300      # ... or larger, so that about this many points fit ...
INTERIOR_MAX_STEP_KM = 50.0    # ... but never sparser than this
SINGLE_IF_DIAMETER_KM = 10.0   # areas smaller than this (bbox diagonal) become one point
# Areas at least this big get no interior points: they go to the polygons section ("under us")
# instead; their contour is kept only where the edge is a visible line (coast, ice edge).
MEGA_AREA_KM2 = 50_000
MEGA_EDGE_TYPES = {"island", "peninsula", "glacier", "desert", "sea", "bay", "strait", "lake",
                   "reservoir", "salt_lake"}
LINE_STEP_DIVISOR = 24         # river step = length / 24, clamped
LINE_STEP_MIN_KM, LINE_STEP_MAX_KM = 5.0, 25.0

# Name files: app language -> Wikidata language chain; NE name field fills gaps.
APP_LANGS = [("en", ["en"], "name_en"), ("ru", ["ru"], "name_ru"), ("de", ["de"], "name_de"),
             ("es", ["es"], "name_es"), ("fr", ["fr"], "name_fr"), ("it", ["it"], "name_it"),
             ("pt-BR", ["pt-br", "pt"], "name_pt"), ("pl", ["pl"], "name_pl"),
             ("tr", ["tr"], "name_tr"), ("uk", ["uk"], "name_uk"), ("ar", ["ar"], "name_ar"),
             ("hi", ["hi"], "name_hi"), ("id", ["id"], "name_id"), ("ja", ["ja"], "name_ja"),
             ("ko", ["ko"], "name_ko"), ("kk", ["kk", "kk-cyrl"], None),
             ("vi", ["vi"], "name_vi"), ("zh-CN", ["zh-cn", "zh-hans", "zh"], "name_zh")]
# Second-choice language before English (label and description): Kazakh readers get Russian
# when there is no Kazakh name (kk -> kk-cyrl -> ru -> en). The fallback is stored in the file.
LANG_FALLBACK = {"kk": (["ru"], "name_ru")}
DESC_MAX_CHARS = 120

# Binary layout (FORMAT.md)
MAGIC_BASE, MAGIC_NAMES = b"SKYS", b"SKYN"
VERSION = 2                     # v2: 8-byte points, OBJECTS byte 5 = flags2
HEADER = struct.Struct(">4sHHHHIIIIIIIIII")     # 52 bytes, padded to 64 (v2: + QIDS offset)
HEADER_BYTES = 64
OBJECT = struct.Struct(">BBBBBBHH")             # 10 bytes
POINT = struct.Struct(">HHI")                   # lat, lon offsets in the cell (1/65536°), obj << 8 | kind -> 8
POINT_FRAC = 65536
GRID_CELLS = 180 * 360
POLY_DIR = struct.Struct(">IiiiiI")             # object u32, bbox (1e-5°), data offset -> 24
SHAPES_FILE = "sights-shapes.bin.gz"
NAMES_HEADER = struct.Struct(">4sHHI8s")        # magic, version, reserved, count, lang -> 20

# =============================================================================================
# encodings
# =============================================================================================

def enc_value(x):
    """u16: 0 = unknown; bit 15 = negative; low 15 bits = 1 + round(2048·log10(1 + |x|))."""
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return 0
    v = 1 + round(2048 * math.log10(1 + abs(x)))
    v = min(v, 0x7FFF)
    return v | (0x8000 if x < 0 else 0)


def dec_value(v):
    if v == 0:
        return None
    m = 10 ** (((v & 0x7FFF) - 1) / 2048) - 1
    return -m if v & 0x8000 else m


def enc_radius(km):
    """u8: radius = 50 m · 2^(v/16); 0 = unknown."""
    if not km or km <= 0:
        return 0
    return max(1, min(255, round(16 * math.log2(km * 1000 / 50))))


def dec_radius(v):
    return 0.0 if v == 0 else 0.05 * 2 ** (v / 16)


def enc_step(km):
    """u8: sampling step in 0.25 km units (0 = single point)."""
    return 0 if not km else max(1, min(255, round(km * 4)))


def dec_step(v):
    return v / 4


def enc_prominence(sitelinks):
    """u8: round(64·log10(1 + sitelinks))."""
    return max(0, min(255, round(64 * math.log10(1 + max(0, sitelinks)))))


def dec_prominence(p):
    return 10 ** (p / 64) - 1


def cell_of(lat, lon):
    r = min(179, max(0, int(math.floor(lat)) + 90))
    c = min(359, max(0, int(math.floor(lon)) + 180))
    return r * 360 + c


def qid_num(qid):
    """u32 numeric part of a Wikidata QID ("Q84" -> 84), 0 = none."""
    if qid and qid[0] == "Q" and qid[1:].isdigit() and int(qid[1:]) < 1 << 32:
        return int(qid[1:])
    return 0


def enc_point(lat, lon):
    """(cell, lat offset, lon offset): offsets from the cell's south-west corner in 1/65536°
    (1.7 m), clamped to 0..65535 (lat 90 and lon 180 fall into the last row / column)."""
    c = cell_of(lat, lon)
    r, k = divmod(c, 360)
    fl = min(POINT_FRAC - 1, max(0, round((lat - (r - 90)) * POINT_FRAC)))
    fo = min(POINT_FRAC - 1, max(0, round((lon - (k - 180)) * POINT_FRAC)))
    return c, fl, fo


def dec_point(cell, fl, fo):
    r, k = divmod(cell, 360)
    return r - 90 + fl / POINT_FRAC, k - 180 + fo / POINT_FRAC


# =============================================================================================
# loading
# =============================================================================================

def wkt_points(s):
    out = []
    for c in (s or "").split("|"):
        if c.startswith("Point("):
            try:
                lon, lat = map(float, c[6:-1].split())
            except ValueError:
                continue
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                out.append((lat, lon))
    return out


def medoid(pts):
    if len(pts) <= 2:
        return pts[0]
    return min(pts, key=lambda p: sum(geo.haversine_km(p[0], p[1], q[0], q[1]) for q in pts))


def nums(s):
    out = []
    for v in (s or "").split("|"):
        try:
            out.append(float(v))
        except ValueError:
            pass
    return out


class WdItem:
    __slots__ = ("qid", "types", "classes", "sitelinks", "coord", "props", "countries", "p757")

    def __init__(self, qid):
        self.qid = qid
        self.types = []
        self.classes = set()
        self.sitelinks = 0
        self.coord = None
        self.props = {}
        self.countries = ""
        self.p757 = False


def load_wd(d, stats):
    """All item files of one Wikidata run, merged by QID."""
    from fetch_wikidata import TYPES as WD_TYPES
    items = {}
    raw_counts = collections.Counter()
    for p in sorted(glob.glob(os.path.join(d, "*.json.gz"))):
        f = os.path.basename(p)
        if f.startswith(("classes-", "labels-")):
            continue
        t = max((k for k in WD_TYPES if f == k + ".json.gz" or f.startswith(k + "-")), key=len)
        with gzip.open(p) as fh:
            rows = json.load(fh)["results"]["bindings"]
        for b in rows:
            qid = b["item"]["value"].rsplit("/", 1)[1]
            it = items.get(qid)
            if it is None:
                it = items[qid] = WdItem(qid)
            if t not in it.types:
                it.types.append(t)
                raw_counts[t] += 1
            it.sitelinks = max(it.sitelinks, int(b.get("sitelinks", {}).get("value", 0)))
            it.classes.update(c for c in b.get("classes", {}).get("value", "").split("|") if c)
            if it.coord is None:
                pts = wkt_points(b.get("coords", {}).get("value"))
                if pts:
                    it.coord = medoid(pts)
            it.countries = it.countries or b.get("countries", {}).get("value", "")
            for k, v in b.items():
                if k.endswith("s") and k[0] == "P" and k[1:-1].isdigit():
                    p_ = k[:-1]
                    if p_ == "P757":
                        it.p757 = it.p757 or bool(v["value"])
                        continue
                    vals = nums(v["value"])
                    lo, hi = BOUNDS.get(p_, (-1e300, 1e300))
                    if p_ == "P2044" and vals and max(vals) > MAX_ELEVATION:
                        it.props["_too_high"] = max(vals)
                    vals = [x for x in vals if lo <= x <= hi]
                    if vals:
                        it.props[p_] = max(vals + [it.props.get(p_, -1e300)])
    stats["wd_raw_per_type"] = dict(raw_counts)
    stats["wd_items"] = len(items)
    return items


def settlement_good_classes(d):
    p = os.path.join(d, "classes-settlement.json.gz")
    with gzip.open(p) as fh:
        rows = json.load(fh)["results"]["bindings"]
    good, bad = set(), set()
    for b in rows:
        q = b["cls"]["value"].rsplit("/", 1)[1]
        (bad if SETTLEMENT_BAD_LABEL.search(b.get("label", {}).get("value", "")) else good).add(q)
    return good, bad


_ESC = re.compile(r'\\(u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|.)')


def _unescape(s):
    def rep(m):
        e = m.group(1)
        if e[0] in "uU":
            return chr(int(e[1:], 16))
        return {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f"}.get(e, e)
    return _ESC.sub(rep, s) if "\\" in s else s


_LIT = re.compile(r'^"(.*)"@([A-Za-z-]+)$', re.S)


def load_en_labels(d):
    """{qid: English label, else the language-independent "mul" label} for all items."""
    out = {}
    for p in sorted(glob.glob(os.path.join(d, "labels-*.tsv.gz"))):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            next(fh)
            for line in fh:
                if '"@en\t' not in line and '"@mul\t' not in line:
                    continue
                parts = line.split("\t")
                m = _LIT.match(parts[1]) if len(parts) > 1 and parts[1] else None
                if m and m.group(2) in ("en", "mul"):
                    qid = parts[0][parts[0].rfind("/") + 1:].rstrip(">")
                    if m.group(2) == "en" or qid not in out:
                        out[qid] = _unescape(m.group(1))
    return out


_ABBR = [(re.compile(r"\bmts?\.?(?=\s|$)"), "mount"), (re.compile(r"\bi\.(?=\s|$)"), "island"),
         (re.compile(r"\bl\.(?=\s|$)"), "lake"), (re.compile(r"\bmount(ains)?\b"), "mount")]


def norm_name(s):
    """Loose key for name matching: case, accents, punctuation and a few NE abbreviations."""
    s = unicodedata.normalize("NFKD", s or "").casefold()
    s = "".join(c for c in s if not unicodedata.combining(c))
    for rx, r in _ABBR:
        s = rx.sub(r, s)
    s = re.sub(r"[^\w]+", " ", s).strip()
    return s


def load_labels(d, wanted):
    """{qid: {lang: label}}, {qid: {lang: description}} for wanted QIDs (lang lower-case)."""
    lab = collections.defaultdict(dict)
    desc = collections.defaultdict(dict)
    for p in sorted(glob.glob(os.path.join(d, "labels-*.tsv.gz"))):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            next(fh)
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 3:
                    continue
                qid = parts[0][parts[0].rfind("/") + 1:].rstrip(">")
                if qid not in wanted:
                    continue
                for col, dst in ((1, lab), (2, desc)):
                    if parts[col]:
                        m = _LIT.match(parts[col])
                        if m:
                            dst[qid][m.group(2).lower()] = _unescape(m.group(1))
    return lab, desc


# =============================================================================================
# objects
# =============================================================================================

class Obj:
    __slots__ = ("code", "flags", "sitelinks", "radius_km", "step_km", "value", "value2", "qid",
                 "ne_names", "points", "rings", "src", "extra")

    def __init__(self, key, src):
        self.code = CODE[key]
        self.flags = 0
        self.sitelinks = 0
        self.radius_km = 0.0
        self.step_km = 0.0
        self.value = None
        self.value2 = None
        self.qid = None
        self.ne_names = {}
        self.points = []           # (lat, lon, kind)
        self.rings = None          # polygon rings for the POLYGONS section [(lon, lat)]
        self.src = src
        self.extra = {}

    @property
    def key(self):
        return TYPES[self.code][0]


def ne_sitelinks(rec):
    try:
        sr = int(float(rec.get("scalerank") or 10))
    except ValueError:
        sr = 10
    return SCALERANK_SITELINKS[max(0, min(len(SCALERANK_SITELINKS) - 1, sr))]


def ne_names(rec):
    out = {}
    for _, _, f in APP_LANGS:
        if f and rec.get(f):
            out[f] = rec[f]
    nm = rec.get("name") or rec.get("name_en") or ""
    if nm:
        out["name"] = nm.title() if nm.isupper() and len(nm) > 3 else nm
    return out


def city_radius_km(pop):
    dens = CITY_DENSITY * max(1.0, pop / 1e5) ** CITY_DENSITY_EXP
    return min(CITY_RADIUS_KM[1], max(CITY_RADIUS_KM[0], math.sqrt(pop / dens / math.pi)))


def point_radius_km(key, rule, it):
    """Visible radius of a Wikidata point object (km) and whether it is a default guess."""
    p = it.props
    if rule == "city":
        pop = p.get("P1082")
        return (city_radius_km(pop) if pop else DEFAULT_RADIUS_KM[key]), not pop
    if rule == "relief":
        prom = p.get("P2660")
        elev = p.get("P2044")
        if prom is None and elev is None:
            return DEFAULT_RADIUS_KM[key], True
        h = prom if prom is not None else max(300.0, 0.25 * elev)
        return min(15.0, max(1.0, 2 * h / 1000)), prom is None
    if rule == "area":
        a = p.get("P2046")
        return (min(POINT_RADIUS_MAX_KM, math.sqrt(a / 1e6 / math.pi)), False) if a else \
            (DEFAULT_RADIUS_KM[key], True)
    if rule == "length":       # elongated: equivalent disk of an L × L/8 strip
        L = p.get("P2043")
        return (min(POINT_RADIUS_MAX_KM / 3, max(DEFAULT_RADIUS_KM[key] / 2, 0.2 * L / 1000)), False) \
            if L else (DEFAULT_RADIUS_KM[key], True)
    if rule == "diameter":
        dm = p.get("P2386")
        return (dm / 2000, False) if dm else (DEFAULT_RADIUS_KM[key], True)
    if rule == "height":
        h = p.get("P2048")
        return (max(DEFAULT_RADIUS_KM[key], h / 1000), False) if h else (DEFAULT_RADIUS_KM[key], True)
    return DEFAULT_RADIUS_KM[key], True


def set_values(o, it, area_km2=None, length_km=None):
    """value / value2 in the type's natural unit (FORMAT.md, "Values")."""
    p = it.props if it else {}
    k = o.key
    if k == "city":
        pop = p.get("P1082") or o.extra.get("ne_pop")
        o.value = pop
        o.value2 = (p.get("P2046") or 0) / 1e6 or None
    elif k in ("mountain", "volcano"):
        o.value = p.get("P2044", o.extra.get("ne_elev"))
        o.value2 = p.get("P2660")
    elif k in ("river", "canal", "range", "canyon", "valley", "strait"):
        o.value = length_km or ((p.get("P2043") or 0) / 1000 or None)
        o.value2 = (p.get("P4511") if k == "canyon" else p.get("P2044")) if k != "river" else \
            ((p.get("P2053") or 0) / 1e6 or None)
    elif k == "waterfall":
        o.value = p.get("P2048")
        o.value2 = p.get("P2044")
    elif k == "dam":
        o.value = p.get("P2048")
        o.value2 = (p.get("P2043") or 0) / 1000 or None
    elif k == "bridge":
        o.value = (p.get("P2043") or 0) / 1000 or None
        o.value2 = p.get("P2787")
    elif k == "crater":
        o.value = (p.get("P2386") or 0) / 1000 or None
    else:   # areas
        o.value = area_km2 or ((p.get("P2046") or 0) / 1e6 or None)
        o.value2 = p.get("P2044")


def wd_passes(t, it):
    rule = WD_RULES.get(t)
    if rule is None:
        return False
    _, alts, sl_any, _ = rule
    if sl_any is not None and it.sitelinks >= sl_any:
        return True
    for prop, mn, slmin in alts:
        v = it.props.get(prop)
        if v is not None and v >= mn and it.sitelinks >= slmin:
            return True
    return False


def parts_gap_km(a, b, most=300):
    """Distance between two shapes, vertex to vertex (of at most [most] vertices each, so for big
    shapes a little too much)."""
    pa, pb = ([p for r in x for p in r] for x in (a, b))
    pa, pb = (p[::max(1, -(-len(p) // most))] for p in (pa, pb))
    return min(geo.haversine_km(p[1], p[0], q[1], q[0]) for p in pa for q in pb)


def off_shape_km(coord, rings):
    """How far a (lat, lon) lies outside a shape, 0 inside."""
    lat, lon = coord
    if geo.point_in_rings(lon, lat, rings):
        return 0.0
    return min(geo.haversine_km(lat, lon, p[1], p[0]) for r in rings for p in r)


def is_fresh(classes, texts):
    """Wikidata calls a lake fresh and nowhere salt (FRESH_*, SALT_*)."""
    if classes & SALT_CLASSES or any(SALT_TEXT.search(t) for t in texts):
        return False
    return bool(classes & FRESH_CLASSES) or any(FRESH_TEXT.search(t) for t in texts)


def without_polders(rings):
    """Lake rings with every POLDER_* hole joined to the land; the same list if there is none."""
    for hole in rings:
        if shapes.signed_area(hole) <= 0:
            continue
        for outer in rings:
            if shapes.signed_area(outer) >= 0 or \
                    geo.ring_area_km2(hole) < POLDER_MIN_SHARE * geo.ring_area_km2(outer) or \
                    shapes._inside_share(hole, outer) < 0.5:
                continue
            ring = _join_hole(outer, hole)
            if ring:
                rest = [r for r in rings if r is not hole and r is not outer]
                inner = [r for r in rest if shapes.signed_area(r) > 0 and
                         shapes._inside_share(r, outer) >= 0.5 > shapes._inside_share(r, ring)]
                return without_polders([ring] + [r for r in rest if all(r is not x for x in inner)])
    return rings


def _join_hole(outer, hole):
    """The clockwise outer ring that runs along the hole instead of round its channels, or None."""
    o, h = (r[:-1] if r[0] == r[-1] else list(r) for r in (outer, hole))
    n = len(h)
    width = [min(shapes._edge_km(y, x, o)) for x, y in h]
    limit = POLDER_CHANNEL_SHARE * math.sqrt(geo.ring_area_km2(o) - geo.ring_area_km2(h))
    i = min(range(n), key=lambda k: width[k])
    if width[i] > POLDER_PINCH_KM:
        return None
    best = (0.0, 0, 0)                          # length of the channel, direction, its other end
    for way in (1, -1):
        length, k = 0.0, i
        while width[(k + way) % n] <= limit and (k + way) % n != i:
            length += geo.seg_km(*h[k], *h[(k + way) % n])
            k = (k + way) % n
        best = max(best, (length, way, k))
    length, way, j = best
    if length < POLDER_MIN_THIN * geo.path_length_km(h + h[:1]):
        return None

    def shore(p):                               # the vertex of the outer ring across the channel
        return min(range(len(o)), key=lambda k: geo.seg_km(*p, *o[k]))

    def run(r, a, b):
        return [r[(a + k) % len(r)] for k in range((b - a) % len(r) + 1)]
    # both rings have the water on their right: keep the shore and the part of the hole's edge
    # that do not border the channel
    if way > 0:
        ring = run(o, shore(h[i]), shore(h[j])) + run(h, j, i)
    else:
        ring = run(o, shore(h[j]), shore(h[i])) + run(h, i, j)
    return ring + ring[:1]


def sample_area(o, rings, area_km2, perimeter_km):
    """Contour + interior points of an area; small areas collapse to one point."""
    lons = [p[0] for r in rings for p in r]
    lats = [p[1] for r in rings for p in r]
    diag = geo.haversine_km(min(lats), min(lons), max(lats), max(lons))
    cx, cy = geo.centroid(rings)
    if diag <= SINGLE_IF_DIAMETER_KM or area_km2 <= 0:
        o.points = [(cy, cx, K_SINGLE | K_ANCHOR)]
        o.radius_km = max(0.3, math.sqrt(max(area_km2, 0.1) / math.pi))
        return
    step = min(STEP_MAX_KM, max(STEP_MIN_KM, math.sqrt(area_km2) / STEP_AREA_DIVISOR))
    istep = min(INTERIOR_MAX_STEP_KM, max(step * INTERIOR_STEP_FACTOR,
                                          math.sqrt(area_km2 / INTERIOR_MAX_POINTS)))
    mega = area_km2 >= MEGA_AREA_KM2
    o.radius_km = math.sqrt(area_km2 / math.pi)
    if mega:
        o.flags |= F_POLYGON
        o.rings = rings
        if o.key not in MEGA_EDGE_TYPES:
            o.points = []
            return
    pts = []
    for r in rings:
        if geo.ring_area_km2(r) < step * step / 4 and len(rings) > 1:
            continue           # tiny islets/holes of a multi-ring shape
        for lon, lat in geo.sample_path(r, step, closed=True):
            pts.append((lat, lon, K_CONTOUR))
    inner = [] if mega else geo.interior_grid(rings, istep)
    for lon, lat in inner:
        pts.append((lat, lon, K_INTERIOR))
    if not pts:
        pts = [(cy, cx, K_SINGLE)]
    # anchor: point nearest to the centroid (interior preferred)
    cand = [i for i, p in enumerate(pts) if p[2] == K_INTERIOR] or list(range(len(pts)))
    a = min(cand, key=lambda i: (pts[i][0] - cy) ** 2 + ((pts[i][1] - cx) * math.cos(math.radians(cy))) ** 2)
    pts[a] = (pts[a][0], pts[a][1], pts[a][2] | K_ANCHOR)
    o.points = pts
    o.step_km = step if not inner else min(step, istep)
    o.extra["istep"] = istep
    o.flags |= F_AREA


def sample_line(o, parts, length_km):
    step = min(LINE_STEP_MAX_KM, max(LINE_STEP_MIN_KM, length_km / LINE_STEP_DIVISOR))
    pts = []
    for part in parts:
        for lon, lat in geo.sample_path(part, step):
            pts.append((lat, lon, K_LINE))
    if not pts:
        return
    mid = len(pts) // 2
    pts[mid] = (pts[mid][0], pts[mid][1], K_LINE | K_ANCHOR)
    o.points = pts
    o.step_km = step
    o.flags |= F_LINE
    o.radius_km = length_km / 2


class Builder:
    def __init__(self, ne_dir, wd_dir, stats):
        self.ne_dir = ne_dir
        self.wd_dir = wd_dir
        self.stats = stats
        self.objects = []
        self.used_qids = set()
        self.ne_kept = collections.Counter()
        self.ne_dropped = collections.Counter()

    def layer(self, name):
        return geo.read_layer(os.path.join(self.ne_dir, name + ".zip"))[1]

    def wd(self, qid):
        return self.items.get(qid) if qid else None

    def junk(self, it):
        return bool(it.classes & JUNK_CLASSES) or "_too_high" in it.props

    def attach(self, o, rec):
        """Join a NE feature to its Wikidata item (names, sitelinks, attributes)."""
        qid = (rec.get("wikidataid") or "").strip()
        o.extra.pop("no_wd", None)
        o.ne_names = ne_names(rec)
        it = self.wd(qid)
        if it is not None and not self.junk(it):
            o.qid = qid
            o.sitelinks = it.sitelinks
            if it.qid in self.unesco:
                o.flags |= F_UNESCO
        else:                                  # no item, or a junk item: keep NE data only
            o.qid = qid or None
            o.sitelinks = ne_sitelinks(rec)
            if o.key not in NO_QID_UNCAPPED:
                o.sitelinks = min(o.sitelinks, NO_QID_MAX_SITELINKS.get(
                    o.key, NO_QID_MAX_SITELINKS["default"]))
            o.extra["no_wd"] = True
        return it if o.qid and not o.extra.get("no_wd") else None

    def named(self, o):
        return bool(o.ne_names) or (o.qid in self.label_qids)

    # ---- Natural Earth polygons ----------------------------------------------------------
    def fresh_lakes(self):
        """QIDs of the "Alkaline Lake" records that Wikidata calls fresh (is_fresh)."""
        qids = {rec.get("wikidataid") for layer, m in NE_POLY_LAYERS.items() if "Alkaline Lake" in m
                for rec, _ in self.layer(layer) if rec.get("featurecla") == "Alkaline Lake"} & set(self.items)
        lab, desc = load_labels(self.wd_dir, qids)
        langs = {c for _, chain, _ in APP_LANGS for c in chain}
        return {q for q in qids if is_fresh(self.items[q].classes, [
            t for c, t in desc.get(q, {}).items() if c in langs])}

    def ne_polygons(self, glacier_points):
        apart = []                             # see JOIN_*: records with the QID of a far one
        for layer, mapping in NE_POLY_LAYERS.items():
            for rec, g in self.layer(layer):
                key = mapping.get(rec.get("featurecla"), "?")
                if key == "?":
                    self.ne_dropped[(layer, "class " + rec.get("featurecla", ""))] += 1
                    continue
                if key is None or g is None or g[0] != "polygon":
                    self.ne_dropped[(layer, "class " + rec.get("featurecla", ""))] += 1
                    continue
                rings = [r for r in g[1] if len(r) >= 3]
                if key in LAKE_KEYS:
                    whole, rings = rings, without_polders(rings)
                    if rings is not whole:
                        self.stats.setdefault("polders_cut", []).append(rec.get("name"))
                area = geo.polygon_area_km2(rings)
                if key == "salt_lake" and rec.get("wikidataid") in self.fresh:
                    key = "lake"
                    self.stats_retyped[f"{layer}: {rec.get('featurecla')} -> lake"] += 1
                o = Obj(key, layer)
                o.extra["rec"] = rec
                it = self.attach(o, rec)
                if key == "glacier" and not o.ne_names.get("name") and o.qid is None:
                    qid = self.glacier_join(rings, glacier_points, area)
                    if qid:
                        rec = dict(rec, wikidataid=qid)
                        it = self.attach(o, rec)
                        o.extra["qid_approx"] = True
                        self.stats_name_join[layer + " (glacier inside)"] += 1
                if it is None and o.ne_names:
                    qid = self.name_join(o, rings=rings)
                    if qid:
                        rec = dict(rec, wikidataid=qid)
                        it = self.attach(o, rec)
                        o.extra["qid_approx"] = True
                        self.stats_name_join[layer] += 1
                if key in RETYPE_AS_GLACIER and it is not None and "glacier" in it.types and \
                        RETYPE_AS_GLACIER[key] not in it.types:
                    key = "glacier"            # Vatnajökull: NE "Range/mtn", Wikidata ice cap
                    o.code = CODE[key]
                    self.stats_retyped[f"{layer}: {rec.get('featurecla')} -> glacier"] += 1
                minarea = NE_MIN_AREA_KM2.get(key, NE_MIN_AREA_KM2["default"])
                if area < minarea:
                    self.ne_dropped[(layer, f"area < {minarea} km²")] += 1
                    continue
                if layer.startswith("ne_10m_lakes_") and o.extra.get("no_wd") and \
                        area < NE_REGIONAL_NO_QID_MIN_KM2:
                    self.ne_dropped[(layer, f"no Wikidata item, area < {NE_REGIONAL_NO_QID_MIN_KM2} km²")] += 1
                    continue
                if not self.named(o):
                    if key == "glacier" and area >= UNNAMED_GLACIER_MIN_KM2:
                        o.extra["unnamed"] = True
                        o.sitelinks = UNNAMED_SITELINKS
                        self.ne_kept[layer + " (unnamed)"] += 1
                    else:
                        self.ne_dropped[(layer, "no name")] += 1
                        continue
                # parts of one feature: same QID, or same name in the same layer, close together
                nk = (layer, norm_name(o.ne_names.get("name", ""))) if o.ne_names.get("name") else None
                first = next((f for k in (o.qid, nk) if k for f in self.parts_of[k]
                              if self.one_feature(f, o, it, rings, area)), None)
                if first is not None:
                    self.merge_parts(first, rings, area)
                    if o.qid and not first.qid and o.qid not in self.used_qids:
                        first.qid, first.sitelinks = o.qid, o.sitelinks
                        first.extra["qid_approx"] = o.extra.get("qid_approx", False)
                        first.extra.pop("no_wd", None)
                        self.used_qids.add(o.qid)
                        self.parts_of[o.qid].append(first)
                    continue
                if o.qid in self.used_qids:
                    if self.parts_of[o.qid]:
                        apart.append((o, it, rings, area))
                    else:
                        self.ne_dropped[(layer, "qid used by another object")] += 1
                    continue
                self.add_area(o, it, rings, area, nk)
        self.stats["ne_same_name_apart"] = [self.split_off(*a) for a in apart]

    def add_area(self, o, it, rings, area, name_key=None):
        """A new object with a Natural Earth shape."""
        if o.qid:
            self.used_qids.add(o.qid)
            self.parts_of[o.qid].append(o)
        if name_key:
            self.parts_of[name_key].append(o)
        set_values(o, it, area_km2=area)
        o.extra["area"] = area
        o.extra["rings"] = rings
        if o.key == "ocean":
            o.flags |= F_POLYGON
            o.rings = rings
        else:
            o.extra["perimeter"] = sum(geo.path_length_km(r + r[:1]) for r in rings)
        if o.key in ("sea", "bay", "strait"):
            o.rings = rings
            o.flags |= F_POLYGON
        if o.key in UPRIGHT:
            o.flags |= F_UPRIGHT
        self.objects.append(o)
        self.ne_kept[o.src] += 1

    def one_feature(self, first, o, it, rings, area):
        """JOIN_*: the record [o] (item [it], shape [rings]) is a part of the object [first]."""
        gap = parts_gap_km(first.extra["rings"], rings)
        if gap <= JOIN_NEAR_KM:
            return True
        if gap > max(JOIN_GAP_KM, JOIN_GAP_SHARE * (math.sqrt(first.extra["area"]) + math.sqrt(area))):
            return False
        if o.qid != first.qid:
            return it is None or self.wd(first.qid) is None
        want = it.props.get("P2046") if it else None
        if not want or not it.coord:
            return True
        there = min((off_shape_km(it.coord, r), a) for r, a in (
            (first.extra["rings"], first.extra["area"]), (rings, area)))[1]
        return not JOIN_WHOLE_RATIO[0] <= there / (want / 1e6) <= JOIN_WHOLE_RATIO[1]

    def split_off(self, o, it, rings, area):
        """A record whose QID belongs to a feature far away: the one at the item's position keeps
        the QID, the other one becomes an object of its own. Returns a line for the statistics."""
        first = self.parts_of[o.qid][0]
        if it is not None and it.coord and \
                off_shape_km(it.coord, rings) < off_shape_km(it.coord, first.extra["rings"]):
            self.objects.remove(first)
            self.ne_kept[first.src] -= 1
            self.parts_of[o.qid].remove(first)
            self.add_area(o, it, rings, area)
            o, rings, area = first, first.extra["rings"], first.extra["area"]
        lat, lon = geo.centroid(rings)[::-1]
        where = f"{o.ne_names.get('name')} ({o.key}, {o.qid}) at {lat:.1f} {lon:.1f}, {area:.0f} km²"
        n = Obj(o.key, o.src)
        n.ne_names = o.ne_names
        new, how = self.item_inside(n.key, rings, area), "position"
        if new is None:
            new, how = self.wd(self.name_join(n, rings=rings)), "name"
        self.attach(n, dict(o.extra["rec"], wikidataid=new.qid if new is not None else ""))
        if new is None:
            box = shapes.bbox(rings)
            twin = next((x for x in self.objects if x.key == n.key and x.extra.get("rings") and
                         shapes._same_box(box, shapes.bbox(x.extra["rings"]), 0.0)), None)
            if twin is not None:               # Lake Bolsena, once more under the name Bracciano
                self.ne_dropped[(o.src, "repeats another shape under a wrong name")] += 1
                return where + f": dropped, repeats {twin.ne_names.get('name')} {twin.qid}"
            if n.ne_names.get("name_en", "") in n.ne_names.get("name", ""):
                n.ne_names = {k: v for k, v in n.ne_names.items() if k != "name_en"}     # "Trout"
            if o.src.startswith("ne_10m_lakes_") and area < NE_REGIONAL_NO_QID_MIN_KM2:
                self.ne_dropped[(o.src, f"no Wikidata item, area < {NE_REGIONAL_NO_QID_MIN_KM2} km²")] += 1
                return where + ": dropped, small and without an item"
        else:
            n.extra["qid_approx"] = True
            if how == "position":
                n.ne_names = {}                # the record's names are the other feature's
        self.add_area(n, new, rings, area)
        return where + (f": {new.qid} by {how}" if new is not None else ": without an item")

    def item_inside(self, key, rings, area):
        """The unused Wikidata item of the shape's kind that lies in it and has its area."""
        types, best = JOIN_WD_TYPES.get(key), None
        if not types:
            return None
        box = shapes.bbox(rings)
        for it in self.items.values():
            if it.coord is None or it.qid in self.used_qids or not it.props.get("P2046") or \
                    not box[0] <= it.coord[1] <= box[2] or not box[1] <= it.coord[0] <= box[3] or \
                    not types & set(it.types) or self.junk(it):
                continue
            ratio = area / (it.props["P2046"] / 1e6)
            if JOIN_AREA_RATIO[0] <= ratio <= JOIN_AREA_RATIO[1] and \
                    geo.point_in_rings(it.coord[1], it.coord[0], rings):
                off = (abs(math.log(ratio)), it.qid)
                if best is None or off < best[0]:
                    best = (off, it)
        return best[1] if best else None

    def merge_parts(self, o, rings, area):
        o.extra["rings"] = o.extra["rings"] + rings
        o.extra["area"] += area
        o.extra["perimeter"] = o.extra.get("perimeter", 0) + sum(
            geo.path_length_km(r + r[:1]) for r in rings)
        if o.rings is not None:
            o.rings = o.rings + rings
        if o.value is not None:
            o.value = o.extra["area"]

    def name_join(self, o, rings=None, point=None):
        """Wikidata item with the same English/"mul" label inside the NE polygon (or within
        NAME_JOIN_KM of the NE point), for NE features that have no usable wikidataid."""
        keys = {norm_name(o.ne_names.get(f, "")) for f in ("name", "name_en")} - {""}
        cands = [it for k in keys for it in self.by_label.get(k, ())
                 if it.qid not in self.used_qids and it.coord and not self.junk(it)]
        if not cands:
            return None
        ok = []
        if rings is not None:
            lats = [p[1] for r in rings for p in r]
            lons = [p[0] for r in rings for p in r]
            for it in cands:
                la, lo = it.coord
                if min(lats) - 0.3 <= la <= max(lats) + 0.3 and min(lons) - 0.3 <= lo <= max(lons) + 0.3:
                    ok.append(it)
        else:
            for it in cands:
                if geo.haversine_km(point[0], point[1], it.coord[0], it.coord[1]) <= NAME_JOIN_KM:
                    ok.append(it)
        return max(ok, key=lambda it: it.sitelinks).qid if ok else None

    def glacier_join(self, rings, glacier_points, area_km2):
        lons = [p[0] for r in rings for p in r]
        lats = [p[1] for r in rings for p in r]
        bb = (min(lats), min(lons), max(lats), max(lons))
        best = None
        for lat, lon, it in glacier_points:
            if {"mountain", "peak", "volcano"} & set(it.types):
                continue          # a summit inside an ice field stays a summit
            if bb[0] <= lat <= bb[2] and bb[1] <= lon <= bb[3] and geo.point_in_rings(lon, lat, rings):
                a = it.props.get("P2046")
                ok = (a / 1e6 >= GLACIER_JOIN_MIN_SHARE * area_km2) if a else \
                    it.sitelinks >= GLACIER_JOIN_MIN_SITELINKS
                if not ok:
                    continue
                key = (it.sitelinks, a or 0)
                if best is None or key > best[0]:
                    best = (key, it.qid)
        return best[1] if best else None

    # ---- Natural Earth lines (rivers) ----------------------------------------------------
    def ne_rivers(self):
        groups = collections.OrderedDict()
        for layer in NE_LINE_LAYERS:
            regional = layer != NE_LINE_LAYERS[0]
            for rec, g in self.layer(layer):
                key = RIVER_CLASSES.get(rec.get("featurecla"))
                if key is None or g is None:
                    self.ne_dropped[(layer, "class " + rec.get("featurecla", ""))] += 1
                    continue
                qid = (rec.get("wikidataid") or "").strip()
                nm = rec.get("name") or rec.get("name_en")
                if not qid and not nm:
                    self.ne_dropped[(layer, "no name")] += 1
                    continue
                gk = qid or (layer, nm, rec.get("rivernum"))
                grp = groups.setdefault(gk, {"recs": [], "parts": [], "regional": regional,
                                             "key": key})
                grp["recs"].append(rec)
                grp["parts"].extend(g[1])
                grp["regional"] = grp["regional"] and regional
        for gk, grp in groups.items():
            rec = min(grp["recs"], key=lambda r: float(r.get("scalerank") or 99))
            if not rec.get("wikidataid") and isinstance(gk, str):
                rec = dict(rec, wikidataid=gk)
            o = Obj(grp["key"], "rivers")
            it = self.attach(o, rec)
            length = sum(geo.path_length_km(p) for p in grp["parts"])
            mn = RIVER_MIN_KM["regional" if grp["regional"] else "global"]
            wl = (it.props.get("P2043") or 0) / 1000 if it else 0
            if max(length, wl) < mn:
                self.ne_dropped[("rivers", f"length < {mn} km")] += 1
                continue
            if not self.named(o):
                self.ne_dropped[("rivers", "no name")] += 1
                continue
            if o.qid in self.used_qids:
                self.ne_dropped[("rivers", "qid used by another shape")] += 1
                continue
            if o.qid:
                self.used_qids.add(o.qid)
            set_values(o, it, length_km=wl or length)
            o.extra["parts"] = grp["parts"]
            o.extra["length"] = length
            self.objects.append(o)
            self.ne_kept["rivers"] += 1

    # ---- Natural Earth points ------------------------------------------------------------
    def ne_points(self):
        for layer, mapping in NE_POINT_LAYERS.items():
            for rec, g in self.layer(layer):
                key = mapping.get(rec.get("featurecla"), None)
                if key is None or g is None or g[0] != "point":
                    self.ne_dropped[(layer, "class " + rec.get("featurecla", ""))] += 1
                    continue
                qid = (rec.get("wikidataid") or "").strip()
                it0 = self.wd(qid)
                if it0 is not None and key == "mountain" and "volcano" in it0.types:
                    key = "volcano"
                o = Obj(key, layer)
                it = self.attach(o, rec)
                if it is None and o.ne_names:
                    q2 = self.name_join(o, point=(g[2], g[1]))
                    if q2:
                        rec = dict(rec, wikidataid=q2)
                        it = self.attach(o, rec)
                        o.extra["qid_approx"] = True
                        self.stats_name_join[layer] += 1
                        if key == "mountain" and "volcano" in it.types:
                            o.code = CODE["volcano"]
                            key = "volcano"
                if not self.named(o):
                    self.ne_dropped[(layer, "no name")] += 1
                    continue
                if o.qid in self.used_qids:
                    self.ne_dropped[(layer, "qid used by a shape")] += 1
                    continue
                if o.qid:
                    self.used_qids.add(o.qid)
                try:
                    o.extra["ne_elev"] = float(rec.get("elevation") or "nan")
                    if not math.isfinite(o.extra["ne_elev"]):
                        del o.extra["ne_elev"]
                except ValueError:
                    pass
                set_values(o, it)
                rule = WD_RULES.get({"mountain": "mountain", "volcano": "volcano", "cape": "cape",
                                     "island": "island", "waterfall": "waterfall",
                                     "plain": "plain", "plateau": "plateau",
                                     "island_group": "island_group"}[key])[3]
                if it is not None:
                    o.radius_km, approx = point_radius_km(key, rule, it)
                else:
                    if rule == "relief" and o.extra.get("ne_elev"):
                        o.radius_km, approx = min(15.0, max(1.0, 2 * max(300, 0.25 * o.extra["ne_elev"]) / 1000)), True
                    else:
                        o.radius_km, approx = DEFAULT_RADIUS_KM[key], True
                if approx:
                    o.flags |= F_APPROX
                if key in UPRIGHT:
                    o.flags |= F_UPRIGHT
                o.points = [(g[2], g[1], K_SINGLE | K_ANCHOR)]
                self.objects.append(o)
                self.ne_kept[layer] += 1

    def ne_places(self):
        for rec, g in self.layer(PLACES):
            fc = rec.get("featurecla")
            if fc in PLACE_DROP or g is None:
                self.ne_dropped[(PLACES, "class " + fc)] += 1
                continue
            qid = (rec.get("wikidataid") or "").strip()
            it = self.wd(qid)
            try:
                ne_pop = float(rec.get("pop_max") or 0)
                ne_pop_min = float(rec.get("pop_min") or 0)
            except ValueError:
                ne_pop = ne_pop_min = 0
            wd_pop = it.props.get("P1082", 0) if it else 0
            capital = fc.startswith("Admin-0 capital")
            sl = it.sitelinks if it else 0
            pop = max(ne_pop, wd_pop)        # selection only (metro population counts here)
            if not (pop >= 50_000 or (pop >= 20_000 and sl >= 40) or capital):
                self.ne_dropped[(PLACES, "population < threshold")] += 1
                continue
            o = Obj("city", PLACES)
            it = self.attach(o, rec)
            if o.qid in self.used_qids:
                self.ne_dropped[(PLACES, "qid used")] += 1
                continue
            if o.qid:
                self.used_qids.add(o.qid)
            own = (it.props.get("P1082") if it else None) or ne_pop_min or ne_pop
            o.extra["ne_pop"] = ne_pop_min or ne_pop or None
            set_values(o, it)
            o.flags |= F_NIGHT | (F_CAPITAL if is_capital(fc, rec.get("name")) else 0)
            o.radius_km = city_radius_km(own) if own else DEFAULT_RADIUS_KM["city"]
            if not own:
                o.flags |= F_APPROX
            o.points = [(g[2], g[1], K_SINGLE | K_ANCHOR)]
            self.objects.append(o)
            self.ne_kept[PLACES] += 1

    # ---- Wikidata-only points ------------------------------------------------------------
    def wd_points(self):
        before = collections.Counter()
        after = collections.Counter()
        why = collections.Counter()
        retyped = collections.Counter()
        for it in self.items.values():
            for t in it.types:
                before[t] += 1
            if it.qid in self.used_qids:
                why["joined to a NE shape"] += 1
                continue
            if it.coord is None:
                why["no Earth coordinate"] += 1
                continue
            if self.junk(it):
                why["junk class / elevation"] += 1
                continue
            if JUNK_NAME.search(self.en_labels.get(it.qid, "")):
                why["junk name (underwater)"] += 1
                continue
            if it.qid in self.country_qids:
                why["is a country"] += 1
                continue
            chosen = None
            protected = bool(PROTECTED_LABEL.search(self.en_labels.get(it.qid, "")))
            order = PROTECTED_FIRST + [t for t in PRIORITY if t not in PROTECTED_FIRST] \
                if protected else PRIORITY
            for t in order:
                if t not in it.types:
                    continue
                if protected and t in PROTECTED_SKIP_TYPES:
                    retyped[t] += 1
                    continue          # "Dunes of Texel National Park" is not an island
                if t == "settlement" and (not (it.classes & self.settle_good) or
                                          it.classes & self.settle_bad or
                                          it.qid in self.admin_qids):
                    continue          # admin units (Somerset, Upazilas) are not cities
                if t == "unesco" and not it.p757:
                    continue
                if wd_passes(t, it):
                    chosen = t
                    break
            if chosen is None:
                why["below thresholds / not a settlement"] += 1
                continue
            key, _, _, rule = WD_RULES[chosen]
            o = Obj(key, "wd:" + chosen)
            o.qid = it.qid
            o.sitelinks = it.sitelinks
            o.radius_km, approx = point_radius_km(key, rule, it)
            if approx:
                o.flags |= F_APPROX
            if key == "city":
                o.flags |= F_NIGHT
            if key in UPRIGHT:
                o.flags |= F_UPRIGHT
            if it.qid in self.unesco:
                o.flags |= F_UNESCO
            set_values(o, it)
            o.points = [(it.coord[0], it.coord[1], K_SINGLE | K_ANCHOR)]
            self.used_qids.add(it.qid)
            self.objects.append(o)
            after[chosen] += 1
        self.stats["wd_before"] = dict(before)
        self.stats["wd_points_after"] = dict(after)
        self.stats["wd_skip_reasons"] = dict(why)
        self.stats["wd_protected_label_types_skipped"] = dict(retyped)

    def drop_small_landmasses(self):
        """SMALL_LANDMASS_*: small Wikidata islands / peninsulas inside a city disk."""
        cities = collections.defaultdict(list)
        for o in self.objects:
            if o.key == "city":
                la, lo, _ = o.points[0]
                cities[(math.floor(la), math.floor(lo))].append((la, lo, o.radius_km))
        drop, examples = set(), []
        for o in self.objects:
            if o.key not in SMALL_LANDMASS_TYPES or not o.src.startswith("wd:") or \
                    o.sitelinks >= SMALL_LANDMASS_MIN_SITELINKS:
                continue
            it = self.items.get(o.qid)
            a = it.props.get("P2046") / 1e6 if it and it.props.get("P2046") else None
            la, lo, _ = o.points[0]
            why = None
            if a is None or a < SMALL_LANDMASS_IN_CITY_KM2:
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        for cla, clo, r in cities[(math.floor(la) + dr, math.floor(lo) + dc)]:
                            if geo.haversine_km(la, lo, cla, clo) < r:
                                why = f"inside a city, {'area unknown' if a is None else f'{a:.2f} km²'}"
            if why:
                drop.add(id(o))
                examples.append(f"{self.en_labels.get(o.qid, o.qid)} ({o.key} {o.qid} "
                                f"sl {o.sitelinks}): {why}")
        self.objects = [o for o in self.objects if id(o) not in drop]
        self.stats["small_landmasses_dropped"] = len(drop)
        self.stats["small_landmass_examples"] = sorted(examples)

    def dedupe_cities(self):
        cities = [o for o in self.objects if o.key == "city"]
        cities.sort(key=lambda o: (-o.sitelinks, o.src != PLACES))
        grid = collections.defaultdict(list)
        drop = set()
        for o in cities:
            lat, lon, _ = o.points[0]
            pop = o.value or o.extra.get("ne_pop") or 0
            dup = False
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    for a, alat, alon, apop in grid[(math.floor(lat) + dr, math.floor(lon) + dc)]:
                        d = geo.haversine_km(lat, lon, alat, alon)
                        if d < CITY_DEDUPE_FRACTION * a.radius_km and (
                                o.src != PLACES or pop < CITY_DEDUPE_POP_RATIO * apop):
                            dup = True
                            break
                    if dup:
                        break
                if dup:
                    break
            if dup:
                drop.add(id(o))
            else:
                grid[(math.floor(lat), math.floor(lon))].append((o, lat, lon, max(pop, o.extra.get("ne_pop") or 0)))
        self.stats["cities_deduped"] = len(drop)
        self.objects = [o for o in self.objects if id(o) not in drop]

    # ---- polygons section ----------------------------------------------------------------
    def admin_polygons(self):
        for layer, key, tol in POLY_SOURCES:
            if key is None:
                continue
            recs = [(rec, g) for rec, g in self.layer(layer) if g is not None and g[0] == "polygon"]
            fine = set()
            if key == "region":
                areas = collections.defaultdict(list)
                for rec, g in recs:
                    areas[rec.get("adm0_a3")].append(geo.polygon_area_km2([r for r in g[1] if len(r) >= 3]))
                fine = {c for c, a in areas.items() if statistics.median(a) < ADMIN1_MIN_MEDIAN_KM2}
                self.stats["admin1_dropped_countries"] = {c: len(areas[c]) for c in sorted(fine)}
            for rec, g in recs:
                o = Obj(key, layer)
                self.attach(o, rec)
                if rec.get("adm0_a3") in fine:
                    self.admin_qids.add(o.qid)      # still an admin unit, not a city
                    self.ne_dropped[(layer, f"country admin-1 median < {ADMIN1_MIN_MEDIAN_KM2} km²")] += 1
                    continue
                o.flags |= F_POLYGON
                o.rings = [r for r in g[1] if len(r) >= 3]
                if key == "country":
                    self.country_qids.add(o.qid)
                self.admin_qids.add(o.qid)
                self.objects.append(o)
                self.ne_kept[layer] += 1
            if key == "region":
                self.map_units(fine)

    def map_units(self, fine):
        """MAP_UNITS as regions for the countries whose admin-1 units are too fine."""
        recs = [(rec, g) for rec, g in self.layer(MAP_UNITS)
                if g is not None and g[0] == "polygon" and rec.get("adm0_a3") in fine]
        areas = collections.defaultdict(list)
        for rec, g in recs:
            areas[rec.get("adm0_a3")].append(geo.polygon_area_km2([r for r in g[1] if len(r) >= 3]))
        ok = {c for c, a in areas.items() if len(a) >= MAP_UNITS_MIN_PER_COUNTRY and
              statistics.median(a) >= ADMIN1_MIN_MEDIAN_KM2}
        used = {}
        for rec, g in recs:
            if rec.get("adm0_a3") not in ok:
                continue
            o = Obj("region", MAP_UNITS)
            self.attach(o, rec)
            o.flags |= F_POLYGON
            o.rings = [r for r in g[1] if len(r) >= 3]
            self.admin_qids.add(o.qid)
            self.objects.append(o)
            self.ne_kept[MAP_UNITS] += 1
            used.setdefault(rec.get("adm0_a3"), []).append(rec.get("name_en") or rec.get("name"))
        self.stats["map_units_used"] = used

    def build(self):
        t0 = time.time()
        self.items = load_wd(self.wd_dir, self.stats)
        self.stats["t_load_wd"] = round(time.time() - t0, 1)
        self.settle_good, self.settle_bad = settlement_good_classes(self.wd_dir)
        self.unesco = {q for q, it in self.items.items() if "unesco" in it.types and it.p757}
        self.parts_of = collections.defaultdict(list)    # QID or (layer, name) -> objects
        self.country_qids = set()
        self.admin_qids = set()
        # QIDs that have at least one label (checked lazily through labels later; for "named"
        # tests during build we accept any fetched Wikidata item: all of them were labelled).
        self.label_qids = set(self.items)
        en = self.en_labels = load_en_labels(self.wd_dir)
        self.by_label = collections.defaultdict(list)
        for q, it in self.items.items():
            if q in en:
                self.by_label[norm_name(en[q])].append(it)
        self.stats_name_join = collections.Counter()
        self.stats_retyped = collections.Counter()
        self.stats["t_en_labels"] = round(time.time() - t0, 1)
        glacier_points = [(it.coord[0], it.coord[1], it) for it in self.items.values()
                          if "glacier" in it.types and it.coord and not self.junk(it)]
        self.fresh = self.fresh_lakes()
        self.admin_polygons()
        self.ne_polygons(glacier_points)
        self.ne_rivers()
        self.ne_places()
        self.ne_points()
        self.wd_points()
        self.dedupe_cities()
        self.drop_small_landmasses()
        self.stats["t_build_objects"] = round(time.time() - t0, 1)
        # sampling
        for o in self.objects:
            if "rings" in o.extra and o.key != "ocean":
                sample_area(o, o.extra["rings"], o.extra["area"], o.extra["perimeter"])
            elif "parts" in o.extra:
                sample_line(o, o.extra["parts"], o.extra["length"])
        self.objects = [o for o in self.objects if o.points or o.rings]
        self.stats["t_sampled"] = round(time.time() - t0, 1)
        self.stats["ne_kept"] = dict(self.ne_kept)
        self.stats["ne_joined_by_name"] = dict(self.stats_name_join)
        self.stats["ne_retyped"] = dict(self.stats_retyped)
        self.stats["ne_dropped"] = {f"{a}: {b}": c for (a, b), c in sorted(self.ne_dropped.items())}
        return self.objects


# =============================================================================================
# names
# =============================================================================================

def build_names(objects, lab, desc):
    """{app_lang: [(label, description)]} aligned with objects; coverage stats."""
    out = {}
    cover = {}
    for lang, chain, nef in APP_LANGS:
        rows = []
        have = have_d = have_fb = have_d_fb = 0
        fb_chain, fb_nef = LANG_FALLBACK.get(lang, ([], None))
        for o in objects:
            if o.extra.get("unnamed"):
                rows.append(("", ""))
                continue
            L = lab.get(o.qid, {}) if o.qid else {}
            D = desc.get(o.qid, {}) if o.qid else {}
            label = next((L[c] for c in chain if c in L), None)
            if label is None and nef:
                label = o.ne_names.get(nef)
            d = next((D[c] for c in chain if c in D), "")
            if label:
                have += 1
            if d:
                have_d += 1
            if fb_chain:
                if not label:
                    label = next((L[c] for c in fb_chain if c in L), None) or \
                        (o.ne_names.get(fb_nef) if fb_nef else None)
                d = d or next((D[c] for c in fb_chain if c in D), "")
                have_fb += bool(label)
                have_d_fb += bool(d)
            if lang == "en" and not label:
                label = L.get("mul") or o.ne_names.get("name") or o.ne_names.get("name_en") or \
                    next((L[c] for _, ch, _ in APP_LANGS for c in ch if c in L), "")
            if len(d) > DESC_MAX_CHARS:
                d = d[:DESC_MAX_CHARS - 1].rstrip() + "…"
            rows.append((label or "", d))
        out[lang] = rows
        cover[lang] = (have, have_d, have_fb, have_d_fb)
    return out, cover


def find_duplicates(objects, en_rows):
    """{dropped index: kept index} for same-name objects close to each other (DUP_KM)."""
    groups = collections.defaultdict(list)
    for i, o in enumerate(objects):
        if not o.points or o.key in ("country", "region", "ocean"):
            continue
        groups[(norm_name(en_rows[i][0]), o.key == "city")].append(i)

    def rank(i):
        o = objects[i]
        return (bool(o.flags & (F_AREA | F_LINE | F_POLYGON)), bool(o.qid),
                not o.src.startswith("wd:"), o.sitelinks)

    def close(i, k):
        oi, ok = objects[i], objects[k]
        if oi.flags & F_LINE or ok.flags & F_LINE:
            # lines (rivers): the same river only if the point sets touch
            pk = [(p[0], p[1]) for p in ok.points]
            return any(geo.haversine_km(p[0], p[1], q[0], q[1]) <= DUP_KM / 2
                       for p in oi.points for q in pk if abs(p[0] - q[0]) < 0.3)
        a = next((p for p in oi.points if p[2] & K_ANCHOR), oi.points[0])
        b = next((p for p in ok.points if p[2] & K_ANCHOR), ok.points[0])
        lim = max(DUP_KM, min(oi.radius_km + ok.radius_km, 300))
        return geo.haversine_km(a[0], a[1], b[0], b[1]) <= lim
    dups = {}
    for (nm, _), idx in groups.items():
        if len(idx) < 2 or not nm:
            continue
        idx.sort(key=rank, reverse=True)
        kept = []
        for i in idx:
            hit = next((k for k in kept if close(i, k)), None)
            if hit is None:
                kept.append(i)
            else:
                dups[i] = hit
                ko, do = objects[hit], objects[i]
                if not ko.qid and do.qid:        # the shape takes the Wikidata identity
                    ko.qid, ko.sitelinks = do.qid, max(ko.sitelinks, do.sitelinks)
                    ko.extra["qid_approx"] = True     # joined by name and distance
                    ko.flags |= do.flags & F_UNESCO
    return dups


def _overlap_kind(oa, ob):
    """None (never one thing), "absorb" (a NE shape without a Wikidata item and a Wikidata point
    of the same type), "landmass" (protected area + island / peninsula) or "same"."""
    a, b = oa.key, ob.key
    if a in OVERLAP_PROTECTED or b in OVERLAP_PROTECTED:
        if not ((a in OVERLAP_PROTECTED or a in OVERLAP_NATURAL) and
                (b in OVERLAP_PROTECTED or b in OVERLAP_NATURAL)):
            return None
        return "landmass" if a in OVERLAP_LANDMASS or b in OVERLAP_LANDMASS else "same"
    # two natural features only when one is a Natural Earth shape without a Wikidata item and
    # the other a Wikidata point of the same type (Jostedalsbreen / Jostedal Glacier); two items
    # with their own QIDs are too often near-misses (Hebrides / Outer Hebrides)
    if a == b and (oa.qid is None) != (ob.qid is None):
        shape, point = (oa, ob) if oa.qid is None else (ob, oa)
        if not shape.src.startswith("wd:") and point.src.startswith("wd:"):
            return "absorb"
    return None


_LATIN_WORD = re.compile(r"^[a-z]{4,}$")


def label_words(labels):
    """All words of a set of labels: Latin script, >= 4 letters (after norm_name)."""
    out = set()
    for s in labels:
        for w in norm_name(s).split():
            if _LATIN_WORD.match(w):
                out.add(w)
    return out


def name_key(label):
    """The words that make a name (OVERLAP_*): no designation or filler words, no generic
    geographic words unless nothing else is left. Empty for non-Latin labels."""
    core = label_words([label]) - OVERLAP_DESIGNATION
    return frozenset(core - OVERLAP_GENERIC or core)


def names_agree(kind, oa, key_a, words_a, ob, key_b, words_b):
    """Name test of an overlap pair (OVERLAP_*), by pair kind:
    "same": the whole name key of one is among the other's words;
    "landmass": the protected area's whole key is among the landmass's words (named after it);
    "absorb" (same type, point inside the shape): one word of a key is among the other's words."""
    if kind == "absorb":
        return bool(key_a & words_b or key_b & words_a)
    ab = bool(key_a) and key_a <= words_b
    ba = bool(key_b) and key_b <= words_a
    if kind == "landmass":
        return ab if oa.key in OVERLAP_PROTECTED else ba
    return ab or ba


def find_overlaps(objects, en_rows, lab, skip, log=None):
    """{dropped index: kept index} for differently named objects that are one thing
    (OVERLAP_*). Kept objects are updated in place. skip: indexes already dropped.
    log: optional list, gets (dropped, kept, kind) in merge order."""
    types = OVERLAP_PROTECTED | OVERLAP_NATURAL
    anchors = {}
    words, keys = {}, {}
    for i, o in enumerate(objects):
        if i in skip or o.key not in types or not o.points or o.extra.get("unnamed"):
            continue
        a = next((p for p in o.points if p[2] & K_ANCHOR), o.points[0])
        anchors[i] = [(a[0], a[1])]
        words[i] = label_words([en_rows[i][0], *o.ne_names.values(),
                                *(lab.get(o.qid, {}).values() if o.qid else ())])
        keys[i] = name_key(en_rows[i][0]) or name_key(o.ne_names.get("name", ""))

    def rank(i):
        o = objects[i]
        return (bool(o.flags & (F_AREA | F_LINE | F_POLYGON)), o.sitelinks, o.key != "heritage")

    def find_pairs(dropped):
        cand = sorted((la, lo, i) for i, pts in anchors.items() if i not in dropped
                      for la, lo in pts)
        best = {}
        for x, (la, lo, i) in enumerate(cand):
            for la2, lo2, k in cand[x + 1:]:
                if la2 - la > 2.0:
                    break
                if i == k:
                    continue
                oi, ok = objects[i], objects[k]
                kind = _overlap_kind(oi, ok)
                if kind is None or not names_agree(kind, oi, keys[i], words[i],
                                                   ok, keys[k], words[k]):
                    continue
                ri, rk = max(oi.radius_km, 0.1), max(ok.radius_km, 0.1)
                if min(ri, rk) / max(ri, rk) < OVERLAP_RATIO:
                    continue
                d = geo.haversine_km(la, lo, la2, lo2)
                if kind == "absorb":
                    shape, pt = (oi, (la2, lo2)) if oi.qid is None else (ok, (la, lo))
                    rings = shape.extra.get("rings")
                    if not (rings and geo.point_in_rings(pt[1], pt[0], rings)) and \
                            d > max(shape.radius_km, 0.1):
                        continue
                else:
                    if d > OVERLAP_CENTRE * max(ri, rk):
                        continue
                    big, small, sp = (oi, ok, (la2, lo2)) if ri >= rk else (ok, oi, (la, lo))
                    rings = big.extra.get("rings")
                    if rings and not geo.point_in_rings(sp[1], sp[0], rings):
                        continue
                # same name key both ways first (Shantar Islands NP -> Shantar Islands, not
                # Bolshoy Shantar), then by distance
                exact = bool(keys[i]) and keys[i] == keys[k]
                pk = (min(i, k), max(i, k))
                order = (0 if kind == "absorb" else 1, not exact, d)
                if pk not in best or order < best[pk][0]:
                    best[pk] = (order, kind)
        return sorted((*order, i, k, kind) for (i, k), (order, kind) in best.items())

    dropped = {}

    def merge(keep, drop, kind):
        ko, do = objects[keep], objects[drop]
        ko.flags |= do.flags & F_UNESCO
        if ko.qid is None and do.qid:            # the shape takes the item's identity
            ko.qid, ko.sitelinks = do.qid, max(ko.sitelinks, do.sitelinks)
            ko.extra["qid_approx"] = True
        if ko.key == "heritage":
            ko.code = do.code
        if not ko.flags & (F_AREA | F_LINE | F_POLYGON) and not do.flags & (F_AREA | F_LINE | F_POLYGON):
            ko.radius_km = max(ko.radius_km, do.radius_km)
        dropped[drop] = keep
        if log is not None:
            log.append((drop, keep, kind))

    # 1. NE shapes take their Wikidata point (QID, labels and the point's position as a second
    #    centre for the merges below)
    for ph, _, d, i, k, kind in find_pairs(dropped):
        if ph != 0 or i in dropped or k in dropped:
            continue
        shape, pt = (i, k) if objects[i].qid is None else (k, i)
        if objects[shape].qid is not None:     # took another point already
            continue
        merge(shape, pt, kind)
        anchors[shape] += anchors[pt]
        words[shape] |= words[pt]
    # 2. everything else
    for ph, _, d, i, k, kind in find_pairs(dropped):
        if i in dropped or k in dropped:
            continue
        keep, drop = (i, k) if rank(i) >= rank(k) else (k, i)
        merge(keep, drop, kind)
    return dropped


def names_bytes(lang, rows, en_rows=None):
    """Names file: header, u16 entry lengths, UTF-8 blob of "label␟description" entries.
    In non-English files a label equal to the English one is stored empty (reader falls back)."""
    blob = bytearray()
    lens = bytearray()
    for i, (label, d) in enumerate(rows):
        if en_rows is not None and label == en_rows[i][0]:
            label = ""
        e = (label + ("\x1f" + d if d else "")).encode("utf-8") if (label or d) else b""
        if len(e) > 0xFFFF:
            e = e[:0xFFFF]
        lens += struct.pack(">H", len(e))
        blob += e
    hdr = NAMES_HEADER.pack(MAGIC_NAMES, VERSION, 0, len(rows), lang.encode("ascii")[:8].ljust(8, b"\0"))
    return hdr + bytes(lens) + bytes(blob)


# =============================================================================================
# writing
# =============================================================================================

def polygons_bytes(objects):
    """POLYGONS section: u32 count, directory (24 B each), data (varint rings)."""
    dirs = []
    data = bytearray()
    q = 1 / POLY_QUANT
    n_vertices = 0
    tol_of = {"country": POLY_SOURCES[0][2], "region": POLY_SOURCES[1][2]}
    marine = {"ocean", "sea", "bay", "strait"}
    for idx, o in enumerate(objects):
        if not (o.flags & F_POLYGON) or not o.rings:
            continue
        tol = tol_of.get(o.key, POLY_SOURCES[2][2] if o.key in marine else MEGA_POLY_TOL_KM)
        rings = []
        for r in o.rings:
            if geo.ring_area_km2(r) < POLY_MIN_RING_KM2:
                continue
            s = geo.simplify(r, tol)
            if len(s) >= 3:
                rings.append(s)
        if not rings:
            big = max(o.rings, key=geo.ring_area_km2)
            rings = [geo.simplify(big, tol)]
            if len(rings[0]) < 3:
                continue
        lats = [p[1] for r in rings for p in r]
        lons = [p[0] for r in rings for p in r]
        off = len(data)
        geo.put_varint(data, len(rings))
        px = py = 0
        for r in rings:
            geo.put_varint(data, len(r))
            for lon, lat in r:
                x, y = round(lon * q), round(lat * q)
                geo.put_varint(data, geo.zigzag(x - px))
                geo.put_varint(data, geo.zigzag(y - py))
                px, py = x, y
            n_vertices += len(r)
        dirs.append(POLY_DIR.pack(idx, round(min(lats) * 1e5), round(min(lons) * 1e5),
                                  round(max(lats) * 1e5), round(max(lons) * 1e5), off))
    return struct.pack(">I", len(dirs)) + b"".join(dirs) + bytes(data), len(dirs), n_vertices


def base_bytes(objects, created):
    objs = bytearray()
    points = []
    for idx, o in enumerate(objects):
        objs += OBJECT.pack(o.code, o.flags, enc_prominence(o.sitelinks), enc_radius(o.radius_km),
                            enc_step(o.step_km),
                            (F2_UNNAMED if o.extra.get("unnamed") else 0) |
                            (F2_QID_APPROX if o.qid and o.extra.get("qid_approx") else 0),
                            enc_value(o.value), enc_value(o.value2))
        for lat, lon, kind in o.points:
            c, fl, fo = enc_point(lat, lon)
            points.append((c, idx, fl, fo, kind))
    points.sort()
    grid = [0] * (GRID_CELLS + 1)
    for c, *_ in points:
        grid[c + 1] += 1
    for i in range(GRID_CELLS):
        grid[i + 1] += grid[i]
    pts = bytearray()
    assert len(objects) < 1 << 24
    for c, idx, fl, fo, kind in points:
        pts += POINT.pack(fl, fo, (idx << 8) | kind)
    poly, n_poly, n_vert = polygons_bytes(objects)
    o_objects = HEADER_BYTES
    o_grid = o_objects + len(objs)
    o_points = o_grid + 4 * (GRID_CELLS + 1)
    o_poly = o_points + len(pts)
    qids = struct.pack(f">{len(objects)}I", *(qid_num(o.qid) for o in objects))
    o_qids = o_poly + len(poly)
    hdr = HEADER.pack(MAGIC_BASE, VERSION, OBJECT.size, POINT.size, 0, len(objects), len(points),
                      o_objects, o_grid, o_points, o_poly, len(poly), created, n_poly, o_qids)
    hdr = hdr.ljust(HEADER_BYTES, b"\0")
    body = hdr + bytes(objs) + struct.pack(f">{GRID_CELLS + 1}I", *grid) + bytes(pts) + poly + qids
    info = {"objects": len(objects), "points": len(points), "polygons": n_poly,
            "polygon_vertices": n_vert, "objects_bytes": len(objs),
            "grid_bytes": 4 * (GRID_CELLS + 1), "points_bytes": len(pts),
            "polygons_bytes": len(poly), "qids_bytes": len(qids), "max_points_per_cell": max(grid[i + 1] - grid[i] for i in range(GRID_CELLS))}
    return body, info


def write_gz(path, data):
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=9, mtime=0) as g:
            g.write(data)
    os.replace(tmp, path)
    with open(path, "rb") as f:
        raw = f.read()
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "raw_bytes": len(data)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ne", default="5.1.2")
    ap.add_argument("--wd")
    ap.add_argument("--out", default=os.path.join(RAW, "out"))
    ap.add_argument("--date", default=datetime.date.today().isoformat())
    args = ap.parse_args()
    wd = args.wd or sorted(os.listdir(os.path.join(RAW, "wikidata")))[-1]
    ne_dir = os.path.join(RAW, "naturalearth", args.ne)
    wd_dir = os.path.join(RAW, "wikidata", wd)
    os.makedirs(args.out, exist_ok=True)
    stats = {}
    t0 = time.time()
    b = Builder(ne_dir, wd_dir, stats)
    objects = b.build()
    # stable order: by type code, then descending prominence (big things first), then qid
    objects.sort(key=lambda o: (o.code, -o.sitelinks, o.qid or "", o.src))
    wanted = {o.qid for o in objects if o.qid}
    lab, desc = load_labels(wd_dir, wanted)
    stats["t_labels"] = round(time.time() - t0, 1)
    # drop objects that ended up without any name at all
    names, cover = build_names(objects, lab, desc)
    dups = find_duplicates(objects, names["en"])
    stats["dropped_duplicates"] = len(dups)
    stats["duplicate_examples"] = [f"{names['en'][j][0]} ({objects[j].key} {objects[j].qid}) = "
                                   f"{objects[i].key} {objects[i].qid}" for j, i in list(dups.items())[:40]]
    over_log = []
    over = find_overlaps(objects, names["en"], lab, dups, log=over_log)
    stats["dropped_overlaps"] = len(over)
    stats["overlap_merges"] = [
        f"{names['en'][j][0]} ({objects[j].key} {objects[j].qid} sl {objects[j].sitelinks}) -> "
        f"{names['en'][i][0]} ({objects[i].key} {objects[i].qid} sl {objects[i].sitelinks})"
        f"{' [shape takes the point]' if kind == 'absorb' else ''}"
        for j, i, kind in sorted(over_log, key=lambda x: -objects[x[0]].sitelinks)]
    dups = {**dups, **over}
    keep = [i for i, (label, _) in enumerate(names["en"])
            if (label or objects[i].extra.get("unnamed")) and i not in dups]
    stats["dropped_unnamed"] = len(objects) - len(keep)
    if len(keep) != len(objects):
        objects = [objects[i] for i in keep]
        wanted = {o.qid for o in objects if o.qid} - set(lab) - set(desc)
        if wanted:
            l2, d2 = load_labels(wd_dir, wanted)
            lab.update(l2)
            desc.update(d2)
        names, cover = build_names(objects, lab, desc)
    created = int(args.date.replace("-", ""))
    base, info = base_bytes(objects, created)
    files = []
    e = write_gz(os.path.join(args.out, "sights-base.bin.gz"), base)
    files.append(dict(name="sights-base.bin.gz", kind="base", **e))
    sizes = {"base": e}
    # polygons-only size estimate (gzip of the section alone)
    poly_off = len(base) - info["qids_bytes"] - info["polygons_bytes"]
    sizes["polygons_gz_alone"] = len(gzip.compress(base[poly_off:len(base) - info["qids_bytes"]], 9))
    sizes["points_gz_alone"] = len(gzip.compress(base[HEADER_BYTES + info["objects_bytes"]:poly_off], 9))
    sizes["objects_gz_alone"] = len(gzip.compress(base[HEADER_BYTES:HEADER_BYTES + info["objects_bytes"]], 9))
    sizes["qids_gz_alone"] = len(gzip.compress(base[len(base) - info["qids_bytes"]:], 9))
    sizes["base_without_qids_gz"] = len(gzip.compress(base[:len(base) - info["qids_bytes"]], 9))
    qcov = collections.defaultdict(lambda: [0, 0, 0])
    for o in objects:
        c = qcov[o.key]
        c[0] += 1
        c[1] += bool(qid_num(o.qid))
        c[2] += bool(qid_num(o.qid) and o.extra.get("qid_approx"))
    stats["qid_per_type"] = {k: {"objects": a, "qid_pct": round(100 * b / a, 1),
                                 "approx_pct": round(100 * c / a, 1)}
                             for k, (a, b, c) in sorted(qcov.items(), key=lambda x: -x[1][0])}
    tot = [sum(v[i] for v in qcov.values()) for i in range(3)]
    stats["qid_total"] = {"objects": tot[0], "qid_pct": round(100 * tot[1] / tot[0], 1),
                          "approx_pct": round(100 * tot[2] / tot[0], 1)}
    n = len(objects)
    lang_stats = {}
    for lang, _, _ in APP_LANGS:
        data = names_bytes(lang, names[lang], None if lang == "en" else names["en"])
        fn = f"names-{lang}.bin.gz"
        e = write_gz(os.path.join(args.out, fn), data)
        files.append(dict(name=fn, kind="names", lang=lang, **e))
        lang_stats[lang] = {"gz": e["bytes"], "raw": e["raw_bytes"],
                            "label_pct": round(100 * cover[lang][0] / n, 1),
                            "desc_pct": round(100 * cover[lang][1] / n, 1)}
        if lang in LANG_FALLBACK:
            lang_stats[lang]["label_pct_with_fallback"] = round(100 * cover[lang][2] / n, 1)
            lang_stats[lang]["desc_pct_with_fallback"] = round(100 * cover[lang][3] / n, 1)
    stats["languages"] = lang_stats
    stats["base"] = info
    stats["sizes"] = sizes
    kept_wd = collections.Counter()
    for o in objects:
        it = b.items.get(o.qid) if o.qid else None
        if it is not None:
            kept_wd[next((t for t in PRIORITY if t in it.types), it.types[0])] += 1
    stats["wd_kept_per_type"] = dict(kept_wd)     # final objects backed by an item of the type
    per_type = collections.Counter(o.key for o in objects)
    pts_type = collections.Counter()
    for o in objects:
        pts_type[o.key] += len(o.points)
    stats["objects_per_type"] = dict(per_type)
    stats["points_per_type"] = dict(pts_type)
    stats["objects_per_source"] = dict(collections.Counter(o.src for o in objects))
    stats["t_total"] = round(time.time() - t0, 1)
    # outlines for the object card, in a file of their own: base and names files do not change
    polygons = shapes.Polygons(b.layer)
    shapes.finer_shapes(polygons, objects, stats)
    shapes.find_shapes(polygons, objects, stats)
    data, shape_info = shapes.shapes_bytes(objects, base, created)
    e = write_gz(os.path.join(args.out, SHAPES_FILE), data)
    stats["shapes"] = dict(shape_info, **e)
    stats["t_total"] = round(time.time() - t0, 1)
    manifest = {
        "format": VERSION, "generated": args.date,
        "licence": "Natural Earth: public domain; Wikidata: CC0",
        "sources": {"naturalearth": args.ne, "wikidata": wd},
        "objects": n, "points": info["points"], "polygons": info["polygons"],
        "languages": [lang for lang, _, _ in APP_LANGS],
        "files": files,
        # not in "files": apps before the shapes reject a manifest with a file name they do not know
        "shapes": dict(name=SHAPES_FILE, format=shapes.VERSION, count=shape_info["shapes"], **e),
    }
    with open(os.path.join(args.out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    with open(os.path.join(args.out, "stats.json"), "w") as f:
        json.dump(stats, f, indent=1, ensure_ascii=False)
    # eyeballing table
    with gzip.open(os.path.join(args.out, "report-objects.tsv.gz"), "wt", encoding="utf-8") as f:
        f.write("idx\ttype\tqid\tqid_approx\tsitelinks\tsrc\tpoints\tstep_km\tradius_km\tvalue\tvalue2\tflags\tlat\tlon\tname_en\tname_ru\n")
        ru = names["ru"]
        for i, o in enumerate(objects):
            a = next((p for p in o.points if p[2] & K_ANCHOR), o.points[0] if o.points else (0, 0, 0))
            f.write(f"{i}\t{o.key}\t{o.qid or ''}\t{int(bool(o.qid and o.extra.get('qid_approx')))}\t{o.sitelinks}\t{o.src}\t{len(o.points)}\t"
                    f"{o.step_km:.1f}\t{o.radius_km:.2f}\t{o.value if o.value is None else round(o.value, 2)}\t"
                    f"{o.value2 if o.value2 is None else round(o.value2, 2)}\t{o.flags}\t"
                    f"{a[0]:.4f}\t{a[1]:.4f}\t{names['en'][i][0]}\t{ru[i][0]}\n")
    print(json.dumps({k: stats[k] for k in ("objects_per_type", "points_per_type", "base",
                                             "sizes", "t_total")}, indent=1))


if __name__ == "__main__":
    main()
