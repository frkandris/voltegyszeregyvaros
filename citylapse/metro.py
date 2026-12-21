"""Nagyvárosi évmodell és kétszintű részletesség (Sydney k2, #347, #348).

A belvárosi távolság-proxy (`years.ProxyYearModel`: év a történeti magtól mért távolságból) egy
70×60 km-es nagyvárosban téved: a peremvárosok (Parramatta, Windsor, Liverpool, Penrith) saját
magjukból nőttek, a belső külvárosok egy része (Paddington, Marrickville) 1880-ban még üres volt
(docs/kutatas-sydney-terkepek.md). Ez a modell három forrásból becsül:

1. **Városmagok** (`docs/<város>-telepulesek.csv`: név, lat, lon, first_year, dense_from,
   dense_until): a mag körül `core_m` sugárban a sűrű beépülés `dense_from`-tól `dense_until`-ig
   halad kifelé, a legközepén néhány ház (`early_share`) már `first_year`-tól áll; a magon túl
   a város `spread_m_per_year` sebességgel terjed. Egy pont éve a magok becsléseinek minimuma.
2. **Térképi korlát** (`docs/<város>-beepules.csv`: lat, lon, radius_m, built_by_year,
   empty_year): a kör belseje legkésőbb `built_by_year`-ra beépült (felső korlát); ha a térkép
   szerint `empty_year`-ban még üres volt, a beépülés a kettő közé kerül (alsó korlát).
3. **GHSL-korszak** (`tools/metro_inputs.py` rácsa): ha a 100 m-es cella 1975 után épült be, az
   év a korszak öt évén belül van; ha 1975-re már beépült, legfeljebb 1975 (a magokból számolt
   későbbi évet a háború utáni hullámba, 1975 elé szórjuk).

A magokból és a korlátokból számolt évet egy `field_m` lépésközű rácson előre kiszámoljuk
(a magok × házak párosítás 1,17 M házra tisztán Pythonban lassú lenne), a házak bilineárisan
olvasnak belőle. A `year(distance, osm_id, xy)` felület a `ProxyYearModel`-ével egyezik, így a
`scene.assemble_buildings` változatlanul használja; a `distance` itt nem számít.
"""

import csv
import json
import math
from dataclasses import dataclass
from pathlib import Path

from .geo import LocalProjection
from .hashing import unit_hash
from .years import cluster_noise

FIRST_YEAR = 1788  # a `year_min` alapértéke (Sydney); a scene.make_proxy a year_range elejét adja
EMPTY_TO_BUILT = 0.5  # a „még üres” és a „már beépült” év közt ennyinél nő be a terület


@dataclass(frozen=True)
class Center:
    x: float
    y: float
    first_year: float
    dense_from: float
    dense_until: float


@dataclass(frozen=True)
class BuiltBy:
    x: float
    y: float
    radius: float
    year: float
    empty: float | None = None  # ebben az évben a kör még üres volt (alsó korlát)


def _num(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def load_centers(path: Path, proj: LocalProjection) -> list[Center]:
    out = []
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            lat, lon, first = _num(r.get("lat")), _num(r.get("lon")), _num(r.get("first_year"))
            if lat is None or lon is None or first is None:
                continue
            dense = _num(r.get("dense_from")) or first
            until = _num(r.get("dense_until")) or dense + 30
            x, y = proj.to_xy(lat, lon)
            out.append(Center(x, y, first, max(dense, first), max(until, dense)))
    return out


def load_built_by(path: Path, proj: LocalProjection) -> list[BuiltBy]:
    out = []
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            lat, lon = _num(r.get("lat")), _num(r.get("lon"))
            rad, yr = _num(r.get("radius_m")), _num(r.get("built_by_year"))
            if None in (lat, lon, rad, yr):
                continue
            x, y = proj.to_xy(lat, lon)
            out.append(BuiltBy(x, y, rad, yr, _num(r.get("empty_year"))))
    return out


@dataclass(frozen=True)
class EpochGrid:
    """A GHSL első beépülési korszaka egy WGS84-rácson (`tools/metro_inputs.py`)."""

    south: float
    west: float
    dlat: float
    dlon: float
    rows: int
    cols: int
    epochs: tuple[int, ...]
    cells: tuple[str, ...]  # soronként (délről), karakterenként az `epochs` indexe

    @classmethod
    def load(cls, path: Path) -> "EpochGrid":
        d = json.loads(path.read_text())
        return cls(d["south"], d["west"], d["dlat"], d["dlon"], d["rows"], d["cols"],
                   tuple(d["epochs"]), tuple(d["grid"].split("\n")))

    def epoch(self, lat: float, lon: float) -> int | None:
        """A cella korszaka (0: soha), vagy None a rácson kívül."""
        r = math.floor((lat - self.south) / self.dlat)
        c = math.floor((lon - self.west) / self.dlon)
        if not (0 <= r < self.rows and 0 <= c < self.cols):
            return None
        return self.epochs[int(self.cells[r][c], 16)]


def epoch_grid_doc(south: float, west: float, cell_deg: float, grid, epochs: list[int],
                   **extra) -> dict:
    """Az EpochGrid JSON-ja (`EpochGrid.load` olvassa): `grid` soronként (délről) az `epochs`
    indexei, cellánként egy hexadecimális karakter. A tools/metro_inputs.py (GHSL, Sydney) és a
    tools/szfv_metro_inputs.py (WSF, Székesfehérvár) közös írója (#410 review P3)."""
    rows = [list(map(int, row)) for row in grid]
    if any(v >= 16 for row in rows for v in row) or len(epochs) > 16:
        raise ValueError("legfeljebb 16 korszak fér egy hexadecimális karakterbe")
    return {"south": south, "west": west, "dlat": cell_deg, "dlon": cell_deg,
            "rows": len(rows), "cols": len(rows[0]) if rows else 0, "epochs": list(epochs),
            "grid": "\n".join("".join(format(v, "X") for v in row) for row in rows), **extra}


EMPTY_LAG_YEARS = (1.0, 2.0)  # az „üres” év után legalább ennyi, plusz legfeljebb ennyi év
# ennél rövidebb üres → kész ablakban a ház az ablakon belül épül (Sydney k3: 3 → 6 év, a Rose
# Hill 1788,85 → 1794-es ablaka; a többi sor ablaka legalább 9 év, nem változik)
EMPTY_SHORT_SPAN = 6.0
EMPTY_SHORT_FIRST = 0.05  # … az ablak ennyi részénél korábban nem


def empty_lag(span: float, u: float) -> float:
    """Hány évvel az „üres” év (`empty_year`) után épül a ház (`u`: 0..1 hash). Alapból 1–3
    év. Sydney k3 (#353, kritika-sydney-k3 P1-2): ha a térkép szerinti kész év ennél közelebb van
    (Rose Hill: üres 1788,85 – a tisztás –, kész 1790), az 1–3 év a kész év utánra tolta volna a
    házakat; ilyenkor az ablak 5–100%-ánál, hogy a kép alatt egyenként nőjenek ki."""
    if not 0 < span < EMPTY_SHORT_SPAN:  # a kész év az üres előtt: a térképek ellentmondanak
        return EMPTY_LAG_YEARS[0] + EMPTY_LAG_YEARS[1] * u
    return span * (EMPTY_SHORT_FIRST + (1 - EMPTY_SHORT_FIRST) * u)


def center_year(c: Center, d: float, core_m: float, v: float) -> float:
    """Egy mag becslése `d` méterre: a magban `dense_from` → `dense_until` kifelé, utána
    `v` m/év terjedés."""
    if d <= core_m:
        return c.dense_from + (c.dense_until - c.dense_from) * d / core_m
    return c.dense_until + (d - core_m) / v


@dataclass
class MetroYearModel:
    centers: list[Center]
    built_by: list[BuiltBy]
    grid: EpochGrid | None
    proj: LocalProjection
    bounds: tuple[float, float, float, float]  # x0, y0, x1, y1 (helyi méter)
    core_m: float = 800.0
    spread_m_per_year: float = 50.0
    early_share: float = 0.08
    jitter: float = 6.0
    cluster_m: float = 400.0
    postwar_from: float = 1947.0
    field_m: float = 250.0
    year_max: float = 2025.0
    # a legkorábbi év (Székesfehérvár, #410: a rögzített 1788-as alsó határ a 972-es várost 1788-ig
    # tolta volna); a scene.make_proxy a konfig year_range elejét adja
    year_min: float = FIRST_YEAR
    # a year_max fölé eső becslés ennyi évre szórva a year_max elé (#410: Székesfehérváron 535 ház
    # esett egyetlen évre, a plan_check „udvar-villanás”); 0: a régi levágás (Sydney)
    overflow_years: float = 0.0

    def __post_init__(self) -> None:
        x0, y0, x1, y1 = self.bounds
        self._nx = max(2, math.ceil((x1 - x0) / self.field_m) + 1)
        self._ny = max(2, math.ceil((y1 - y0) / self.field_m) + 1)
        self._field = [self._base(x0 + i * self.field_m, y0 + j * self.field_m)
                       for j in range(self._ny) for i in range(self._nx)]

    def _base(self, x: float, y: float) -> float:
        best = math.inf
        for c in self.centers:
            d = math.hypot(x - c.x, y - c.y)
            if (c.dense_until + max(0.0, d - self.core_m) / self.spread_m_per_year) < best:
                best = min(best, center_year(c, d, self.core_m, self.spread_m_per_year))
        inside = [b for b in self.built_by if math.hypot(x - b.x, y - b.y) <= b.radius]
        for b in inside:
            best = min(best, b.year)
        for b in inside:  # „még üres”: a beépülés az üres év és a kész év közé esik
            if b.empty is not None and best <= b.empty:
                best = b.empty + EMPTY_TO_BUILT * (b.year - b.empty)
        return min(best, self.year_max)

    def field(self, x: float, y: float) -> float:
        """A magokból és a térképi korlátokból számolt év (bilineárisan a rácsból)."""
        x0, y0, _, _ = self.bounds
        gx = min(max((x - x0) / self.field_m, 0.0), self._nx - 1.000001)
        gy = min(max((y - y0) / self.field_m, 0.0), self._ny - 1.000001)
        i, j = int(gx), int(gy)
        fx, fy = gx - i, gy - j
        f = self._field
        a, b = f[j * self._nx + i], f[j * self._nx + i + 1]
        c, d = f[(j + 1) * self._nx + i], f[(j + 1) * self._nx + i + 1]
        return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy

    def _early(self, x: float, y: float, key: object) -> float | None:
        """A mag közepén álló korai házak (`first_year` → `dense_from`)."""
        if unit_hash("metro-early", key) >= self.early_share:
            return None
        best = None
        for c in self.centers:
            d = math.hypot(x - c.x, y - c.y)
            if d < self.core_m / 2 and c.dense_from > c.first_year:
                yr = c.first_year + (c.dense_from - c.first_year) * unit_hash("metro-e2", key)
                best = yr if best is None else min(best, yr)
        return best

    def _empty_until(self, x: float, y: float) -> BuiltBy | None:
        """A kör, amelyben a térkép szerint a hely a legkésőbb még üres volt."""
        return max((b for b in self.built_by if b.empty is not None
                    and math.hypot(x - b.x, y - b.y) <= b.radius),
                   key=lambda b: b.empty, default=None)

    def year_at(self, x: float, y: float, key: object) -> float:
        noise = (0.7 * cluster_noise(x, y, scale=self.cluster_m)
                 + 0.3 * (2 * unit_hash("metro-jit", key) - 1))
        year = self.field(x, y) + self.jitter * noise
        if (early := self._early(x, y, key)) is not None:
            year = min(year, early)
        floor = self.year_min  # a legkorábbi hihető év (az overflow szórásának alsó határa)
        if (b := self._empty_until(x, y)) is not None:
            floor = b.empty + empty_lag(b.year - b.empty, unit_hash("metro-empty", key))
            year = max(year, floor)
        if self.grid is not None:
            lat, lon = self.proj.to_latlon(x, y)
            ep = self.grid.epoch(lat, lon)
            first = self.grid.epochs[1]  # az első korszak: „erre az évre már beépült” (GHSL
            # 1975, Sydney; WSF 1985, Székesfehérvár)
            if ep is not None and ep > first:  # az első korszak után épült be: a korszakában
                prev = max(e for e in self.grid.epochs if e < ep)
                year = prev + (ep - prev) * unit_hash("metro-ep", key)
            elif ep == first and year > ep:  # az első korszakra kész, a modell későbbit adna:
                # háború utáni hullám a postwar_from és az első korszak között
                year = self.postwar_from + (ep - self.postwar_from) * unit_hash("metro-pw", key)
        if year > self.year_max and self.overflow_years > 0:
            # #410 review P2: a visszaszórt év se kerüljön a térkép szerinti „még üres” év és a
            # legkorábbi városmag kezdete elé
            lo = max(self.year_max - self.overflow_years, floor,
                     min((c.first_year for c in self.centers), default=floor))
            year = lo + (self.year_max - lo) * unit_hash("metro-over", key)
        return round(min(max(year, self.year_min), self.year_max), 3)

    # a ProxyYearModel felülete (scene._proxy_year)
    def year(self, distance: float, osm_id: object = 0, xy: tuple[float, float] | None = None
             ) -> float:
        if xy is None:
            raise ValueError("a MetroYearModel a ház helyéből számol (xy)")
        return self.year_at(xy[0], xy[1], osm_id)


def input_paths(mcfg: dict, root: Path = Path(".")) -> dict[str, Path]:
    """A `proxy_years.metro` által olvasott fájlok (útvonalak a projekt gyökeréhez képest): a
    from_config ezeket olvassa, a prepare cache-e ezekkel kulcsol (#450 Codex P1). A `ghsl`
    hiányozhat (akkor nincs rács), ezért a nem létező is szerepel."""
    out = {"settlements": root / mcfg["settlements"]}
    if mcfg.get("built_by"):
        out["built_by"] = root / mcfg["built_by"]
    if mcfg.get("ghsl"):
        out["ghsl"] = root / mcfg["ghsl"]
    return out


def from_config(mcfg: dict, proj: LocalProjection, bounds: tuple[float, float, float, float],
                root: Path = Path(".")) -> MetroYearModel:
    """A `proxy_years.metro` konfigból (útvonalak a projekt gyökeréhez képest; input_paths)."""
    paths = input_paths(mcfg, root)
    grid_path = paths.get("ghsl")
    grid = EpochGrid.load(grid_path) if grid_path and grid_path.exists() else None
    kw = {k: float(mcfg[k]) for k in ("core_m", "spread_m_per_year", "early_share", "jitter",
                                      "cluster_m", "postwar_from", "field_m", "year_max",
                                      "year_min", "overflow_years")
          if k in mcfg}
    return MetroYearModel(
        centers=load_centers(paths["settlements"], proj),
        built_by=load_built_by(paths["built_by"], proj) if "built_by" in paths else [],
        grid=grid, proj=proj, bounds=bounds, **kw)
