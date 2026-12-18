"""Vizes talaj az évben (Szfv k16, #554, rendező: „épületek vannak a vízben vagy mocsárban, nem
jó”): egy pont az adott évben a vízmaszkon (a mai vízfelületek), egy mesterséges tavon (a konfig
`dated_water`-e, az évétől), a vízszint alatt, vagy a mocsárban áll-e (a `marsh` effekt, a sziget
gyűrűjével: marsh.marsh_state, island_top, a mocsár domborzatán – a plan_check mocsármércéivel
azonos szabály, a házak körüli száraz perem nélkül).

A jelenet összeállítása (scene.apply_wet_years) ezzel tolja a ház évét a talaja kiszáradása utánra,
vagy hagyja ki a házat, ha a talaja végig víz; a tools/wet_buildings.py ugyanezzel méri a kész
scene.json-t. Városfüggetlen: mocsár, vízmaszk és mesterséges tó nélkül semmi sem vizes (a
Sydney-jelenet változatlan)."""

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from .marsh import island_extra, island_top, marsh_relief, marsh_state

WetAt = Callable[[float, float], bool]
WET_YEAR_TOL = 0.05  # a kiszáradás évének pontossága (felezéses keresés)


@dataclass
class WetGround:
    """`grid`: a túlzott terep (mint a Blenderé és a plan_checké); `marshes`: a `marsh`
    effektek (timeline.Effect); `water`: a vízmaszk (x, y) → bool vagy None; `dated`: a
    mesterséges tavak (x, y) → bool vagy None, `dated_year`-től víz; `dated_edge`: a tóperem
    ráhagyása tengelyenként (m) – a tavat rajzoló raszter (dated_water.png) fél pixele
    (`half_pixel`); None: a rács ismeretlen, DATED_EDGE_M."""

    grid: object
    water_level: float
    exaggeration: float = 1.0
    marshes: list = field(default_factory=list)
    water: WetAt | None = None
    dated: WetAt | None = None
    dated_year: float | None = None
    dated_edge: tuple[float, float] | None = None

    def __post_init__(self) -> None:
        self._reliefs = [(e, marsh_relief(self.grid, self.water_level, e, self.exaggeration))
                         for e in self.marshes]
        ex, ey = self.dated_edge or (DATED_EDGE_M, DATED_EDGE_M)
        self._dated_offsets = [(0.0, 0.0)] + [(dx * ex, dy * ey) for dx in (-1, 0, 1)
                                              for dy in (-1, 0, 1) if dx or dy]

    def dated_near(self, x: float, y: float) -> bool:
        """A pont a mesterséges tavon vagy a peremén (a ráhagyáson belül) áll-e – az évtől
        függetlenül."""
        return self.dated is not None and any(self.dated(x + dx, y + dy)
                                              for dx, dy in self._dated_offsets)

    def _height(self, x: float, y: float) -> float:
        """A talaj magassága túlzás nélkül."""
        k = self.exaggeration or 1.0
        return self.water_level + (self.grid.sample(x, y) - self.water_level) / k

    def always_wet(self, x: float, y: float) -> str | None:
        """Évtől független víz (a vízmaszk, a vízszint alatti talaj): miért, vagy None."""
        if self.water is not None and self.water(x, y):
            return "a vízmaszkon"
        if self._height(x, y) <= self.water_level:
            return "a vízszint alatt"
        return None

    def marsh_at(self, x: float, y: float, year: float) -> bool:
        """A pont az évben a mocsárban van-e (a mocsár ereje > 0, a felső éle alatt)."""
        if self._height(x, y) <= self.water_level:
            return False
        for e, rel in self._reliefs:
            if math.hypot(x - e.x, y - e.y) > e.radius:
                continue
            top, amount = marsh_state(e, year, self.water_level)
            if amount <= 0.0:
                continue
            r = rel.sample(x, y)
            if r is not None and r < island_top(e, top, island_extra(e, year), x, y):
                return True
        return False

    def reason(self, x: float, y: float, year: float) -> str | None:
        """Miért vizes a pont az évben (vagy None, ha száraz)."""
        if (why := self.always_wet(x, y)) is not None:
            return why
        if self.dated_year is not None and year >= self.dated_year and self.dated_near(x, y):
            return "mesterséges tavon"
        if self.marsh_at(x, y, year):
            return "a mocsárban"
        return None

    def dry_year(self, points: list[tuple[float, float]], year: float) -> float | None:
        """Az első év `year`-től, amikor a pontok egyike sincs a mocsárban (a mocsár a
        lecsapolással csak fogy: felezéssel); None, ha valamelyik pont évtől függetlenül víz
        vagy a mesterséges tó alá kerül (onnan sosem száraz)."""
        if any(self.always_wet(x, y) for x, y in points):
            return None
        if self.dated_year is not None and any(self.dated_near(x, y) for x, y in points):
            return None
        if not any(self.marsh_at(x, y, year) for x, y in points):
            return year
        lo, hi = year, max([year] + [e.year + e.years for e in self.marshes])
        while hi - lo > WET_YEAR_TOL:
            mid = (lo + hi) / 2
            if any(self.marsh_at(x, y, mid) for x, y in points):
                lo = mid
            else:
                hi = mid
        return hi


# Szfv k16 (owner-teszt W1, #554): a mesterséges tó a jelenetben a dated_water.png-ként
# rajzolódik, a sokszög szélén álló ház csúcsa a raszter tócellájába esett (225934789, 2012):
# a tó a sokszögnél tengelyenként fél pixellel tágabbnak számít (k16 P2: a tényleges raszter
# pixeléből, `half_pixel`). DATED_EDGE_M csak a tartalék, ha a rács nem ismert (a ~24 m-es
# Szfv-raszter fele, felfelé kerekítve).
DATED_EDGE_M = 13.0


def half_pixel(extent, width: int, height: int) -> tuple[float, float]:
    """A `width`×`height` pixeles, `extent` (x0, y0, x1, y1) területű raszter fél pixele
    tengelyenként (m)."""
    x0, y0, x1, y1 = extent
    return abs(x1 - x0) / width / 2, abs(y1 - y0) / height / 2


def footprint_points(footprint) -> list[tuple[float, float]]:
    """A ház mintapontjai: az alaprajz közepe és a csúcsai."""
    pts = [(float(p[0]), float(p[1])) for p in footprint]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    return [(cx, cy), *pts]
