"""Kétszintű részletesség, a távoli szint: egyszerű dobozok (Sydney k2, #347).

Egy 70×60 km-es nagyvárosban az egész városos képen egy ház fél pixel (docs/kutatas-sydney-
epuletadat.md), a teljes körvonalas épületmodell (`osm.py` → `scene.assemble_buildings` →
`blender/scenekit/buildings.py`) 1,17 M házra pedig túl nehéz. Ezért a közeli zónákon
(`far_buildings.near`: a fejezetek nézőpontjai körüli körök) kívül az Overture minden épülete egy
négyzetes doboz: az alapterületből oldalhossz, az Overture-magasság (ennek híján becslés), a
talaj magassága a terepből, az év a becsült évek modelljéből (`metro.MetroYearModel`). A
közeli zónán belül a meglévő, részletes épületek maradnak; a zónán kívüli részletes épületek
kimaradnak (a doboz helyettesíti őket).

A dobozok nem a scene.json-ba kerülnek (1 M sor JSON-ban több száz MB lenne), hanem mellé egy
float32 bináris fájlba (`FAR_FIELDS` sorrendben), a Blender numpy-jal olvassa
(`blender/scenekit/far.py`).
"""

import csv
import gzip
import math
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .geo import LocalProjection
from .hashing import unit_hash
from .scale import DEFAULT_RULES, ScaleRules
from .terrain import HeightGrid

FAR_FIELDS = ("x", "y", "z", "half", "height", "year")
# a távoli dobozok tetőszínei (sRGB 0–1; blender/scenekit/far.py): cserép, 1960-tól
# (FLAT_ROOF_FROM) a lapos tetők szürkéje; a konfig `far_buildings.roof_palette`-je városonként
# felülírja (Sydney k3: a harmadik régi tető és a legsötétebb szürke a talaj tónusába esett)
ROOF_OLD_SRGB = [(0.62, 0.30, 0.20), (0.55, 0.27, 0.19), (0.44, 0.36, 0.32)]
ROOF_NEW_SRGB = [(0.55, 0.55, 0.53), (0.42, 0.42, 0.41), (0.68, 0.66, 0.62)]
FLAT_ROOF_FROM = 1960.0
MIN_AREA_M2 = 12.0  # a kisebb (fészer, garázs) kimarad
MAX_HALF_M = 60.0  # a nagy csarnok se legyen 120 m-nél szélesebb doboz
DEFAULT_HEIGHT_M = (4.0, 8.0)  # magasság híján: családi ház / kis társasház
LARGE_AREA_M2 = 1500.0  # ennél nagyobb alapterületen magasság híján 10–16 m
LARGE_HEIGHT_M = (10.0, 16.0)


@dataclass(frozen=True)
class NearZone:
    x: float
    y: float
    radius: float

    def contains(self, x: float, y: float) -> bool:
        return math.hypot(x - self.x, y - self.y) <= self.radius


def near_zones(specs: Iterable[dict], proj: LocalProjection) -> list[NearZone]:
    out = []
    for z in specs:
        x, y = proj.to_xy(z["lat"], z["lon"])
        out.append(NearZone(x, y, float(z["radius_m"])))
    return out


def in_near(zones: list[NearZone], x: float, y: float) -> bool:
    return any(z.contains(x, y) for z in zones)


def read_far_csv(path: Path) -> Iterator[tuple[str, float, float, float, float | None]]:
    """`tools/metro_inputs.py --far-out`: id, lon, lat, area_m2, height (üres: nincs)."""
    with gzip.open(path, "rt", newline="") as f:
        for r in csv.DictReader(f):
            h = r.get("height") or ""
            yield r["id"], float(r["lon"]), float(r["lat"]), float(r["area_m2"]), (
                float(h) if h else None)


def box_height(key: str, area: float, height: float | None) -> float:
    if height is not None and height > 0:
        return height
    lo, hi = LARGE_HEIGHT_M if area >= LARGE_AREA_M2 else DEFAULT_HEIGHT_M
    return lo + (hi - lo) * unit_hash("far-h", key)


def tall_floor(height: float, key: str, rules: ScaleRules) -> float | None:
    """A magas ház legkorábbi éve (`scale_floors.tall`: a legmagasabb illeszkedő szabály)."""
    for min_h, year, spread in rules.tall:  # csökkenő magasság szerint rendezve
        if height >= min_h:
            return year + spread * unit_hash("far-tall", key)
    return None


def far_boxes(rows: Iterable[tuple[str, float, float, float, float | None]], *,
              proj: LocalProjection, grid: HeightGrid, year_of, bounds: tuple[float, float,
                                                                                  float, float],
              near: list[NearZone], year_range: tuple[float, float],
              rules: ScaleRules = DEFAULT_RULES) -> tuple[bytes, dict]:
    """A dobozok float32 rekordjai (`FAR_FIELDS`) és egy rövid összesítés a meta-ba.
    `year_of(x, y, key)` a becsült év (pl. `MetroYearModel.year_at`)."""
    x0, y0, x1, y1 = bounds
    lo, hi = year_range
    pack = FAR_RECORD.pack
    out, n_near, n_small, n_out = bytearray(), 0, 0, 0
    tallest = 0.0
    for key, lon, lat, area, height in rows:
        if area < MIN_AREA_M2:
            n_small += 1
            continue
        x, y = proj.to_xy(lat, lon)
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            n_out += 1
            continue
        if in_near(near, x, y):
            n_near += 1
            continue
        h = box_height(key, area, height)
        year = year_of(x, y, key)
        if (floor := tall_floor(h, key, rules)) is not None:
            year = max(year, floor)
        tallest = max(tallest, h)
        out += pack(x, y, grid.sample(x, y), min(math.sqrt(area) / 2, MAX_HALF_M), h,
                    min(max(year, lo), hi))
    n = len(out) // FAR_RECORD.size
    return bytes(out), {"count": n, "fields": list(FAR_FIELDS), "skipped_near": n_near,
                        "skipped_small": n_small, "skipped_outside": n_out,
                        "tallest_m": round(tallest, 1)}


FAR_RECORD = struct.Struct("<6f")  # a far.bin egy rekordja (FAR_FIELDS, float32)


def iter_records(body: bytes) -> Iterator[tuple[float, float, float, float, float, float]]:
    """A far.bin rekordjai (x, y, z, half, height, year; FAR_FIELDS) – a fájl egyetlen
    olvasója a Blenderen kívül (Fowler/Google P2-4: három helyen volt kézzel bontva)."""
    return FAR_RECORD.iter_unpack(body)


def year_points(body: bytes) -> list[tuple[tuple[float, float], float]]:
    """A dobozok helye és éve (az utak évéhez: scene._road_years)."""
    return [((x, y), year) for x, y, _z, _half, _h, year in iter_records(body)]


DEFAULT_YARD_CELL_M = 30.0  # a beépült cella mérete (`far_buildings.yard_cell_m`, Sydney k3)


def cell_px(cell_m: float, extent: tuple[float, float, float, float], width: int) -> int:
    """A `cell_m` méteres cella pixelben a `width` pixel széles, `extent`-et lefedő rácson
    (legalább 1; a kerekítés miatt a valódi cella a meta.landcover.far_yards.cell_m)."""
    return max(1, round(cell_m * width / (extent[2] - extent[0])))


class CellGrid(NamedTuple):
    """A beépült cellák rácsa (Sydney k3): a `width`×`height` pixeles, `extent`-et (x0, y0, x1,
    y1; észak felül) lefedő talajréteg `cell_px` pixeles cellái (oszlop, sor; sor 0 az északi
    szél). A rajz (scene.far_yard_cells) és a mérés (plan_check.built_contrast) ugyanezt a rácsot
    használja (Fowler/Google P1-1)."""

    extent: tuple[float, float, float, float]
    width: int
    height: int
    cell_px: int

    def cell_of(self, x: float, y: float) -> tuple[int, int]:
        """A pont cellája (a rácson kívül is: a hívó szűr)."""
        x0, y0, x1, y1 = self.extent
        return (int((x - x0) * self.width / (x1 - x0) / self.cell_px),
                int((y1 - y) * self.height / (y1 - y0) / self.cell_px))

    def centre(self, i: int, j: int) -> tuple[float, float]:
        """Az (i, j) cella középpontja helyi méterben (a cell_of fordítottja)."""
        x0, y0, x1, y1 = self.extent
        return (x0 + (i + 0.5) * self.cell_px * (x1 - x0) / self.width,
                y1 - (j + 0.5) * self.cell_px * (y1 - y0) / self.height)

    def cells_in(self, zone: "NearZone") -> Iterator[tuple[int, int]]:
        """A rács azon cellái, amelyek középpontja a `zone` körön belül van (a rácson kívüliek
        is: a hívó szűr)."""
        x0, y0, x1, y1 = self.extent
        ia, ja = self.cell_of(zone.x - zone.radius, zone.y + zone.radius)
        ib, jb = self.cell_of(zone.x + zone.radius, zone.y - zone.radius)
        for i in range(ia, ib + 1):
            for j in range(ja, jb + 1):
                if zone.contains(*self.centre(i, j)):
                    yield i, j

    def cover(self, rects: Iterable[tuple[float, float, float, float, float]]
              ) -> dict[tuple[int, int], float]:
        """A téglalapok (közép x, y, fél szélesség, fél magasság, év) alatti cellák → a cellát
        fedő legkorábbi év; a rácson kívüli téglalap kimarad. Az 1,1 M doboz egy menet (a Raster
        sokszögkitöltése dobozonként percekig tartana)."""
        x0, y0, x1, y1 = self.extent
        sx = self.width / (x1 - x0) / self.cell_px
        sy = self.height / (y1 - y0) / self.cell_px
        nx, ny = math.ceil(self.width / self.cell_px), math.ceil(self.height / self.cell_px)
        cells: dict[tuple[int, int], float] = {}
        get = cells.get
        for x, y, hx, hy, year in rects:
            ia, ib = int((x - hx - x0) * sx), int((x + hx - x0) * sx)
            ja, jb = int((y1 - y - hy) * sy), int((y1 - y + hy) * sy)
            if ib < 0 or jb < 0 or ia >= nx or ja >= ny:
                continue
            for i in range(max(ia, 0), min(ib, nx - 1) + 1):
                for j in range(max(ja, 0), min(jb, ny - 1) + 1):
                    if get((i, j), math.inf) > year:
                        cells[(i, j)] = year
        return cells


def box_rects(body: bytes) -> Iterator[tuple[float, float, float, float, float]]:
    """A távoli dobozok négyzete (±half) és éve téglalapként (CellGrid.cover)."""
    return ((x, y, half, half, year) for x, y, _z, half, _h, year in iter_records(body))


def built_cells(body: bytes, extent: tuple[float, float, float, float], width: int,
                height: int, cell_px: int) -> dict[tuple[int, int], float]:
    """A „beépült cellák” (Sydney k3, docs/sydney-k3-szerkezet-es-kontraszt.md 2. rész): a
    CellGrid cellái → a cellát fedő legkorábbi doboz éve. A doboz a négyzete (±half) alatti
    cellákat fedi; a rácson kívüli doboz kimarad."""
    return CellGrid(extent, width, height, cell_px).cover(box_rects(body))


def drop_near_cells(cells: dict[tuple[int, int], float], grid: CellGrid,
                    zones: Iterable[NearZone]) -> int:
    """Sydney k3 P1-3 (kritika-sydney-k3: Green Valley-ben a beépült cella szürkéje megelőzte a
    házat): a közeli zónák (`far_buildings.near`) celláit törli – ott a részletes ház udvara a
    házzal együtt jelenik meg, a zóna szélén túlnyúló távoli doboz nem színezi előre. A törölt
    cellák száma."""
    n = 0
    for zone in zones:
        for cell in grid.cells_in(zone):
            if cells.pop(cell, None) is not None:
                n += 1
    return n


def far_roof_palette(fb: dict) -> dict:
    """A `far_buildings.roof_palette` ({old, new}: sRGB 0–1 hármasok listája) a scene.json
    meta.far-jába (`roof_old`, `roof_new`); üres, ha nincs megadva (a Blender a ROOF_*_SRGB-t
    használja, a többi város scene.json-ja nem változik)."""
    pal = fb.get("roof_palette") or {}
    return {f"roof_{k}": [list(c) for c in pal[k]] for k in ("old", "new") if k in pal}
