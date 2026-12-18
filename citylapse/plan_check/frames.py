"""A közös képkocka-tábla (#447): kockánként egyszer számolt, lustán épülő réteg a kamerához, a
nézet bázisához (vetítés és sugár), az évhez és a terepet érő sugarak találatához.

Az ellenőrzések korábban mind maguk számolták újra ugyanazt: kockánként a kamera bázisát
(`screen_motion.project` minden pontnál), a HUD évét (`Timeline.year_at`), és a sarkokba lőtt
sugarak terep-találatát (a világ széle, a ködfolt, a párás képközép és a pára-fátyol ugyanazokat
a sarokpontokat méri). A tábla ezeket a terv gyorsítótárában (`plan.cache["frames"]`) tartja:

- `year(f)`: `Timeline.year_at(f)`, kockánként egyszer;
- `project(f, p, lens_mm=…, aspect=…)`: a `screen_motion.project`-tel bitre azonos vetítés, a
  kocka bázisával (`project_basis`) egyszer számolva;
- `ray(f, sx, sy, …)`: a `screen_motion.ray`-jel bitre azonos sugár (`ray_basis`);
- `ground_hit(f, sx, sy, …, step, reach)`: a sugár és a terep első találata (a hívó
  `hit` függvényével), a paraméterekkel kulcsolva;
- `grid_top()`: a terep legmagasabb pontja (#452: a sugárkövetés e fölött nem vesz mintát).

Érvényesség: a pálya kulcsa (CameraKey) cserélhető (a tools/meadow_framing.py helyben módosítja a
pályát; Codex #446: a kockaszám önmagában nem pózkulcs), ezért minden bejegyzés a kulcs
azonosságát is őrzi, és eltérésnél újraszámol; a terep és az idővonal azonossága szintén. A
`Plan.geometry_changed()` a gyorsítótárral együtt a táblát is eldobja.

Cserélhető vetítés (Codex #447 P2): a `project` név ennek a modulnak is a része, így a csomag
`monkeypatch.setattr(pc, "project", …)`-ja (a `_Package` továbbítása) itt is felülírja. Felülírt
vetítésnél a tábla kimarad, és minden pont a felülírt `project`-en megy át – a csomag minden
ellenőrzése ugyanazt a vetítést látja, mint a régi, egyfájlos modulban.
"""

from ..screen_motion import project, project_basis, project_with, ray_basis, ray_with
from ..terrain import finite_max

_PROJECT = project  # az eredeti: ha a modul `project` neve más, felül van írva


class FrameTable:
    """Egy terv kockánkénti gyorsítótára (a modul leírása szerint)."""

    def __init__(self, plan):
        self._plan = plan
        self._timeline = plan.timeline
        self._years: dict = {}
        self._proj: dict = {}
        self._rays: dict = {}
        self._hits: dict = {}
        self._grid = None
        self._top: float | None = None

    def key(self, f: int):
        return self._plan.track[f]

    def year(self, f) -> float:
        tl = self._plan.timeline
        if tl is not self._timeline:  # az idővonal cseréje (tesztek): minden év újra
            self._timeline, self._years = tl, {}
        try:
            return self._years[f]
        except KeyError:
            y = self._years[f] = tl.year_at(f)
            return y

    def _basis(self, store: dict, make, key):
        got = store.get(key.frame)
        if got is None or got[0] is not key:
            got = store[key.frame] = (key, make(key))
        return got[1]

    def project_basis(self, key):
        """A kulcs `screen_motion.project_basis`-a, kockánként egyszer (#452: a képmozgás)."""
        return self._basis(self._proj, project_basis, key)

    def ray_basis(self, key):
        """A kulcs `screen_motion.ray_basis`-a, kockánként egyszer (#452: a képmozgás)."""
        return self._basis(self._rays, ray_basis, key)

    def project_key(self, key, point, *, lens_mm: float, aspect: float):
        """A `screen_motion.project(key, point, …)` a kulcs gyorsítótárazott bázisával; felülírt
        `project`-nél (tesztek) maga a felülírt függvény, gyorsítótár nélkül."""
        if project is not _PROJECT:
            return project(key, point, lens_mm=lens_mm, aspect=aspect)
        return project_with(self._basis(self._proj, project_basis, key), point,
                            lens_mm=lens_mm, aspect=aspect)

    def project(self, f: int, point, *, lens_mm: float, aspect: float):
        """A `screen_motion.project(plan.track[f], point, …)`."""
        return self.project_key(self._plan.track[f], point, lens_mm=lens_mm, aspect=aspect)

    def ray_key(self, key, sx: float, sy: float, *, lens_mm: float, aspect: float):
        """A `screen_motion.ray(key, sx, sy, …)` a kulcs gyorsítótárazott bázisával."""
        return ray_with(self._basis(self._rays, ray_basis, key), sx, sy, lens_mm=lens_mm,
                        aspect=aspect)

    def grid(self):
        """A terv terepe; a cseréje a találatokat és a terepmaximumot is eldobja."""
        grid = self._plan.grid
        if grid is not self._grid:
            self._grid, self._hits, self._top = grid, {}, None
        return grid

    def grid_top(self) -> float:
        """A terep felső korlátja (#452: a sugárkövetés e fölött nem vesz mintát): max(grid.z),
        nem véges értéknél +∞. Valódi tervnél a terv felszíncache-éből (`plan_surfaces(plan)
        .ground_bound`, Codex #452 P2): az a terephasználatot regisztrálja, így a helyben
        módosított terepet a check_all eleji `verify()` észreveszi, és a korlát újraszámolódik.
        A tesztek álterve (nem Plan) a táblában tartja, a terep cseréjéig."""
        from .core import Plan, plan_surfaces

        grid = self.grid()
        if isinstance(self._plan, Plan):
            return plan_surfaces(self._plan).ground_bound
        if self._top is None:
            self._top = finite_max(grid.z)
        return self._top

    def ground_hit(self, key, sx: float, sy: float, *, lens_mm: float, aspect: float,
                   step: float, reach: float, hit):
        """(kezdőpont, irány, találat): a `ray_key` sugara és a
        `hit(grid, o, d, step, reach, grid_top)` találata; az ég felé néző sugárnál (d[2] ≥ 0) a
        találat None (nem számolódik)."""
        grid = self.grid()
        k = (key.frame, sx, sy, lens_mm, aspect, step, reach)
        got = self._hits.get(k)
        if got is None or got[0] is not key or got[1] is not hit:
            o, d = self.ray_key(key, sx, sy, lens_mm=lens_mm, aspect=aspect)
            got = self._hits[k] = (key, hit, o, d, None if d[2] >= 0 else
                                   hit(grid, o, d, step, reach, self.grid_top()))
        return got[2], got[3], got[4]


def plan_frames(plan) -> FrameTable:
    """A terv képkocka-táblája (a gyorsítótárban, első kéréskor épül; a tesztek gyorsítótár
    nélküli álterve minden hívásra újat kap)."""
    cache = getattr(plan, "cache", None)
    if cache is None:
        return FrameTable(plan)
    got = cache.get("frames")
    if got is None or got._plan is not plan:
        got = cache["frames"] = FrameTable(plan)
    return got
