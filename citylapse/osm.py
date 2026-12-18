"""Overpass API JSON (`out geom`) → helyi méterben megadott épület-lábnyomok."""

import re
from dataclasses import dataclass

from .geo import LocalProjection
from .years import parse_osm_date

LEVEL_HEIGHT_M = 3.2
ROOF_ALLOWANCE_M = 1.5
MIN_AREA_M2 = 4.0
_DEFAULT_HEIGHT_M = 6.0
_HEIGHT_BY_TYPE = {
    "church": 16.0,
    "cathedral": 22.0,
    "chapel": 8.0,
    "garage": 3.0,
    "garages": 3.0,
    "shed": 3.0,
    "hut": 3.0,
    "roof": 4.0,
    "apartments": 12.0,
    "industrial": 8.0,
    "warehouse": 8.0,
}
_NUMBER = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:m)?\s*$")

Point = tuple[float, float]


@dataclass(frozen=True)
class Building:
    osm_id: int
    footprint: list[Point]  # nyitott, óramutatóval ellentétes körüljárású gyűrű
    height: float
    start_year: int | None
    name: str | None
    kind: str = "yes"  # az OSM `building` értéke (house, apartments, church, …)
    height_tagged: bool = False  # a magasság OSM-címkéből (height, building:levels) jön
    roof_shape: str | None = None  # az OSM `roof:shape` (kisbetűs; #545, roofs.roof_form)


def signed_area(ring: list[Point]) -> float:
    """Előjeles terület (shoelace); pozitív = óramutatóval ellentétes."""
    n = len(ring)
    return 0.5 * sum(
        ring[i][0] * ring[(i + 1) % n][1] - ring[(i + 1) % n][0] * ring[i][1] for i in range(n)
    )


def _number(raw: str | None) -> float | None:
    if raw and (m := _NUMBER.match(raw)):
        return float(m[1].replace(",", "."))
    return None


def building_height(tags: dict[str, str]) -> float:
    if (h := _number(tags.get("height"))) is not None and h > 0:
        return h
    if (levels := _number(tags.get("building:levels"))) is not None and levels > 0:
        return levels * LEVEL_HEIGHT_M + ROOF_ALLOWANCE_M
    return _HEIGHT_BY_TYPE.get(tags.get("building", ""), _DEFAULT_HEIGHT_M)


def _ring(way: dict, proj: LocalProjection) -> list[Point] | None:
    """Zárt út csúcsai a záró ismétlés nélkül; nyitott útra None (hiányos OSM-adat)."""
    geom = way.get("geometry", [])
    if len(geom) < 4 or geom[0] != geom[-1]:
        return None
    return [proj.to_xy(p["lat"], p["lon"]) for p in geom[:-1]]


def _footprints(el: dict, proj: LocalProjection) -> list[list[Point]]:
    """Egy zárt `way` gyűrűje, vagy egy multipolygon-reláció önmagukban zárt külső gyűrűi
    (a belső udvarokat a prototípus elhanyagolja; a több darabból összefűzött külső
    gyűrűket kihagyja)."""
    if el.get("type") == "way":
        ring = _ring(el, proj)
        return [ring] if ring else []
    if el.get("type") == "relation":
        outers = [m for m in el.get("members", []) if m.get("role") == "outer"]
        rings = [r for m in outers if (r := _ring(m, proj))]
        open_ways = [[(p["lat"], p["lon"]) for p in m.get("geometry", [])] for m in outers
                     if len(m.get("geometry", [])) >= 2 and _ring(m, proj) is None]
        rings += [[proj.to_xy(*p) for p in ring[:-1]] for ring in stitch_rings(open_ways)
                  if len(ring) >= 4]
        return rings
    return []


def stitch_rings(ways: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Darabokból álló külső gyűrűk összefűzése (a vonalak végpontjaik mentén, szükség
    esetén megfordítva). Csak a bezárult gyűrűk térnek vissza (záró ismétléssel); a
    lezáratlan maradék elvész, mint eddig. Sydney (2026-11-07): az Operaház reláció 16
    darabból áll, korábban kimaradt."""
    pending = [list(w) for w in ways if len(w) >= 2]
    out = []
    while pending:
        ring = pending.pop(0)
        changed = True
        while ring[0] != ring[-1] and changed:
            changed = False
            for k, w in enumerate(pending):
                if w[0] == ring[-1]:
                    ring += w[1:]
                elif w[-1] == ring[-1]:
                    ring += w[-2::-1]
                elif w[-1] == ring[0]:
                    ring = w[:-1] + ring
                elif w[0] == ring[0]:
                    ring = w[:0:-1] + ring
                else:
                    continue
                pending.pop(k)
                changed = True
                break
        if ring[0] == ring[-1]:
            out.append(ring)
    return out


def buildings_from_overpass(data: dict, proj: LocalProjection) -> list[Building]:
    """Zárt `way` épületek és multipolygon-relációk külső gyűrűi (Budapesten a belső
    udvaros tömbök, pl. az Országház, relációk)."""
    out = []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        if tags.get("building", "no") == "no":
            continue
        for ring in _footprints(el, proj):
            if len(set(ring)) >= 3:
                out.extend(_building(el, ring, tags))
    return out


def _building(el: dict, ring: list[Point], tags: dict) -> list[Building]:
    area = signed_area(ring)
    if abs(area) < MIN_AREA_M2:
        return []
    if area < 0:
        ring.reverse()
    return [Building(osm_id=el["id"], footprint=ring, height=building_height(tags),
                     start_year=parse_osm_date(tags.get("start_date")), name=tags.get("name"),
                     kind=tags.get("building", "yes"),
                     height_tagged=any((_number(tags.get(k)) or 0) > 0
                                       for k in ("height", "building:levels")),
                     roof_shape=(tags.get("roof:shape") or "").strip().lower() or None)]
