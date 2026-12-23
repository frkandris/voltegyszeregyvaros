"""Az OpenStreetMapről hiányzó házak pótlása a Microsoft nyilvános épületkörvonalaiból.

Sok magyar településen a házak nagy része nincs fent az OpenStreetMapen, és a film üres mezőt
mutat. A film.json `"extra_buildings": "microsoft"` sorára a `scripts/fetch_data.py` letölti a
területet érintő csempéket, és a hiányzó házakat az Overpass formátumában az osm.json mellé írja
(`FILE`), a `scripts/prepare_scene.py` pedig a többi házzal együtt olvassa.

A Microsoft-adat mesterséges intelligenciával, légifelvételről készült (Global ML Building
Footprints, ODbL). Nincs benne név, év és magasság.
"""

import csv
import gzip
import hashlib
import json
import math
from collections.abc import Callable
from pathlib import Path

from .fetch import FetchError, fetch_file, http_get
from .fileio import write_atomic
from .geo import LocalProjection
from .osm import Point, buildings_from_overpass, signed_area

LINKS_URL = "https://minedbuildings.z5.web.core.windows.net/global-buildings/dataset-links.csv"
FILE = "extra_buildings.json"
MIN_AREA_M2 = 40.0  # a kisebb többnyire fészer, garázs vagy téves felismerés
CELL_M = 2.0
MAX_OVERLAP = 0.15  # ennél nagyobb fedésnél ugyanaz a ház, vagy a meglévőbe lógna
FEW_HOUSES = 5  # ennyi lakosnál több jut egy épületre: hiányos a térkép
SMALL_TOWN = 30_000  # nagyobb városban a társasházak miatt a fenti arány nem jelez semmit


def tile_bounds(quadkey: str) -> tuple[float, float, float, float]:
    """A csempe határai: dél, nyugat, észak, kelet."""
    x = y = 0
    for digit in map(int, quadkey):
        x, y = x * 2 + (digit & 1), y * 2 + (digit >> 1)
    n = 2 ** len(quadkey)

    def lat(row: int) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return lat(y + 1), x / n * 360 - 180, lat(y), (x + 1) / n * 360 - 180


def tile_urls(links: str, bbox: dict) -> list[str]:
    """A területet érintő csempék címei (a határ mentén több ország fájlja is)."""
    out = []
    for row in csv.DictReader(links.splitlines()):
        s, w, n, e = tile_bounds(row["QuadKey"])
        if s < bbox["north"] and n > bbox["south"] and w < bbox["east"] and e > bbox["west"]:
            out.append(row["Url"])
    return out


def _cells(ring: list[Point]) -> set[tuple[int, int]]:
    """A körvonal alatti rácscellák (a cella közepe számít)."""
    ys = [p[1] for p in ring]
    out = set()
    for j in range(math.floor(min(ys) / CELL_M), math.ceil(max(ys) / CELL_M)):
        y = (j + 0.5) * CELL_M
        cuts = sorted(
            x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True)
            if (y1 > y) != (y2 > y)
        )
        for a, b in zip(cuts[::2], cuts[1::2], strict=True):
            first, last = math.ceil(a / CELL_M - 0.5), math.floor(b / CELL_M - 0.5)
            out.update((i, j) for i in range(first, last + 1))
    return out


def missing_houses(osm: dict, rings: list[list[list[float]]], bbox: dict) -> list[dict]:
    """A `rings` (lon, lat gyűrűk) közül azok, amelyek helyén még nincs ház, Overpass-elemként."""
    proj = LocalProjection((bbox["south"] + bbox["north"]) / 2, (bbox["west"] + bbox["east"]) / 2)
    taken: set[tuple[int, int]] = set()
    for b in buildings_from_overpass(osm, proj):
        taken |= _cells(b.footprint)
    out = []
    for ring in rings:
        ring = ring[:-1] if ring[0] == ring[-1] else ring
        lon, lat = (sum(p[k] for p in ring) / len(ring) for k in (0, 1))
        if not (bbox["south"] <= lat <= bbox["north"] and bbox["west"] <= lon <= bbox["east"]):
            continue
        xy = [proj.to_xy(p[1], p[0]) for p in ring]
        cells = _cells(xy)
        if abs(signed_area(xy)) < MIN_AREA_M2 or not cells:
            continue
        if len(cells & taken) > MAX_OVERLAP * len(cells):
            continue
        taken |= cells
        # negatív, a helyből számolt azonosító: nem ütközik az OSM-mel, és újrafutáskor sem változik
        digest = hashlib.sha256(f"{lon:.6f},{lat:.6f}".encode()).digest()
        geometry = [{"lat": p[1], "lon": p[0]} for p in [*ring, ring[0]]]
        out.append({"type": "way", "id": -int.from_bytes(digest[:6]), "geometry": geometry,
                    "tags": {"building": "yes", "source": "Microsoft"}})
    return out


def fetch_extra(bbox: dict, base: Path, *, get: Callable[..., bytes] = http_get,
                force: bool = False) -> int | None:
    """A hiányzó házak a `base` / FILE fájlba. Visszaad: a házak száma, vagy None, ha a
    meglévő fájl ugyanebből az osm.json-ból és területből készült."""
    osm_bytes, dest = (base / "osm.json").read_bytes(), base / FILE
    made_from = hashlib.sha256(osm_bytes + json.dumps(bbox, sort_keys=True).encode()).hexdigest()
    if dest.exists() and not force and json.loads(dest.read_bytes())["made_from"] == made_from:
        return None
    urls = tile_urls(get(LINKS_URL).decode(), bbox)
    if not urls:
        raise FetchError("a Microsoft épületadata nem fedi le ezt a területet")
    rings = []
    for url in urls:
        path = fetch_file(url, base / "microsoft" / url.rsplit("/", 1)[1], get=get, force=force)
        with gzip.open(path, "rt") as lines:
            rings += [json.loads(line)["geometry"]["coordinates"][0] for line in lines]
    found = missing_houses(json.loads(osm_bytes), rings, bbox)
    write_atomic(dest, json.dumps({"made_from": made_from, "elements": found}).encode())
    return len(found)


def few_houses_hint(houses: int, population: list | None) -> str | None:
    """Figyelmeztetés, ha kisebb településen a lakossághoz képest kevés a letöltött épület."""
    if not population:
        return None
    people = population[-1][1]
    if people > SMALL_TOWN or people <= FEW_HOUSES * houses:
        return None
    return (f"{people} lakosra csak {houses} épület jut: a térképről valószínűleg házak "
            "hiányoznak. Pótlás: docs/filmterv.md, „Hiányzó házak”.")
