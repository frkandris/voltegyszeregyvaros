"""Épületek építési éve: OSM `start_date` értelmezése és proxy-évszám, ha nincs adat."""

import math
import re
import zlib
from dataclasses import dataclass

from .interp import piecewise, smoothstep, validate_keys

_MIN_YEAR, _MAX_YEAR = 1000, 2100

_RANGE = re.compile(r"^(\d{4})\s*\.\.\s*(\d{4})$")
_DECADE = re.compile(r"^(\d{3})0s$")
_CENTURY = re.compile(r"^(?:(early|mid|late)\s+)?(\d{1,2})(?:st|nd|rd|th)\s+century$")
_YEAR = re.compile(r"^(?:~|c\.?\s*|ca\.?\s*|before\s+|after\s+)?(\d{4})(?:-\d{2}){0,2}$")
_CENTURY_OFFSET = {"early": 20, None: 50, "mid": 50, "late": 80}


def _valid(year: int) -> int | None:
    return year if _MIN_YEAR <= year <= _MAX_YEAR else None


def parse_osm_date(raw: str | None) -> int | None:
    """OSM-dátum → egyetlen évszám, vagy None, ha nem értelmezhető.

    Tartomány és évtized esetén a közepét adja; „before 1800” → 1800 (felső korlát,
    a prototípusnak elég).
    """
    if not raw:
        return None
    s = raw.strip().lower()
    if m := _RANGE.match(s):
        a, b = int(m[1]), int(m[2])
        return _valid((a + b) // 2)
    if m := _DECADE.match(s):
        return _valid(int(m[1]) * 10 + 5)
    if m := _CENTURY.match(s):
        return _valid((int(m[2]) - 1) * 100 + _CENTURY_OFFSET[m[1]])
    if m := _YEAR.match(s):
        return _valid(int(m[1]))
    return None


def _lattice(i: int, j: int) -> float:
    """Determinisztikus −1..1 érték a rácspontban (crc32: stabil a futások között)."""
    return zlib.crc32(f"{i},{j}".encode()) / 0xFFFFFFFF * 2 - 1


def cluster_noise(x: float, y: float, *, scale: float) -> float:
    """Sima, térben korrelált −1..1 zajmező (value noise, smoothstep-interpolációval),
    `scale` méteres korrelációs hosszal: a közeli pontok közel azonos értéket kapnak.
    (Makse–Havlin–Stanley korrelált perkolációja nyomán: a városok tömbönként nőnek.)"""
    gx, gy = x / scale, y / scale
    i, j = math.floor(gx), math.floor(gy)
    fx, fy = gx - i, gy - j
    sx, sy = smoothstep(fx), smoothstep(fy)
    top = _lattice(i, j) + (_lattice(i + 1, j) - _lattice(i, j)) * sx
    bottom = _lattice(i, j + 1) + (_lattice(i + 1, j + 1) - _lattice(i, j + 1)) * sx
    return top + (bottom - top) * sy


@dataclass(frozen=True)
class ProxyYearModel:
    """Becsült építési év a történeti magtól mért távolságból.

    `stops`: növekvő távolság szerinti (méter, évszám) töréspontok; köztük lineáris
    interpoláció, kívül a szélső érték. A `jitter` (év) determinisztikus szórás, hogy ne
    egyszerre nőjön ki egy egész gyűrű. `cluster_m` esetén a szórás `cluster_weight`
    része térben korrelált (cluster_noise a ház helyén): a szomszédos házak, tömbök,
    utcasorok együtt épülnek; a maradék házanként független (OSM-azonosítóból).
    """

    stops: list[tuple[float, float]]
    jitter: float
    cluster_m: float | None = None
    cluster_weight: float = 0.8

    def __post_init__(self) -> None:
        validate_keys(self.stops)

    def year(self, distance: float, osm_id: int,
             xy: tuple[float, float] | None = None) -> int:
        # crc32: stabil a futások között (a beépített hash() nem az).
        u = zlib.crc32(str(osm_id).encode()) / 0xFFFFFFFF * 2 - 1  # −1..1
        if self.cluster_m and xy is not None:
            w = self.cluster_weight
            u = w * cluster_noise(xy[0], xy[1], scale=self.cluster_m) + (1 - w) * u
        return round(piecewise(self.stops, distance) + u * self.jitter)
