"""Templomok homlokzati részletei (7. kör, a tulajdonos: „legyen részlet az összes templom …
látszódjanak rajtuk az ablakok, meg a minták”): félköríves ablakok a hajó falain, sarok- és
ablakközi lizénák, főpárkány; a tornyon emeletövek, óralapok, hangablakok és kapu.

Tiszta Python: a lapok (3D sokszögek) és fajtájuk; a színt és a mesh-be írást a
blender/scenekit/buildings.py végzi. A lapok kissé a fal elé állnak (`*_PROUD_M`), hogy a
nagy távolságból se villogjanak (z-fighting). A méretek a légi kamera (250–650 m) miatt a
valódinál valamivel nagyobbak; a templomonkénti számok: docs/templom-reszletek-k7.md.
"""

import math
from dataclasses import dataclass

from .style import Tower

Point3 = tuple[float, float, float]

WINDOW_W_M, WINDOW_H_M = 2.1, 4.8  # félköríves ablak (a valódi kb. 1,4 × 3,2 m)
WINDOW_SPACING_M = 4.3  # ablaktengelyek távolsága a hajó falán
WINDOW_SILL = 0.32  # az ablak alja a fal magasságának ennyiedénél
ARCH_SEGMENTS = 6  # a félkörív ennyi szakaszból
WINDOW_PROUD_M = 0.30
PILASTER_W_M, PILASTER_PROUD_M = 1.1, 0.22
CORNICE_H_M, CORNICE_PROUD_M = 0.9, 0.45  # főpárkány a fal tetején
BAND_H_M, BAND_PROUD_M = 0.7, 0.35  # emeletöv a tornyon
CLOCK_R_M = 1.5
CLOCK_AT = 0.74  # az óralap a torony testének ennyiedénél
BELFRY_AT = 0.86  # a hangablakok közepe
TOWER_BANDS = (0.42, 0.66, 0.97)  # emeletövek a torony testén (arányban; 0,97: a sisak alatt)
DOOR_W_M, DOOR_H_M = 2.6, 4.6


@dataclass(frozen=True)
class Face:
    kind: str  # window | trim | clock | door
    points: list[Point3]


def _signed_area(ring) -> float:
    return sum(ax * by - bx * ay for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1],
                                                              strict=True)) / 2


def _edges(ring):
    """(a, b, egységirány, kifelé mutató normális, hossz) minden falszakaszra."""
    ccw = _signed_area(ring) > 0
    for a, b in zip(ring, ring[1:] + ring[:1], strict=True):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            continue
        ux, uy = dx / length, dy / length
        nx, ny = (uy, -ux) if ccw else (-uy, ux)
        yield a, (ux, uy), (nx, ny), length


def _arched(cx, cy, u, n, z_bottom, w, h, proud) -> list[Point3]:
    """Félköríves nyílás a falon: alul egyenes, felül félkör; `cx, cy` a nyílás közepe a
    fal síkjában, `u` a fal iránya, `n` a kifelé mutató normális."""
    ox, oy = cx + n[0] * proud, cy + n[1] * proud
    r = w / 2
    spring = z_bottom + max(h - r, 0.0)
    pts = [(ox - u[0] * r, oy - u[1] * r, z_bottom), (ox + u[0] * r, oy + u[1] * r, z_bottom)]
    for k in range(ARCH_SEGMENTS + 1):
        a = math.pi * k / ARCH_SEGMENTS
        pts.append((ox + u[0] * r * math.cos(a), oy + u[1] * r * math.cos(a),
                    spring + r * math.sin(a)))
    return pts


def _rect(cx, cy, u, n, z0, z1, w, proud) -> list[Point3]:
    ox, oy = cx + n[0] * proud, cy + n[1] * proud
    r = w / 2
    return [(ox - u[0] * r, oy - u[1] * r, z0), (ox + u[0] * r, oy + u[1] * r, z0),
            (ox + u[0] * r, oy + u[1] * r, z1), (ox - u[0] * r, oy - u[1] * r, z1)]


def _disc(cx, cy, n, z, r, proud, sides: int = 12) -> list[Point3]:
    ux, uy = -n[1], n[0]
    ox, oy = cx + n[0] * proud, cy + n[1] * proud
    return [(ox + ux * r * math.cos(2 * math.pi * k / sides),
             oy + uy * r * math.cos(2 * math.pi * k / sides),
             z + r * math.sin(2 * math.pi * k / sides)) for k in range(sides)]


def _inside(x, y, square, margin: float) -> bool:
    xs, ys = [p[0] for p in square], [p[1] for p in square]
    return (min(xs) - margin <= x <= max(xs) + margin
            and min(ys) - margin <= y <= max(ys) + margin)


def _band(ring, z0, z1, proud) -> list[Face]:
    """Körbefutó, a falsík elé álló sáv (párkány, emeletöv) falszakaszonként."""
    return [Face("trim", _rect(a[0] + u[0] * length / 2, a[1] + u[1] * length / 2, u, n,
                               z0, z1, length + 2 * proud, proud))
            for a, u, n, length in _edges(ring)]


def nave_details(ring, z0: float, z1: float, tower: Tower | None, *,
                 spacing: float = WINDOW_SPACING_M) -> list[Face]:
    """A hajó: ablaksor minden elég hosszú falon (a torony mögé eső helyek kimaradnak),
    lizéna a sarkokon és az ablakok között, főpárkány a fal tetején."""
    wall = z1 - z0
    faces: list[Face] = []
    win_h = min(WINDOW_H_M, wall * 0.5)
    win_z = z0 + wall * WINDOW_SILL
    for a, u, n, length in _edges(ring):
        bays = int((length - PILASTER_W_M) // spacing)
        step = length / max(bays, 1)
        for k in range(bays):
            d = step * (k + 0.5)
            x, y = a[0] + u[0] * d, a[1] + u[1] * d
            if tower is not None and _inside(x, y, tower.base, 1.0):
                continue
            faces.append(Face("window", _arched(x, y, u, n, win_z, WINDOW_W_M, win_h,
                                                WINDOW_PROUD_M)))
            if k:  # lizéna az ablakok között
                bx, by = a[0] + u[0] * step * k, a[1] + u[1] * step * k
                faces.append(Face("trim", _rect(bx, by, u, n, z0, z1 - CORNICE_H_M,
                                                PILASTER_W_M, PILASTER_PROUD_M)))
        for d in (PILASTER_W_M / 2, length - PILASTER_W_M / 2):  # sarok-lizénák
            x, y = a[0] + u[0] * d, a[1] + u[1] * d
            faces.append(Face("trim", _rect(x, y, u, n, z0, z1 - CORNICE_H_M, PILASTER_W_M,
                                            PILASTER_PROUD_M)))
    faces += _band(ring, z1 - CORNICE_H_M, z1, CORNICE_PROUD_M)
    return faces


def tower_details(tower: Tower, base_z: float) -> list[Face]:
    """A torony: emeletövek, mind a négy oldalon óralap és félköríves hangablak, a
    homlokzati (a hajóval ellentétes) oldalon kapu és fölötte ablak."""
    body = tower.top_z - base_z
    faces: list[Face] = []
    for f in TOWER_BANDS:
        z = base_z + body * f
        faces += _band(tower.base, z - BAND_H_M, z, BAND_PROUD_M)
    side = math.dist(tower.base[0], tower.base[1])
    front = tower.front  # k20: a hajó tengelye szerint (a toronnyal együtt)
    for a, u, n, length in _edges(tower.base):
        cx, cy = a[0] + u[0] * length / 2, a[1] + u[1] * length / 2
        faces.append(Face("clock", _disc(cx, cy, n, base_z + body * CLOCK_AT,
                                         min(CLOCK_R_M, side * 0.28), WINDOW_PROUD_M)))
        belfry_h = min(body * 0.1, 5.0)
        faces.append(Face("window", _arched(cx, cy, u, n, base_z + body * BELFRY_AT
                                            - belfry_h / 2, min(1.8, side * 0.3), belfry_h,
                                            WINDOW_PROUD_M)))
        if n[0] * front[0] + n[1] * front[1] > 0.9:  # a főhomlokzat
            faces.append(Face("door", _arched(cx, cy, u, n, base_z, min(DOOR_W_M, side * 0.4),
                                              DOOR_H_M, WINDOW_PROUD_M)))
            faces.append(Face("window", _arched(cx, cy, u, n, base_z + body * 0.5,
                                                WINDOW_W_M, WINDOW_H_M, WINDOW_PROUD_M)))
    return faces
