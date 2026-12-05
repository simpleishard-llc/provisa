#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: 191df7e5-f975-4786-8c36-762eb0ad9371
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Build the name and street-type reference lists of the profiler's classification kinds (REQ-2147).

Writes provisa/profiler/reference/*.txt.gz, one normalised value a line (``classify.normalise``),
sorted and without repeats:

* given_names.txt.gz -- the native labels (P1705) of the Wikidata items that are a given name
  (Q202444, Q12308941, Q11879590, Q3409032) borne by at least two people (P735); Wikidata is CC0;
* family_names.txt.gz -- the native labels of the Wikidata items that are a family name
  (Q101352) borne by at least two people (P734), and the surnames of 300 people or more of the US Census Bureau's 2010 surname file (public
  domain);
* street_types.txt.gz -- words that end a street name: the USPS Publication 28 Appendix C1
  street suffixes, primary names and abbreviations (public domain, transcribed below), and the
  common English forms outside it;
* street_prefixes.txt.gz -- words that begin a street name in the Romance and Slavic forms
  (Rue de Rivoli, Calle Mayor, Via Roma, ulica Długa);
* street_endings.txt.gz -- the endings of the compound street names of the Germanic and Nordic
  forms (Hauptstraße, Keizersgracht, Kongensgade).

Two steps:

    .venv/bin/python3 scripts/build_name_street_reference.py fetch DIR
    .venv/bin/python3 scripts/build_name_street_reference.py build DIR

``fetch`` writes into DIR the two Wikidata query results (wikidata_given_names.tsv,
wikidata_family_names.tsv, from QLever's Wikidata endpoint https://qlever.dev/api/wikidata) and the Census file
(census_surnames_2010.zip, from https://www2.census.gov/topics/genealogy/2010surnames/names.zip);
``build`` reads them from DIR. The street words are this script's own tables. Nothing is fetched
when Provisa runs.
"""

# Requirements: REQ-2147

from __future__ import annotations

import csv
import gzip
import io
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from provisa.profiler.classify import REFERENCE_DIR, normalise  # noqa: E402

USER_AGENT = "provisa-reference-builder/1.0 (classification reference lists)"
# QLever's Wikidata endpoint (University of Freiburg): the same CC0 data as query.wikidata.org,
# which times out on the family-name query.
WIKIDATA = "https://qlever.dev/api/wikidata"
_PREFIXES = (
    "PREFIX wd: <http://www.wikidata.org/entity/> "
    "PREFIX wdt: <http://www.wikidata.org/prop/direct/> "
)
CENSUS_URL = "https://www2.census.gov/topics/genealogy/2010surnames/names.zip"
# A name is kept when at least BORNE_BY people in Wikidata bear it (given name P735, family name
# P734): a name no two people bear is too rare to hold the list's memory (about 60 bytes a name).
BORNE_BY = 2
GIVEN_QUERY = _PREFIXES + (
    "SELECT DISTINCT ?l WHERE { { SELECT ?i (COUNT(?p) AS ?n) WHERE { "
    "VALUES ?c { wd:Q202444 wd:Q12308941 wd:Q11879590 wd:Q3409032 } "
    f"?i wdt:P31 ?c . ?p wdt:P735 ?i . }} GROUP BY ?i }} FILTER(?n >= {BORNE_BY}) "
    "?i wdt:P1705 ?l . }"
)
FAMILY_QUERY = _PREFIXES + (
    "SELECT DISTINCT ?l WHERE { { SELECT ?i (COUNT(?p) AS ?n) WHERE { "
    f"?i wdt:P31 wd:Q101352 . ?p wdt:P734 ?i . }} GROUP BY ?i }} FILTER(?n >= {BORNE_BY}) "
    "?i wdt:P1705 ?l . }"
)
GIVEN_FILE = "wikidata_given_names.tsv"
FAMILY_FILE = "wikidata_family_names.tsv"
CENSUS_FILE = "census_surnames_2010.zip"
# The file lists every surname of 100 people or more; one of fewer than 300 is as often a word
# (TABLE, CHAIR) as a name, and the cut keeps the list to about a third.
CENSUS_MIN_COUNT = 300

# USPS Publication 28, Appendix C1 (Street Suffix Abbreviations): each primary street suffix name
# and the abbreviations and spellings listed for it.
USPS_C1: dict[str, tuple[str, ...]] = {
    "alley": ("allee", "aly", "ally"),
    "anex": ("anx", "annex", "annx"),
    "arcade": ("arc",),
    "avenue": ("av", "ave", "aven", "avenu", "avn", "avnue"),
    "bayou": ("bayoo", "byu"),
    "beach": ("bch",),
    "bend": ("bnd",),
    "bluff": ("blf", "bluf"),
    "bluffs": ("blfs",),
    "bottom": ("bot", "btm", "bottm"),
    "boulevard": ("blvd", "boul", "boulv"),
    "branch": ("br", "brnch"),
    "bridge": ("brdge", "brg"),
    "brook": ("brk",),
    "brooks": ("brks",),
    "burg": ("bg",),
    "burgs": ("bgs",),
    "bypass": ("byp", "bypa", "bypas", "byps"),
    "camp": ("cp", "cmp"),
    "canyon": ("canyn", "cnyn", "cyn"),
    "cape": ("cpe",),
    "causeway": ("causwa", "cswy"),
    "center": ("cen", "cent", "centr", "centre", "cnter", "cntr", "ctr"),
    "centers": ("ctrs",),
    "circle": ("cir", "circ", "circl", "crcl", "crcle"),
    "circles": ("cirs",),
    "cliff": ("clf",),
    "cliffs": ("clfs",),
    "club": ("clb",),
    "common": ("cmn",),
    "commons": ("cmns",),
    "corner": ("cor",),
    "corners": ("cors",),
    "course": ("crse",),
    "court": ("ct",),
    "courts": ("cts",),
    "cove": ("cv",),
    "coves": ("cvs",),
    "creek": ("crk",),
    "crescent": ("cres", "crsent", "crsnt"),
    "crest": ("crst",),
    "crossing": ("crssng", "xing"),
    "crossroad": ("xrd",),
    "crossroads": ("xrds",),
    "curve": ("curv",),
    "dale": ("dl",),
    "dam": ("dm",),
    "divide": ("div", "dv", "dvd"),
    "drive": ("dr", "driv", "drv"),
    "drives": ("drs",),
    "estate": ("est",),
    "estates": ("ests",),
    "expressway": ("exp", "expr", "express", "expw", "expy"),
    "extension": ("ext", "extn", "extnsn"),
    "extensions": ("exts",),
    "fall": (),
    "falls": ("fls",),
    "ferry": ("frry", "fry"),
    "field": ("fld",),
    "fields": ("flds",),
    "flat": ("flt",),
    "flats": ("flts",),
    "ford": ("frd",),
    "fords": ("frds",),
    "forest": ("forests", "frst"),
    "forge": ("forg", "frg"),
    "forges": ("frgs",),
    "fork": ("frk",),
    "forks": ("frks",),
    "fort": ("frt", "ft"),
    "freeway": ("freewy", "frway", "frwy", "fwy"),
    "garden": ("gardn", "grden", "grdn", "gdn"),
    "gardens": ("gdns", "grdns"),
    "gateway": ("gatewy", "gatway", "gtway", "gtwy"),
    "glen": ("gln",),
    "glens": ("glns",),
    "green": ("grn",),
    "greens": ("grns",),
    "grove": ("grov", "grv"),
    "groves": ("grvs",),
    "harbor": ("harb", "harbr", "hbr", "hrbor"),
    "harbors": ("hbrs",),
    "haven": ("hvn",),
    "heights": ("ht", "hts"),
    "highway": ("highwy", "hiway", "hiwy", "hway", "hwy"),
    "hill": ("hl",),
    "hills": ("hls",),
    "hollow": ("hllw", "hollows", "holw", "holws"),
    "inlet": ("inlt",),
    "island": ("is", "islnd"),
    "islands": ("iss", "islnds"),
    "isle": ("isles",),
    "junction": ("jct", "jction", "jctn", "junctn", "juncton"),
    "junctions": ("jctns", "jcts"),
    "key": ("ky",),
    "keys": ("kys",),
    "knoll": ("knl", "knol"),
    "knolls": ("knls",),
    "lake": ("lk",),
    "lakes": ("lks",),
    "land": (),
    "landing": ("lndg", "lndng"),
    "lane": ("ln",),
    "light": ("lgt",),
    "lights": ("lgts",),
    "loaf": ("lf",),
    "lock": ("lck",),
    "locks": ("lcks",),
    "lodge": ("ldg", "ldge", "lodg"),
    "loop": ("loops",),
    "mall": (),
    "manor": ("mnr",),
    "manors": ("mnrs",),
    "meadow": ("mdw",),
    "meadows": ("mdws", "medows"),
    "mews": (),
    "mill": ("ml",),
    "mills": ("mls",),
    "mission": ("missn", "mssn", "msn"),
    "motorway": ("mtwy",),
    "mount": ("mnt", "mt"),
    "mountain": ("mntain", "mntn", "mountin", "mtin", "mtn"),
    "mountains": ("mntns", "mtns"),
    "neck": ("nck",),
    "orchard": ("orch", "orchrd"),
    "oval": ("ovl",),
    "overpass": ("opas",),
    "park": ("prk", "parks"),
    "parkway": ("parkwy", "pkway", "pkwy", "pky", "parkways", "pkwys"),
    "pass": (),
    "passage": ("psge",),
    "path": ("paths",),
    "pike": ("pikes",),
    "pine": ("pne",),
    "pines": ("pnes",),
    "place": ("pl",),
    "plain": ("pln",),
    "plains": ("plns",),
    "plaza": ("plz", "plza"),
    "point": ("pt",),
    "points": ("pts",),
    "port": ("prt",),
    "ports": ("prts",),
    "prairie": ("pr", "prr"),
    "radial": ("rad", "radiel", "radl"),
    "ramp": (),
    "ranch": ("ranches", "rnch", "rnchs"),
    "rapid": ("rpd",),
    "rapids": ("rpds",),
    "rest": ("rst",),
    "ridge": ("rdg", "rdge"),
    "ridges": ("rdgs",),
    "river": ("riv", "rvr", "rivr"),
    "road": ("rd",),
    "roads": ("rds",),
    "route": ("rte",),
    "row": (),
    "rue": (),
    "run": (),
    "shoal": ("shl",),
    "shoals": ("shls",),
    "shore": ("shoar", "shr"),
    "shores": ("shoars", "shrs"),
    "skyway": ("skwy",),
    "spring": ("spg", "spng", "sprng"),
    "springs": ("spgs", "spngs", "sprngs"),
    "spur": ("spurs",),
    "square": ("sq", "sqr", "sqre", "squ"),
    "squares": ("sqrs", "sqs"),
    "station": ("sta", "statn", "stn"),
    "stravenue": ("stra", "strav", "straven", "stravn", "strvn", "strvnue"),
    "stream": ("streme", "strm"),
    "street": ("strt", "st", "str"),
    "streets": ("sts",),
    "summit": ("smt", "sumit", "sumitt"),
    "terrace": ("ter", "terr"),
    "throughway": ("trwy",),
    "trace": ("traces", "trce"),
    "track": ("tracks", "trak", "trk", "trks"),
    "trafficway": ("trfy",),
    "trail": ("trails", "trl", "trls"),
    "trailer": ("trlr", "trlrs"),
    "tunnel": ("tunel", "tunl", "tunls", "tunnels", "tunnl"),
    "turnpike": ("trnpk", "turnpk", "tpke"),
    "underpass": ("upas",),
    "union": ("un",),
    "unions": ("uns",),
    "valley": ("vally", "vlly", "vly"),
    "valleys": ("vlys",),
    "viaduct": ("vdct", "via", "viadct"),
    "view": ("vw",),
    "views": ("vws",),
    "village": ("vill", "villag", "villg", "villiage", "vlg"),
    "villages": ("vlgs",),
    "ville": ("vl",),
    "vista": ("vist", "vst", "vsta", "vis"),
    "walk": ("walks",),
    "wall": (),
    "way": ("wy",),
    "ways": (),
    "well": ("wl",),
    "wells": ("wls",),
}

# English forms in use outside the USPS list (chiefly British, Irish and Commonwealth).
ENGLISH_TYPES = (
    "close",
    "gate",
    "gardens",
    "grove",
    "hill",
    "mews",
    "parade",
    "rise",
    "wharf",
    "wynd",
    "quay",
    "esplanade",
    "promenade",
    "embankment",
    "broadway",
    "crt",
    "pde",
    "cl",
    "cct",
    "circuit",
)

# Words that begin a street name in the Romance and Slavic forms, with their abbreviations.
STREET_PREFIXES = (
    # French
    "rue",
    "avenue",
    "av.",
    "boulevard",
    "bd",
    "bd.",
    "boul.",
    "chemin",
    "ch.",
    "allée",
    "allee",
    "impasse",
    "imp.",
    "place",
    "pl.",
    "quai",
    "cours",
    "passage",
    "route",
    "rte",
    "square",
    "voie",
    "sentier",
    "faubourg",
    "fbg",
    # Spanish and Catalan
    "calle",
    "c/",
    "c.",
    "avenida",
    "avda",
    "avda.",
    "av",
    "paseo",
    "pº",
    "plaza",
    "pza",
    "pza.",
    "camino",
    "carretera",
    "ctra",
    "ctra.",
    "ronda",
    "travesía",
    "travesia",
    "glorieta",
    "carrer",
    "passeig",
    "rambla",
    "plaça",
    "via",
    "vía",
    # Portuguese
    "rua",
    "r.",
    "travessa",
    "tv.",
    "praça",
    "praca",
    "largo",
    "estrada",
    "alameda",
    "beco",
    # Italian
    "viale",
    "v.le",
    "piazza",
    "p.za",
    "piazzale",
    "corso",
    "c.so",
    "vicolo",
    "lungomare",
    "lungarno",
    "strada",
    "contrada",
    "borgo",
    "salita",
    "galleria",
    # Polish, Czech, Slovak and Romanian
    "ulica",
    "ul.",
    "aleja",
    "al.",
    "plac",
    "pl",
    "osiedle",
    "os.",
    "ulice",
    "ul",
    "náměstí",
    "namesti",
    "nám.",
    "trieda",
    "str.",
    "strada",
    "bulevardul",
    "bd-ul",
    "calea",
    "piața",
    "piata",
    "șoseaua",
    "soseaua",
    "aleea",
)

# Endings of compound street names in the Germanic and Nordic forms (Hauptstraße, Keizersgracht).
# An ending matches only a longer word, so a word that merely is the ending is not one.
STREET_ENDINGS = (
    # German
    "straße",
    "strasse",
    "str.",
    "gasse",
    "weg",
    "platz",
    "allee",
    "damm",
    "ufer",
    "chaussee",
    "steig",
    "pfad",
    "markt",
    "graben",
    # Dutch and Flemish
    "straat",
    "laan",
    "gracht",
    "plein",
    "kade",
    "singel",
    "dijk",
    "steeg",
    "dreef",
    # Danish, Norwegian, Swedish, Finnish
    "gade",
    "vej",
    "gaden",
    "vejen",
    "gata",
    "gatan",
    "veien",
    "vegen",
    "vägen",
    "torget",
    "plassen",
    "katu",
)


def _write(name: str, values: set[str]) -> None:
    kept = sorted({v for v in (normalise(x) for x in values) if v})
    path = REFERENCE_DIR / f"{name}.txt.gz"
    # mtime 0: the file is the same bytes for the same list, so a rebuild changes nothing.
    with gzip.GzipFile(path, "wb", mtime=0) as out:
        out.write(("\n".join(kept) + "\n").encode("utf-8"))
    print(f"{path.relative_to(ROOT)}: {len(kept)} values, {path.stat().st_size} bytes")


# An item whose native label is Wikidata's "unknown value" comes back as a generated node.
_UNKNOWN_VALUE = "<http://www.wikidata.org/.well-known/genid/"
_LABEL = re.compile(r'^"(.*)"@[A-Za-z0-9-]+$')
# A name holds letters, marks, spaces, apostrophes, hyphens and dots; a label with a digit or a
# bracket is a disambiguated title, not a name.
_NOT_A_NAME = re.compile(r"[\d()\[\]{}<>/\\|_@#%&*+=?!;:\"]")


def _labels(path: Path) -> set[str]:
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        if line.startswith(_UNKNOWN_VALUE):
            continue
        m = _LABEL.match(line)
        if m is None:
            raise ValueError(f"{path.name}: not a language-tagged label: {line!r}")
        label = m.group(1)
        if not _NOT_A_NAME.search(label):
            out.add(label)
    return out


def _census(path: Path) -> set[str]:
    with zipfile.ZipFile(path) as z:
        text = z.read("Names_2010Census.csv").decode("utf-8")
    rows = csv.DictReader(io.StringIO(text))
    # The last row totals every surname the file leaves out (fewer than 100 people).
    return {
        r["name"]
        for r in rows
        if r["name"] != "ALL OTHER NAMES" and int(r["count"]) >= CENSUS_MIN_COUNT
    }


def _get(url: str, accept: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 -- fixed https URLs
        return response.read()


def fetch(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name, query in ((GIVEN_FILE, GIVEN_QUERY), (FAMILY_FILE, FAMILY_QUERY)):
        url = f"{WIKIDATA}?{urllib.parse.urlencode({'query': query})}"
        (target / name).write_bytes(_get(url, "text/tab-separated-values"))
        print(f"{target / name}")
    (target / CENSUS_FILE).write_bytes(_get(CENSUS_URL, "application/zip"))
    print(f"{target / CENSUS_FILE}")


def build(source: Path) -> None:
    _write("given_names", _labels(source / GIVEN_FILE))
    _write("family_names", _labels(source / FAMILY_FILE) | _census(source / CENSUS_FILE))
    usps = set(USPS_C1) | {a for spellings in USPS_C1.values() for a in spellings}
    _write("street_types", usps | set(ENGLISH_TYPES))
    _write("street_prefixes", set(STREET_PREFIXES))
    _write("street_endings", set(STREET_ENDINGS))


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("fetch", "build"):
        raise SystemExit(__doc__)
    {"fetch": fetch, "build": build}[sys.argv[1]](Path(sys.argv[2]))
