"""A kép mozgása render nélkül: a kép rácspontjait sugárral a terepre, a vízre és az akkor álló
házak tetejére vetítjük, majd a következő kocka kamerájával vissza (kritika-k8 P1-1).

Két mérés jön ki belőle kockánként:
- `median`: a rácspontok elmozdulásának mediánja (képszélesség/kocka);
- `estimate`: a kész videó kockakülönbségének becslése (YAVG, 0–255; mint a
  tools/check_render.py mérése: 320 px, tblend difference). A tetők suhanása több
  fényességváltozást ad, mint a terepé, a vízé kevesebbet: a 8. körös próbakörön (2026-10-29,
  `tools/flow_calibrate.py`, a prológus nélkül) a súlyozott becslés r = 0,95-tel követte a
  videót, és a négy gyors átrepülést (1888→1926, 1935→1944, 1970→1974, 1974→1978) mind
  jelezte; a medián (r = 0,89) ezeket a határ alattinak látta.

A render előtti ellenőrzés (`plan_check`) és a jelenet előkészítése (`scene`, az utak
lassítása) is ezt használja.
"""

import math
from collections.abc import Callable

from .camera import CameraKey
from .terrain import GroundBlocks, finite_max

GRID = (6, 4)  # a kép rácspontjai (vízszintesen, függőlegesen)
HIT_STEP_M = 25.0  # a sugár lépése a lehetséges találati sávban (ne ugorjon át tetőt)
ROOF_CELL_M = 10.0  # a saját, finom tetőrács
# #452: a sugárkövetés felső korlátjának blokkja (Surface.bound): ennyi tetőcella oldalanként, és
# a korlát tartaléka (m) a bilineáris minta kerekítésére (néhány ulp, ~1e-13 m)
BOUND_ROOF_CELLS = 8
BOUND_BLOCK_M = BOUND_ROOF_CELLS * ROOF_CELL_M
BOUND_EPS_M = 1e-6
MIN_HITS = 8  # ennél kevesebb találat (sok ég a képen): a kocka nem mérhető
# a videó kockakülönbsége (YAVG) a rácspontok elmozdulásából (képszélesség/kocka), a találat
# fajtája szerint; a 8. körös próbakör legkisebb négyzetes illesztése (tools/flow_calibrate.py)
WEIGHT_ROOF, WEIGHT_LAND, WEIGHT_WATER = 2600.0, 1540.0, 675.0
# Szfv k13 (#530, kritika-szekesfehervar-k12 P2-1: a nyitás 0:01–0:06 között a valódi YAVG
# 0,06–0,11, a becslés 0,47–0,50; a zárás mocsarán 0,18–0,26-szoros): a részletszegény kép (puszta
# terep, a közelben ház nélkül) a kamerától kevesebb fényességváltozást kap, mint a 8. körös
# illesztés városi képe. Az alsó becslés (`frame_motion(…, bare=True)`: a „kép nem áll” típusú
# ellenőrzések, amelyek mozgást ígérnek) a ház nélküli szárazföldi találatot WEIGHT_BARE-rel
# súlyozza; a felső határok (túl gyors kép) és a kamerapálya illesztése a régi súlyokkal mér.
# A súly a k12 kritikus-renderén (out/szekesfehervar/kritika-k12/mozgas.tsv): a nyitás 0:01–0:06
# és a zárás 4:11–4:15 csupa puszta terepű másodpercein a valódi YAVG / becslés 0,177–0,26
# (medián 0,22) → a legkisebb arány · 1540 ≈ 270: az alsó becslés egyik mért másodpercen sem ígér
# többet a videónál (tests/test_szekesfehervar_k13.py). A k13 próbáján (az új, mozgó nyitással:
# out/szekesfehervar/kritika-p13a) a 270-es súly a nyitás 0:01–0:02-jén még 10–12%-kal többet
# ígért (valódi / alsó 0,88–0,90), ezért 235 (tools/floor_vs_video.py: 1,01–1,23).
WEIGHT_BARE = 235.0
DETAIL_CELL_M = 100.0  # a „részletes” (ház a közelben) rács cellamérete
DETAIL_RING = 1  # … és ennyi szomszédos cella: a találattól 100–200 m-en belül álló ház


def _unit(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def project(key: CameraKey, point, *, lens_mm: float, aspect: float,
            sensor_mm: float = 36.0) -> tuple[float, float] | None:
    """A pont helye a képen (0..1, bal felső sarok 0,0) a célpontra néző kamerával
    (TRACK_TO, a felfelé irány a világ Z); a kamera mögötti pontra None. A Blender
    alapérzékelője (36 mm, AUTO illesztés) a hosszabb képoldalra vonatkozik."""
    loc, tgt = key.location, key.target
    f = _unit([t - c for t, c in zip(tgt, loc, strict=True)])
    r = [f[1], -f[0], 0.0]  # f × z
    rn = math.hypot(r[0], r[1]) or 1.0
    r = [v / rn for v in r]
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    v = [p - c for p, c in zip(point, loc, strict=True)]
    z = sum(a * b for a, b in zip(v, f, strict=True))
    if z <= 0:
        return None
    x = sum(a * b for a, b in zip(v, r, strict=True)) / z
    y = sum(a * b for a, b in zip(v, u, strict=True)) / z
    scale = lens_mm / sensor_mm  # a hosszabb oldal egységében
    if aspect >= 1:
        return 0.5 + x * scale, 0.5 - y * scale * aspect
    return 0.5 + x * scale / aspect, 0.5 - y * scale


def ray(key: CameraKey, sx: float, sy: float, *, lens_mm: float, aspect: float,
        sensor_mm: float = 36.0):
    """A képpont (0..1) sugara: (kezdőpont, irány); a `project` inverze."""
    loc, tgt = key.location, key.target
    f = _unit([t - c for t, c in zip(tgt, loc, strict=True)])
    r = _unit([f[1], -f[0], 0.0])
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    scale = lens_mm / sensor_mm
    if aspect >= 1:
        x, y = (sx - 0.5) / scale, (0.5 - sy) / (scale * aspect)
    else:
        x, y = (sx - 0.5) * aspect / scale, (0.5 - sy) / scale
    return loc, [f[i] + x * r[i] + y * u[i] for i in range(3)]


# #447: a vetítés és a sugár kamerabázisa (hely, előre, jobbra, fel) kulcsonként változatlan: a
# plan_check.frames képkocka-táblája kockánként egyszer számolja. A *_with függvények a project és
# a ray képleteit ugyanabban a sorrendben végzik, így az eredmény bitre azonos
# (tests/test_plan_check_frames.py); a project és a ray maga változatlan (a prepare ideje sem nő).


def project_basis(key: CameraKey):
    """A `project` kamerabázisa: (hely, előre, jobbra, fel)."""
    loc, tgt = key.location, key.target
    f = _unit([t - c for t, c in zip(tgt, loc, strict=True)])
    r = [f[1], -f[0], 0.0]  # f × z
    rn = math.hypot(r[0], r[1]) or 1.0
    r = [v / rn for v in r]
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    return loc, f, r, u


def project_with(basis, point, *, lens_mm: float, aspect: float,
                 sensor_mm: float = 36.0) -> tuple[float, float] | None:
    """`project(key, point, …)` a `project_basis(key)` bázisával."""
    loc, f, r, u = basis
    # #452: a pont és a bázis elemei helyi változókban, a skalárszorzatok sum()-ja egy hármas
    # soron (a generátor nélkül). A sum() a 3.12 óta kompenzált (Neumaier) összegzés: ugyanazon
    # a soron ugyanazt adja, ezért nem (a+b)+c – az eredmény bitre a régi
    px, py, pz = point
    v0, v1, v2 = px - loc[0], py - loc[1], pz - loc[2]
    z = sum((v0 * f[0], v1 * f[1], v2 * f[2]))
    if z <= 0:
        return None
    x = sum((v0 * r[0], v1 * r[1], v2 * r[2])) / z
    y = sum((v0 * u[0], v1 * u[1], v2 * u[2])) / z
    scale = lens_mm / sensor_mm  # a hosszabb oldal egységében
    if aspect >= 1:
        return 0.5 + x * scale, 0.5 - y * scale * aspect
    return 0.5 + x * scale / aspect, 0.5 - y * scale


def ray_basis(key: CameraKey):
    """A `ray` kamerabázisa: (hely, előre, jobbra, fel)."""
    loc, tgt = key.location, key.target
    f = _unit([t - c for t, c in zip(tgt, loc, strict=True)])
    r = _unit([f[1], -f[0], 0.0])
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    return loc, f, r, u


def ray_with(basis, sx: float, sy: float, *, lens_mm: float, aspect: float,
             sensor_mm: float = 36.0):
    """`ray(key, sx, sy, …)` a `ray_basis(key)` bázisával."""
    loc, f, r, u = basis
    scale = lens_mm / sensor_mm
    if aspect >= 1:
        x, y = (sx - 0.5) / scale, (0.5 - sy) / (scale * aspect)
    else:
        x, y = (sx - 0.5) * aspect / scale, (0.5 - sy) / scale
    return loc, [f[i] + x * r[i] + y * u[i] for i in range(3)]

def hit(origin, d, floor: Callable[[float, float], float], top: float, max_t: float = 12000.0,
        bound: Callable[[float, float], float] | None = None, far: float = 0.0):
    """A sugár első találata a terepen, a vízen vagy a tetőkön: a `top` (a legmagasabb
    lehetséges felszín) alá érés után HIT_STEP_M-es lépésekkel, a végén felezéssel; az ég
    felé menő sugárra None. A `bound` (Surface.bound) a `floor` olcsó felső korlátja: a fölötte
    járó lépésnél a `floor` elmarad (#452). A `far` (Szfv k16, #547; Surface.far_march) a `top`
    alá érés után legalább ennyi métert halad a sugár, a `max_t`-n túl is: a 12 km-nél magasabb
    nagytotál (Szfv: 32 km) különben egy rácspontot sem ér el, és a képmozgása mérhetetlen."""
    if d[2] >= 0:
        return None
    t = max((origin[2] - top) / -d[2], 1.0)
    if far > 0.0:
        max_t = max(max_t, t + far)
    prev = t
    # #452: a koordináták helyi változókból (a generátor nélkül); a képletek (origin + d·t) és a
    # lépések sorrendje a régi, a találat bitre azonos
    ox, oy, oz = origin
    dx, dy, dz = d
    while t < max_t:
        z = oz + dz * t
        x, y = ox + dx * t, oy + dy * t
        if (bound is None or z <= bound(x, y)) and z <= floor(x, y):
            lo, hi = prev, t
            for _ in range(6):
                mid = (lo + hi) / 2
                lo, hi = (lo, mid) if oz + dz * mid <= floor(ox + dx * mid, oy + dy * mid) \
                    else (mid, hi)
            return ox + dx * hi, oy + dy * hi, oz + dz * hi
        prev, t = t, t + HIT_STEP_M
    return None


def roof_spans(buildings, margin: float) -> list[tuple]:
    """#452: házanként a tetőrács évtől független része (év, eltűnés, tetőmagasság, a lefedett
    cellák i- és j-tartománya), egyszer számolva; a `roof_cells` vödrönként csak ezt szűri."""
    out = []
    for b in buildings:
        xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
        if not xs:  # üres lábnyom: a régi roof_cells is csak az álló háznál bukott el rajta
            out.append((b["year"], b.get("gone_from", 1e9), 0.0, range(0), range(0)))
            continue
        out.append((b["year"], b.get("gone_from", 1e9), b["base_z"] + b["height"] * margin,
                    range(int(min(xs) // ROOF_CELL_M), int(max(xs) // ROOF_CELL_M) + 1),
                    range(int(min(ys) // ROOF_CELL_M), int(max(ys) // ROOF_CELL_M) + 1)))
    return out


def roof_cells(buildings, year: float, margin: float,
               spans: list[tuple] | None = None) -> dict[tuple[int, int], float]:
    """Az adott évben álló házak tetőmagassága ROOF_CELL_M-es rácson (`margin`: a stílus
    szerinti magasítás). A `spans` a `roof_spans(buildings, margin)` kész listája (#452: a
    SurfaceCache vödrönként újrahasznosítja); ugyanazt a rácsot adja."""
    cells: dict[tuple[int, int], float] = {}
    get = cells.get
    for built, gone, z, irange, jrange in spans or roof_spans(buildings, margin):
        if built > year or gone <= year:
            continue
        for i in irange:
            for j in jrange:
                if get((i, j), -1e9) < z:
                    cells[(i, j)] = z
    return cells


class Surface:
    """A terep, a víz és egy év tetői együtt: a sugár ezek közül a legmagasabbat éri el."""

    # Szfv k16 (#547): a sugár a `top` alá érés után legalább ennyit halad (hit `far`); 0: a régi
    # 12 km-es határ (Sydney). A SurfaceCache `far_march`-a állítja (plan_check.plan_surfaces, a
    # konfig `camera.far_motion_m`-e)
    far_march = 0.0

    def __init__(self, ground: Callable[[float, float], float], ground_top: float,
                 water: float, cells: dict[tuple[int, int], float], blocks=None):
        self.ground, self.water, self.cells = ground, water, cells
        self.top = max(ground_top, water, max(cells.values(), default=-1e9)) + 5.0
        # #452: a `ground` terepének blokkmaximumai (terrain.GroundBlocks, BOUND_BLOCK_M-es
        # blokkok); ezekkel a `bound` a sugárkövetésnek a felszín felső korlátját adja. None
        # (pl. a camera_plan saját felszíne): nincs korlát, a hit minden lépésben mintát vesz
        self.blocks = blocks
        self._bounds: dict[tuple[int, int], float] = {}
        if blocks is None:
            self.bound = None

    def bound(self, x: float, y: float) -> float:
        """#452: a `floor` felső korlátja az (x, y) pont blokkjában: a terep blokkmaximuma, a
        víz és a blokkot (egy tetőcellányi ráhagyással) érintő tetőcellák legmagasabbja, plusz
        BOUND_EPS_M a kerekítésre. A hit csak az e fölött járó lépésnél hagyja ki a `floor`-t:
        ott a sugár biztosan nem éri el a felszínt, a találat bitre ugyanaz."""
        key = (int(x // BOUND_BLOCK_M), int(y // BOUND_BLOCK_M))
        got = self._bounds.get(key)
        if got is None:
            bi, bj = key
            per = BOUND_ROOF_CELLS
            cells = self.cells
            roof = finite_max(cells.get((ci, cj), -1e9)
                              for ci in range(bi * per - 1, bi * per + per + 1)
                              for cj in range(bj * per - 1, bj * per + per + 1))
            # Codex #452 P2: nem véges összetevőnél (NaN víz, tető, terep) +∞: nincs kihagyás
            got = self._bounds[key] = finite_max((self.blocks.top(bi, bj), self.water,
                                                  roof)) + BOUND_EPS_M
        return got

    def roof(self, x: float, y: float) -> float:
        return self.cells.get((int(x // ROOF_CELL_M), int(y // ROOF_CELL_M)), -1e9)

    def floor(self, x: float, y: float) -> float:
        # #452: a `roof` törzse helyben (a sugárkövetés legforróbb hívása); ugyanaz az érték
        return max(self.ground(x, y), self.water,
                   self.cells.get((int(x // ROOF_CELL_M), int(y // ROOF_CELL_M)), -1e9))

    def weight(self, p) -> float:
        """A találat súlya a videó fényességváltozásában: tető, szárazföld vagy víz."""
        g, r = self.ground(p[0], p[1]), self.roof(p[0], p[1])
        if r >= max(g, self.water) and p[2] >= r - 1.0:
            return WEIGHT_ROOF
        return WEIGHT_WATER if self.water >= g else WEIGHT_LAND

    @property
    def detail(self) -> set[tuple[int, int]]:
        """Szfv k13 (#530): a DETAIL_CELL_M-es cellák, ahol (vagy amelyek DETAIL_RING szomszédjában)
        tetőcella van – a részletes kép; egyszer számolva."""
        got = getattr(self, "_detail", None)
        if got is None:
            per = DETAIL_CELL_M / ROOF_CELL_M
            own = {(int(i // per), int(j // per)) for i, j in self.cells}
            got = self._detail = {(a + di, b + dj) for a, b in own
                                  for di in range(-DETAIL_RING, DETAIL_RING + 1)
                                  for dj in range(-DETAIL_RING, DETAIL_RING + 1)}
        return got

    def bare_weight(self, p, year: float | None = None) -> float:
        """Az alsó becslés súlya (Szfv k13, #530): mint a `weight`, de a ház nélküli környék
        szárazföldi találata WEIGHT_BARE (a részletszegény terepen a mozgás alig látszik).

        Szfv k14 (#537, Codex k13 P2, screen_motion.py:280): a felszín tetőrácsa a vödör (évtized)
        végén álló házaké – a még meg nem épült ház a puszta terepet WEIGHT_LAND-re, a tetejét
        WEIGHT_ROOF-ra emelte, és az alsó becslés megint többet ígért a videónál. A `year`-rel
        (és a SurfaceCache-ből jött `history_source`-szal) csak az akkor álló házak számítanak
        (RoofHistory); a még nem álló ház tetőtalálata szárazföld."""
        src = getattr(self, "history_source", None)
        if year is not None and src is not None:
            hist = src.history
            g = self.ground(p[0], p[1])
            # Szfv k15 (#541, Codex k14): a tető az évben álló házaké (a vödör tetőrácsa nem)
            r = hist.roof_z(p[0], p[1], year)
            if r >= max(g, self.water) and p[2] >= r - 1.0:
                return WEIGHT_ROOF
            if self.water >= g:
                return WEIGHT_WATER
            return WEIGHT_LAND if hist.detail_at(p[0], p[1], year) else WEIGHT_BARE
        w = self.weight(p)
        if w != WEIGHT_LAND:
            return w
        key = (int(p[0] // DETAIL_CELL_M), int(p[1] // DETAIL_CELL_M))
        return WEIGHT_LAND if key in self.detail else WEIGHT_BARE


class RoofHistory:
    """Szfv k14 (#537): a tetőcellák és a „részletes” (ház a közelben) DETAIL_CELL_M-es cellák
    házainak álló évei ([épült, eltűnt) intervallumok), egyszer számolva a `roof_spans`-ból – az
    alsó becslés (`Surface.bare_weight(p, year)`) ebből tudja, mi áll az adott évben. Egy év akkor
    álló, ha a ház éve legfeljebb az, és az eltűnése utána van (mint a `roof_cells`)."""

    def __init__(self, spans: list[tuple]):
        per = int(DETAIL_CELL_M // ROOF_CELL_M)
        # Szfv k15 (#541, Codex k14 screen_motion.py:286): a tetőcellák élettartamai a tető
        # magasságával – a sugár az évben álló tetőkön áll meg (roof_z), nem a vödör végén
        # állókon; az `ever` a cella valaha volt legmagasabb teteje (a sugárkövetés korlátja)
        self.roofs: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
        self.ever: dict[tuple[int, int], float] = {}
        self.detail: dict[tuple[int, int], list[tuple[float, float]]] = {}
        self._bounds: dict[tuple[int, int], float] = {}
        for built, gone, z, irange, jrange in spans:
            if not irange or not jrange:
                continue
            life = (built, gone)
            for i in irange:
                for j in jrange:
                    self.roofs.setdefault((i, j), []).append((built, gone, z))
                    if self.ever.get((i, j), -1e9) < z:
                        self.ever[(i, j)] = z
            own = {(i // per, j // per) for i in (irange[0], irange[-1])
                   for j in (jrange[0], jrange[-1])}
            for a in range(min(c[0] for c in own) - DETAIL_RING,
                           max(c[0] for c in own) + DETAIL_RING + 1):
                for b in range(min(c[1] for c in own) - DETAIL_RING,
                               max(c[1] for c in own) + DETAIL_RING + 1):
                    self.detail.setdefault((a, b), []).append(life)

    @staticmethod
    def _standing(lives, year: float) -> bool:
        return any(life[0] <= year < life[1] for life in lives or ())

    def roof_at(self, x: float, y: float, year: float) -> bool:
        return self._standing(self.roofs.get((int(x // ROOF_CELL_M), int(y // ROOF_CELL_M))),
                              year)

    def roof_z(self, x: float, y: float, year: float) -> float:
        """Az (x, y) cellájában az évben álló házak legmagasabb teteje (-1e9, ha nincs)."""
        lives = self.roofs.get((int(x // ROOF_CELL_M), int(y // ROOF_CELL_M)))
        return max((z for b, g, z in lives if b <= year < g), default=-1e9) if lives else -1e9

    def floor(self, surface: "Surface", year: float) -> Callable[[float, float], float]:
        """A `surface` terepe és vize az évben álló tetőkkel (a `Surface.floor` évhez kötve)."""
        ground, water, roofs = surface.ground, surface.water, self.roofs

        def floor(x: float, y: float) -> float:
            lives = roofs.get((int(x // ROOF_CELL_M), int(y // ROOF_CELL_M)))
            roof = max((z for b, g, z in lives if b <= year < g), default=-1e9) if lives \
                else -1e9
            return max(ground(x, y), water, roof)
        return floor

    def bound(self, surface: "Surface") -> Callable[[float, float], float] | None:
        """A `floor(surface, év)` felső korlátja minden évre: mint a `Surface.bound`, de a cella
        valaha volt legmagasabb tetejével (`ever`) – a vödör tetőrácsából hiányozhat az évben még
        álló ház. None, ha a felszínnek nincs blokkmaximuma."""
        blocks = getattr(surface, "blocks", None)
        if blocks is None:
            return None
        ever, cache, per = self.ever, self._bounds, BOUND_ROOF_CELLS

        def bound(x: float, y: float) -> float:
            key = (int(x // BOUND_BLOCK_M), int(y // BOUND_BLOCK_M))
            got = cache.get(key)
            if got is None:
                bi, bj = key
                roof = finite_max(ever.get((ci, cj), -1e9)
                                  for ci in range(bi * per - 1, bi * per + per + 1)
                                  for cj in range(bj * per - 1, bj * per + per + 1))
                got = cache[key] = finite_max((blocks.top(bi, bj), surface.water,
                                               roof)) + BOUND_EPS_M
            return got
        return bound

    def detail_at(self, x: float, y: float, year: float) -> bool:
        return self._standing(self.detail.get((int(x // DETAIL_CELL_M),
                                               int(y // DETAIL_CELL_M))), year)


SURFACE_BUCKET_YEARS = 10  # a tetőrács ennyi évenként újraszámolva (a vödör végén álló házak)


def surface_bucket(year: float) -> int:
    return int(year // SURFACE_BUCKET_YEARS)


def bucket_surface(ground: Callable[[float, float], float], ground_top: float, water: float,
                   buildings, bucket: int, margin: float, blocks=None,
                   spans: list[tuple] | None = None) -> Surface:
    """A vödör (`surface_bucket`) felszíne: a vödör utolsó évében álló házak tetejével – a
    jelenet előkészítése (scene.slow_fast_travels) és a render előtti ellenőrzés ugyanazt méri
    (review k9: az egyik a vödör végét, a másik az elsőként kért kocka évét vette)."""
    year = (bucket + 1) * SURFACE_BUCKET_YEARS - 1e-6
    return Surface(ground, ground_top, water, roof_cells(buildings, year, margin, spans), blocks)


class SurfaceCache:
    """Egy geometria (nagyított terep, vízszint, ültetett házak, tetőráhagyás) vödrönkénti
    felszínei (`bucket_surface`), gyorsítótárazva (#446). Csak a geometriától függ, a kamerapályától
    nem: a kamerapálya illesztése (FlowMeter), a render előtti ellenőrzés (plan_check._surface)
    és ugyanazon a geometrián több terv (pl. tools/szfv_shot_search.py jelöltjei) közösen
    használhatja. A terep legmagasabb pontja csak egyszer, első kéréskor számolódik.

    Érvényesség (Codex #446 review P2): a `matches` olcsó bélyeget néz minden híváskor (a terep,
    a z-lista és a házlista azonossága és hossza: a csere és az `append` látszik), és a hívó
    revízióját (`plan_check.Plan.geometry_rev`, a `Plan.geometry_changed()` emeli). A helyben
    módosított ház vagy terepmagasság bélyeg nélkül nem látszik: erre a `verify()` a tartalmi
    ujjlenyomatot veti össze azzal, amelyből az első felszín épült (a check_all az elején hívja).
    A vödrök száma a film évtartományának tizede; a MAX_BUCKETS csak biztonsági korlát (LRU)."""

    MAX_BUCKETS = 256  # 2560 év: egyetlen film sem hosszabb; fölötte a legrégebben kért vödör megy

    def __init__(self, grid, water: float, buildings, margin: float, *, revision: int = 0,
                 verifiable: bool = False, far_march: float = 0.0):
        self.grid, self.water, self.buildings, self.margin = grid, water, buildings, margin
        self.revision = revision
        self.far_march = far_march  # Szfv k16 (#547): a felszínek `far_march`-a (hit `far`)
        # verifiable: az első felhasználáskor tartalmi ujjlenyomat (kb. 0,16 s a Szfv-tervnél); a
        # csak egy hívásig élő (prepare, plan_tracks) cache-nek nem kell, a tervé (plan_check) igen
        self.verifiable = verifiable
        self._stamp = self.stamp(grid, buildings)
        self._top: float | None = None
        self._surfaces: dict[int, Surface] = {}
        self._digest: str | None = None  # a tartalom ujjlenyomata az első felhasználáskor
        self._blocks = None  # #452: a terep blokkmaximumai (GroundBlocks), első kéréskor
        self._spans: list[tuple] | None = None  # #452: a házak tetőrács-tartománya (roof_spans)
        self._ground_bound: float | None = None  # #452: a terep felső korlátja (ground_bound)
        self._history: RoofHistory | None = None  # Szfv k14: az alsó becslés álló házai

    @staticmethod
    def stamp(grid, buildings) -> tuple:
        return (id(grid), id(grid.z), len(grid.z), id(buildings), len(buildings))

    @staticmethod
    def content_digest(grid, buildings) -> str:
        """A felszínt meghatározó tartalom kivonata: a terep minden pontja és fejléce, házanként
        a tetőrács mezői (roof_cells: év, eltűnés, talp, magasság, lábnyom)."""
        import hashlib
        from array import array

        h = hashlib.blake2b(digest_size=16)
        h.update(repr((grid.x0, grid.y0, grid.step, grid.nx, grid.ny)).encode())
        h.update(array("d", grid.z).tobytes())
        h.update(repr([(b["year"], b.get("gone_from"), b["base_z"], b["height"], b["footprint"])
                       for b in buildings]).encode())
        return h.hexdigest()

    def _used(self) -> None:
        if self.verifiable and self._digest is None:
            self._digest = self.content_digest(self.grid, self.buildings)

    def invalidate(self) -> None:
        """Minden felszín és a terepmaximum eldobva (a geometria helyben változott)."""
        self._top, self._surfaces, self._digest = None, {}, None
        self._blocks = self._spans = self._ground_bound = self._history = None
        self._stamp = self.stamp(self.grid, self.buildings)

    def verify(self) -> bool:
        """Igaz, ha a tartalom azóta sem változott, hogy az első felszín vagy terepmaximum
        épült belőle; különben érvénytelenít, és hamis. Nem ellenőrizhető cache-nél mindig
        érvénytelenít (és hamis)."""
        if not self.verifiable:
            self.invalidate()
            return False
        if self._digest is None or self._digest == self.content_digest(self.grid,
                                                                       self.buildings):
            return True
        self.invalidate()
        return False

    @property
    def ground_top(self) -> float:
        if self._top is None:
            self._used()
            self._top = max(self.grid.z)
        return self._top

    @property
    def ground_bound(self) -> float:
        """#452: a terep felső korlátja a sugárkövetés kihagyásához (plan_check._ground_hit):
        max(grid.z), nem véges értéknél +∞ (terrain.finite_max). A terephasználatot a `_used()`
        regisztrálja (Codex #452 P2), így a helyben módosított terepet a `verify()` észreveszi,
        és az `invalidate()` a korlátot is eldobja."""
        if self._ground_bound is None:
            self._used()
            self._ground_bound = finite_max(self.grid.z)
        return self._ground_bound

    def matches(self, grid, water: float, buildings, margin: float, *,
                revision: int | None = None) -> bool:
        """Ugyanaz a geometria-e: azonosság, olcsó bélyeg (csere, `append`, új z-lista) és – ha
        megadott – a hívó geometriarevíziója."""
        return (grid is self.grid and buildings is self.buildings and water == self.water
                and margin == self.margin and self._stamp == self.stamp(grid, buildings)
                and (revision is None or revision == self.revision))

    def bucket(self, bucket: int) -> Surface:
        if (got := self._surfaces.pop(bucket, None)) is None:
            self._used()
            if self._blocks is None:
                self._blocks = GroundBlocks(self.grid, BOUND_BLOCK_M)
            if self._spans is None:
                self._spans = roof_spans(self.buildings, self.margin)
            got = bucket_surface(self.grid.sample, self.ground_top, self.water, self.buildings,
                                 bucket, self.margin, self._blocks, self._spans)
            got.history_source = self  # Szfv k14 (#537): az alsó becslés álló házai (lustán)
            got.far_march = self.far_march
            while len(self._surfaces) >= self.MAX_BUCKETS:
                self._surfaces.pop(next(iter(self._surfaces)))
        self._surfaces[bucket] = got  # a végére: a legutóbb kért (LRU)
        return got

    def surface(self, year: float) -> Surface:
        return self.bucket(surface_bucket(year))

    @property
    def history(self) -> RoofHistory:
        """Szfv k14 (#537): a házak álló évei tetőcellánként (RoofHistory), első kéréskor."""
        if self._history is None:
            self._used()
            if self._spans is None:
                self._spans = roof_spans(self.buildings, self.margin)
            self._history = RoofHistory(self._spans)
        return self._history


class FlowMeter:
    """A videó képmozgásának becslése két egymás utáni kocka közt (`frame_motion` második
    értéke), az év vödrének felszínén (`SurfaceCache`): a kamerapálya illesztése
    (camera_plan.plan_tracks) és a jelenet előkészítése (scene.slow_fast_travels) közös mérője
    (Fowler k20 #7: kétszer volt megírva)."""

    def __init__(self, surfaces: SurfaceCache, *, lens_mm: float, aspect: float):
        self.surfaces = surfaces
        self.lens_mm, self.aspect = lens_mm, aspect

    def surface(self, year: float) -> Surface:
        return self.surfaces.surface(year)

    def flow(self, a: CameraKey, b: CameraKey, year: float) -> float | None:
        got = frame_motion(a, b, self.surface(year), lens_mm=self.lens_mm, aspect=self.aspect)
        return None if got is None else got[1]


def frame_motion(a: CameraKey, b: CameraKey, surface: Surface, *, lens_mm: float,
                 aspect: float, grid: tuple[int, int] = GRID, ray_base=None,
                 project_base=None, bare: bool = False,
                 year: float | None = None) -> tuple[float, float] | None:
    """(medián, becslés): a rácspontok elmozdulásának mediánja (képszélesség/kocka; a
    függőleges is képszélességben) és a videó kockakülönbségének becslése (YAVG). A
    mérhetetlen kockára (kevés találat) None. #452: a két kamerabázis (`ray_basis(a)`,
    `project_basis(b)`) kockánként egyszer számolódik, nem rácspontonként (a *_with képletek
    bitre a `ray` és a `project`); a `ray_base`, `project_base` a hívó kész bázisa (a plan_check
    képkocka-táblája). A `bare` (Szfv k13, #530) az alsó becslés: a ház nélküli szárazföld
    WEIGHT_BARE súllyal (`Surface.bare_weight`) – a mozgást ígérő ellenőrzések mércéje. A `year`
    (Szfv k14, #537) az alsó becslésnél a kocka éve: csak az akkor álló házak számítanak."""
    rb = ray_basis(a) if ray_base is None else ray_base
    weigh = ((lambda p: surface.bare_weight(p, year)) if bare and year is not None
             else surface.bare_weight if bare else surface.weight)
    floor, top, bound = surface.floor, surface.top, getattr(surface, "bound", None)
    far = getattr(surface, "far_march", 0.0)
    src = getattr(surface, "history_source", None)
    if bare and year is not None and src is not None:
        # Szfv k15 (#541, Codex k14 screen_motion.py:286): az alsó becslés sugara is az évben álló
        # tetőkön áll meg – a még meg nem épült magas ház nem takarja a mögötte lévő terepet
        hist = src.history
        floor, bound = hist.floor(surface, year), hist.bound(surface)
        top = max(top, max(hist.ever.values(), default=-1e9) + 5.0)
    pb = project_basis(b) if project_base is None else project_base
    moves, est, n = [], 0.0, 0
    for i in range(grid[0]):
        for j in range(grid[1]):
            sx, sy = (i + 0.5) / grid[0], (j + 0.5) / grid[1]
            p = hit(*ray_with(rb, sx, sy, lens_mm=lens_mm, aspect=aspect), floor, top,
                    bound=bound, far=far)
            if p is None:
                continue
            q = project_with(pb, p, lens_mm=lens_mm, aspect=aspect)
            if q is None:
                continue
            m = math.hypot(q[0] - sx, (q[1] - sy) / aspect)
            moves.append(m)
            est += m * weigh(p)
            n += 1
    if n < MIN_HITS:
        return None
    return sorted(moves)[n // 2], est / n


def per_second(values: dict[int, float], fps: int, start: int) -> dict[int, float]:
    """A kockánkénti értékek másodpercenkénti átlaga (a `start` kockától számolt
    másodpercekre), mint a check_render mérése."""
    acc: dict[int, list[float]] = {}
    for f, v in values.items():
        acc.setdefault((f - start) // fps, []).append(v)
    return {s: sum(v) / len(v) for s, v in acc.items()}
