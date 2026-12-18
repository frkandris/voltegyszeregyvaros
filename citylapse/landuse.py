"""Felszínborítás az OSM-ből (Latos: mezők, erdőfoltok, utak): területek és utak
osztályozása, majd raszterezés két RGBA-textúrába. Az alaptextúra RGB-je a terep színe,
alfája a fasűrűség (0–255): erdőben sűrű, szántón nincs fa. Az utak külön, korszakhű
rétegbe kerülnek: RGB az útszín, alfa a megjelenés kódolt éve (render_streets)."""

import math
from dataclasses import dataclass, field
from typing import NamedTuple

from . import formulas
from .geo import LocalProjection, distance_to_ring, point_in_ring
from .raster import Raster
from .roman import CASTRUM_FALL_S

# osztály → (RGB, fasűrűség 0–255); a rajzolási sorrend a felsorolásé (később = felül)
AREA_STYLE: dict[str, tuple[tuple[int, int, int], int]] = {
    "farmland": ((150, 152, 78), 0),
    "meadow": ((108, 132, 62), 18),
    "vineyard": ((122, 128, 62), 10),
    "orchard": ((86, 124, 50), 110),
    "park": ((84, 132, 56), 60),
    "residential": ((104, 124, 70), 30),
    "forest": ((38, 74, 30), 255),
}
BASE_STYLE = ((96, 120, 56), 70)  # a többi terület: rét, szórt fákkal
ROAD_STYLE: dict[str, tuple[tuple[int, int, int], float]] = {  # osztály → (RGB, szélesség m)
    "major": ((196, 188, 168), 9.0),
    "minor": ((182, 176, 158), 5.5),
    "track": ((164, 150, 120), 3.0),
    "rail": ((96, 90, 84), 3.5),
    "light_rail": ((96, 90, 84), 3.0),  # HÉV
}

# k14 (#64, konkurencia-k13 P2-5): az út burkolata mutatja a kort – a burkolás éve előtt
# földszín. Illusztráció: a belváros (a magtól PAVE_CORE_M-en belül) 1880-tól, a külső utcák
# 1930-ig kapnak burkolatot (Szentendrére nincs forrásunk); a terep-shader keveri
DIRT_RGB = (176, 150, 110)
PAVE_CORE_YEAR, PAVE_OUTER_YEAR, PAVE_CORE_M, PAVE_OUTER_M = 1880.0, 1930.0, 600.0, 2500.0
PAVE_FADE_YEARS = 4.0


PAVE = {"core_year": PAVE_CORE_YEAR, "outer_year": PAVE_OUTER_YEAR, "core_m": PAVE_CORE_M,
        "outer_m": PAVE_OUTER_M}  # a formulas.paved_year paraméterei (Python és shader)


def paved_year(dist_from_core_m: float) -> float:
    """A burkolás éve a magtól mért távolság szerint (a belváros korábban; formulas)."""
    return formulas.paved_year(formulas.NUM, dist_from_core_m, **PAVE)


def road_color(rgb: tuple[int, int, int], paved: float, year: float) -> tuple[int, int, int]:
    """Az út színe az `year` évben: a `paved` (burkolás éve) előtt DIRT_RGB, utána PAVE_FADE_YEARS
    alatt a saját (mai) színe felé – a terep-shader (terrain._road_era) ugyanezt számolja, de
    lineáris színtérben keveri (a köztes árnyalat kissé eltér); a sínre nem hat."""
    t = formulas.paved_done(formulas.NUM, year, paved, PAVE_FADE_YEARS)
    return tuple(round(d + (c - d) * t) for d, c in zip(DIRT_RGB, rgb, strict=True))


_LANDUSE = {"farmland": "farmland", "meadow": "meadow", "grass": "meadow",
            "vineyard": "vineyard", "orchard": "orchard", "forest": "forest",
            "residential": "residential", "allotments": "orchard",
            "recreation_ground": "park", "village_green": "park"}
_NATURAL = {"wood": "forest", "scrub": "orchard", "grassland": "meadow", "heath": "meadow"}
_LEISURE = {"park": "park", "garden": "park"}
_HIGHWAY = {**dict.fromkeys(("motorway", "trunk", "primary", "secondary", "tertiary",
                             "motorway_link", "trunk_link", "primary_link",
                             "secondary_link", "tertiary_link"), "major"),
            **dict.fromkeys(("residential", "unclassified", "living_street", "service"),
                            "minor"),
            "track": "track"}


WATER_MASK = (255, 255, 255, 255)  # a vízmaszk-textúrában a víz; a szárazföld (0, 0, 0, 0)


def _is_water(tags: dict) -> bool:
    return (tags.get("natural") == "water" or tags.get("waterway") == "riverbank"
            or tags.get("landuse") in ("reservoir", "basin"))


@dataclass(frozen=True)
class Area:
    kind: str
    ring: list[tuple[float, float]]


@dataclass(frozen=True)
class Road:
    kind: str
    points: list[tuple[float, float]]
    name: str | None = None
    bridge: bool = False
    service: bool = False  # mellékvágány (OSM service=yard/siding/… vagy usage=tourism; #118)
    # Székesfehérvár k2 (#417, #419): a darab egy egészében megjelenő út része (street_piece_clocks
    # `fixed`; scene.fixed_roads). A darab maga már nem metszi feltétlenül az ősi út dobozát: a
    # doboz szélén túli darabot az üres-utca és az utca-előfutás mérése eddig háznak várt utcának
    # vette (a Budai út a nyitás 3,8 s-ától, a háza 130 s múlva)
    whole: bool = False


def _area_kind(tags: dict) -> str | None:
    return (_LANDUSE.get(tags.get("landuse", "")) or _NATURAL.get(tags.get("natural", ""))
            or _LEISURE.get(tags.get("leisure", "")))


def _road_kind(tags: dict) -> str | None:
    if tags.get("railway") in ("rail", "light_rail"):
        return tags["railway"]
    return _HIGHWAY.get(tags.get("highway", ""))


RAIL_SERVICE_USAGES = frozenset({"tourism", "industrial", "military", "test"})


def _rail_service(tags: dict) -> bool:
    """Mellékvágány-e a vasúti vonal (k18, #118, a tulajdonos: „a hév az elején nem hiszem, hogy
    ennyi vágányon ment volna, azok később épüljenek be oda”): a kocsiszín, a kitérők, az
    iparvágányok (`service`) és a skanzen kisvasútja (`usage=tourism`) nem a fővonal."""
    return bool(tags.get("railway") in ("rail", "light_rail")
                and (tags.get("service") or tags.get("usage") in RAIL_SERVICE_USAGES))


def _xy(geometry: list[dict], proj: LocalProjection) -> list[tuple[float, float]]:
    return [proj.to_xy(p["lat"], p["lon"]) for p in geometry]


def areas_and_roads_from_overpass(data: dict,
                                  proj: LocalProjection) -> tuple[list[Area], list[Road]]:
    areas, roads = [], []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        if "building" in tags:
            continue
        if el.get("type") == "way":
            geom = el.get("geometry", [])
            if (kind := _area_kind(tags)) and len(geom) >= 4 and geom[0] == geom[-1]:
                areas.append(Area(kind, _xy(geom[:-1], proj)))
            elif (kind := _road_kind(tags)) and len(geom) >= 2:
                roads.append(Road(kind, _xy(geom, proj), tags.get("name"),
                                  bridge=tags.get("bridge", "no") != "no",
                                  service=_rail_service(tags)))
        elif el.get("type") == "relation" and (kind := _area_kind(tags)):
            for m in el.get("members", []):  # csak a önmagukban zárt külső gyűrűk
                geom = m.get("geometry", [])
                if m.get("role") == "outer" and len(geom) >= 4 and geom[0] == geom[-1]:
                    areas.append(Area(kind, _xy(geom[:-1], proj)))
    return areas, roads


Ring = list[tuple[float, float]]


def stitch_rings(chains: list[Ring]) -> list[Ring]:
    """Nyitott vonaldarabok összefűzése zárt gyűrűkké a közös végpontjaik mentén (a darab
    iránya tetszőleges); a záró ismétlés nélkül adja vissza őket. A be nem záródó láncot
    eldobja (hiányos OSM-adat, pl. a lekérdezés határán)."""
    return [ring for ring, _ in stitch_tagged(list(enumerate(chains)))]


def stitch_tagged(chains: list[tuple[object, Ring]]) -> list[tuple[Ring, set]]:
    """Mint a stitch_rings, de a darabok azonosítóval jönnek, és gyűrűnként visszaadja,
    mely darabok épültek bele."""
    rings, open_chains = [], []
    for key, c in chains:
        if len(c) < 2:  # üres/egypontos darab: hiányos adat
            continue
        if len(c) >= 4 and c[0] == c[-1]:
            rings.append((list(c[:-1]), {key}))
        else:
            open_chains.append((list(c), {key}))
    while open_chains:
        chain, keys = open_chains.pop()
        grown = True
        while chain[0] != chain[-1] and grown:
            grown = False
            for i, (other, other_keys) in enumerate(open_chains):
                if other[0] == chain[-1]:
                    chain += other[1:]
                elif other[-1] == chain[-1]:
                    chain += other[-2::-1]
                else:
                    continue
                keys |= other_keys
                open_chains.pop(i)
                grown = True
                break
        if chain[0] == chain[-1] and len(chain) >= 4:
            rings.append((chain[:-1], keys))
    return rings


@dataclass(frozen=True)
class WaterArea:
    """Vízfelület külső gyűrűvel és szigetekkel (a multipolygon belső gyűrűi)."""

    outer: list[tuple[float, float]]
    holes: list[list[tuple[float, float]]] = field(default_factory=list)

    def contains(self, pt: tuple[float, float]) -> bool:
        return point_in_ring(pt, self.outer) and not any(point_in_ring(pt, h)
                                                         for h in self.holes)


def _member_ways(rel: dict, role: str, proj: LocalProjection,
                 way_geometry: dict[int, list[dict]]) -> list[tuple[int | None, list]]:
    """A reláció adott szerepű út-tagjai (azonosító, helyi pontok); a tag hiányzó
    geometriáját az azonos azonosítójú (akár címkézetlen) önálló út pótolja."""
    return [(m.get("ref"), _xy(m.get("geometry") or way_geometry.get(m.get("ref"), []), proj))
            for m in rel.get("members", []) if m.get("type") == "way" and m.get("role") == role]


# k9 (#509, kritika-szekesfehervar-k8 P3-1): a mai mesterséges tavak (halastavak, tározók,
# ülepítők) a középkori képen anakronizmusok. A konfig `dated_water` szabályával (config.
# _check_dated_water) az ilyen víz nem kerül a vízmaszkba (nincs kivájt meder, gát, körvonal), hanem
# a saját rétegébe (scene.dated_water_layer) az építési évével: előtte nincs.
DATED_WATER_STRAIGHT_M = 60.0  # ennél hosszabb szakasz egyenes partnak számít
DATED_WATER_SHARE = 0.7  # a kerület legalább ennyi része egyenes: mesterséges tó
DATED_WATER_MAX_VERTICES = 5  # a négy-öt csúcsú (téglalap) tó is mesterséges
# a plan_check egyenes part-mértéke (a konfig szabályától független, hogy a szabály lazítása ne
# engedje át): 40 m-es szakaszok legalább 75%-a. A probe-k9d 1314-es kockáján a beszögellő sarkú
# halastavak (60 m-rel 0,62–0,70) így is fennakadnak, a Velencei-tó (0,61) nem
DATED_WATER_CHECK_M = 40.0
DATED_WATER_CHECK_SHARE = 0.75
# … és csak ekkora tóra (a 0,1–0,2 ha-os, 30–40 m-es tócsa a képen 1–2 px, az időszakos
# vízelöntés sem gát)
DATED_WATER_CHECK_MIN_M2 = 5000.0


def straight_share(ring: list[tuple[float, float]], min_m: float = DATED_WATER_STRAIGHT_M
                   ) -> float:
    """A kerület `min_m`-nél hosszabb (egyenes) szakaszainak aránya (0..1)."""
    segs = [math.dist(a, b) for a, b in zip(ring, ring[1:] + ring[:1], strict=True)]
    total = sum(segs)
    return sum(d for d in segs if d >= min_m) / total if total > 0 else 0.0


def is_dated_water(tags: dict, ring: list[tuple[float, float]], rule: dict | None,
                   osm_id: int | None = None) -> bool:
    """A víz a `dated_water` szabály szerint mesterséges (az építési éve előtt nincs): a címkéje a
    szabály `tags`-ában van (pl. water=fishpond), vagy egyenes partú (straight_share legalább
    `straight_share`, alapból DATED_WATER_SHARE), vagy legfeljebb `max_vertices` csúcsú, vagy az
    OSM-azonosítója (út vagy reláció) a szabály `ids`-ében (a beszögellő sarkú halastó-rendszer)."""
    if not rule:
        return False
    if osm_id is not None and osm_id in rule.get("ids", ()):
        return True
    if any(tags.get(k) in vs for k, vs in rule.get("tags", {}).items()):
        return True
    pts = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    if len(pts) < 3:
        return False
    return (len(pts) <= rule.get("max_vertices", DATED_WATER_MAX_VERTICES)
            or straight_share(pts, rule.get("straight_m", DATED_WATER_STRAIGHT_M))
            >= rule.get("straight_share", DATED_WATER_SHARE))


def water_areas_from_overpass(data: dict, proj: LocalProjection, dated: dict | None = None,
                              want_dated: bool = False) -> list[WaterArea]:
    """Vízfelületek (tavak, a folyómeder multipolygonja) helyi méterben; a reláció belső
    gyűrűi (szigetek) azokhoz a külső gyűrűkhöz tartoznak, amelyekben benne vannak. k9 (#509):
    a `dated` szabály (is_dated_water) mesterséges tavai kimaradnak, `want_dated`-del csak azok.
    A reláció tagjaként is címkézett önálló út csak akkor marad ki, ha a reláció egy
    összeállt gyűrűjébe beépült (különben a sziget nélküli másolata eltüntetné a sziget
    házait, a hiánya pedig a vizet)."""
    elements = data.get("elements", [])
    way_geometry = {el["id"]: el.get("geometry", []) for el in elements
                    if el.get("type") == "way" and "id" in el}
    water = [el for el in elements if _is_water(el.get("tags", {}))]
    areas, represented = [], set()
    for rel in (el for el in water if el.get("type") == "relation"):
        inner = stitch_tagged(_member_ways(rel, "inner", proj, way_geometry))
        for outer, outer_refs in stitch_tagged(_member_ways(rel, "outer", proj, way_geometry)):
            holes = [(h, refs) for h, refs in inner if point_in_ring(h[0], outer)]
            # k9 (#509): a reláció külső gyűrűje is mesterséges lehet (pl. a 220 csúcsú,
            # 74%-ban egyenes partú halastó-reláció a város nyugati szélén)
            if is_dated_water(rel.get("tags", {}), outer, dated, rel.get("id")) == want_dated:
                areas.append(WaterArea(outer, [h for h, _ in holes]))
            # csak a ténylegesen beépült tagutak (egy kiadott terület gyűrűi) maradnak ki
            represented |= outer_refs.union(*(refs for _, refs in holes))
    for way in (el for el in water if el.get("type") == "way"):
        if way.get("id") not in represented:
            for r in stitch_rings([_xy(way.get("geometry", []), proj)]):
                if is_dated_water(way.get("tags", {}), r, dated, way.get("id")) == want_dated:
                    areas.append(WaterArea(r))
    return areas


def render_water(areas: list[WaterArea], extent: tuple[float, float, float, float],
                 size: int, aa: int = 0) -> Raster:
    """Vízmaszk (víz: WATER_MASK, máshol és a szigeteken 0) a felszínborítással azonos
    rácson: ebből lesz a sima partvonal (a terep rácsa ehhez durva). `aa` > 1 (a konfig
    `terrain.water_aa`-ja, Sydney k3 P2-6): élsimított maszk, a pixel a vízfedés aránya
    (Raster.coverage, `aa` alsorral) – ugyanakkora kép, de a lineárisan mintázott part nem
    lépcsős; a fogyasztók (flood.WATER_MASK_MIN, a vörös > 127) a felénél húzzák a partot."""
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    raster = Raster(size, height, x0, y0, x1, y1)
    if aa > 1:
        raster.coverage([[a.outer, *a.holes] for a in areas], aa)
        return raster
    # unió: a szigetes területet külön rajzoljuk, és csak a vizét másoljuk át, így a
    # szigete nem törölheti egy másik terület (pl. egy szigeten lévő tó) vizét
    for area in sorted(areas, key=lambda a: not a.holes):
        if area.holes:
            _merge_water(raster, area)
        else:
            raster.fill_polygon(area.outer, WATER_MASK)
    return raster


def _merge_water(raster: Raster, area: WaterArea) -> None:
    """A terület (szigetekkel) egy, a fő rács pixeleihez igazított részrácson; a víz
    pixelei a fő rácsba kerülnek."""
    xs = [raster.to_pixel(x, y)[0] for x, y in area.outer]
    ys = [raster.to_pixel(x, y)[1] for x, y in area.outer]
    ia, ib, ja, jb = min(xs), max(xs), min(ys), max(ys)
    # a kivágat a fő raszter pixelrácsán rajzol (frame/offset): pixelre ugyanaz az eredmény
    sub = Raster(ib - ia + 1, jb - ja + 1, raster.x0, raster.y0, raster.x1, raster.y1)
    sub.fill_polygon(area.outer, WATER_MASK, frame=raster, offset=(ia, ja))
    for hole in area.holes:
        sub.fill_polygon(hole, (0, 0, 0, 0), frame=raster, offset=(ia, ja))
    for j in range(sub.height):
        for i in range(sub.width):
            if sub.get(i, j)[0]:
                k = ((ja + j) * raster.width + ia + i) * 4
                raster.data[k:k + 4] = bytes(WATER_MASK)


def thin_trees(base: Raster, rings: list[Ring], radius: float, density: int) -> None:
    """A házak körül `radius` méteren belül legfeljebb `density` fasűrűség (az alfa), a
    szín marad: a városban kertek vannak, nem erdő (Latos)."""
    mask = Raster(base.width, base.height, base.x0, base.y0, base.x1, base.y1)
    for ring in rings:
        mask.fill_polygon(ring, (0, 0, 0, 255))
        mask.draw_line([*ring, ring[0]], 2 * radius, (0, 0, 0, 255))
    data = base.data
    for i in range(3, len(data), 4):
        if mask.data[i] and data[i] > density:
            data[i] = density


YEAR_CODE_BASE, YEAR_CODE_STEP = 1600, 2  # utca-évszám kódolása az alfában: 1600 + 2·kód


def encode_year(year: float) -> int:
    """Évszám → 1..255 (a 0 azt jelenti: itt nincs utca; YEAR_CODE)."""
    return YEAR_CODE.encode(year)


def decode_year(code: int) -> float:
    return YEAR_CODE.decode(code)


def _densify(points: list[tuple[float, float]], step: float) -> list[tuple[float, float]]:
    """Mintapontok a töröttvonal mentén legfeljebb `step` távolságra (a szakaszok belseje
    is számít, nem csak a töréspontok)."""
    out = [points[0]]
    for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
        n = max(1, math.ceil(math.hypot(bx - ax, by - ay) / step))
        out += [(ax + (bx - ax) * k / n, ay + (by - ay) * k / n) for k in range(1, n + 1)]
    return out


def road_base_year(road: Road, defaults: dict[str, float]) -> float:
    """Az út osztályának alapéve; a mellékvágányé (Road.service) a `<osztály>_service` éve, ha a
    konfig megadja (k18, #118). A street_years és a filmidős útóra (scene._road_clocks) is ebből
    számol (Codex k18 #1: a filmidős ág a mellékvágányt is 1888-ban rajzolta)."""
    extra = f"{road.kind}_service"
    return defaults[extra] if road.service and extra in defaults else defaults[road.kind]


@dataclass(frozen=True)
class AncientRoad:
    """k21 (konkurencia-k21 P2-1): az ősi út (a római limes-út, később a budai országút) szabálya
    – a konfig `ancient_road.names` nevű útjai, amelyek a `box` (lat/lon) téglalapot metszik. A
    név magában nem elég: a terepen a szomszéd falvaknak is van Kossuth Lajos utcája. k22
    (Fowler k21 #3): egyszer vetítve, a jelenet ezt adja tovább (előtte útonként 5–6-szor
    számolódott újra); Codex k21 #5: a szakasz metszése dönt, nem a töréspontok (a dobozon
    belső töréspont nélkül átfutó darab is ősi út)."""

    year: float = 0.0
    names: frozenset[str] = frozenset()  # üres: nincs ősi út (a konfigban nincs `ancient_road`)
    box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # x0, y0, x1, y1 (m)

    @classmethod
    def from_spec(cls, spec: dict | None, to_xy) -> "AncientRoad":
        """A konfig `ancient_road`-ja `to_xy(lat, lon)` vetítéssel; None-ra az üres szabály."""
        if not spec:
            return cls()
        b = spec["box"]
        x0, y0 = to_xy(b["south"], b["west"])
        x1, y1 = to_xy(b["north"], b["east"])
        return cls(float(spec["year"]), frozenset(spec["names"]), (x0, y0, x1, y1))

    def contains(self, road: Road) -> bool:
        return road.name in self.names and any(_segment_hits_box(a, b, self.box)
                                               for a, b in _segments(road.points))

    def year_of(self, road: Road) -> float | None:
        """Az ősi út darabjának éve, különben None."""
        return self.year if self.contains(road) else None


# a vasútvonal folyosója: a vágány ennyin belül a legközelebbi szakasz évét kapja
RAIL_LINE_M = 1500.0
RAIL_LINE_KINDS = frozenset({"rail"})


def _point_segment_m(p: tuple[float, float], a: tuple[float, float],
                     b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else min(max(((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n, 0.0), 1.0)
    return math.dist(p, (a[0] + dx * t, a[1] + dy * t))


@dataclass(frozen=True)
class RailLines:
    """Sydney k3 (#353, plan_check „az utak folyamatosan épülnek ki”, 2:03,8: a vasút mind az
    1855-ös alapévben, egy kódlépésben jelent meg – az utak 11%-a): a konfig `rail_lines`
    vonalai (`year`, `via`: állomások lat/lon pontjai) helyi méterben. A vasúti út
    (RAIL_LINE_KINDS) közepéhez legközelebbi szakasz évét kapja, ha RAIL_LINE_M-en belül van; a
    mellékvágány (Road.service) legkorábban az osztály `_service` alapévében. A vonalon kívüli
    vágány az alapévét tartja. Üres: nincs vonal (a többi város változatlan)."""

    sections: tuple[tuple[tuple[float, float], tuple[float, float], float], ...] = ()
    # Szfv k16 (#544): állomáskörzetek (x, y, sugár, év): a közepükkel ide eső vágány legkésőbb
    # ebben az évben (a kiemelt hálózat állomása; a legközelebbi szakasz szabálya a közös
    # állomás vágányait a később megnyílt vonalhoz adta). Üres: nincs körzet.
    yards: tuple[tuple[float, float, float, float], ...] = ()

    @classmethod
    def from_spec(cls, spec: list | None, to_xy, yards=()) -> "RailLines":
        out = []
        for line in spec or []:
            pts = [to_xy(p["lat"], p["lon"]) for p in line["via"]]
            out += [(a, b, float(line["year"])) for a, b in zip(pts, pts[1:], strict=False)]
        return cls(tuple(out), tuple(tuple(y) for y in yards))

    def year_of(self, road: Road, defaults: dict[str, float] | None = None) -> float | None:
        if not self.sections or road.kind not in RAIL_LINE_KINDS or not road.points:
            return None
        mid = road.points[len(road.points) // 2]
        d, year = min((_point_segment_m(mid, a, b), y) for a, b, y in self.sections)
        yard = [y for x0, y0, r, y in self.yards if math.dist(mid, (x0, y0)) <= r]
        if d > RAIL_LINE_M and not yard:
            return None
        if yard:
            year = min([*yard, year] if d <= RAIL_LINE_M else yard)
        if road.service and defaults and (extra := f"{road.kind}_service") in defaults:
            year = max(year, defaults[extra])
        return year


def ancient_roads(roads: list[Road], spec: dict | None, to_xy) -> list[bool]:
    """Útonként: ősi út-e (AncientRoad.contains). `to_xy(lat, lon)`."""
    rule = AncientRoad.from_spec(spec, to_xy)
    return [rule.contains(r) for r in roads]


def street_years(roads: list[Road], buildings: list[tuple[tuple[float, float], float]],
                 radius: float, defaults: dict[str, float], fixed: frozenset[str] = frozenset(),
                 overrides: dict[str, float] | None = None,
                 pinned: list[float | None] | None = None) -> list[float]:
    """Útonként a megjelenés éve. Elsőbbség: az útonkénti rögzített év (`pinned`, k21: az ősi
    út) → név szerinti felülírás (pl. egy elkerülő út
    építési éve) → a `fixed` osztályoknál (vasút, földút) az osztály alapéve (a mellékvágányé
    a `<osztály>_service` éve, ha van; #118) → a `radius` méteren belüli legkorábbi ház éve (az
    út a házakkal együtt jelenik meg) → az osztály alapéve, ha nincs ház a közelében."""
    overrides = overrides or {}
    pinned = pinned or [None] * len(roads)
    cell = radius
    grid: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    for (x, y), year in buildings:
        grid.setdefault((int(x // cell), int(y // cell)), []).append((x, y, year))
    out = []
    for road, pin in zip(roads, pinned, strict=True):
        if pin is not None:
            out.append(pin)
            continue
        if road.name in overrides:
            out.append(overrides[road.name])
            continue
        if road.kind in fixed:
            out.append(road_base_year(road, defaults))
            continue
        best = None
        for x, y in _densify(road.points, radius / 2):
            cx, cy = int(x // cell), int(y // cell)
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for bx, by, year in grid.get((gx, gy), ()):
                        if (bx - x) ** 2 + (by - y) ** 2 <= radius ** 2 and (
                                best is None or year < best):
                            best = year
        out.append(defaults[road.kind] if best is None else best)
    return out


CLOCK_CODE_STEP_S = 1.25  # filmidő-kód (k14, #55): kód = filmmásodperc / lépés (255 · 1,25 ≈ 5:19)
CLOCK_FADE_S = 1.0  # a filmidő-kódos réteg ennyi alatt jelenik meg (az évkódosé 4 év)
# TikTok-k2 (#276, kritika-tiktok-k1 P3-5: a növekedés lüktet – 1 s beúszás, 0,25 s szünet
# kódlépésenként): a `terrain.clock_fade_full` változatban a beúszás a teljes kódlépés, a
# lépések rétegei egymásba érnek (a scene.json `meta.landcover.clock_fade`)
# k24 (#253, kritika-k23 P2-1: az udvarfolt kb. 0,9 s-mal a házak után jelent meg – a felfelé
# kerekített 1,3 s-os kódlépés és az 1 s-os beúszás miatt): az udvarok és terek rétege finom kódot
# is kap (ground_fine.png, FINE_STEPS), és ennyi alatt úszik be
GROUND_FADE_S = 0.25
FINE_STEPS = 256  # a finom kód a kódlépés ennyiedrészeit adja (1,3 s-os lépésnél ~5 ms)


CLOCK_MAX_CODE = 249  # a film vége legfeljebb ennyi (a 255 alatt ráhagyással: a záró szakasz)


# Fowler k21-1 #15: az encode_after osztásának lebegőpontos hibája – a pontosan kódhatáron álló
# érték (pl. a decode(k) visszakódolva) a saját kódját kapja, ne a következőt
CODE_EPS = 1e-9


@dataclass(frozen=True)
class LayerCode:
    """A korszakhű rétegek (utak, udvarok) alfakódja (k14 Fowler #3): érték = alap + (kód −
    eltolás)·lépés, a réteg `fade` alatt jelenik meg. A Python (render_*, plan_check) és a
    terep-shader (terrain.year_layer) is ebből számol."""

    name: str  # "year" vagy "clock" (a meta.landcover.code)
    step: float
    base: float
    fade: float
    offset: int  # ennyi kód felel az alapnak (clock: 1 = 0 s; a 0 kód: itt nincs semmi)

    def encode(self, value: float) -> int:
        return min(max(round((value - self.base) / self.step) + self.offset, 1), 255)

    def encode_after(self, value: float) -> int:
        """A legkisebb kód, amelynek értéke nem korábbi `value`-nál (k20, #187: a kerekítés a
        telket és az utcát legfeljebb lépés/2-vel a ház elé hozta); a 255-ös kód fölött 255."""
        return min(max(math.ceil((value - self.base) / self.step - CODE_EPS) + self.offset, 1),
                   255)

    def to_meta(self) -> dict:
        """A scene.json `meta.landcover` kódmezői (review F13: a prepare_scene ne a kód belsejéből
        rakja össze): `code`, `clock_step`, és a változat saját beúszása (`clock_fade`), ha az
        eltér a CLOCK_FADE_S-től – a hosszú film scene.json-ja így bájtra azonos."""
        out = {"code": self.name, "clock_step": self.step}
        if self.name == "clock" and self.fade != CLOCK_FADE_S:
            out["clock_fade"] = self.fade
        return out

    def decode(self, code: int) -> float:
        return formulas.layer_value(formulas.NUM, code, step=self.step, base=self.base,
                                    offset=self.offset)

    def encode_fine(self, value: float) -> tuple[int, int]:
        """(kód, finom kód): a kód lefelé, a finom kód (a lépés FINE_STEPS-edrészei) felfelé
        kerekítve – a decode_fine nem korábbi `value`-nál, és legfeljebb lépés/FINE_STEPS-szel
        későbbi (k24, #253: az udvar a kódlépés kerekítése nélkül, a házzal együtt jelenik meg).
        A tartomány alatt (1, 0), fölötte (255, FINE_STEPS − 1)."""
        q = math.ceil(((value - self.base) / self.step - CODE_EPS) * FINE_STEPS)
        code, fine = q // FINE_STEPS + self.offset, q % FINE_STEPS
        if code < 1:
            return 1, 0
        if code > 255:
            return 255, FINE_STEPS - 1
        return code, fine

    def decode_fine(self, code: int, fine: int) -> float:
        """Az encode_fine párja (a terep-shader ugyanezt a képletet hívja: terrain.year_layer
        `fine`, formulas.fine_value)."""
        return formulas.fine_value(formulas.NUM, self.decode(code), fine / 255.0,
                                   step=self.step, steps=FINE_STEPS)


YEAR_CODE = LayerCode("year", float(YEAR_CODE_STEP), float(YEAR_CODE_BASE), 4.0, 0)


def clock_code(step: float, fade: float | None = None) -> LayerCode:
    """A filmidő-kód (k14, #55) a megadott lépéssel (clock_step); `fade` (TikTok-k2, #276): a
    beúszás ideje, alapból CLOCK_FADE_S."""
    return LayerCode("clock", step, 0.0, CLOCK_FADE_S if fade is None else fade, 1)


def layer_code_from_meta(spec: dict) -> LayerCode:
    """A scene.json `meta.landcover` (`code`, `clock_step`, opcionálisan `clock_fade`) kódja;
    régi jelenetnél évkód."""
    if spec.get("code") == "clock":
        return clock_code(spec.get("clock_step") or CLOCK_CODE_STEP_S, spec.get("clock_fade"))
    return YEAR_CODE


def clock_step(film_seconds: float) -> float:
    """A filmidő-kód lépése (s): CLOCK_CODE_STEP_S, vagy hosszabb filmnél annyi, hogy a film
    vége is beférjen (Codex k14: 318,75 s után a rétegek a 255-ös kódra szorultak)."""
    return max(CLOCK_CODE_STEP_S, film_seconds / CLOCK_MAX_CODE)


def encode_clock(seconds: float, step: float = CLOCK_CODE_STEP_S) -> int:
    """Filmidő (s a film elejétől) → 1..255 (1 = 0 s; clock_code)."""
    return clock_code(step).encode(seconds)


def decode_clock(code: int, step: float = CLOCK_CODE_STEP_S) -> float:
    """1..255 → filmidő (s): (kód − 1)·lépés (Google k14: kód·lépésnél a film elején álló utak
    1,25 s-ig hiányoztak)."""
    return clock_code(step).decode(code)


@dataclass(frozen=True)
class RewindTail:
    """A visszatekerés vége (k15: a k14 epilógusában 298,9 s-nál a tábor udvara egy kockán ugrott
    elő – az utolsó visszatekert lépés (100,4 → 100) a film kezdő kulcsszakaszát, a tábor 4,5 s-os
    építését egy kockára sűrítette). A prológus végén (a tábor lebomlása, roman.CASTRUM_FALL_S,
    rövid prológusnál a prológus – Codex k15 #4) a rétegóra legfeljebb ezen a töröttvonalon fut le:
    `start`-tól `top`-ról a felénél (`knee`) a kezdő kulcsszakasz végére (`opening_s`), onnan
    egyenletesen 0-ra (`end`). A layer_clock és a plan_check is ebből számol."""

    start: float
    knee: float
    end: float
    top: float
    opening_s: float

    def clock(self, frame: float) -> float:
        if frame >= self.knee:
            return self.opening_s * (self.end - frame) / (self.end - self.knee)
        return self.opening_s + (self.top - self.opening_s) * (self.knee - frame) / (
            self.knee - self.start)


def opening_seconds(timeline) -> float:
    """A film kezdő kulcsszakaszának hossza (s): az első két kulcs között (Szentendrén a tábor
    építése, 100 → 100,5) – a visszatekerés ezt sűríti a legjobban."""
    return timeline.seconds_at(timeline.keys[1][0])


def rewind_tail(timeline) -> RewindTail | None:
    """A visszatekerés lefutása (RewindTail), vagy None, ha nincs prológus vagy kezdő szakasz."""
    if len(timeline.keys) < 2 or not timeline.prologue_frames:
        return None
    end = float(timeline.last_frame)
    start = end - min(CASTRUM_FALL_S * timeline.fps, timeline.prologue_frames)
    top = timeline.film_seconds(timeline.year_at(start))
    return RewindTail(start, (start + end) / 2, end, top, min(opening_seconds(timeline), top))


def layer_clock(timeline, frame: int, code: "LayerCode", *, tail: bool = True) -> float:
    """A korszakhű rétegek (utak, udvarok) aktuális értéke a kockán: évkódnál az év, filmidő-
    kódnál a filmben maga a kocka ideje (Codex k14: az év inverze álló évszámnál megállt, majd
    ugrott), a prológusban (visszatekerés) a visszafelé futó év filmideje, így a rétegek ugyanúgy
    tűnnek el, ahogy megjelentek; a prológus végén legfeljebb a RewindTail töröttvonalán (k15).
    k6 (#484): `tail=False` a házak évével (timeline.upright) együtt járó óra, a töröttvonal nélkül
    (a mocsár száraz pereme: marsh.dry_clock_keys)."""
    if code.name != "clock":
        return timeline.year_at(frame)
    if frame <= timeline.frame_end:
        return timeline.seconds_at(frame)
    clock = timeline.film_seconds(timeline.year_at(frame))
    if tail and (rt := rewind_tail(timeline)) is not None and frame > rt.start:
        clock = min(clock, rt.clock(frame))
    return clock


def _split(points: list[tuple[float, float]], piece_m: float) -> list[list[tuple[float, float]]]:
    """A töröttvonal kb. `piece_m` hosszú darabokra (a darabok a töréspontokat megtartják)."""
    pieces, cur, left = [], [points[0]], piece_m
    for a, b in zip(points, points[1:], strict=False):
        seg = math.dist(a, b)
        t = 0.0
        while seg - t > left:
            t += left
            p = (a[0] + (b[0] - a[0]) * t / seg, a[1] + (b[1] - a[1]) * t / seg)
            pieces.append([*cur, p])
            cur, left = [p], piece_m
        left -= seg - t
        cur.append(b)
    if len(cur) > 1:
        if pieces and math.dist(cur[0], cur[-1]) < piece_m / 4:  # a maradék a végére tapad
            pieces[-1] += cur[1:]
        else:
            pieces.append(cur)
    return pieces


STREET_HOUSE_M = 60.0  # az utca „házas”, ha ennyin belül ház áll (scene.STREET_RADIUS_M is ez)
STREET_EMPTY_WAIT_S = 3.0  # ennél tovább ház nélkül álló utca „üres” (#72)
STREET_TOWN_M = 150.0  # a városon belüli darab: ennyin belül végül ház áll (#72)
STREET_HOUSE_SHARE = 0.3  # az utcadarab a környéke házainak ekkora részével jelenik meg (#72)
# a ház nélküli városi darab (földút, csonk) a környéke ekkora részével (k16, #86, kritika-k15
# P2-3: 30%-nál a HÉV-állomás körül Y alakú csonkok álltak)
STREET_TOWN_SHARE = 0.7


class HouseGrid:
    """Házak (hely, idő) rácsba rendezve: a vonal `radius`-on belüli legkorábbi háza (k14
    Fowler #12: a street_piece_clocks-ból kiemelve)."""

    def __init__(self, houses: list[tuple[tuple[float, float], float]], radius: float):
        self.radius = radius
        self.cells: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
        for (x, y), t in houses:
            self.cells.setdefault((int(x // radius), int(y // radius)), []).append((x, y, t))

    def times(self, points) -> list[float]:
        """A vonal `radius`-on belüli házainak ideje, növekvő sorrendben (minden ház egyszer)."""
        r, found = self.radius, {}
        for x, y in _densify(points, r / 2):
            cx, cy = int(x // r), int(y // r)
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for bx, by, t in self.cells.get((gx, gy), ()):
                        if (bx - x) ** 2 + (by - y) ** 2 <= r * r:
                            found[(bx, by, t)] = t
        return sorted(found.values())

    def earliest(self, points) -> float | None:
        return times[0] if (times := self.times(points)) else None

    def share_time(self, points, share: float) -> float | None:
        """Mikor áll a vonal környékén végül álló házak `share` része (0: az első ház)."""
        if not (times := self.times(points)):
            return None
        return times[max(math.ceil(share * len(times)) - 1, 0)]


class RingGrid:
    """Házgyűrűk (alaprajz, idő) rácsba rendezve: a pontot fedő vagy `reach`-en belüli
    legkorábbi gyűrű ideje (Fowler k21-1 #4: a plan_check.plot_leads saját rácsa helyett; a
    HouseGrid a középpontokkal dolgozik, ez a gyűrűkkel)."""

    def __init__(self, rings: list[tuple[list[tuple[float, float]], float]], reach: float,
                 cell: float = 50.0):
        self.reach, self.cell = reach, cell
        self.cells: dict[tuple[int, int], list[tuple[list, float]]] = {}
        for ring, t in rings:
            xs, ys = [p[0] for p in ring], [p[1] for p in ring]
            for gx in range(int((min(xs) - reach) // cell), int((max(xs) + reach) // cell) + 1):
                for gy in range(int((min(ys) - reach) // cell),
                                int((max(ys) + reach) // cell) + 1):
                    self.cells.setdefault((gx, gy), []).append((ring, t))

    def earliest(self, point: tuple[float, float]) -> float | None:
        x, y = point
        return min((t for ring, t in self.cells.get((int(x // self.cell), int(y // self.cell)), ())
                    if point_in_ring(point, ring) or distance_to_ring(point, ring) <= self.reach),
                   default=None)


# k19 (#151, konkurencia-k18 P1-1): a lakóutca (residential, service, unclassified,
# living_street → `minor`) a város határán kívül csak ennyin belüli házzal kerül a rétegbe
ORPHAN_STREET_M = 80.0
LOCAL_ROAD_KINDS = frozenset({"minor"})


def _segments(points) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """A vonal szakaszai; az egypontos vonal egy nulla hosszú szakasz."""
    pts = [tuple(p) for p in points]
    return list(zip(pts, pts[1:], strict=False)) or [(p, p) for p in pts[:1]]


def _segment_distance2(px: float, py: float, a, b) -> float:
    """A pont és az a–b szakasz távolságának négyzete (pontosan, nem mintavételezve)."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    n = dx * dx + dy * dy
    u = 0.0 if n == 0 else min(1.0, max(0.0, ((px - ax) * dx + (py - ay) * dy) / n))
    return (ax + u * dx - px) ** 2 + (ay + u * dy - py) ** 2


def _segment_hits_box(a, b, box: tuple[float, float, float, float]) -> bool:
    """Codex k19 #5: az a–b szakasz metszi-e (vagy érinti-e) a téglalapot (Liang–Barsky)."""
    x0, y0, x1, y1 = box
    (ax, ay), (bx, by) = a, b
    lo, hi = 0.0, 1.0
    for d, near, far in ((bx - ax, x0 - ax, x1 - ax), (by - ay, y0 - ay, y1 - ay)):
        if d == 0:
            if near > 0 or far < 0:  # a tengellyel párhuzamos szakasz a sávon kívül
                return False
            continue
        t0, t1 = sorted((near / d, far / d))
        lo, hi = max(lo, t0), min(hi, t1)
        if lo > hi:
            return False
    return True


class NearGrid:
    """Fowler #17 (k19 review): pontok (házak) rácsban, idő nélkül; a vonal `radius`-on belül
    van-e pont. Előtte a drop_houseless_streets ál-időpontokkal épített HouseGrid-et, és az
    `earliest() is not None` jelentette a közelséget. Codex k19 #5: a rács csak a jelölteket
    szűri, a döntés a pont–szakasz pontos távolsága (a mintavételezett vonalpontok a szakasz
    közepén 79 m-re álló házat nem látták, ha a végpontoktól 80 m-nél messzebb volt)."""

    def __init__(self, points: list[tuple[float, float]], radius: float):
        self.radius = radius
        self.cells: dict[tuple[int, int], list[tuple[float, float]]] = {}
        for x, y in points:
            self.cells.setdefault((int(x // radius), int(y // radius)), []).append((x, y))

    def any_near(self, points) -> bool:
        r = self.radius
        for a, b in _segments(points):
            gx0, gx1 = int((min(a[0], b[0]) - r) // r), int((max(a[0], b[0]) + r) // r)
            gy0, gy1 = int((min(a[1], b[1]) - r) // r), int((max(a[1], b[1]) + r) // r)
            if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > len(self.cells):  # hosszú szakasz: mind
                cells = (c for (gx, gy), c in self.cells.items()
                         if gx0 <= gx <= gx1 and gy0 <= gy <= gy1)
            else:
                cells = (self.cells.get((gx, gy), ()) for gx in range(gx0, gx1 + 1)
                         for gy in range(gy0, gy1 + 1))
            if any(_segment_distance2(x, y, a, b) <= r * r for cell in cells for x, y in cell):
                return True
        return False


def drop_houseless_streets(roads: list[Road], houses: list[tuple[float, float]],
                           town: tuple[float, float, float, float], *,
                           radius: float = ORPHAN_STREET_M,
                           kinds: frozenset[str] = LOCAL_ROAD_KINDS,
                           keep_names=frozenset(), keep_road=lambda road: False) -> list[Road]:
    """k19 (#151, konkurencia-k18 P1-1: a nyitó- és a záróképen a sziget és Pomáz felé a teljes
    mai utcaháló állt egyetlen ház nélkül – „befejezetlen makett”). A `town` téglalapot (a város
    bbox-a + GROUND_MARGIN_M) metsző út marad; kívül a `kinds` osztályú (lakó)utca csak akkor,
    ha a vonalától `radius`-on belül ház áll (mindkettő pontosan, szakaszonként: Codex k19 #5).
    A fő- és összekötő út, a földút, a vasút és a név szerint felülírt út (`keep_names`)
    marad, és a `keep_road(road)` út is (k21: az ősi út). Útonként dönt, a geometria nem változik,
    így a megmaradó utak évei (street_years,
    street_piece_clocks) is ugyanazok."""
    grid = NearGrid(houses, radius)

    def keep(road: Road) -> bool:
        if road.kind not in kinds or road.name in keep_names or keep_road(road):
            return True
        return (any(_segment_hits_box(a, b, town) for a, b in _segments(road.points))
                or grid.any_near(road.points))
    return [r for r in roads if keep(r)]


def _town_floor(t: float, part, town: "HouseGrid | None", share: float) -> float:
    """A ház nélküli darab ideje legkorábban a beépülő környékével (#72, Codex k15 #1)."""
    if town is not None and (built := town.share_time(part, share)) is not None:
        t = max(t, built)
    return t


def _houseless(road: Road, part, default, town: "HouseGrid | None", share: float) -> float:
    """A messzi ház nélküli darab ideje: az alapidő (hullám), de a beépülő környéke előtt nem."""
    return _town_floor(default(road, part[len(part) // 2]), part, town, share)


def street_piece_clocks(roads: list[Road], houses: list[tuple[tuple[float, float], float]], *,
                        radius: float, speed: float, piece_m: float,
                        fixed: list[float | None], default, reach: float = math.inf,
                        share: float = 0.0, outer: float | None = None,
                        outer_share: float | None = None
                        ) -> tuple[list[Road], list[float]]:
    """Az utak darabokra bontva, darabonként a megjelenés ideje (k14, #55, a tulajdonos:
    „utak jelennek meg helyeken, ahol még nincs ház […] az utaknak is folyamatos kiépülést”):
    a darab a `radius`-on belüli legkorábbi ház idejével jelenik meg, a ház nélküli darab a
    legközelebbi házas darabtól az út hosszában `speed` (m/s) sebességgel nő ki, legfeljebb
    `reach` méterre (azon túl, mint a ház nélküli út; k14: a lassított fejezetben a házaktól
    200–300 m-es csonkok futottak ki a rétre). Az utanként
    `fixed` idő (név szerinti felülírás, vasút) az egész útra érvényes; a ház nélküli út
    darabjai a `default(út, a darab közepe)` idejével jelennek meg (scene: a magtól kifelé futó
    hullám, ne egy kockán). k15 (#72, kritika-k14 P1-2: egy magányos korai ház egész utcát
    húzott be, a HÉV-ív mentén 15 s-ig üres zsákutcák álltak): a darab akkor jelenik meg, amikor
    a környékén végül álló házak `share` része már áll; a ház nélküli darab (a földút is) az
    `outer` sugarú környéke beépülését is megvárja (a városon belül nincs üres telekkeret): a
    környék `outer_share` részét (k16, #86; None: a `share`), a magtól kinövő darab is."""
    near = HouseGrid(houses, radius)
    town = HouseGrid(houses, outer) if outer else None

    out_roads, out_clocks = [], []
    for road, own in zip(roads, fixed, strict=True):
        parts = _split(road.points, piece_m)
        along, s = [], 0.0
        for part in parts:
            length = sum(math.dist(a, b) for a, b in zip(part, part[1:], strict=False))
            along.append(s + length / 2)
            s += length
        whole = own is not None
        if whole:
            clocks = [own] * len(parts)
        else:
            own = [near.share_time(part, share) for part in parts]
            seeds = [(m, t) for m, t in zip(along, own, strict=True) if t is not None]
            # a saját házas darab a saját küszöbével (Codex k15 #1: a szomszéd korai magja
            # behúzta); a ház nélküli a magtól hosszában nő ki, de a beépülő környéke előtt nem
            clocks = [t if t is not None else
                      min((ts + abs(m - sm) / speed for sm, ts in seeds if abs(m - sm) <= reach),
                          default=None) for m, t in zip(along, own, strict=True)]
            town_share = share if outer_share is None else outer_share
            clocks = [_houseless(road, part, default, town, town_share) if c is None
                      else c if t is not None else _town_floor(c, part, town, town_share)
                      for c, t, part in zip(clocks, own, parts, strict=True)]
        out_roads += [Road(road.kind, part, road.name, road.bridge, whole=whole)
                      for part in parts]
        out_clocks += clocks
    return out_roads, out_clocks


def empty_streets(pieces: list[Road], clocks: list[float],
                  houses: list[tuple[tuple[float, float], float]], *, film_s: float,
                  skip=lambda road: False, wait_s: float = STREET_EMPTY_WAIT_S,
                  step_s: float = 2.0
                  ) -> tuple[float, float]:
    """A legrosszabb pillanat (rész, filmidő) a városon belüli (STREET_TOWN_M-en belül végül ház
    áll) látható utcadarabok közül: a hossz mekkora része áll `wait_s`-nál tovább úgy, hogy
    STREET_HOUSE_M-en belül még nincs ház, de később lesz (telek; k15, #72, kritika-k14 P1-2).
    A `skip` darabok
    (név szerinti felülírás, vasút) szándékosak, nem számítanak."""
    near, town = HouseGrid(houses, STREET_HOUSE_M), HouseGrid(houses, STREET_TOWN_M)
    items = []
    for road, clock in zip(pieces, clocks, strict=True):
        if skip(road) or town.earliest(road.points) is None:
            continue
        length = sum(math.dist(a, b) for a, b in zip(road.points, road.points[1:], strict=False))
        # a soha házat nem kapó darab (földút, park) a környéke beépülésével jelenik meg
        # (street_piece_clocks `outer`): az a mai térkép része, nem üres utca
        first = near.earliest(road.points)
        items.append((clock, first if first is not None else -math.inf, length))
    worst, t = (0.0, 0.0), 0.0
    while t <= film_s:
        shown = sum(w for c, _, w in items if c <= t)
        empty = sum(w for c, h, w in items if c <= t - wait_s and h > t)
        if shown and empty / shown > worst[0]:
            worst = (empty / shown, t)
        t += step_s
    return worst


HOUSELESS_LEAD_MAX_S = 0.5  # k20 (#187): a telek és az utca legfeljebb ennyivel a ház előtt látszik
# Fowler k21-1 #6: a határ tűrése (a telek, az utca és az arány-számlálás ugyanezzel; a kódolás
# lebegőpontos hibája ennél jóval kisebb, a mért előfutás s-ban 3 tizedesre kerekített)
LEAD_TOL_S = 1e-3


class StreetLead(NamedTuple):
    """Az utcák előfutása (street_lead; Fowler k21-1 #5: a névtelen hármas helyett)."""

    lead_s: float  # a legnagyobb előfutás (s): ennyivel látszik az utca a háza előtt
    at_s: float  # a legrosszabb darab megjelenésének filmideje
    share: float  # a `limit`-nél jobban előfutó darabok hosszaránya

    def rounded(self, digits: int = 3) -> "StreetLead":
        return StreetLead(*(round(v, digits) for v in self))

    @classmethod
    def from_json(cls, value) -> "StreetLead | None":
        """A scene.json `landcover.street_lead`-je: {"lead_s", "at_s", "share"}, vagy (a k21
        előtti scene.json) [előfutás, filmidő, arány]."""
        if not value:
            return None
        if isinstance(value, dict):
            return cls(value["lead_s"], value["at_s"], value["share"])
        return cls(*value)


def street_lead(pieces: list[Road], clocks: list[float],
                houses: list[tuple[tuple[float, float], float]], *, shown=lambda t: t,
                skip=lambda road: False, radius: float = STREET_HOUSE_M,
                limit: float = HOUSELESS_LEAD_MAX_S) -> StreetLead:
    """k20 (#187, kritika-k20 P3-10: 1690-ben az utcák vonalai 1 s-mal a házak előtt): mennyivel
    látszik az utcadarab a `radius`-on belüli első ház kinövése előtt. A darab a terep rétegén
    `shown(óra)`-kor jelenik meg (a kódolás kerekítésével; LayerCode), a `houses` ideje a ház
    kinövésének kezdete. A soha házat nem kapó darab (földút, főút a réten) és a `skip` darab
    (név szerinti felülírás, vasút) nem számít. Eredmény: (a legnagyobb előfutás s-ban, a darab
    megjelenésének filmideje, a `limit`-nél jobban előfutó darabok hosszaránya: StreetLead)."""
    near = HouseGrid(houses, radius)
    worst_lead, worst_at, total, over = 0.0, 0.0, 0.0, 0.0
    for road, clock in zip(pieces, clocks, strict=True):
        if skip(road) or (first := near.earliest(road.points)) is None:
            continue
        length = sum(math.dist(a, b) for a, b in zip(road.points, road.points[1:], strict=False))
        lead = first - (t := shown(clock))
        total += length
        over += length if lead > limit + LEAD_TOL_S else 0.0
        if lead > worst_lead:
            worst_lead, worst_at = lead, t
    return StreetLead(worst_lead, worst_at, over / total if total else 0.0)


def render_streets(roads: list[Road], years: list[float],
                   extent: tuple[float, float, float, float], size: int,
                   encode=None) -> Raster:
    """Az utak korszakhű rétege: RGB az útszín, alfa az út megjelenésének kódolt éve (a
    terep-shader csak akkor rajzolja ki, ha az aktuális év elérte). A keskenyebb, majd a
    korábbi utak kerülnek felülre, hogy egy átfedésnél a korábbi évszám látsszon."""
    encode = encode or YEAR_CODE.encode
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    color = Raster(size, height, x0, y0, x1, y1, fill=(0, 0, 0, 0))
    year = Raster(size, height, x0, y0, x1, y1, fill=(0, 0, 0, 0))
    pairs = list(zip(roads, years, strict=True))
    for road, _ in sorted(pairs, key=lambda ry: -ROAD_STYLE[ry[0].kind][1]):  # keskeny felül
        rgb, width = ROAD_STYLE[road.kind]
        color.draw_line(road.points, max(width, color.m_per_px), (*rgb, 255))
    for road, y in sorted(pairs, key=lambda ry: -ry[1]):  # a korábbi év kerül felülre
        width = ROAD_STYLE[road.kind][1]
        year.draw_line(road.points, max(width, year.m_per_px), (0, 0, 0, encode(y)))
    # szín a színrétegből, évkód a korábbi évet megtartó rétegből (kereszteződésnél a régié)
    color.data[3::4] = year.data[3::4]
    return color


# k10 (#513, kritika-szekesfehervar-k9 P2-3: „lépcsős utcasávok” a 2012-es kockán): a terep-shader
# az útréteg látszását a Closest évkód (alfa > 0) bináris lépcsőjével vágta. A STREET_COVER
# mellett a látszás az élsimított lefedettség lineáris mintájából jön (formulas.street_edge), a kód
# a vonalnál STREET_CODE_PAD_PX-lel szélesebb (a szegély texelein is érvényes), a szín pedig
# ugyanennyivel kifelé is az útszín (a lineáris mintázás ne keverjen feketét a szegélybe)
STREET_CODE_PAD_PX = 1.0


def render_street_cover(roads: list[Road], years: list[float],
                        extent: tuple[float, float, float, float], size: int,
                        encode=None) -> Raster:
    """k10 (#513): az útréteg lefedettségképe a render_streets rácsán: R = G = B az élsimított
    lefedettség (Raster.draw_line_aa, max(szélesség, pixel)), A = a kód a vonalnál
    STREET_CODE_PAD_PX-lel szélesebben (a korábbi év felül, mint a render_streets-ben).

    k11 (#518, Codex k10 P2, landuse.py:1020): a párna csak gazdátlan szélpixelre kerül. Két
    menet: előbb a kipárnázott vonalak, aztán felülre a párnázatlanok (mindkettőben a korábbi év
    felül), így a vonal saját pixelein a render_streets kódja áll – egy közeli régebbi út párnája
    nem írja felül az újabb út dátumát (a k10-ben az újabb út széle a régi évével korán
    megjelent)."""
    encode = encode or YEAR_CODE.encode
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    cover = Raster(size, height, x0, y0, x1, y1, fill=(0, 0, 0, 0))
    code = Raster(size, height, x0, y0, x1, y1, fill=(0, 0, 0, 0))
    pad = 2 * STREET_CODE_PAD_PX * cover.m_per_px
    for road in roads:
        cover.draw_line_aa(road.points, max(ROAD_STYLE[road.kind][1], cover.m_per_px))
    by_year = sorted(zip(roads, years, strict=True), key=lambda ry: -ry[1])
    for extra in (pad, 0.0):  # a párna (gazdátlan szél), aztán a vonal saját pixelei felül
        for road, y in by_year:
            code.draw_line(road.points, max(ROAD_STYLE[road.kind][1], code.m_per_px) + extra,
                           (0, 0, 0, encode(y)))
    cover.data[3::4] = code.data[3::4]
    return cover


def pad_street_colors(streets: Raster) -> None:
    """k10 (#513): az útréteg színe a lefedett pixelek 8-szomszédjában is (a legközelebbi út
    színe; az alfa, a kód 0 marad), hogy a terep-shader lineáris színmintája a szegélyen ne
    keverjen feketét az útszínbe."""
    w, h, d = streets.width, streets.height, streets.data
    src = bytes(d)
    full = (1 << (8 * w)) - 1  # pixelenként egy bájt (0/1)
    rows = [int.from_bytes(src[j * w * 4 + 3:(j + 1) * w * 4:4].translate(_NONZERO), "big")
            for j in range(h)]
    for j in range(h):
        near = 0
        for y in (j - 1, j, j + 1):
            if 0 <= y < h and (r := rows[y]):
                near |= r | (r << 8) & full | r >> 8
        out = near & ~rows[j]
        if not out:
            continue
        for i in _ones(out.to_bytes(w, "big")):  # bájtonként: 1 a kitöltendő pixel
            p = (j * w + i) * 4
            for y, x in ((j, i - 1), (j, i + 1), (j - 1, i), (j + 1, i), (j - 1, i - 1),
                         (j - 1, i + 1), (j + 1, i - 1), (j + 1, i + 1)):
                if 0 <= y < h and 0 <= x < w and src[(q := (y * w + x) * 4) + 3]:
                    d[p:p + 3] = src[q:q + 3]
                    break


YARD_RGB = (166, 154, 116)  # udvarok, döngölt föld a házak körül (Latos: nem zöld a város)
PAVED_RGB = (160, 154, 142)  # terek, piacok kockaköve (docs/referenciak.md, mért)
# a konfig `ground_colors` kulcsai (Sydney k3, városonként felülírható talajszínek): az udvar, a
# felszínborítás osztályai és a többi terület (`base`, BASE_STYLE)
GROUND_COLOR_KEYS = ("yard", *AREA_STYLE, "base")


def _is_square(tags: dict) -> bool:
    return (tags.get("place") == "square" or tags.get("amenity") == "marketplace"
            or tags.get("area:highway") in ("pedestrian", "footway")
            or (tags.get("highway") == "pedestrian" and tags.get("area") == "yes"))


def square_rings_from_overpass(data: dict, proj: LocalProjection) -> list[Ring]:
    """Terek, piacterek, gyalogos felületek (zárt utak) helyi méterben."""
    return [r for el in data.get("elements", [])
            if el.get("type") == "way" and _is_square(el.get("tags", {}))
            for r in stitch_rings([_xy(el.get("geometry", []), proj)])]


def _ground_items(buildings: list[tuple[Ring, float]], squares: list[Ring], *, yard_m: float,
                  square_year, yard_rgb: tuple[int, int, int] = YARD_RGB
                  ) -> list[tuple[float, Ring, float | None, tuple]]:
    """A talajréteg sokszögei rajzolási sorrendben (a későbbi előbb: átfedésnél a korábbi év
    marad felül): (év, gyűrű, udvar-margó, szín)."""
    items = [(square_year(r), r, None, PAVED_RGB) for r in squares]
    items += [(year, ring, yard_m, yard_rgb) for ring, year in buildings]
    return sorted(items, key=lambda it: -it[0])


@dataclass(frozen=True)
class BuiltCells:
    """A „beépült cellák” rétege (Sydney k3, a távoli dobozok udvara): a talajréteg pixelrácsához
    igazított, `px` pixel széles négyzetes cellák (oszlop, sor) → a megjelenés ideje (az alfakód
    értéke: év vagy filmidő). A közeli udvarokkal és a terekkel időrendben rajzolódnak
    (_ground_ops: átfedésnél a korábbi idő marad felül; a távoli doboz a közeli zónán kívül áll,
    átfedés csak a zóna szélén)."""

    px: int
    times: dict[tuple[int, int], float]


def _ground_ops(items: list[tuple[float, Ring, float | None, tuple]],
                cells: BuiltCells | None) -> list[tuple[float, BuiltCells | tuple]]:
    """A talajréteg rajzolási sorrendje a sokszögekkel (_ground_items) és a beépült cellákkal
    együtt: (idő, a cellák azonos idejű csoportja vagy a sokszög), a későbbi előbb, így
    átfedésnél mindenhol a korábbi idő marad felül (Codex P2-5: a cellák eddig alul voltak, és a
    később rajzolt közeli udvar vagy tér a távoli cella korábbi évét felülírta). Azonos időnél a
    cella kerül alulra. Cellák nélkül a _ground_items sorrendje."""
    groups: dict[float, dict] = {}
    for cell, t in (cells.times.items() if cells is not None else ()):
        groups.setdefault(t, {})[cell] = t
    ops = [(t, 0, BuiltCells(cells.px, group)) for t, group in groups.items()]
    ops += [(it[0], 1, it) for it in items]
    return [(t, op) for t, _kind, op in sorted(ops, key=lambda o: (-o[0], o[1]))]


def _draw_cells(raster: Raster, cells: BuiltCells, color_of) -> None:
    """A cellák kitöltése soronkénti szeletekkel (1 M doboz Python-sokszögként percekig tartana);
    `color_of(idő)` → RGBA bájtok."""
    w, h, k, data = raster.width, raster.height, cells.px, raster.data
    for (cx, cy), t in cells.times.items():
        xa, ya = cx * k, cy * k
        if xa >= w or ya >= h or xa < 0 or ya < 0:
            continue
        n = min(k, w - xa)
        row = bytes(color_of(t)) * n
        for py in range(ya, min(ya + k, h)):
            i = (py * w + xa) * 4
            data[i:i + 4 * n] = row


def _ground_raster(extent: tuple[float, float, float, float], size: int) -> Raster:
    x0, y0, x1, y1 = extent
    return Raster(size, max(1, round(size * (y1 - y0) / (x1 - x0))), x0, y0, x1, y1)


def _draw_ground(raster: Raster, ring: Ring, margin: float | None, color: tuple) -> None:
    raster.fill_polygon(ring, color)
    if margin:
        raster.draw_line([*ring, ring[0]], 2 * margin, color)


def render_ground(buildings: list[tuple[Ring, float]], squares: list[Ring],
                  extent: tuple[float, float, float, float], size: int, *, yard_m: float,
                  square_year, encode=None, yard_rgb: tuple[int, int, int] = YARD_RGB,
                  cells: BuiltCells | None = None) -> Raster:
    """A beépített talaj korszakhű rétege (mint a render_streets: RGB a szín, alfa a
    megjelenés kódolt éve, `encode`): a házak körül `yard_m` méteres udvar a ház évével, a
    terek a `square_year(gyűrű)` évével. A `cells` (a távoli dobozok beépült cellái) is
    udvarszínnel. Átfedésnél a korábbi év marad felül (_ground_ops). A finom kódos változat:
    render_ground_layers."""
    encode = encode or YEAR_CODE.encode
    raster = _ground_raster(extent, size)
    for year, op in _ground_ops(_ground_items(buildings, squares, yard_m=yard_m,
                                              square_year=square_year, yard_rgb=yard_rgb), cells):
        if isinstance(op, BuiltCells):
            _draw_cells(raster, op, lambda t: (*yard_rgb, encode(t)))
        else:
            _year, ring, margin, rgb = op
            _draw_ground(raster, ring, margin, (*rgb, encode(year)))
    return raster


def render_ground_layers(buildings: list[tuple[Ring, float]], squares: list[Ring],
                         extent: tuple[float, float, float, float], size: int, *, yard_m: float,
                         square_year, code: LayerCode, yard_rgb: tuple[int, int, int] = YARD_RGB,
                         cells: BuiltCells | None = None) -> tuple[Raster, Raster]:
    """(talaj, finom kód): a render_ground rétege a `code` finom kódolásával (k24, #253:
    LayerCode.encode_fine – az alfa a lefelé kerekített kód), és mellé a finom kód rétege
    (ground_fine.png: R = a felfelé kerekített finom kód, G = 255 a lefedettség, B = a kód – k7
    #495, soften_ground_edges –, A = 255), egy rendezett menetben,
    ugyanazokkal a sokszögekkel (Fowler/Google k24 #17: eddig a `fine` flag ugyanazt a
    függvényt fordította át, az `encode`-ot csendben figyelmen kívül hagyva, és a két kép csak a
    két hívás azonos rendezése miatt illeszkedett)."""
    ground, fine = _ground_raster(extent, size), _ground_raster(extent, size)
    for year, op in _ground_ops(_ground_items(buildings, squares, yard_m=yard_m,
                                              square_year=square_year, yard_rgb=yard_rgb), cells):
        k, f = code.encode_fine(year)
        if isinstance(op, BuiltCells):  # a távoli dobozok cellái (az azonos idejű csoport)
            _draw_cells(ground, op, lambda _t, k=k: (*yard_rgb, k))
            _draw_cells(fine, op, lambda _t, f=f, k=k: (f, 255, k, 255))
        else:
            _year, ring, margin, rgb = op
            _draw_ground(ground, ring, margin, (*rgb, k))
            _draw_ground(fine, ring, margin, (f, 255, k, 255))
    return ground, fine


# k8 (#498, kritika-szekesfehervar-k7 P2-1: a k7-es udvarszegély a k6-tal pixelre azonos): a k7-ben
# a G csatorna bináris lefedettség volt (0 vagy 255). A bináris maszk bilineáris szintvonala a
# pixellépcsőt csak a sarkaiban kerekíti le, a lépcső marad (a szegély 46%-a tengelyirányú, az
# alaprajzoké 8%). Ezért a G a lefedettség elmosott mezője: COVER_BLUR_PASSES-szer
# (2·COVER_BLUR_PX + 1) pixeles dobozszűrő mindkét irányban (≈ Gauss, σ ≈ 1,4 px), és a terep-shader
# a lineárisan mintázott mező 0,5-ös szintvonalánál vág (formulas.COVER_EDGE): a lépcső helyett a
# legalább 2 texeles átmenet sima vonala.
COVER_BLUR_PX = 1
COVER_BLUR_PASSES = 3


def _blur_kernel(radius: int = COVER_BLUR_PX, passes: int = COVER_BLUR_PASSES) -> list[int]:
    """Az ismételt dobozszűrő 1D súlyai (egész): r = 1, 3 menet → 1, 3, 6, 7, 6, 3, 1."""
    k = [1]
    for _ in range(passes):
        out = [0] * (len(k) + 2 * radius)
        for i, v in enumerate(k):
            for d in range(2 * radius + 1):
                out[i + d] += v
        k = out
    return k


def cover_field(mask_rows: list[bytes], width: int) -> list[bytes]:
    """A bináris lefedettség (soronként 0/1 bájtok) elmosott mezője 0..255-ben (_blur_kernel
    mindkét irányban, a képen kívül 0). Sávos egészaritmetika (soronként egy nagy egész, pixelenként
    16 bites sáv): a 4096 × 4630-as talajképen néhány másodperc, stdlib-only."""
    kernel = _blur_kernel()
    half, total = len(kernel) // 2, sum(kernel) ** 2
    lanes = (1 << (16 * width)) - 1
    rows = []
    for row in mask_rows:
        wide = bytearray(2 * width)
        wide[1::2] = row
        r = int.from_bytes(wide, "big")
        h = 0
        if r:
            for k, d in zip(kernel, range(-half, half + 1), strict=True):
                h += k * (((r << (16 * d)) & lanes) if d > 0 else r >> (-16 * d))
        rows.append(h)
    lut = bytes(min(255, (v * 255 + total // 2) // total) for v in range(total + 1))
    out, n = [], len(rows)
    zero = bytes(width)
    for j in range(n):
        v = 0
        for k, d in zip(kernel, range(-half, half + 1), strict=True):
            if 0 <= j + d < n and rows[j + d]:
                v += k * rows[j + d]
        if not v:
            out.append(zero)
            continue
        vals = v.to_bytes(2 * width, "big")
        out.append(bytes(map(lut.__getitem__, map(int.__add__, map((256).__mul__,
                                                                   vals[0::2]), vals[1::2]))))
    return out


def soften_ground_edges(ground: Raster, fine: Raster, steps: Raster | None = None) -> int:
    """k7 (#495) / k8 (#498): a finom kód képén (render_ground_layers: R = finom kód, G = 255 a
    lefedettség, B = a kód) a G a lefedettség elmosott mezője lesz (cover_field), és minden
    lefedetlen pixel, ahol a mező nem 0 (legfeljebb a maszktól 3 pixelre), megkapja a lefedett
    8-szomszédja kódját (a legkésőbbit: a szegély nem jelenik meg korábban, mint az udvar);
    a talajkép RGB-je ugyanígy (az alfa, a plan_check kódja, marad 0). A terep-shader
    (terrain.year_layer `cover`) a G-t lineárisan mintázza, és a 0,5-ös szintvonalánál vágja az
    udvart (formulas.cover_edge): a szegély a pixellépcső helyett sima vonal, és a kívül eső
    pixeleknek is van érvényes kódja. k9 (#505): a `steps` (azonos méretű) a lépcsős lefedettség
    képe lesz (cover_steps_layer). A kitöltött pixelek száma a visszatérési érték."""
    w, h, fd, gd = fine.width, fine.height, fine.data, ground.data
    mask = [bytes(fd[j * w * 4 + 1:(j + 1) * w * 4:4]).translate(_NONZERO) for j in range(h)]
    codes = ([bytes(fd[j * w * 4 + 2:(j + 1) * w * 4:4]) for j in range(h)]
             if steps is not None else None)
    field = cover_field(mask, w)
    have = [bytearray(m) for m in mask]
    pending = []
    for j in range(h):
        out = (int.from_bytes(field[j].translate(_NONZERO), "big")
               & ~int.from_bytes(mask[j], "big"))
        if out:
            pending += [(j, i) for i in _ones(out.to_bytes(w, "big"))]
    done = 0
    for _ring in range(len(_blur_kernel()) // 2):
        new, rest = [], []
        for j, i in pending:
            best = None
            for y in (j - 1, j, j + 1):
                if not 0 <= y < h:
                    continue
                hy = have[y]
                for x in (i - 1, i, i + 1):
                    if 0 <= x < w and hy[x]:
                        q = (y * w + x) * 4
                        if best is None or (fd[q + 2], fd[q]) > (fd[best + 2], fd[best]):
                            best = q
            (new if best is not None else rest).append((j, i, best))
        for j, i, best in new:
            p = (j * w + i) * 4
            fd[p:p + 4] = bytes((fd[best], 0, fd[best + 2], 255))
            gd[p:p + 3] = gd[best:best + 3]
            have[j][i] = 1
        done += len(new)
        pending = [(j, i) for j, i, _b in rest]
        if not pending or not new:
            break
    for j in range(h):
        fd[j * w * 4 + 1:(j + 1) * w * 4:4] = field[j]
    if steps is not None:
        cover_steps_layer(steps, fine, mask, codes)
    return done


# k9 (#505, kritika-szekesfehervar-k8 P2-1: a 2012-es kockán a beépülő negyed udvarszegélye
# texelnyi lépcső, a k7-es és a k8-as javítás után is). A felhős jelölt próbán (probe-k9c: a
# `cover` ág tagjai külön színcsatornán) az elmosott G (present) sima volt, a lépcsőt a Closest
# évkód (`shown`) vágta: két szomszédos, eltérő évű udvar (vagy beépült cella) határán a G
# végig 1, a látszó szélt a kódhatár adja, ami a texelrácsot követi. A valódi kép t időben az
# akkorra megjelent elemek maszkjának elmosott mezője, C_t(x) = Σ w·[maszk és kód ≤ t]; ennek
# szintvonala sima. A t-től lépcsősen függő C_t(x)-et texelenként három lépcsővel tároljuk (a
# 7 × 7-es mosóablak legkorábbi kódja `a`, a texel saját kódja, a legkésőbbi `b`; a köztes kódok
# a következő lépcsőhöz soroltak), és a shader négy texel lépcsőfüggvényét az aktuális időben
# kiértékelve bilineárisan mos (terrain.year_layer, formulas.cover_steps).
def _lane_max(a: int, b: int, guard: int) -> int:
    """Sávonkénti maximum (16 bites sávok, 0..255 értékek): a `guard` minden sáv 8. bitje."""
    sel = ((((b | guard) - a) & guard) >> 8) * 0x1FF
    return a ^ ((a ^ b) & sel)


def _window_max(rows: list[int], width: int, half: int) -> list[bytes]:
    """A (2·half + 1)²-es ablak maximuma soronként (16 bites sávos egészekből, a képen kívül 0)."""
    lanes = (1 << (16 * width)) - 1
    guard = int.from_bytes(b"\x01\x00" * width, "big")
    horiz = []
    for r in rows:
        m = r
        if r:
            for d in range(1, half + 1):
                m = _lane_max(m, (r << (16 * d)) & lanes, guard)
                m = _lane_max(m, r >> (16 * d), guard)
        horiz.append(m)
    out, n = [], len(horiz)
    for j in range(n):
        m = 0
        for y in range(max(0, j - half), min(n, j + half + 1)):
            if horiz[y]:
                m = _lane_max(m, horiz[y], guard) if m else horiz[y]
        out.append(m.to_bytes(2 * width, "big")[1::2])
    return out


def _lanes(row: bytes, width: int) -> int:
    wide = bytearray(2 * width)
    wide[1::2] = row
    return int.from_bytes(wide, "big")


def cover_steps_layer(steps: Raster, fine: Raster, mask: list[bytes], codes: list[bytes]) -> int:
    """k9 (#505): a `steps` képe a lefedettség lépcsőfüggvénye texelenként (a soften_ground_edges
    után, a `fine` G-je már az elmosott mező, a B a saját kód): R = `a`, a mosóablak legkorábbi
    kódja, G = C_a (az `a`-ig megjelent elemek elmosott lefedettsége), B = `b`, a legkésőbbi kód,
    A = C_saját (a texel kódjáig megjelentek). Ahol az ablakban egy kód van: R = B = a saját kód,
    G = A = a fine G-je. A shader a fine G-jével (C_mind) együtt értékeli ki (formulas.cover_steps).
    A vegyes (több kódú) texelek száma a visszatérési érték.

    k11 (#518): a vegyes texel `fine` alfája a korai (R-kódú) elemek legkorábbi és a késői
    (B-kódú) elemek legkésőbbi finom kódja, formulas.step_frac_level szinten (korai · 16 +
    késői): a shader e lépcsőket az elem finom idején úsztatja be (formulas.step_fracs)."""
    w, h, fd, sd = fine.width, fine.height, fine.data, steps.data
    kernel = _blur_kernel()
    half, total = len(kernel) // 2, sum(kernel) ** 2
    masked = [bytes(c if m else 0 for c, m in zip(cr, mr, strict=True))
              for cr, mr in zip(codes, mask, strict=True)]
    inv = bytes([0] + [256 - c for c in range(1, 256)])
    hi = _window_max([_lanes(r, w) for r in masked], w, half)
    lo = _window_max([_lanes(r.translate(inv), w) for r in masked], w, half)
    weights = [(dy, dx, ky * kx) for dy, ky in zip(range(-half, half + 1), kernel, strict=True)
               for dx, kx in zip(range(-half, half + 1), kernel, strict=True)]
    mixed = 0
    for j in range(h):
        base = j * w * 4
        row = fd[base:base + w * 4]
        out = bytearray(w * 4)
        out[0::4] = row[2::4]
        out[1::4] = row[1::4]
        out[2::4] = row[2::4]
        out[3::4] = row[1::4]
        hj, lj = hi[j], lo[j]
        for i in _ones(bytes(1 if x and x != 256 - y else 0 for x, y in zip(hj, lj, strict=True))):
            g = row[i * 4 + 1]
            if not g:
                continue
            a, b, own = 256 - lj[i], hj[i], row[i * 4 + 2]
            ca = co = 0
            fa, fb = 255, 0  # k11 (#518): a korai elem legkorábbi, a késői legkésőbbi finom kódja
            for dy, dx, k in weights:
                y, x = j + dy, i + dx
                if 0 <= y < h and 0 <= x < w and (c := masked[y][x]):
                    ca += k * (c <= a)
                    co += k * (c <= own)
                    if c == a:
                        fa = min(fa, fd[(y * w + x) * 4])
                    if c == b:
                        fb = max(fb, fd[(y * w + x) * 4])
            ca = min(g, (ca * 255 + total // 2) // total)
            co = min(g, max(ca, (co * 255 + total // 2) // total))
            out[i * 4:i * 4 + 4] = bytes((a, ca, b, co))
            fd[base + i * 4 + 3] = (formulas.step_frac_level(fa) * formulas.STEP_FRAC_LEVELS
                                    + formulas.step_frac_level(fb))
            mixed += 1
        sd[base:base + w * 4] = out
    return mixed


_NONZERO = bytes([0] + [1] * 255)


def _ones(row: bytes):
    """Az 1-es bájtok indexei (bytes.find a nulla sávok átugrására)."""
    i = row.find(1)
    while i != -1:
        yield i
        i = row.find(1, i + 1)


def render_landcover(areas: list[Area], extent: tuple[float, float, float, float],
                     size: int, colors: dict[str, tuple[int, int, int]] | None = None) -> Raster:
    """Területek (az utak a korszakhű rétegbe kerülnek, lásd render_streets); `extent` =
    (x0, y0, x1, y1) helyi méterben, négyzetes pixelekkel, `size` széles. A `colors` (a konfig
    `ground_colors`-a, Sydney k3) osztályonként felülírja az AREA_STYLE színét (a `base` kulcs a
    BASE_STYLE-ét); a fasűrűség marad."""
    colors = colors or {}
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    raster = Raster(size, height, x0, y0, x1, y1,
                    fill=(*colors.get("base", BASE_STYLE[0]), BASE_STYLE[1]))
    order = list(AREA_STYLE)
    for area in sorted(areas, key=lambda a: order.index(a.kind)):
        rgb, trees = AREA_STYLE[area.kind]
        raster.fill_polygon(area.ring, (*colors.get(area.kind, rgb), trees))
    return raster


STREAM_KINDS = frozenset({"stream", "river", "canal"})
STREAM_WIDTH_M = 14.0  # a patak (Bükkös, Dera) szélessége a terepen; nagyítva, hogy látsszon


def stream_lines_from_overpass(data: dict, proj: LocalProjection) -> list[Ring]:
    """Vízfolyások (patak, csatorna) vonalai helyi méterben; a föld alatti (átereszben
    futó) szakaszok nélkül. A folyómeder (riverbank) területként a vízmaszkba kerül."""
    return [_xy(el.get("geometry", []), proj) for el in data.get("elements", [])
            if el.get("type") == "way" and el.get("tags", {}).get("waterway") in STREAM_KINDS
            and el.get("tags", {}).get("tunnel") not in ("culvert", "yes")
            and len(el.get("geometry", [])) >= 2]


def render_streams(lines: list[Ring], extent: tuple[float, float, float, float], size: int,
                   width: float = STREAM_WIDTH_M) -> Raster:
    """Patakmaszk (R = 1 a patakon) a felszínborítással azonos rácson. Csak színez (a terep
    nem süllyed a Duna szintjére, mint a vízmaszknál), és ott nincs fa."""
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    raster = Raster(size, height, x0, y0, x1, y1)
    for line in lines:  # élsimítva (k14, #60, kritika-k13 P2-5: a bináris maszk lépcsős volt)
        raster.draw_line_aa(line, width)
    return raster
