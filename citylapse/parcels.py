"""Telekosztás: a nagy tömb-lábnyomok (pl. egy egész háztömb egyetlen OSM-sokszögként)
felbontása keskeny, egymás melletti házakra (Vanegas et al. 2012, OBB-felosztás).

A lábnyom minimális befoglaló téglalapját (OBB) a hossztengelyére merőlegesen, kissé
véletlenszerű helyen kettévágjuk, és ezt ismételjük, amíg a darab elég kicsi. A vágás
félsík-vágás (Sutherland–Hodgman); homorú lábnyomon közelítés, messziről nem látszik.
"""

import math
import zlib

from .osm import signed_area

Point = tuple[float, float]


def oriented_box(ring: list[Point]) -> tuple[Point, Point, float, float]:
    """Minimális területű befoglaló téglalap a lábnyom éleinek irányai közül:
    (középpont, hossztengely egységvektora, hossz, szélesség)."""
    best = None
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1], strict=True):
        n = math.hypot(bx - ax, by - ay)
        if n == 0:
            continue
        ux, uy = (bx - ax) / n, (by - ay) / n
        us = [x * ux + y * uy for x, y in ring]
        vs = [-x * uy + y * ux for x, y in ring]
        du, dv = max(us) - min(us), max(vs) - min(vs)
        if best is None or du * dv < best[0]:
            best = (du * dv, ux, uy, us, vs)
    _, ux, uy, us, vs = best
    cu, cv = (max(us) + min(us)) / 2, (max(vs) + min(vs)) / 2
    centre = (cu * ux - cv * uy, cu * uy + cv * ux)
    du, dv = max(us) - min(us), max(vs) - min(vs)
    if dv > du:  # a hossztengely a hosszabb oldal
        return centre, (-uy, ux), dv, du
    return centre, (ux, uy), du, dv


def clip_half_plane(ring: list[Point], *, point: Point, normal: Point) -> list[Point]:
    """A lábnyom azon része, ahol (p − point)·normal ≥ 0 (Sutherland–Hodgman)."""
    def side(p):
        return (p[0] - point[0]) * normal[0] + (p[1] - point[1]) * normal[1]
    out = []
    for a, b in zip(ring, ring[1:] + ring[:1], strict=True):
        sa, sb = side(a), side(b)
        if sa >= 0:
            out.append(a)
        if (sa >= 0) != (sb >= 0):
            t = sa / (sa - sb)
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


def cut_crossings(ring: list[Point], *, point: Point, normal: Point) -> int:
    """Hányszor metszi a vágóegyenes a lábnyom határát. Kettőnél több metszésnél a
    félsík-vágás nem egyszerű sokszöget adna (homorú lábnyom két szára összekötve)."""
    def side(p):
        return (p[0] - point[0]) * normal[0] + (p[1] - point[1]) * normal[1]
    return sum((side(a) >= 0) != (side(b) >= 0)
               for a, b in zip(ring, ring[1:] + ring[:1], strict=True))


def _split(ring: list[Point], seed: int, path: str, min_width: float):
    """A darab két fele a hossztengelyre merőleges, 42–58% közötti (a seed-ből
    determinisztikus) vágással, vagy None, ha nem vágható (rövid, vagy a vágás homorú
    részen menne át)."""
    centre, (ux, uy), length, _ = oriented_box(ring)
    if length < 2 * min_width:
        return None
    u = zlib.crc32(f"{seed}:{path}".encode()) / 0xFFFFFFFF
    offset = (0.42 + 0.16 * u - 0.5) * length
    cut = (centre[0] + ux * offset, centre[1] + uy * offset)
    if cut_crossings(ring, point=cut, normal=(ux, uy)) != 2:
        return None
    halves = [clip_half_plane(ring, point=cut, normal=n) for n in ((-ux, -uy), (ux, uy))]
    if any(len(h) < 3 or abs(signed_area(h)) < 1e-6 for h in halves):
        return None
    return halves


def subdivide(ring: list[Point], *, max_area: float, min_width: float, seed: int,
              max_parts: int = 64) -> list[list[Point]]:
    """A lábnyom darabjai: mindig a legnagyobb, még vágható darabot felezzük (lásd
    _split), amíg minden darab legfeljebb `max_area`, vagy elfogy a `max_parts` keret;
    a maradék vágatlanul megmarad, így terület nem vész el. A körüljárás megmarad."""
    parts = [(ring, "")]
    done: list[tuple[list[Point], str]] = []
    while parts and len(parts) + len(done) < max_parts:
        parts.sort(key=lambda pr: abs(signed_area(pr[0])))
        piece, path = parts.pop()
        halves = (_split(piece, seed, path, min_width)
                  if abs(signed_area(piece)) > max_area else None)
        if halves is None:
            done.append((piece, path))
        else:
            parts += [(h, path + tag) for h, tag in zip(halves, "ab", strict=True)]
    return [p for p, _ in sorted(done + parts, key=lambda pr: pr[1])]
