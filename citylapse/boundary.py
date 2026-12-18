"""A városhatár (Sydney k4, rendező 2026-11-13: „a városhatárt jelző sárga vonal jöhet”): a beépült
terület simított körvonala a talajon, amely az évekkel együtt tágul (a Mapnificent Sydney-filmje és
a Latos Charts sárga határvonala nyomán). Szfv k16 (#553): ugyanebből a mezőből a városon kívüli
táj tompítása is (`dim`; a vonal `line: false`-szal kikapcsolható).

A vonal nem kockánként számolt geometria, hanem egy statikus **érkezési idő mező** szintvonala:
minden cellának van egy éve (`F`), amikor a határon belülre kerül, és az adott év (`Y`) határa az
`F = Y` szintvonal. Ebből ingyen jön, hogy

- a határ **nem zsugorodik**: az `{F ≤ Y}` halmaz `Y`-ban monoton bővül, bármilyen `F`-re;
- **időben sima**: `F` folytonos (a pufferelés a beépült cellák köré `grow_m_per_year`
  sebességgel nő, a simítás a lépcsőket tompítja), így a szintvonal kockáról kockára csak
  keveset mozdul;
- a Blender egyetlen textúrából, shaderben rajzolja (`blender/scenekit/boundary.py`): a vonal
  ott van, ahol `|F − Y| / |∇F|` (méterben a szintvonaltól) a vonal félszélessége alatt van.

A mező a meglévő beépülés-idősorból jön (nem új kézi adatból): a közeli házak (`scene.json`
`buildings[].year`) és a távoli dobozok (`far.bin`, `metro.MetroYearModel` évei) helye és éve.

A lépések (`cell_m` rácson, sor 0 az északi szél, mint a `Raster`):

1. **beépülés**: a cellában álló legkorábbi ház éve (`t0`);
2. **szigetszűrés**: a cella csak akkor számít, ha a `NEIGHBOUR_RADIUS` sugarú szomszédságában
   legalább `min_cells` beépült cella van – az éve a `min_cells`-edik legkorábbi év (egy magányos
   tanya nem kap saját karikát);
3. **puffer**: a beépült cellák köré `reach_m` sugárban, `grow_m_per_year` sebességgel (a
   keskeny rések és a kis parkok bezárulnak, a határ lekerekedik);
3a. **zárás** (`close_m`, 2026-11-17): a `2 · close_m`-nél keskenyebb rések bezárulnak, a
   közeli külvárosok egy foltba kerülnek;
3b. **kis szigetek**: vagy a régi szabály (`delay_small_islands`: minden `min_area_km2` fölötti
   darab saját határt kap), vagy `main_only` mellett csak a városmaghoz kötött rész
   (`connect_main`: egy folt, egy körvonal; a külváros a bekötésekor `reveal_m_per_year`-rel nő
   be) – rendező 2026-11-17: „nem körbeöleli a várost, hanem ilyen buborékok vannak”;
4. **lyukkitöltés**: a körbezárt terület (`widest_path`: a cella addig kint van, amíg van út a
   rács széléig a határon kívül) a bezáródás évében belülre kerül – nincs belső karika;
5. **simítás**: `smooth` menet 3×3-as átlag;
6. a shader segédcsatornái: a mező meredeksége (`|∇F|`, évben méterenként; a sík részen nincs
   vonal), a **zsák bezáródása** (a körbezárt rész széle a bezáródás előtt `pocket_fade_years`
   alatt halványul el, nem egy kockán tűnik el) és a **part** (a víz mellett nincs vonal: a
   város és a tenger határa nem városhatár).

Csak a standard könyvtár (a többi `citylapse`-modullal együtt Blenderben is futhat).
"""

import heapq
import math
import struct
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .png import PNG_SIGNATURE, _chunk

INF = math.inf
NEIGHBOUR_RADIUS = 2  # a szigetszűrés szomszédsága: (2·2 + 1)² = 25 cella
FLAT_GRADIENT = 1e-5  # év/m: ennél laposabb mezőn (körbezárt sík rész) nincs vonal
# a textúra kódolása: az év (BASE_YEAR … BASE_YEAR + YEAR_SPAN) és a meredekség (0 … GRAD_MAX
# év/m) 16 biten; a „soha” érték a skála teteje. Ha a mező évei (a legkorábbi ház, a „soha” év)
# kilógnak, a skála mezőnként tágul (`year_scale`, a meta `base_year`/`year_span`-je viszi a
# shaderhez; k4 review, Codex P2-6: az 1700 előtti város minden éve 1700-ra vágódott)
BASE_YEAR, YEAR_SPAN = 1700.0, 400.0
YEAR_SCALE_STEP = 100.0  # a tágított skála határai erre kerekednek
GRAD_MAX = 0.25


@dataclass(frozen=True)
class BoundaryParams:
    """A konfig `city_boundary` blokkja (config.validate_city_boundary ellenőrzi)."""

    cell_m: float = 150.0
    min_cells: int = 3
    min_area_km2: float = 2.0  # ennél kisebb önálló darab még nem kap határt
    reveal_m_per_year: float = 600.0  # … a küszöböt elérő darab ilyen gyorsan nő ki
    reach_m: float = 450.0
    grow_m_per_year: float = 150.0
    smooth: int = 2
    pocket_fade_years: float = 3.0
    coast_m: tuple[float, float] = (150.0, 450.0)  # a víztől ennyi méteren belül nincs / teljes
    never_year: float = 2060.0  # a sosem beépülő cella éve (a film vége után)
    # Sydney k4 (rendező 2026-11-17: „nem körbeöleli a várost, hanem ilyen buborékok vannak”):
    # morfológiai zárás ennyi méteres sugárral (0: nincs) …
    close_m: float = 0.0
    # … és csak a városmaghoz kapcsolt rész kap határt (connect_main; False: a régi szigetek)
    main_only: bool = False

    @classmethod
    def from_config(cls, spec: dict) -> "BoundaryParams":
        kw = {k: spec[k] for k in ("cell_m", "min_cells", "min_area_km2", "reveal_m_per_year",
                                   "reach_m", "grow_m_per_year", "smooth", "pocket_fade_years",
                                   "never_year", "close_m", "main_only") if k in spec}
        if "coast_m" in spec:
            kw["coast_m"] = tuple(spec["coast_m"])
        return cls(**kw)


@dataclass
class Grid:
    """`nx` × `ny` cellás rács a `extent`-en (x0, y0, x1, y1; sor 0 az északi szél)."""

    extent: tuple[float, float, float, float]
    cell: float
    nx: int
    ny: int

    @classmethod
    def over(cls, extent: tuple[float, float, float, float], cell: float) -> "Grid":
        """A rács az `extent` nyugati és északi széléhez igazítva; a kelet és dél felé a teljes
        cellákig tágul, hogy a meta `extent`-je (a shader erre feszíti a textúrát) pontosan
        nx·cell × ny·cell legyen (k4 review, Codex P2-5: a nem osztható terület a textúrát
        a házakhoz képest legfeljebb egy cellával elcsúsztatta)."""
        x0, y0, x1, y1 = extent
        nx, ny = max(2, math.ceil((x1 - x0) / cell)), max(2, math.ceil((y1 - y0) / cell))
        return cls((x0, y1 - ny * cell, x0 + nx * cell, y1), cell, nx, ny)

    def index(self, x: float, y: float) -> int | None:
        x0, _, _, y1 = self.extent
        i, j = math.floor((x - x0) / self.cell), math.floor((y1 - y) / self.cell)
        if 0 <= i < self.nx and 0 <= j < self.ny:
            return j * self.nx + i
        return None

    def centre(self, k: int) -> tuple[float, float]:
        x0, _, _, y1 = self.extent
        j, i = divmod(k, self.nx)
        return x0 + (i + 0.5) * self.cell, y1 - (j + 0.5) * self.cell

    @property
    def size(self) -> int:
        return self.nx * self.ny


def built_years(grid: Grid, points: Iterable[tuple[float, float, float]]) -> list[float]:
    """1. A cella legkorábbi házának éve (INF: üres). `points`: (x, y, év)."""
    t0 = [INF] * grid.size
    for x, y, year in points:
        if (k := grid.index(x, y)) is not None and year < t0[k]:
            t0[k] = year
    return t0


def drop_islands(grid: Grid, t0: list[float], min_cells: int,
                 radius: int = NEIGHBOUR_RADIUS) -> list[float]:
    """2. A cella éve a szomszédsága `min_cells`-edik legkorábbi éve (legalább a sajátja);
    ennél kevesebb beépült szomszéddal INF. A magányos ház és a kis szórvány így kimarad,
    a sűrűsödő negyed pedig akkor kerül be, amikor már összefüggő."""
    nx, ny = grid.nx, grid.ny
    out = [INF] * grid.size
    for k, own in enumerate(t0):
        if own == INF:
            continue
        j, i = divmod(k, nx)
        near = [t0[jj * nx + ii]
                for jj in range(max(0, j - radius), min(ny, j + radius + 1))
                for ii in range(max(0, i - radius), min(nx, i + radius + 1))
                if t0[jj * nx + ii] != INF]
        if len(near) >= min_cells:
            near.sort()
            out[k] = max(own, near[min_cells - 1])
    return out


def buffer_years(grid: Grid, t1: list[float], reach_m: float, speed: float) -> list[float]:
    """3. Puffer: a cella éve a `reach_m`-en belüli beépült cellák `év + távolság / speed`
    értékeinek minimuma (a határ a beépült terület körül `speed` m/év sebességgel ér ki)."""
    nx, ny, c = grid.nx, grid.ny, grid.cell
    r = int(reach_m // c)
    offsets = [(di, dj, math.hypot(di, dj) * c / speed)
               for dj in range(-r, r + 1) for di in range(-r, r + 1)
               if math.hypot(di, dj) * c <= reach_m]
    out = list(t1)
    for k, year in enumerate(t1):
        if year == INF:
            continue
        j, i = divmod(k, nx)
        for di, dj, lag in offsets:
            ii, jj = i + di, j + dj
            if 0 <= ii < nx and 0 <= jj < ny:
                n = jj * nx + ii
                if year + lag < out[n]:
                    out[n] = year + lag
    return out


def _window(f: list[float], nx: int, ny: int, op, cross: bool) -> list[float]:
    """Egy 3×3-as (`cross`: 4-szomszédos kereszt) min/max szűrő menet (`op` = min | max)."""
    if cross:
        out = []
        for j in range(ny):
            for i in range(nx):
                k = j * nx + i
                out.append(op(f[k], f[k - 1] if i else f[k], f[k + 1] if i < nx - 1 else f[k],
                              f[k - nx] if j else f[k], f[k + nx] if j < ny - 1 else f[k]))
        return out
    rows = []
    for j in range(ny):  # vízszintes, majd függőleges menet (a négyzet szétválasztható)
        row = f[j * nx:(j + 1) * nx]
        rows.extend(op(row[max(i - 1, 0)], row[i], row[min(i + 1, nx - 1)]) for i in range(nx))
    return [op(rows[max(j - 1, 0) * nx + i], rows[j * nx + i], rows[min(j + 1, ny - 1) * nx + i])
            for j in range(ny) for i in range(nx)]


def close_years(grid: Grid, t: list[float], radius_m: float) -> list[float]:
    """3a. Morfológiai zárás (Sydney k4, 2026-11-17): minden év határán belüli halmaz
    (`{t ≤ Y}`) `radius_m` sugarú nyolcszöggel tágítva, majd ugyanannyival szűkítve. A
    `2 · radius_m`-nél keskenyebb rések, öblök és a közeli külvárosok közti sávok bezárulnak, a
    körvonal a beépült terület külső szélén marad (a szűkítés visszahúzza). Szürkeárnyalatos
    min-, majd max-szűrő a mezőn: a szintvonalanként vett zárással azonos, így a határ továbbra
    sem zsugorodik (`{t ≤ Y}` monoton), és a mező sehol sem nő (a zárás bővít). A nyolcszög a
    3×3-as négyzet és a kereszt váltakozó menetei (`radius_m / cell_m` menet)."""
    passes = round(radius_m / grid.cell)
    if passes <= 0:
        return list(t)
    f = list(t)
    for op in (min, max):
        for n in range(passes):
            f = _window(f, grid.nx, grid.ny, op, cross=n % 2 == 1)
    return [min(a, b) for a, b in zip(f, t, strict=True)]


def core_seed(grid: Grid, t: list[float], min_cells: int, never: float) -> int | None:
    """A városmag: annak a darabnak a legkorábbi cellája, amelyik elsőként éri el a
    `min_cells` cellát (4-szomszédság, a cellák `t` szerinti sorrendjében). Nem egyszerűen a
    legkorábbi cella: Sydneyben a Parramatta farmjai is 1788-asok, de a város a Cove."""
    nx = grid.nx
    parent = list(range(grid.size))
    area = [0] * grid.size
    first = list(range(grid.size))
    seen = [False] * grid.size

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    order = sorted((k for k in range(grid.size) if t[k] < never), key=t.__getitem__)
    for k in order:
        seen[k], area[k] = True, 1
        root = k
        j, i = divmod(k, nx)
        for ii, jj in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
            if 0 <= ii < nx and 0 <= jj < grid.ny and seen[jj * nx + ii]:
                other = find(jj * nx + ii)
                if other != root:
                    big, small = (root, other) if area[root] >= area[other] else (other, root)
                    parent[small] = big
                    area[big] += area[small]
                    if t[first[small]] < t[first[big]]:
                        first[big] = first[small]
                    root = big
        if area[root] >= min_cells:
            return first[root]
    return order[0] if order else None


def connect_main(grid: Grid, t: list[float], speed: float, never: float,
                 min_cells: int = 1) -> list[float]:
    """3b'. Csak a városmag (`core_seed`) összefüggő része kap határt (Sydney k4, 2026-11-17,
    `main_only`): a cella éve `max(t, a szomszédja éve + cella / speed)`, a magból induló
    Dijkstra-terjedéssel (4-szomszédság). Így minden év határán belüli terület egyetlen
    összefüggő folt; a külön álló külváros akkor kerül be, amikor a fő folt eléri, és az
    érintkezéstől `speed` m/év sebességgel nő ki (nem egy kockán ugrik be). A sosem beépülő
    cella (`never`) kint marad."""
    nx, ny = grid.nx, grid.ny
    out = [never] * grid.size
    seed = core_seed(grid, t, min_cells, never)
    if seed is None:
        return out
    out[seed] = t[seed]
    lag = grid.cell / speed
    heap = [(t[seed], seed)]
    while heap:
        v, k = heapq.heappop(heap)
        if v > out[k]:
            continue
        j, i = divmod(k, nx)
        for ii, jj in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
            if 0 <= ii < nx and 0 <= jj < ny:
                n = jj * nx + ii
                if t[n] >= never:
                    continue
                cand = max(t[n], v + lag)
                if cand < out[n]:
                    out[n] = cand
                    heapq.heappush(heap, (cand, n))
    return out


WAVE_SPAN = 3.0


def delay_small_islands(grid: Grid, t: list[float], min_cells: int, never: float,
                        speed: float) -> list[float]:
    """3b. Kis szigetek: a határon belüli rész (`{t ≤ Y}`) minden összefüggő darabja csak
    akkor látszik, amikor legalább `min_cells` cellás. A darab ekkor (`Y*`) a legkorábbi
    cellájából nő ki `speed` m/év sebességgel (`t' = max(t, Y* + távolság / speed)`), nem
    egy kockán ugrik be. Ha a kis darab egy már látszó darabbal olvad össze (`Y`), a cellái
    legkorábban `Y`-kor kerülnek be. Szomszédság: 4-es (mint a lyukkitöltésnél)."""
    nx = grid.nx
    out = list(t)
    parent = list(range(grid.size))
    area = [0] * grid.size
    shown: dict[int, bool] = {}
    members: dict[int, list[int]] = {}
    # a látszó darab kinövései: (mag x, y, kezdet, sugár); a hullám sugarán belül, a vége előtt
    # csatlakozó cella is a hullámmal jön (különben a küszöb után azonnal belépő szomszédai egy
    # kockán ugranának be)
    waves: dict[int, list[tuple[float, float, float, float]]] = {}
    seen = [False] * grid.size

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def reveal(cells: list[int], year: float, seed: int) -> tuple[float, float, float, float]:
        sx, sy = grid.centre(seed)
        reach = 0.0
        for c in cells:
            cx, cy = grid.centre(c)
            d = math.hypot(cx - sx, cy - sy)
            reach = max(reach, d)
            out[c] = max(out[c], year + d / speed)
        # a hullám a küszöbméretű darab sugarának WAVE_SPAN-szereséig visz (a küszöb után
        # azonnal csatlakozó cellák is vele jönnek, de a távoli városrészeket nem késlelteti)
        return sx, sy, year, max(reach, WAVE_SPAN * math.sqrt(min_cells) * grid.cell)

    def ride(c: int, ws: list[tuple[float, float, float, float]]) -> None:
        cx, cy = grid.centre(c)
        for sx, sy, start, reach in ws:
            d = math.hypot(cx - sx, cy - sy)
            if d <= reach:
                out[c] = max(out[c], start + d / speed)

    order = sorted((k for k in range(grid.size) if t[k] < never), key=t.__getitem__)
    for k in order:
        year = t[k]
        seen[k] = True
        area[k], shown[k], members[k] = 1, False, [k]
        root = k
        j, i = divmod(k, nx)
        for ii, jj in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
            if not (0 <= ii < nx and 0 <= jj < grid.ny) or not seen[jj * nx + ii]:
                continue
            other = find(jj * nx + ii)
            if other == root:
                continue
            a_shown, b_shown = shown[root], shown[other]
            if a_shown != b_shown:  # a kis darab a látszóba olvad: az érintkezéstől nő ki
                small = root if not a_shown else other
                reveal(members.pop(small), year, k)  # (kicsi: a hulláma nem kell tovább)
            big, small = (root, other) if area[root] >= area[other] else (other, root)
            parent[small] = big
            area[big] += area[small]
            shown[big] = a_shown or b_shown
            # a már lefutott hullám (kezdet + sugár / sebesség < most) elhagyható
            waves[big] = [w for w in (*waves.pop(big, []), *waves.pop(small, []))
                          if w[2] + w[3] / speed > year]
            if not shown[big]:
                members[big] = members.pop(big, []) + members.pop(small, [])
            else:
                members.pop(big, None)
                members.pop(small, None)
            root = big
        if not shown[root] and area[root] >= min_cells:
            cells = members.pop(root)
            waves[root] = [reveal(cells, year, min(cells, key=t.__getitem__))]
            shown[root] = True
        elif shown[root] and (ws := waves.get(root)):
            ws[:] = [w for w in ws if w[2] + w[3] / speed > year]  # a lefutottak kimaradnak
            ride(k, ws)
    for cells in members.values():  # sosem érte el a küszöböt: nincs határa
        for c in cells:
            out[c] = never
    return out


def widest_path(grid: Grid, t: list[float]) -> list[float]:
    """4. Lyukkitöltés: a cella éve a „legszélesebb út” értéke a rács széléig – a legnagyobb
    olyan év, ameddig a cellából van 4-szomszédos út a szélig, amelynek minden cellája még a
    határon kívül van. A cella akkor kerül belülre, amikor az utolsó kijárat is bezárul
    (körbezárt park, öböl, tó: a bezáródás évében). Mindig ≤ `t`."""
    nx, ny = grid.nx, grid.ny
    w = [-INF] * grid.size
    heap: list[tuple[float, int]] = []
    for k in range(grid.size):
        j, i = divmod(k, nx)
        if i in (0, nx - 1) or j in (0, ny - 1):
            w[k] = t[k]
            heap.append((-t[k], k))
    heapq.heapify(heap)
    while heap:
        neg, k = heapq.heappop(heap)
        cur = -neg
        if cur < w[k]:
            continue
        j, i = divmod(k, nx)
        for ii, jj in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
            if 0 <= ii < nx and 0 <= jj < ny:
                n = jj * nx + ii
                cand = min(cur, t[n])
                if cand > w[n]:
                    w[n] = cand
                    heapq.heappush(heap, (-cand, n))
    return w


def box_blur(grid: Grid, f: list[float], passes: int) -> list[float]:
    """5. `passes` menet 3×3-as átlag (a szélen a meglévő szomszédokkal)."""
    nx, ny = grid.nx, grid.ny
    for _ in range(passes):
        rows = []
        for j in range(ny):  # vízszintes
            row = f[j * nx:(j + 1) * nx]
            rows.extend((row[max(i - 1, 0)] + row[i] + row[min(i + 1, nx - 1)]) / 3
                        for i in range(nx))
        f = [(rows[max(j - 1, 0) * nx + i] + rows[j * nx + i]
              + rows[min(j + 1, ny - 1) * nx + i]) / 3
             for j in range(ny) for i in range(nx)]
    return f


def gradient(grid: Grid, f: list[float]) -> list[float]:
    """A mező meredeksége (év/m), középdifferenciával."""
    nx, ny, c = grid.nx, grid.ny, grid.cell
    out = [0.0] * grid.size
    for j in range(ny):
        for i in range(nx):
            gx = (f[j * nx + min(i + 1, nx - 1)] - f[j * nx + max(i - 1, 0)]) / (
                (min(i + 1, nx - 1) - max(i - 1, 0)) * c)
            gy = (f[min(j + 1, ny - 1) * nx + i] - f[max(j - 1, 0) * nx + i]) / (
                (min(j + 1, ny - 1) - max(j - 1, 0)) * c)
            out[j * nx + i] = math.hypot(gx, gy)
    return out


def pocket_close(grid: Grid, t: list[float], w: list[float], f: list[float], radius_m: float,
                 never: float) -> list[float]:
    """A közeli, még nyitott zsák bezáródásának éve cellánként. Zsák az a cella, amely előbb
    zárul körbe, mint hogy beépülne (`w < t`); a `p` cellán a vonal akkor halad át, amikor az
    év `f[p]`, ezért a `radius_m`-en belüli zsákcellák közül csak az akkor még nyitottak
    (`w > f[p]`) számítanak, és ezek közül a legkorábban bezáródó. Zsák nélkül `never`. A zsák
    szélén futó vonal így a bezáródás előtt elhalványul (nem egy kockán tűnik el), a régen
    bezárult zsák pedig nem halványítja a mellette később elhaladó vonalat."""
    nx, ny = grid.nx, grid.ny
    r = max(1, math.ceil(radius_m / grid.cell))
    offsets = [(di, dj) for dj in range(-r, r + 1) for di in range(-r, r + 1)
               if di * di + dj * dj <= r * r]
    out = [never] * grid.size
    for q, (wq, tq) in enumerate(zip(w, t, strict=True)):
        if not (wq < tq - 1e-6 and wq < never):
            continue
        j, i = divmod(q, nx)
        for di, dj in offsets:
            ii, jj = i + di, j + dj
            if 0 <= ii < nx and 0 <= jj < ny:
                p = jj * nx + ii
                if f[p] < wq < out[p]:
                    out[p] = wq
    return out


def water_cells(grid: Grid, is_water: Callable[[float, float], bool]) -> list[bool]:
    """A cella víz-e (a középpontja és a négy negyedpontja közül legalább három)."""
    q = grid.cell / 4
    out = []
    for k in range(grid.size):
        x, y = grid.centre(k)
        hits = sum(is_water(x + dx, y + dy)
                   for dx, dy in ((0, 0), (-q, -q), (q, -q), (-q, q), (q, q)))
        out.append(hits >= 3)
    return out


def distance_to(grid: Grid, mask: list[bool]) -> list[float]:
    """Két menetes (chamfer 3-4) távolság a legközelebbi igaz cellától, méterben (INF: nincs)."""
    nx, ny = grid.nx, grid.ny
    big = 10 ** 9
    d = [0 if m else big for m in mask]
    for j in range(ny):
        for i in range(nx):
            k = j * nx + i
            for ii, jj, w in ((i - 1, j, 3), (i - 1, j - 1, 4), (i, j - 1, 3), (i + 1, j - 1, 4)):
                if 0 <= ii < nx and 0 <= jj < ny and d[jj * nx + ii] + w < d[k]:
                    d[k] = d[jj * nx + ii] + w
    for j in range(ny - 1, -1, -1):
        for i in range(nx - 1, -1, -1):
            k = j * nx + i
            for ii, jj, w in ((i + 1, j, 3), (i + 1, j + 1, 4), (i, j + 1, 3), (i - 1, j + 1, 4)):
                if 0 <= ii < nx and 0 <= jj < ny and d[jj * nx + ii] + w < d[k]:
                    d[k] = d[jj * nx + ii] + w
    return [INF if v >= big else v / 3 * grid.cell for v in d]


def coast_factor(dist: list[float], coast_m: tuple[float, float]) -> list[float]:
    """0 a víz mellett (`coast_m[0]`-on belül), 1 `coast_m[1]`-től, közte lineárisan."""
    lo, hi = coast_m
    return [1.0 if d == INF else min(max((d - lo) / max(hi - lo, 1e-6), 0.0), 1.0)
            for d in dist]


@dataclass
class BoundaryField:
    """A kész mező: év (`year`), meredekség (`slope`, év/m), zsák-bezáródás (`pocket`) és
    part-tényező (`coast`) cellánként."""

    grid: Grid
    year: list[float]
    slope: list[float]
    pocket: list[float]
    coast: list[float]
    never: float
    base_year: float = BASE_YEAR  # a 16 bites évkódolás skálája (year_scale)
    year_span: float = YEAR_SPAN

    def inside(self, year: float) -> list[bool]:
        """Az adott év határán belüli cellák."""
        return [f <= year for f in self.year]

    def area_km2(self, year: float) -> float:
        return sum(f <= year for f in self.year) * self.grid.cell ** 2 / 1e6

    def line_cells(self, year: float) -> list[int]:
        """A határvonal cellái: belül vannak, és van kint lévő 4-szomszédjuk (a part menti
        vonal is, a part-tényező nélkül)."""
        nx, ny = self.grid.nx, self.grid.ny
        f = self.year
        out = []
        for k, v in enumerate(f):
            if v > year:
                continue
            j, i = divmod(k, nx)
            if any(0 <= ii < nx and 0 <= jj < ny and f[jj * nx + ii] > year
                   for ii, jj in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1))):
                out.append(k)
        return out

    def visible_line_cells(self, year: float) -> list[int]:
        """A ténylegesen rajzolt vonal cellái: a part mellett, a sík részen és a bezáródó zsák
        szélén (a shaderrel azonos feltételekkel) kimaradók nélkül."""
        return [k for k in self.line_cells(year)
                if self.coast[k] > 0.5 and self.slope[k] > FLAT_GRADIENT
                and self.pocket[k] > year]


def build_field(points: Iterable[tuple[float, float, float]],
                extent: tuple[float, float, float, float], params: BoundaryParams,
                is_water: Callable[[float, float], bool] | None = None) -> BoundaryField:
    """A mező a házak helyéből és évéből (`points`: x, y, év helyi méterben)."""
    grid = Grid.over(extent, params.cell_m)
    t0 = built_years(grid, points)
    t1 = drop_islands(grid, t0, params.min_cells)
    t = buffer_years(grid, t1, params.reach_m, params.grow_m_per_year)
    never = params.never_year
    t = [min(v, never) for v in t]
    if params.close_m > 0:
        t = close_years(grid, t, params.close_m)
    island_cells = max(1, round(params.min_area_km2 * 1e6 / grid.cell ** 2))
    if params.main_only:
        t = connect_main(grid, t, params.reveal_m_per_year, never, island_cells)
    else:
        t = delay_small_islands(grid, t, island_cells, never, params.reveal_m_per_year)
    w = widest_path(grid, t)
    f = box_blur(grid, w, params.smooth)
    if params.main_only:  # a simítás a keskeny nyakat elvághatja: a foltot újra a maghoz kötjük
        f = connect_main(grid, f, params.reveal_m_per_year, never, island_cells)
    pocket = pocket_close(grid, t, w, f, params.reach_m + 2 * params.cell_m, never)
    if is_water is not None:
        coast = coast_factor(distance_to(grid, water_cells(grid, is_water)), params.coast_m)
    else:
        coast = [1.0] * grid.size
    base, span = year_scale(t0, never)
    return BoundaryField(grid, f, gradient(grid, f), pocket, coast, never, base, span)


def year_scale(years: Iterable[float], never: float) -> tuple[float, float]:
    """Az évkódolás skálája (alap, terjedelem): az alapértelmezett BASE_YEAR … BASE_YEAR +
    YEAR_SPAN, ha a legkorábbi véges év és a „soha” év belefér; különben YEAR_SCALE_STEP-re
    kerekítve tágul. A „soha” év mindig a skálán belül marad (a shader ott nem rajzol)."""
    first = min((v for v in years if v < INF), default=BASE_YEAR)
    lo = min(BASE_YEAR, math.floor(first / YEAR_SCALE_STEP) * YEAR_SCALE_STEP)
    hi = max(BASE_YEAR + YEAR_SPAN, math.ceil(never / YEAR_SCALE_STEP) * YEAR_SCALE_STEP)
    return lo, hi - lo


def _u16(value: float, lo: float, span: float) -> int:
    return min(max(round((value - lo) / span * 65535), 0), 65535)


def encode_field(fld: BoundaryField) -> bytes:
    """16 bites RGBA PNG (sor 0 az északi szél): R az év, G a meredekség, B a zsák
    bezáródása (a mező `base_year` + `year_span` skáláján, GRAD_MAX-ig), A a part-tényező."""
    nx, ny = fld.grid.nx, fld.grid.ny
    rows = []
    for j in range(ny):
        vals = []
        for i in range(nx):
            k = j * nx + i
            vals += (_u16(fld.year[k], fld.base_year, fld.year_span),
                     _u16(fld.slope[k], 0.0, GRAD_MAX),
                     _u16(fld.pocket[k], fld.base_year, fld.year_span),
                     _u16(fld.coast[k], 0.0, 1.0))
        rows.append(b"\x00" + struct.pack(f">{len(vals)}H", *vals))
    header = struct.pack(">IIBBBBB", nx, ny, 16, 6, 0, 0, 0)
    return (PNG_SIGNATURE + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + _chunk(b"IEND", b""))


def decode_field(body: bytes, base: float = BASE_YEAR, span: float = YEAR_SPAN
                 ) -> tuple[int, int, list[tuple[float, float, float, float]]]:
    """Az `encode_field` fordítottja (plan_check, tesztek): (szélesség, magasság, cellánként
    (év, meredekség, zsák, part)); `base`/`span` a meta `base_year`/`year_span`-je."""
    from .png import decode_png16

    w, h, samples = decode_png16(body)
    out = []
    for k in range(w * h):
        r, g, b, a = samples[4 * k:4 * k + 4]
        out.append((base + r / 65535 * span, g / 65535 * GRAD_MAX,
                    base + b / 65535 * span, a / 65535))
    return w, h, out


def meta(fld: BoundaryField, spec: dict, file: str) -> dict:
    """A scene.json `meta.city_boundary`-je: a fájl, a rács, a kódolás és a rajz paraméterei
    (a Blender ebből építi a shadert)."""
    style = {k: spec[k] for k in DEFAULT_STYLE if k in spec}
    # a vonal alapból a mező első évétől (k4 review, Fowler P2-2: a régi 1790 Sydney alapítása volt)
    style.setdefault("from_year", first_year(fld))
    return {"file": file, "extent": [round(v, 1) for v in fld.grid.extent],
            "size": [fld.grid.nx, fld.grid.ny], "cell_m": fld.grid.cell,
            "base_year": fld.base_year, "year_span": fld.year_span, "grad_max": GRAD_MAX,
            "flat_gradient": FLAT_GRADIENT,
            "pocket_fade_years": spec.get("pocket_fade_years",
                                          BoundaryParams.pocket_fade_years),
            "never_year": fld.never, **{**DEFAULT_STYLE, **style}}


def first_year(fld: BoundaryField) -> float:
    """A mező legkorábbi éve (a határon belülre kerülő első cella), üres mezőn a „soha” év."""
    return float(min((v for v in fld.year if v < fld.never), default=fld.never))


DEFAULT_STYLE = {
    "color": [1.0, 0.82, 0.08],  # sRGB 0–1: telített sárga (Mapnificent)
    "width_ratio": 0.0022,  # a vonal szélessége a nézési távolság arányában (~4 px 1080p-n)
    "near_m": [2500.0, 6000.0],  # a nézési távolság: ez alatt nincs vonal, efölött teljes
    "from_year": None,  # a vonal ettől az évtől (alapból a mező első éve, first_year) …
    "fade_years": 3.0,  # … ennyi év alatt úszik be
    "emission": 0.6,  # saját fény (a domborzati árnyék és az alkony ne nyelje el)
    "line": True,  # Szfv k16 (#553): a sárga vonal rajzolódik-e (a tompítás mellett kikapcsolható)
    # Szfv k16 (#553, rendező 2026-11-21: „legyen a nem-város-rész valami módon kevésbé
    # hangsúlyos”): a városon kívüli táj tompítása – 0 nincs, 1 teljes; a sötétítés szorzója, a
    # szürke aránya a sötétített saját színhez képest, és a lágy átmenet szélessége (m)
    "dim": 0.0,
    "dim_darken": 0.7,
    "dim_grey": 0.7,
    "dim_soft_m": 300.0,
    "dim_near_m": None,  # a tompítás nézési távolsága (alapból a near_m)
}


def edge_treatment(spec: dict) -> dict:
    """Szfv k16 (#553): a városhatár képi kezelése a jelenetben is olvasható alakban
    (`meta.city_edge`): `boundary_color` „yellow”, ha a sárga vonal rajzolódik, és a városon kívüli
    táj telítettségének aránya a belsőhöz (a Blender-shader keveréke szerint: a szürke arány
    `dim_grey`, `dim` erősséggel keverve, 1 − dim · dim_grey); tompítás nélkül 1."""
    style = {**DEFAULT_STYLE, **spec}
    out = {"outside_saturation_ratio": round(1.0 - style["dim"] * style["dim_grey"], 4)}
    if style["line"]:
        out["boundary_color"] = "yellow"
    return out


def scene_points(doc: dict, far_body: bytes = b"") -> list[tuple[float, float, float]]:
    """A beépülés-idősor pontjai: a scene.json házainak alaprajz-középpontja és éve, és a
    távoli dobozok (far.bin) helye és éve."""
    pts = []
    for b in doc.get("buildings", []):
        ring = b.get("footprint") or []
        if ring and "year" in b:
            pts.append((sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring),
                        float(b["year"])))
    if far_body:
        from .far import iter_records

        pts += [(x, y, year) for x, y, _z, _half, _h, year in iter_records(far_body)]
    return pts


def field_extent(doc: dict) -> tuple[float, float, float, float]:
    """A mező területe: a felszínborítás (a terep teljes területe), ennek híján a terep rácsa."""
    lc = doc["meta"].get("landcover") or {}
    if lc.get("extent"):
        return tuple(lc["extent"])
    t = doc["terrain"]
    return (t["x0"], t["y0"], t["x0"] + (t["nx"] - 1) * t["step"],
            t["y0"] + (t["ny"] - 1) * t["step"])


def field_for_scene(cfg: dict, doc: dict, far_body: bytes = b"",
                    is_water: Callable[[float, float], bool] | None = None) -> BoundaryField:
    """A konfig `city_boundary` blokkja szerinti mező a kész jelenetből (prepare_scene). A víz
    a vízmaszk (`is_water`) és a vízszint alatti terep (a tenger a vízmaszkban nincs benne)."""
    return build_field(scene_points(doc, far_body), field_extent(doc),
                       BoundaryParams.from_config(cfg["city_boundary"]),
                       with_sea(doc, is_water))


SEA_MARGIN_M = 0.5  # a vízszint fölött ennyivel még tenger (a parti terep lépcsője)


def with_sea(doc: dict, is_water: Callable[[float, float], bool] | None
             ) -> Callable[[float, float], bool]:
    """A vízmaszk kiegészítve a vízszint (`meta.water_level`) alatti tereppel."""
    from .terrain import HeightGrid

    grid = HeightGrid.from_dict(doc["terrain"])
    level = doc["meta"]["water_level"] + SEA_MARGIN_M

    def wet(x: float, y: float) -> bool:
        return (is_water is not None and is_water(x, y)) or grid.sample(x, y) <= level
    return wet


def raster_water(raster) -> Callable[[float, float], bool]:
    """A vízmaszk-raszter (landuse.render_water: vörös > 127 a víz) mint (x, y) → víz-e."""
    def wet(x: float, y: float) -> bool:
        if not (raster.x0 <= x < raster.x1 and raster.y0 <= y < raster.y1):
            return False
        px, py = raster.to_pixel(x, y)
        return raster.data[(py * raster.width + px) * 4] > 127
    return wet


FILE = "city_boundary.png"


def scene_layer(cfg: dict, doc: dict, far_body: bytes = b"", water_raster=None
                ) -> tuple[bytes, dict] | None:
    """A prepare_scene lépése: (a PNG, a meta.city_boundary), vagy None, ha a konfigban nincs
    `city_boundary` (vagy `enabled: false`) – ilyenkor a scene.json nem változik."""
    spec = cfg.get("city_boundary")
    if not spec or spec.get("enabled", True) is False:
        return None
    fld = field_for_scene(cfg, doc, far_body,
                          raster_water(water_raster) if water_raster is not None else None)
    return encode_field(fld), meta(fld, spec, FILE)


def scene_water(scene_dir, meta: dict) -> Callable[[float, float], bool] | None:
    """A kész jelenet water.png-je (meta.landcover.water) mint (x, y) → víz-e (vörös > 127),
    vagy None (tools/boundary_layer.py, plan_check)."""
    from pathlib import Path

    from .png import decode_png

    lc = meta.get("landcover") or {}
    path = Path(scene_dir) / lc["water"] if lc.get("water") else None
    if path is None or not path.exists():
        return None
    img = decode_png(path.read_bytes())
    x0, y0, x1, y1 = lc["extent"]

    def wet(x: float, y: float) -> bool:
        i = int((x - x0) / (x1 - x0) * img.width)
        j = int((y1 - y) / (y1 - y0) * img.height)
        return 0 <= i < img.width and 0 <= j < img.height and img.pixel(i, j)[0] > 127
    return wet


def load_field(spec: dict, body: bytes) -> BoundaryField:
    """A scene.json `meta.city_boundary`-je és a PNG → a mező (a kódolás pontosságával)."""
    base = spec.get("base_year", BASE_YEAR)
    span = spec.get("year_span", YEAR_SPAN)
    w, h, cells = decode_field(body, base, span)
    grid = Grid(tuple(spec["extent"]), spec["cell_m"], w, h)
    return BoundaryField(grid, [c[0] for c in cells], [c[1] for c in cells],
                         [c[2] for c in cells], [c[3] for c in cells], spec["never_year"],
                         base, span)


# --- minőségmérés (Sydney k4 javítás: a korai évek pöttyös, a beépüléstől messze futó vonala) ---


def line_pieces(fld: BoundaryField, year: float) -> list[int]:
    """Az `year` évi rajzolt vonal (visible_line_cells) összefüggő darabjainak hossza cellában,
    csökkenő sorrendben (8-szomszédság: az átlósan érintkező vonalcellák egy vonal). A sok
    rövid darab a „pöttyös” határ: kis karikák a peremvárosok körül."""
    cells = set(fld.visible_line_cells(year))
    nx = fld.grid.nx
    sizes = []
    while cells:
        stack = [cells.pop()]
        n = 0
        while stack:
            k = stack.pop()
            n += 1
            j, i = divmod(k, nx)
            for dj in (-1, 0, 1):
                for di in (-1, 0, 1):
                    q = (j + dj) * nx + (i + di)
                    if 0 <= i + di < nx and q in cells:
                        cells.remove(q)
                        stack.append(q)
        sizes.append(n)
    return sorted(sizes, reverse=True)


def built_mask(grid: Grid, points: Iterable[tuple[float, float, float]], year: float,
               min_cells: int = 1) -> list[bool]:
    """A rács beépült cellái az `year` évben (legalább egy ház áll benne; `min_cells` > 1: a
    drop_islands zajszűrésével, mint a mező 2. lépése)."""
    t0 = built_years(grid, points)
    if min_cells > 1:
        t0 = drop_islands(grid, t0, min_cells)
    return [v <= year for v in t0]


def line_gaps(fld: BoundaryField, built: list[bool], year: float) -> list[float]:
    """A rajzolt vonal celláinak távolsága (m) a legközelebbi beépült cellától (`built`,
    built_mask), növekvő sorrendben: a „messze a beépüléstől” mérőszáma."""
    dist = distance_to(fld.grid, built)
    return sorted(dist[k] for k in fld.visible_line_cells(year))


def quantile(values: list[float], q: float) -> float:
    """A rendezett `values` `q`-kvantilise (üres listára 0)."""
    if not values:
        return 0.0
    return values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))]


def islands(fld: BoundaryField, year: float) -> list[float]:
    """A határon belüli terület különálló darabjai (4-szomszédság), amelyeknek van rajzolt
    vonala: a területük km²-ben, csökkenő sorrendben. Sok kis darab = „pöttyös” határ."""
    nx, ny = fld.grid.nx, fld.grid.ny
    inside = fld.inside(year)
    shown = set(fld.visible_line_cells(year))
    seen = [False] * fld.grid.size
    out = []
    cell_km2 = fld.grid.cell ** 2 / 1e6
    for start in range(fld.grid.size):
        if not inside[start] or seen[start]:
            continue
        seen[start] = True
        stack, n, drawn = [start], 0, False
        while stack:
            k = stack.pop()
            n += 1
            drawn = drawn or k in shown
            j, i = divmod(k, nx)
            for ii, jj in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
                q = jj * nx + ii
                if 0 <= ii < nx and 0 <= jj < ny and inside[q] and not seen[q]:
                    seen[q] = True
                    stack.append(q)
        if drawn:
            out.append(n * cell_km2)
    return sorted(out, reverse=True)
