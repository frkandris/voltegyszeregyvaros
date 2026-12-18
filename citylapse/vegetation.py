"""A várossal együtt változó növényzet (k20, #189, #191; docs/konkurencia-k20.md P1-1, P2-3).

Két réteg, a többi korszakhű réteg (utak, udvarok: landuse.LayerCode) mintájára:

- **Fák** (`trees.json`): a város területén (a házak, terek, a falu és a tábor környékén, a
  szőlőhegyeken) a fák nem a statikus erdőből (a felszínborítás alfája) jönnek, hanem egyenként,
  rögzített helyen, és mindegyiknek megvan, mettől meddig áll (legfeljebb MAX_SPANS szakasz,
  filmidőben vagy évben, mint a réteg kódja). A leendő város helyén a beépülés előtt liget áll
  (a domboldalon és a patakok mentén; a sík részen szántó, szórt fával); ahol telek jön, ott a
  fa kevéssel előtte eltűnik, a kertekben (a házfaltól WALL_BAND_M-en túl) egy része megmarad; a
  török korban elnéptelenedő falu helyén visszanő; a szőlőhegyen a telepítéskor eltűnik, a
  filoxéra után gyümölcsös fák nőnek. A Blender (scenekit.terrain.city_tree_node_group) a
  szakaszokat veti össze a kockánként kulcsolt órával.
- **Szőlőhegyek** (`eras.png`): RGB a szőlő színe parcellánként, alfa a telepítés kódolt ideje;
  a vége (filoxéra) egységes, a jelenet `meta.landcover.eras` mezőjében (terrain.year_layer).

Minden szabály egy helyen, tiszta Pythonban (a plan_check és a tesztek is innen számolnak).
"""

import bisect
import math
import zlib
from collections.abc import Callable
from dataclasses import dataclass

from .geo import centroid, distance_to_ring, point_in_ring
from .raster import Raster
from .terrain import HeightGrid

TREE_DENSITY_MAX_PER_M2 = 0.006  # a fasűrűség 255-ös alfája (az erdő); a Blender is ezt használja
CANDIDATE_M = 1.0 / math.sqrt(TREE_DENSITY_MAX_PER_M2)  # a jelölt fák rácsa (cellánként egy)
START = -1.0  # „a film eleje előtt is áll”
FOREVER = 1.0e6  # „a film végéig áll”
MAX_SPANS = 2  # ennyi álló szakasza lehet egy fának (a Blender ennyit olvas)
WALL_BAND_M = 4.0  # a házfal ennyi méteres sávjában nincs kerti fa (a konkurencia-k20 P1-1 6 m-t
# javasolt; a sűrű óvárosban így alig maradt fa – az állóképen 1700-nál 1,8 fa/ha)
CITY_TREE_RADIUS_M = 25.0  # a ház ekkora körében a fák a kert sűrűségére ritkulnak
CITY_TREE_DENSITY = 14  # a kert legkisebb fasűrűsége (0–255): a szántón is ültetnek fát
WILD_KEEP_DENSITY = 110  # ennyi vagy sűrűbb (gyümölcsös, erdő) OSM-terület a város előtt is marad
FOREST_DENSITY = 200  # ennél sűrűbb: erdő (ott nem volt szőlő)
TREE_CLEAR_LEAD_S = 0.6  # a fa ennyi filmidővel a telek előtt tűnik el (filmidő-kódnál) …
TREE_CLEAR_LEAD_YEARS = 1.0  # … évkódnál ennyi évvel (ClockTable.lead; Fowler k20-3 #15)
TREE_FADE_S = 0.8  # a Blenderben a fa ennyi alatt nő ki és zsugorodik el (évkódnál év)
VILLAGE_TREE_M = 25.0  # a falusi ház körül ekkora körben ritkul a liget
VILLAGE_WALL_M = 8.0  # a falusi ház közepétől ennyin belül nincs fa
# k24 (#246): a falu földútjának sávhálója (roman.lane_ribbon) minden második keresztmetszetének
# csúcsai körül ekkora körben nincs fa (≤ VILLAGE_WALL_M: a kör egésze „none”)
VILLAGE_LANE_TREE_M = 6.0
# az épülettípusok, ahol 1960 után (estate_from) a kertnek csak estate_share része marad
ESTATE_KINDS = frozenset({"apartments", "industrial", "warehouse", "commercial", "garages",
                          "retail"})
VINE_RGB = ((122, 116, 60), (98, 110, 52), (134, 124, 70))  # parcellánként: olajzöld, okker
VINE_PARCEL_M = 70.0  # a szőlőparcellák rácsa


def unit(*key) -> float:
    """Determinisztikus 0..1 érték a kulcsból (a jelölt fák küszöbe, a parcellák)."""
    return zlib.crc32(repr(key).encode()) / 0xFFFFFFFF


@dataclass(frozen=True)
class Vineyards:
    """A szőlőhegyek szabálya (config `vegetation.vineyards`; a II. katonai felmérés szerinti
    becslés, docs/kutatas-k9-11es-ut.md 2.1)."""

    start: float  # a telepítés kezdete (év)
    plant_years: float  # a parcellák ennyi év alatt, egymás után kerülnek be
    end: float  # a filoxéra (év): utána a szőlő fade_years alatt kaszálóvá válik
    fade_years: float
    orchard_density: int  # utána a gyümölcsös fasűrűsége (0–255)
    core_m: tuple[float, float]  # a magtól mért távolság (m)
    elevation_m: tuple[float, float]  # tengerszint fölötti magasság (m)
    aspect_deg: tuple[float, float]  # a lejtő iránya (lefelé, észak = 0, kelet = 90)
    min_slope_deg: float
    share: float  # a megfelelő parcellák ekkora része szőlő (a többi rét)


@dataclass(frozen=True)
class Vegetation:
    """A config `vegetation` kulcsa (config.validate_config ellenőrzi)."""

    grove_density: int  # a liget a leendő város helyén (domboldal, patakpart; 0–255)
    field_density: int  # a sík szántón a szórt fák sűrűsége
    hill_slope_deg: float  # ennél meredekebb: domboldal
    stream_grove_m: float  # a patak ekkora sávjában liget
    garden_share: float  # a kertben a liget ekkora része marad
    estate_share: float  # a lakótelepen, ipari telken (ESTATE_KINDS) ekkora része
    estate_from: float  # … ettől az évtől épült házaknál
    regrow_years: float  # a falu, a tábor helyén a liget ennyi év alatt nő vissza
    vineyards: Vineyards | None = None

    @classmethod
    def from_config(cls, spec: dict) -> "Vegetation":
        v = spec.get("vineyards")
        vines = None if v is None else Vineyards(
            float(v["from"]), float(v.get("plant_years", 25)), float(v["to"]),
            float(v.get("fade_years", 5)), int(v.get("orchard_density", 45)),
            tuple(v["core_m"]), tuple(v["elevation_m"]), tuple(v["aspect_deg"]),
            float(v.get("min_slope_deg", 3.0)), float(v.get("share", 0.85)))
        return cls(int(spec["grove_density"]), int(spec.get("field_density", 4)),
                   float(spec.get("hill_slope_deg", 3.0)), float(spec.get("stream_grove_m", 60)),
                   float(spec.get("garden_share", 0.35)), float(spec.get("estate_share", 0.1)),
                   float(spec.get("estate_from", 1960)), float(spec.get("regrow_years", 15)),
                   vines)


class ClockTable:
    """Év → a réteg órája (filmidő a timeline.film_seconds szerint) kockánkénti táblából,
    lineárisan: a felezéses frame_at fánként túl lassú volna. Évkódnál az év maga."""

    def __init__(self, timeline=None) -> None:
        self.timeline = timeline
        if timeline is None:
            return
        frames = range(timeline.frame_start, timeline.frame_end + 1)
        self.years = [timeline.year_at(f) for f in frames]
        for k in range(1, len(self.years)):  # monoton (a smoothstep a kulcsnál lapos)
            self.years[k] = max(self.years[k], self.years[k - 1])
        self.secs = [timeline.seconds_at(f) for f in frames]

    def __call__(self, year: float) -> float:
        if self.timeline is None:
            return year
        ys = self.years
        if year <= ys[0]:
            return self.secs[0]
        if year >= ys[-1]:
            return self.secs[-1]
        k = bisect.bisect_right(ys, year)
        y0, y1 = ys[k - 1], ys[k]
        t = (year - y0) / (y1 - y0) if y1 > y0 else 0.0
        return self.secs[k - 1] + (self.secs[k] - self.secs[k - 1]) * t

    @property
    def lead(self) -> float:
        """A fa ennyivel a telek előtt tűnik el: filmidő-kódnál TREE_CLEAR_LEAD_S, évkódnál
        TREE_CLEAR_LEAD_YEARS."""
        return TREE_CLEAR_LEAD_S if self.timeline is not None else TREE_CLEAR_LEAD_YEARS


# --- domborzat ---

def slope_aspect(grid: HeightGrid, x: float, y: float) -> tuple[float, float]:
    """A lejtő meredeksége (fok) és iránya (a lejtés iránya, észak = 0, kelet = 90 fok) a
    (nem nagyított) terepen, középdifferenciával a rács lépésközén."""
    h = grid.step
    dzdx = (grid.sample(x + h, y) - grid.sample(x - h, y)) / (2 * h)
    dzdy = (grid.sample(x, y + h) - grid.sample(x, y - h)) / (2 * h)
    slope = math.degrees(math.atan(math.hypot(dzdx, dzdy)))
    aspect = math.degrees(math.atan2(-dzdx, -dzdy)) % 360.0
    return slope, aspect


def in_sector(angle: float, sector: tuple[float, float]) -> bool:
    """A szög (fok) a [a, b] körcikkben van-e (az észak átfordulását is kezeli; a legalább
    360 fokos cikk a teljes kör – Codex k20-3: a [0, 360] a modulo után [0, 0] lett)."""
    if sector[1] - sector[0] >= 360.0:
        return True
    a, b = (s % 360.0 for s in sector)
    angle %= 360.0
    return a <= angle <= b if a <= b else angle >= a or angle <= b


def pre_city_density(spec: Vegetation, grid: HeightGrid | None, near_stream: bool,
                     x: float, y: float) -> int:
    """A leendő város helyén a beépülés előtti fasűrűség (a tulajdonos, k20: liget/ritkás erdő a
    domboldalakon és a patakok mentén, szántó a sík részen a Duna mellett)."""
    if near_stream:
        return spec.grove_density
    if grid is not None and slope_aspect(grid, x, y)[0] >= spec.hill_slope_deg:
        return spec.grove_density
    return spec.field_density


def vineyard_site(spec: Vineyards, grid: HeightGrid, core: tuple[float, float],
                  x: float, y: float) -> bool:
    """A szőlőhegy szabálya egy pontban (domborzat és helyzet; az erdőt, a vizet és a korán
    beépülő telket a render_vineyards zárja ki): a magtól core_m távolságra, elevation_m
    magasságban, legalább min_slope_deg lejtésű, aspect_deg irányú (D/DK/DNy) domboldal."""
    d = math.dist((x, y), core)
    if not spec.core_m[0] <= d <= spec.core_m[1]:
        return False
    if not spec.elevation_m[0] <= grid.sample(x, y) <= spec.elevation_m[1]:
        return False
    slope, aspect = slope_aspect(grid, x, y)
    return slope >= spec.min_slope_deg and in_sector(aspect, spec.aspect_deg)


def vine_plant_year(spec: Vineyards, x: float, y: float) -> float | None:
    """A parcella telepítésének éve (a parcellák plant_years alatt, véletlen sorrendben), vagy
    None, ha a parcella rét marad (share)."""
    key = (math.floor(x / VINE_PARCEL_M), math.floor(y / VINE_PARCEL_M))
    if unit("vine", *key) >= spec.share:
        return None
    return spec.start + spec.plant_years * unit("plant", *key)


def render_vineyards(spec: Vineyards, grid: HeightGrid, core: tuple[float, float],
                     extent: tuple[float, float, float, float], size: int, *,
                     excluded: Callable[[float, float], bool], clock, encode) -> Raster:
    """A szőlőhegyek rétege (`eras.png`): RGB a parcella színe (VINE_RGB), alfa a telepítés
    kódolt ideje (`encode(clock(év))`), 0 = itt nincs szőlő. `excluded(x, y)`: erdő, víz, vagy a
    filoxéra előtt beépülő telek."""
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    raster = Raster(size, height, x0, y0, x1, y1)
    m = raster.m_per_px
    for py in range(height):
        y = y1 - (py + 0.5) * m
        for px in range(size):
            x = x0 + (px + 0.5) * m
            if not vineyard_site(spec, grid, core, x, y) or excluded(x, y):
                continue
            year = vine_plant_year(spec, x, y)
            if year is None:
                continue
            key = (math.floor(x / VINE_PARCEL_M), math.floor(y / VINE_PARCEL_M))
            rgb = VINE_RGB[int(unit("shade", *key) * len(VINE_RGB)) % len(VINE_RGB)]
            i = (py * size + px) * 4
            raster.data[i:i + 4] = bytes((*rgb, encode(clock(year))))
    return raster


# --- a fák szakaszai ---

@dataclass(frozen=True)
class Occupation:
    """Egy hely foglalása (telek, út, tér, falusi ház, tábor): `start` és `end` között a fasűrűség
    ott legfeljebb `density` (a kert; 0: nincs fa). Több egyidejűből a legkisebb érvényes."""

    start: float
    end: float
    density: int


def density_at(t: float, base: list[tuple[float, int]], occupations: list[Occupation]) -> int:
    """A fasűrűség (0–255) a `t` időpontban: a foglalások közül a legkisebb, ha van; különben az
    alapállapot (`base`: (ettől, sűrűség) párok, időrendben; pl. a liget, majd a szőlő)."""
    active = [o.density for o in occupations if o.start <= t < o.end]
    if active:
        return min(active)
    value = base[0][1]
    for since, density in base:
        if since <= t:
            value = density
    return value


def alive_spans(u: float, base: list[tuple[float, int]], occupations: list[Occupation]
                ) -> list[tuple[float, float]]:
    """A `u` küszöbű (0..1) fa álló szakaszai: ott áll, ahol u·255 < a fasűrűség. A sűrűség
    darabonként állandó; a szakasz eleje START, ha a film előtt is áll, vége FOREVER."""
    times = sorted({START, *(t for t, _ in base if t > START),
                    *(t for o in occupations for t in (o.start, o.end) if START < t < FOREVER)})
    spans: list[list[float]] = []
    for k, t in enumerate(times):
        alive = u * 255.0 < density_at(t, base, occupations)
        end = times[k + 1] if k + 1 < len(times) else FOREVER
        if not alive:
            continue
        if spans and spans[-1][1] == t:
            spans[-1][1] = end
        else:
            spans.append([t, end])
    return [(a, b) for a, b in spans]


def cap_spans(spans: list[tuple[float, float]], limit: int = MAX_SPANS
              ) -> list[tuple[float, float]]:
    """Legfeljebb `limit` szakasz: a legrövidebb hézagok összevonásával (a fa ott inkább
    állva marad, mint hogy egy pillanatra eltűnjön)."""
    out = list(spans)
    while len(out) > limit:
        k = min(range(len(out) - 1), key=lambda i: out[i + 1][0] - out[i][1])
        out[k:k + 2] = [(out[k][0], out[k + 1][1])]
    return out


@dataclass(frozen=True)
class Site:
    """Egy foglaló a térképen: a telek gyűrűje (vagy kör: `center`, `radius`), és hogy mikor és
    milyen sűrűségre ritkít (a `kind` dönt: house, estate, square, village, castrum)."""

    kind: str
    start: float
    end_year: float | None  # a foglalás vége (évben, a visszanövés innen indul), None: végleg
    ring: tuple | None = None
    center: tuple[float, float] | None = None
    radius: float = 0.0
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


class SiteIndex:
    """Rács a foglalókhoz: a pont környezetében csak a közeli telkeket nézzük."""

    def __init__(self, sites: list[Site], cell: float = CITY_TREE_RADIUS_M) -> None:
        self.cell = cell
        self.cells: dict[tuple[int, int], list[Site]] = {}
        for s in sites:
            x0, y0, x1, y1 = s.bbox
            for i in range(math.floor(x0 / cell), math.floor(x1 / cell) + 1):
                for j in range(math.floor(y0 / cell), math.floor(y1 / cell) + 1):
                    self.cells.setdefault((i, j), []).append(s)

    def near(self, x: float, y: float) -> list[Site]:
        return self.cells.get((math.floor(x / self.cell), math.floor(y / self.cell)), [])


def house_site(ring, plot_clock: float, kind: str, year: float, spec: Vegetation) -> Site:
    """A városi telek foglalója: a telek idejétől CITY_TREE_RADIUS_M-en belül (ESTATE_KINDS-nél
    estate_from után a lakótelep, ipartelep sűrűségével)."""
    estate = kind in ESTATE_KINDS and year >= spec.estate_from
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    r = CITY_TREE_RADIUS_M
    return Site("estate" if estate else "house", plot_clock, None, ring=tuple(ring),
                bbox=(min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r))


def disc_site(kind: str, center, radius: float, start: float, end_year: float | None) -> Site:
    cx, cy = center
    return Site(kind, start, end_year, center=tuple(center), radius=radius,
                bbox=(cx - radius, cy - radius, cx + radius, cy + radius))


def square_site(ring, start: float) -> Site:
    """A kövezett tér: a megjelenésétől nincs rajta fa."""
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return Site("square", start, None, ring=tuple(ring), bbox=(min(xs), min(ys), max(xs), max(ys)))


def prehistory_sites(timeline, sample: Callable[[float, float], float], water_level: float
                     ) -> list[Site]:
    """A római tábor és a középkori falu foglalói (a Blender build_castrum / build_village
    szerint): a tábor és a földje (vicus, CASTRUM_GROUND_M) körében a film elejétől a földje
    eltűnéséig (CASTRUM_GROUND_UNTIL) nincs fa; a falu háza körül (VILLAGE_TREE_M) a háza
    kinövésétől az összeomlása végéig ritkul a liget, utána `regrow_years` alatt visszanő (a
    török kor, 1541–1690). `sample`: a (nagyított) terep, mint a Blenderben
    (roman.village_houses). k24 (#246): a falu földútjain és terén (roman.village_lanes_of) a
    templom kinövésétől az utolsó ház összeomlásáig nincs fa."""
    from .roman import (
        CASTRUM_GROUND_M,
        CASTRUM_GROUND_UNTIL,
        church_and_belfry,
        lane_points,
        village_collapse,
        village_houses,
        village_lanes_of,
    )

    sites: list[Site] = []
    for e in timeline.effects:
        if e.kind == "castrum" and e.paths:
            # a föld köre a tábort (205 × 134 m) is lefedi
            sites.append(disc_site("castrum", centroid([tuple(p) for p in e.paths[0]]),
                                   CASTRUM_GROUND_M, START, CASTRUM_GROUND_UNTIL))
        elif e.kind == "village":
            decline = e.year + e.years
            houses = village_houses(e, timeline, sample, water_level)
            sites += [disc_site("village", centroid(h.block.line), VILLAGE_TREE_M,
                                timeline.seconds_at(h.rise[0]), village_collapse(h.u, decline)[1])
                      for h in houses]
            church = church_and_belfry(houses)[0]
            start, end = timeline.seconds_at(church.rise[0]), village_collapse(0.0, decline)[1]
            for lane in village_lanes_of(e, sample, water_level):
                sites += [disc_site("village", p, VILLAGE_LANE_TREE_M, start, end)
                          for p in lane_points(lane, every=2)]
    return sites


@dataclass
class TreeContext:
    """A fák szakaszaihoz kellő rétegek, mintavevő függvényekként (a scene.build_landcover tölti,
    a tesztek kézzel)."""

    spec: Vegetation
    sites: SiteIndex
    clock: ClockTable
    wild: Callable[[float, float], int]  # az OSM felszínborítás fasűrűsége (ritkítás előtt)
    near_stream: Callable[[float, float], bool]
    road_since: Callable[[float, float], float | None]  # az út megjelenésének órája, vagy None
    vine_since: Callable[[float, float], float | None]  # a szőlő telepítésének órája, vagy None
    grid: HeightGrid | None = None


def _garden(spec: Vegetation, pre: int) -> int:
    return max(CITY_TREE_DENSITY, round(spec.garden_share * pre))


def tree_spans(ctx: TreeContext, x: float, y: float, u: float, u2: float
               ) -> list[tuple[float, float]]:
    """Egy jelölt fa (küszöb `u`, a visszanövés sorrendje `u2`) álló szakaszai a (x, y) helyen:
    a foglalók (telek, tér, út, falu, tábor) és az alapállapot (OSM, liget, szőlő) szerint."""
    spec, clock = ctx.spec, ctx.clock
    occ: list[tuple[str, float, float]] = []  # (sűrűség-fajta, kezdet, vég)
    town = False
    for s in ctx.sites.near(x, y):
        if s.kind in ("house", "estate", "square"):
            if s.kind == "square":
                if not point_in_ring((x, y), list(s.ring)):
                    continue
                kind = "none"
            else:
                d = distance_to_ring((x, y), list(s.ring))
                if d > CITY_TREE_RADIUS_M:
                    continue
                kind = "none" if d <= WALL_BAND_M else "estate" if s.kind == "estate" else "garden"
            town = True
            occ.append((kind, s.start - clock.lead, FOREVER))
        elif s.kind == "village":
            d = math.dist((x, y), s.center)
            if d > s.radius:
                continue
            town = True
            end = clock(s.end_year + spec.regrow_years * u2)
            occ.append(("none" if d <= VILLAGE_WALL_M else "garden", s.start - clock.lead, end))
        elif s.kind == "castrum":
            if math.dist((x, y), s.center) > s.radius:
                continue
            town = True
            occ.append(("none", s.start, clock(s.end_year + spec.regrow_years * u2)))
    if (since := ctx.road_since(x, y)) is not None:
        occ.append(("none", since - clock.lead, FOREVER))
    wild = ctx.wild(x, y)
    pre = wild
    if town and wild < WILD_KEEP_DENSITY:
        pre = pre_city_density(spec, ctx.grid, ctx.near_stream(x, y), x, y)
    base: list[tuple[float, int]] = [(START, pre)]
    if spec.vineyards is not None and (planted := ctx.vine_since(x, y)) is not None:
        v = spec.vineyards
        base += [(planted - clock.lead, 0),
                 (clock(v.end + v.fade_years * (0.3 + 0.7 * u2)), v.orchard_density)]
    # a lakótelep a liget estate_share részét tartja meg (osztás nélkül: a garden_share 0 is
    # érvényes – Codex k20-3, Fowler/Google #1; a kert alsó határa, CITY_TREE_DENSITY, rá nem hat)
    density = {"none": 0, "garden": _garden(spec, pre), "estate": round(spec.estate_share * pre)}
    occupations = [Occupation(a, b, density[k]) for k, a, b in occ]
    return cap_spans(alive_spans(u, base, occupations))


def candidates(extent: tuple[float, float, float, float], keep: Callable[[float, float], bool]
               ):
    """A jelölt fák: CANDIDATE_M-es rács, cellánként egy, rögzített eltolással; (x, y, u, u2)."""
    x0, y0, x1, y1 = extent
    for i in range(math.floor(x0 / CANDIDATE_M), math.ceil(x1 / CANDIDATE_M)):
        for j in range(math.floor(y0 / CANDIDATE_M), math.ceil(y1 / CANDIDATE_M)):
            x = (i + unit("x", i, j)) * CANDIDATE_M
            y = (j + unit("y", i, j)) * CANDIDATE_M
            if x0 <= x < x1 and y0 <= y < y1 and keep(x, y):
                yield x, y, unit("u", i, j), unit("v", i, j)


def max_density(spec: Vegetation) -> int:
    """A tree_spans alapállapotainak és foglalóinak legnagyobb (nem OSM) fasűrűsége: a liget, a
    szántó, a kert alsó határa és a gyümölcsös (Codex k20-3: a field_density kimaradt, a ligetnél
    sűrűbb szántó fái elvesztek a gyors kizárásban)."""
    return max(spec.grove_density, spec.field_density, CITY_TREE_DENSITY,
               spec.vineyards.orchard_density if spec.vineyards else 0)


def tree_points(ctx: TreeContext, extent, keep: Callable[[float, float], bool]) -> list[list]:
    """A `keep` (a változó terület) jelölt fái álló szakaszaikkal: [x, y, a0, b0, a1, b1]
    (a hiányzó második szakasz [-1, -1]); a soha nem álló jelölt kimarad."""
    out = []
    top = max_density(ctx.spec)
    for x, y, u, u2 in candidates(extent, keep):
        if u * 255.0 >= max(top, ctx.wild(x, y)):  # sosem állhat (gyors kizárás)
            continue
        spans = tree_spans(ctx, x, y, u, u2)
        if not spans:
            continue
        flat = [round(v, 2) for span in spans for v in span]
        flat += [-1.0, -1.0] * (MAX_SPANS - len(spans))
        out.append([round(x, 1), round(y, 1), *flat])
    return out


def alive_at(point: list, t: float) -> bool:
    """A trees.json pontja áll-e a `t` órán (a Blender city_tree_node_group-jával azonos)."""
    spans = point[2:]
    return any(a <= t < b for a, b in zip(spans[0::2], spans[1::2], strict=True))


# --- számlálás (plan_check.check_city_trees, check_vineyards és tools/tree_census.py; Fowler
# k20-3 #12: a kettő ugyanazt számolta külön) ---

def layer_time(timeline, code, year: float) -> float:
    """Az év a trees.json órájában: filmidő-kódnál a filmidő, évkódnál az év."""
    return timeline.film_seconds(year) if code.name == "clock" else year


def ring_ha(ring: tuple[float, float]) -> float:
    """A mag körüli (belső, külső] sáv területe (ha)."""
    lo, hi = ring
    return math.pi * (hi * hi - lo * lo) / 1e4


def trees_in_ring(points: list[list], core, t: float, ring: tuple[float, float]) -> int:
    """Az álló városi fák száma a mag körüli (belső, külső] sávban a `t` órán (Fowler k21-1
    #15: a tools/tree_census a sűrűségből szorozta vissza)."""
    lo, hi = ring
    return sum(1 for p in points if lo <= math.dist(p[:2], core) <= hi and alive_at(p, t))


def trees_per_ha(points: list[list], core, t: float, ring: tuple[float, float]) -> float:
    """Az álló városi fák sűrűsége (fa / ha) a mag körüli (belső, külső] sávban a `t` órán."""
    return trees_in_ring(points, core, t, ring) / ring_ha(ring)


def vineyard_codes(image, extent) -> tuple[float, list[int]]:
    """A szőlőhegy-réteg (eras.png, `image`: dekódolt PNG) területe (ha) és a nem üres pixelek
    alfakódjai (a telepítés kódolt ideje). A pixel területe a két irány lépéséből (Fowler
    k21-1 #15: korábban négyzetes pixelt feltételezett)."""
    x0, y0, x1, y1 = extent
    codes = [a for a in image.data[3::4] if a]
    pixel_m2 = (x1 - x0) / image.width * (y1 - y0) / image.height
    return len(codes) * pixel_m2 / 1e4, codes


# --- a Blender pontfelhője (build_scene.build_city_trees) ---

CITY_TREE_SINK_M = 0.3  # a városi fa töve ennyivel a terep alatt
_INT32 = 2 ** 31


def tree_id(x: float, y: float) -> int:
    """A fa tartós azonosítója (előjeles 32 bites egész, a Blender INT attribútuma) a helyéből:
    nem függ a többi fától, így a véletlen méret és fajta akkor sem változik, ha a trees.json
    máshol változik."""
    v = zlib.crc32(repr((round(x, 1), round(y, 1))).encode())
    return v - 2 * _INT32 if v >= _INT32 else v


def city_tree_mesh(points: list[list], grid: HeightGrid
                   ) -> tuple[list[tuple[float, float, float]], dict[str, list]]:
    """A trees.json pontjaiból a Blender pontfelhő-hálójának adata: a csúcsok és a pont-
    attribútumok (a0, b0, a1, b1: a két álló szakasz; `id`: tartós egész azonosító).

    - `id` (Codex k20-3 P1): a city_tree_node_group a nem álló fákat törli (Delete Geometry), a
      megmaradók indexe kockánként átszámozódik; a véletlen méret és fajta ezért az `id`-ból jön
      (tree_id, ütközésnél a következő szabad érték – a sorrend a trees.json-é, rögzített).
    - a magasság (Codex k20-3 P2): a háromszögelt terep alsó magassága (sample_bounds), mint a
      házaknál (terrain.footprint_samples, k20) – a bilineáris minta a cella közepén a háló fölé
      eshet, ott a fa töve lebegett –, CITY_TREE_SINK_M-rel lejjebb."""
    verts, ids, used = [], [], set()
    for x, y, *_ in points:
        verts.append((x, y, grid.sample_bounds(x, y)[0] - CITY_TREE_SINK_M))
        i = tree_id(x, y)
        while i in used:
            i = i + 1 if i < _INT32 - 1 else -_INT32
        used.add(i)
        ids.append(i)
    attrs: dict[str, list] = {name: [p[2 + k] for p in points]
                              for k, name in enumerate(("a0", "b0", "a1", "b1"))}
    attrs["id"] = ids
    return verts, attrs
