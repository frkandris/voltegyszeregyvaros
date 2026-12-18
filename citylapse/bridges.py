"""Hidak (Latos: a Lánchíd, a pontonhíd stb. a videó fontos szereplői): a víz fölötti
`bridge=yes` utak és vasutak hídpályája, a saját évüktől."""

import math
from collections.abc import Callable

from .landuse import Road

DECK_WIDTH = {"major": 14.0, "minor": 9.0, "track": 5.0, "rail": 8.0, "light_rail": 7.0}


def deck_outline(points: list[tuple[float, float]], width: float) -> list[tuple[float, float]]:
    """A középvonal körüli szalag körvonala (a töréspontokban a két szomszédos szakasz
    normálisának átlagával), óramutatóval ellentétesen."""
    half = width / 2
    left, right = [], []
    n = len(points)
    for i, (x, y) in enumerate(points):
        dirs = []
        for a, b in ((i - 1, i), (i, i + 1)):
            if 0 <= a and b < n:
                (ax, ay), (bx, by) = points[a], points[b]
                length = math.hypot(bx - ax, by - ay) or 1.0
                dirs.append(((bx - ax) / length, (by - ay) / length))
        dx = sum(d[0] for d in dirs) / len(dirs)
        dy = sum(d[1] for d in dirs) / len(dirs)
        norm = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / norm * half, dx / norm * half
        left.append((x + nx, y + ny))
        right.append((x - nx, y - ny))
    return right + left[::-1]


def water_bridges(roads: list[Road], years: list[float], ground: Callable[[float, float], float],
                  water_level: float, margin: float = 0.5) -> list[dict]:
    """A hídként jelölt utak közül azok, amelyek alatt (a középvonal mentén mintázva)
    víz van; évük a megadott (az utakéval azonos módon számolt) évszám."""
    out = []
    for road, year in zip(roads, years, strict=True):
        if not road.bridge:
            continue
        samples = []
        for (ax, ay), (bx, by) in zip(road.points, road.points[1:], strict=False):
            steps = max(1, int(math.hypot(bx - ax, by - ay) // 5))
            samples += [(ax + (bx - ax) * k / steps, ay + (by - ay) * k / steps)
                        for k in range(steps + 1)]
        if any(ground(x, y) < water_level + margin for x, y in samples):
            out.append({"name": road.name, "kind": road.kind, "year": year,
                        "width": DECK_WIDTH.get(road.kind, 9.0),
                        "points": [[round(x, 2), round(y, 2)] for x, y in road.points]})
    return out
