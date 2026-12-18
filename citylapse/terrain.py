"""Szabályos magassági rács helyi méterben, bilineáris mintavételezéssel."""

import math
from collections.abc import Callable
from dataclasses import dataclass

from .geo import centroid, distance_to_ring, point_in_ring


def exaggerate(z: float, base: float, factor: float) -> float:
    """Függőleges túlhangsúlyozás egy alapszint (a vízszint) körül: a dombok drámaibbak,
    a víz és a part a helyén marad."""
    return base + (z - base) * factor


@dataclass(frozen=True)
class HeightGrid:
    x0: float  # a (0, 0) rácspont helyi koordinátája (délnyugati sarok)
    y0: float
    step: float
    nx: int
    ny: int
    z: list[float]  # sorfolytonos, délről észak felé: z[j * nx + i]

    def __post_init__(self) -> None:
        if self.nx < 2 or self.ny < 2:
            raise ValueError(f"legalább 2×2-es rács kell (most {self.nx}×{self.ny})")
        if not self.step > 0:
            raise ValueError(f"a lépésköz pozitív legyen (most {self.step})")
        if len(self.z) != self.nx * self.ny:
            raise ValueError(f"z hossza {len(self.z)}, várt {self.nx * self.ny}")

    def at(self, i: int, j: int) -> float:
        """Az (i, j) rácspont magassága; i kelet, j észak felé nő."""
        return self.z[j * self.nx + i]

    def sample(self, x: float, y: float) -> float:
        # #452: a négy sarok közvetlen indexeléssel (az `at` hívása nélkül); a képlet és a
        # műveletek sorrendje a régi, az eredmény bitre azonos (tests/test_terrain_sample_fast.py)
        nx = self.nx
        fx = min(max((x - self.x0) / self.step, 0.0), nx - 1.0)
        fy = min(max((y - self.y0) / self.step, 0.0), self.ny - 1.0)
        i, j = min(int(fx), nx - 2), min(int(fy), self.ny - 2)
        tx, ty = fx - i, fy - j
        z, k = self.z, j * nx + i
        bottom = z[k] * (1 - tx) + z[k + 1] * tx
        top = z[k + nx] * (1 - tx) + z[k + nx + 1] * tx
        return bottom * (1 - ty) + top * ty

    def sample_bounds(self, x: float, y: float) -> tuple[float, float]:
        """(legalsó, legfelső) terepmagasság a pontban a cella két lehetséges háromszögelése
        szerint (a Blender a nem sík négyszöget maga bontja; k19: a mobilgát fejgerendája a
        meredek parton a bilineáris minta szerint 3 m-rel a terep alá került)."""
        fx = min(max((x - self.x0) / self.step, 0.0), self.nx - 1.0)
        fy = min(max((y - self.y0) / self.step, 0.0), self.ny - 1.0)
        i, j = min(int(fx), self.nx - 2), min(int(fy), self.ny - 2)
        tx, ty = fx - i, fy - j
        a, b = self.at(i, j), self.at(i + 1, j)
        c, d = self.at(i + 1, j + 1), self.at(i, j + 1)
        # az (i, j)–(i+1, j+1) átló mentén
        t1 = a + (b - a) * tx + (c - b) * ty if tx >= ty else a + (c - d) * tx + (d - a) * ty
        # az (i+1, j)–(i, j+1) átló mentén
        t2 = (a + (b - a) * tx + (d - a) * ty if tx + ty <= 1
              else c + (d - c) * (1 - tx) + (b - c) * (1 - ty))
        return min(t1, t2), max(t1, t2)

    def min_under(self, ring: list[tuple[float, float]]) -> float:
        """Az épület talpszintje: a csúcsok és a súlypont alatti legkisebb magasság,
        így lejtőn sem lebeg az épület (a felső része belelóg a domboldalba)."""
        return min(self.sample(x, y) for x, y in [*ring, centroid(ring)])

    def exaggerated(self, base: float, factor: float) -> "HeightGrid":
        return HeightGrid(x0=self.x0, y0=self.y0, step=self.step, nx=self.nx, ny=self.ny,
                          z=[exaggerate(v, base, factor) for v in self.z])

    @classmethod
    def from_sampler(
        cls, sampler: Callable[[float, float], float], *, x0: float, y0: float, step: float,
        nx: int, ny: int,
    ) -> "HeightGrid":
        z = [sampler(x0 + i * step, y0 + j * step) for j in range(ny) for i in range(nx)]
        return cls(x0=x0, y0=y0, step=step, nx=nx, ny=ny, z=z)

    def to_dict(self) -> dict:
        return {"x0": self.x0, "y0": self.y0, "step": self.step, "nx": self.nx, "ny": self.ny,
                "z": [round(v, 2) for v in self.z]}

    @classmethod
    def from_dict(cls, d: dict) -> "HeightGrid":
        return cls(x0=d["x0"], y0=d["y0"], step=d["step"], nx=d["nx"], ny=d["ny"], z=list(d["z"]))


def finite_max(values) -> float:
    """#452 (Codex P2): a legnagyobb érték felső korlátnak; ha bármelyik nem véges (NaN, ±∞),
    +∞ – a NaN a beépített max()-ot a sorrendtől függően elnyelheti vagy továbbadhatja, így a
    korlát alacsony lehetne; a +∞ korlát mellett a sugárkövetés semmit nem hagy ki."""
    best = -math.inf
    for v in values:
        if not math.isfinite(v):
            return math.inf
        if v > best:
            best = v
    return best


class GroundBlocks:
    """#452: a terep legmagasabb pontja `size` méteres, a világ origójához igazított blokkokban
    (a blokk: int(x // size), int(y // size)), blokkonként lustán számolva és megjegyezve. A
    sugárkövetés (screen_motion.hit, plan_check._ground_hit) ezzel hagyja ki a mintavételt ott,
    ahol a sugár a blokk teteje fölött jár. Felső korlát: a `HeightGrid.sample` a cellája négy
    sarkának konvex kombinációja (kerekítéssel néhány ulp), a blokk pontjai pedig a rácsindexek
    egy-egy cellányi ráhagyással vett tartományába esnek (a lebegőpontos osztás a határon egy
    cellát tévedhet; a rácson kívüli pont a szélső cellára szorul, mint a `sample`-ben). A
    helyben módosított terephez a tulajdonos (SurfaceCache, FrameTable) újat épít."""

    def __init__(self, grid: HeightGrid, size: float):
        self.grid, self.size = grid, size
        self._top: dict[tuple[int, int], float] = {}

    def _span(self, b: int, origin: float, n: int) -> tuple[int, int]:
        step, size = self.grid.step, self.size
        lo = math.floor((b * size - origin) / step) - 1
        hi = math.floor(((b + 1) * size - origin) / step) + 1
        return min(max(lo, 0), n - 2), min(max(hi, 0), n - 2)

    def top(self, bi: int, bj: int) -> float:
        """A (bi, bj) blokk pontjaiban a `sample` legnagyobb lehetséges értéke (a kerekítés
        nélkül: a hívó tartalékot ad hozzá); nem véges rácsértéknél +∞ (finite_max)."""
        got = self._top.get((bi, bj))
        if got is None:
            g = self.grid
            i0, i1 = self._span(bi, g.x0, g.nx)
            j0, j1 = self._span(bj, g.y0, g.ny)
            z, nx = g.z, g.nx
            got = self._top[(bi, bj)] = finite_max(
                v for j in range(j0, j1 + 2) for v in z[j * nx + i0:j * nx + i1 + 2])
        return got


def _sliding(values: list[float], r: int, pick: Callable[..., float]) -> list[float]:
    """1D csúszóablakos minimum/maximum (a szélen rövidebb ablakkal)."""
    n = len(values)
    return [pick(values[max(0, k - r):min(n, k + r + 1)]) for k in range(n)]


UNDERWATER_FLOOR_M = 30.0  # a talajszűrő a meder mélységét ennyinél vágja (ground_filter)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _filter2d(grid: "HeightGrid", z: list[float], r: int,
              pick: Callable[..., float]) -> list[float]:
    """Szétválasztható négyzetes ablakú min/max szűrő (előbb soronként, aztán oszloponként)."""
    nx, ny = grid.nx, grid.ny
    rows = [v for j in range(ny) for v in _sliding(z[j * nx:(j + 1) * nx], r, pick)]
    out = [0.0] * len(rows)
    for i in range(nx):
        for j, v in enumerate(_sliding(rows[i::nx], r, pick)):
            out[j * nx + i] = v
    return out


def ground_filter(grid: "HeightGrid", radius_m: float, water: float) -> "HeightGrid":
    """A felszínmodell (DSM) épületpúpjainak eltávolítása morfológiai nyitással (minimum, majd
    maximum szűrő `radius_m` sugarú négyzetes ablakkal): ami ennél keskenyebb, és kiemelkedik
    (a felhőkarcolók), eltűnik; a dombhát és a part megmarad. A víz alatti cellák nem változnak,
    és a szárazföld nem süllyedhet a vízszint alá (a part nem úszik el). Sydney (2026-11-07):
    a Terrarium-csempe a CBD-ben a tornyokat 50–100 m-es „hegyekként” adta vissza, 1788-ban
    is."""
    r = max(1, round(radius_m / grid.step))
    opened = _filter2d(grid, _filter2d(grid, grid.z, r, min), r, max)
    for _ in range(2):  # a nyitás négyzetes teraszait két dobozátlag lágyítja (~Gauss)
        opened = _filter2d(grid, opened, r, _mean)
    # a víz alatt a mélység legfeljebb UNDERWATER_FLOOR_M: a Terrarium-csempe a kikötőben
    # -1900 m-es adathibákat is ad, ezek a vízen sötét foltként látszottak (Sydney, 2026-11-08)
    z = [max(v, water - UNDERWATER_FLOOR_M) if v <= water else max(min(v, o), water + 0.5)
         for v, o in zip(grid.z, opened, strict=True)]
    return HeightGrid(x0=grid.x0, y0=grid.y0, step=grid.step, nx=grid.nx, ny=grid.ny, z=z)


# k9 (#509): a mai mesterséges tavak (a konfig `dated_water`-e) gátjai a domborzatban is benne
# vannak (Terrarium: a halastó feneke sík, 104,6 / 105,1 m, a gát 2–4 m-rel fölötte, egy rácslépés
# széles). A probe-k9d 1314-es kockáján a tó színe már nem látszott, a gátak domborzati
# árnyékolása igen (körvonalak). A tó és DATED_FILL_BUFFER_M sávja a környezetéből simítva
# kitöltődik (Laplace-kitöltés a sáv szélének magasságaival), a tó a mai korban a vízrétegen át
# színként látszik.
DATED_FILL_BUFFER_M = 45.0
DATED_FILL_PASSES = 300


def fill_areas(grid: "HeightGrid", rings: list[list[tuple[float, float]]],
               buffer_m: float = DATED_FILL_BUFFER_M,
               passes: int = DATED_FILL_PASSES) -> tuple["HeightGrid", int]:
    """A `rings` gyűrűin belüli és tőlük `buffer_m`-en belüli rácspontok magassága a környezetből
    simítva (a szomszédok átlaga ismételve, a sávon kívüli pontok rögzítettek; a kezdőérték a
    sáv szélének átlaga). Vissza: (új rács, a kitöltött pontok száma)."""
    nx, ny, step = grid.nx, grid.ny, grid.step
    inside: set[int] = set()
    for ring in rings:
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        i0 = max(0, math.floor((min(xs) - buffer_m - grid.x0) / step))
        i1 = min(nx - 1, math.ceil((max(xs) + buffer_m - grid.x0) / step))
        j0 = max(0, math.floor((min(ys) - buffer_m - grid.y0) / step))
        j1 = min(ny - 1, math.ceil((max(ys) + buffer_m - grid.y0) / step))
        for j in range(j0, j1 + 1):
            for i in range(i0, i1 + 1):
                pt = (grid.x0 + i * step, grid.y0 + j * step)
                if point_in_ring(pt, ring) or distance_to_ring(pt, ring) <= buffer_m:
                    inside.add(j * nx + i)
    if not inside:
        return grid, 0
    z = list(grid.z)
    cells = sorted(k for k in inside if 0 < k % nx < nx - 1 and 0 < k // nx < ny - 1)
    edge = [z[n] for k in cells for n in (k - 1, k + 1, k - nx, k + nx) if n not in inside]
    start = sum(edge) / len(edge) if edge else 0.0
    for k in cells:
        z[k] = start
    for _ in range(passes):
        for k in cells:
            z[k] = (z[k - 1] + z[k + 1] + z[k - nx] + z[k + nx]) / 4.0
    return HeightGrid(x0=grid.x0, y0=grid.y0, step=step, nx=nx, ny=ny, z=z), len(cells)


SKY_DIRECTIONS = 8


def sky_view(grid: HeightGrid, *, radius: float,
             directions: int = SKY_DIRECTIONS) -> list[float]:
    """Égboltláthatóság (sky-view factor, Kennelly–Stewart) a rács minden pontjában,
    0..1: `directions` irányban a `radius` méteren belüli legmagasabb horizontszög h,
    SVF = 1 − átlag(sin h). Völgyben, lejtő alján kisebb (kevesebb szórt fény), gerincen
    és síkon 1. Sorfolytonos, mint a `z`."""
    steps = max(1, int(radius // grid.step))
    dirs = [(math.cos(2 * math.pi * k / directions), math.sin(2 * math.pi * k / directions))
            for k in range(directions)]
    out = []
    for j in range(grid.ny):
        for i in range(grid.nx):
            z0 = grid.at(i, j)
            total = 0.0
            for dx, dy in dirs:
                best = 0.0  # a horizont tangense (≥ 0: a sík horizont)
                for s in range(1, steps + 1):
                    ii, jj = round(i + dx * s), round(j + dy * s)
                    if not (0 <= ii < grid.nx and 0 <= jj < grid.ny):
                        break
                    dist = math.hypot(ii - i, jj - j) * grid.step  # a valódi vízszintes táv
                    if dist == 0 or dist > radius:
                        continue
                    best = max(best, (grid.at(ii, jj) - z0) / dist)
                total += best / math.sqrt(1 + best * best)  # sin(atan(t))
            out.append(1.0 - total / directions)
    return out


SLOPE_MIN_M = 0.5  # ennél kisebb terepkülönbség az alaprajzon belül nem számít


SEAT_STEP_M = 5.0  # ilyen sűrűn nézi a terepháló magasságát az alaprajz élein és belsejében


def footprint_samples(ring: list[tuple[float, float]], grid: "HeightGrid | None" = None,
                      step: float = SEAT_STEP_M) -> list[tuple[float, float]]:
    """Az alaprajz csúcsai, az élek `step`-enként és a belseje `step`-es rácson; `grid`
    megadásával a terepháló minden csúcsa az alaprajzon belül, és ahol az élek a háló
    rácsvonalait vagy (bármelyik) átlóit metszik. A háromszögelt háló az alaprajzon e pontok
    valamelyikében a legmagasabb: itt méri a seat_buildings (k20: a sarkok közt a háló
    magasabb lehet; Codex k20 #5: egy belső csúcs csúcsa a rácsmintán át is kimaradt)."""
    from .geo import point_in_ring

    pts = []
    edges = list(zip(ring, ring[1:] + ring[:1], strict=True))
    for (ax, ay), (bx, by) in edges:
        n = max(1, math.ceil(math.dist((ax, ay), (bx, by)) / step))
        pts += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(n)]
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    x, y0 = min(xs) + step / 2, min(ys) + step / 2
    while x < max(xs):
        y = y0
        while y < max(ys):
            if point_in_ring((x, y), ring):
                pts.append((x, y))
            y += step
        x += step
    if grid is None:
        return pts

    def cell(px: float, py: float) -> tuple[float, float]:
        return (px - grid.x0) / grid.step, (py - grid.y0) / grid.step
    for i in range(max(0, math.floor(cell(min(xs), 0)[0])),
                   min(grid.nx - 1, math.ceil(cell(max(xs), 0)[0])) + 1):
        for j in range(max(0, math.floor(cell(0, min(ys))[1])),
                       min(grid.ny - 1, math.ceil(cell(0, max(ys))[1])) + 1):
            gp = (grid.x0 + i * grid.step, grid.y0 + j * grid.step)
            if point_in_ring(gp, ring):
                pts.append(gp)
    for a, b in edges:  # az él metszései a rácsvonalakkal és az átlókkal
        (fa, ga), (fb, gb) = cell(*a), cell(*b)
        for va, vb in ((fa, fb), (ga, gb), (fa - ga, fb - gb), (fa + ga, fb + gb)):
            if va == vb:
                continue
            for k in range(math.ceil(min(va, vb)), math.floor(max(va, vb)) + 1):
                t = (k - va) / (vb - va)
                pts.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return pts


def seat_buildings(buildings: list[dict], grid: "HeightGrid", water: float,
                   factor: float, *, cache=None) -> list[dict]:
    """Az épületek a (túlhangsúlyozott) terepre ültetve, ahogy a Blender is látja: az alj a
    vízszint körül túlhangsúlyozva; lejtőn a falmagasság a telek legmagasabb pontjától
    számít (az alsó oldalon lábazat). 8. kör, a tulajdonos: „az egyik templom félig földben
    van” – a Preobrazsenszka alaprajzán belül a terep 9 m-t emelkedett, a felső oldala félig
    a föld alatt volt. k20 (a tulajdonos: „a templom és a házak is félig a földben vannak”): a
    legmagasabb pont a terepháló bármelyik háromszögelése szerint (HeightGrid.sample_bounds), az
    alaprajz élein és belsejében is (footprint_samples), az alj a háló alatt. A build_scene és
    a render előtti ellenőrzés is ezt használja.

    #446: `cache=True` (vagy egy könyvtár) mellett a házankénti eredmény verziózott lemezcache-ből
    jön (citylapse.seat_cache; a prepare, a plan_check és a build_scene is így hívja); a kimenet
    bitre ugyanaz, mint cache nélkül."""
    if any("slope_top" in b for b in buildings):  # #446: az ültetett ház nem nagyítható újra
        raise ValueError("már ültetett ház (slope_top) került a seat_buildings bemenetébe: az "
                         "eredeti (scene.json) talpmagasság kell, különben kétszer nagyítana")
    root = _seat_cache_root(cache)
    if root is None:
        return [_seated(b, *_seat_one(b, grid, water, factor)) for b in buildings]
    from . import seat_cache

    key = seat_cache.grid_key(grid, water, factor, step=SEAT_STEP_M, algo=_seat_algo())
    path = seat_cache.path_for(root, key)
    entries = seat_cache.load(path, key) or {}  # sérült, más kulcsú: teljes újraszámolás
    out, new = [], {}
    for b in buildings:
        bk = seat_cache.building_key(b)
        if (hit := entries.get(bk)) is None:
            hit = entries[bk] = new[bk] = _seat_one(b, grid, water, factor)
        out.append(_seated(b, *hit))
    if new:  # a zár alatt újraolvasva és összefésülve (párhuzamos bővítés, Codex review P3)
        seat_cache.merge_save(path, key, new)
    return out


def _seat_one(b: dict, grid: "HeightGrid", water: float, factor: float) -> tuple[float, float]:
    """Egy ház (ültetett talp, a lejtő esése) az eredeti talpmagasságból és a lábnyomból: ez a
    terepre ültetés teljes számítása, a lemezcache ezt a két számot őrzi (seat_cache)."""
    ring = [tuple(p) for p in b["footprint"]]
    bounds = [grid.sample_bounds(x, y) for x, y in footprint_samples(ring, grid)]
    base = min(exaggerate(b["base_z"], water, factor), min(lo for lo, _hi in bounds))
    return base, max(hi for _lo, hi in bounds) - base


def _seated(b: dict, base: float, drop: float) -> dict:
    """Az ültetett ház: új szótár, a bemenet nem változik."""
    # slope_top: a lejtő felső pontja a talp fölött – a SLOPE_MIN_M alatti különbség sem
    # lábazat, de a kinövő ház fedele ehhez mér (timeline.lid_shown; Fowler/Google k24 #2:
    # a lábazathoz mérve 961 háznál 1 m-nél alacsonyabb fallal látszott a tető)
    return {**b, "base_z": base, "slope_top": drop,
            **({"height": b["height"] + drop, "plinth": drop} if drop > SLOPE_MIN_M else {})}


_SEAT_ALGO: str | None = None


def seat_dependencies() -> tuple:
    """Az ültetés minden számoló függvénye (a _seat_one-ból hívottak, tranzitívan): ezek
    forrása kerül a cache kulcsába. A tests/test_seat_cache.py AST-bejárással ellenőrzi, hogy
    a lista teljes (Codex #446 review P3: a HeightGrid.at kimaradt)."""
    from .geo import point_in_ring

    return (_seat_one, exaggerate, footprint_samples, point_in_ring, HeightGrid.sample_bounds,
            HeightGrid.at)


def _seat_algo() -> str:
    """Az ültetés algoritmusának kivonata a cache kulcsához (a forrásból, egyszer számolva)."""
    global _SEAT_ALGO
    if _SEAT_ALGO is None:
        from . import seat_cache

        _SEAT_ALGO = seat_cache.source_digest(*seat_dependencies())
    return _SEAT_ALGO


def _seat_cache_root(cache):
    """A `cache` paraméter: None/False – nincs cache; True – az alapkönyvtár (seat_cache.cache_dir,
    CITYLAPSE_SEAT_CACHE=0-val kikapcsolva); útvonal – az a könyvtár."""
    if cache is None or cache is False:
        return None
    if cache is True:
        from .seat_cache import cache_dir

        return cache_dir()
    from pathlib import Path

    return Path(cache)
