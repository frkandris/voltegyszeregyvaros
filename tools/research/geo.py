"""Földrajzi segédek: távolság, láncolt csoportosítás, OSM-elem befoglaló téglalapja."""

from __future__ import annotations

import math


def dist_m(a: tuple[float, float], b: tuple[float, float], *, mean_lat: bool = True) -> float:
    """Közelítő távolság méterben (egyenlítői közelítés városméretben elég).

    ``mean_lat=True``: a két pont átlagszélességével (Sydney-eszközök); ``False``: az ``a`` pont
    szélességével (a Székesfehérvár-gazetteer eredeti képlete)."""
    lat = (a[0] + b[0]) / 2 if mean_lat else a[0]
    dy = (a[0] - b[0]) * 111_320
    dx = (a[1] - b[1]) * 111_320 * math.cos(math.radians(lat))
    return math.hypot(dx, dy)


def cluster(pts: list[dict], gap: float) -> list[list[dict]]:
    """Láncolt (single-linkage) csoportosítás ``gap`` méteres küszöbbel, rácsos gyorsítással.

    A pontok ``lat``/``lon`` kulcsú szótárak; a távolság az ``a`` pont szélességével számol."""
    cell = gap / 111_320
    grid: dict[tuple[int, int], list[int]] = {}
    for i, p in enumerate(pts):
        grid.setdefault((int(p["lat"] / cell), int(p["lon"] / cell)), []).append(i)
    seen, out = set(), []
    for i in range(len(pts)):
        if i in seen:
            continue
        stack, grp = [i], []
        seen.add(i)
        while stack:
            j = stack.pop()
            grp.append(pts[j])
            gy, gx = int(pts[j]["lat"] / cell), int(pts[j]["lon"] / cell)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    for k in grid.get((gy + dy, gx + dx), []):
                        if (
                            k not in seen
                            and dist_m(
                                (pts[j]["lat"], pts[j]["lon"]),
                                (pts[k]["lat"], pts[k]["lon"]),
                                mean_lat=False,
                            )
                            <= gap
                        ):
                            seen.add(k)
                            stack.append(k)
        out.append(grp)
    return out


def to_xy(pts, lat0, lon0):
    return [
        ((lon - lon0) * 111320.0 * math.cos(math.radians(lat0)), (lat - lat0) * 110574.0)
        for lat, lon in pts
    ]


def hull(points):
    p = sorted(set(points))
    if len(p) < 3:
        return p

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lo, hi = [], []
    for q in p:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], q) <= 0:
            lo.pop()
        lo.append(q)
    for q in reversed(p):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], q) <= 0:
            hi.pop()
        hi.append(q)
    return lo[:-1] + hi[:-1]


def min_rect(xy):
    """Minimális befoglaló téglalap: (hossz, szélesség, hossztengely-azimut 0–180°, É=0, K=90)."""
    h = hull(xy)
    if len(h) < 3:
        return None
    best = None
    for i in range(len(h)):
        (x1, y1), (x2, y2) = h[i], h[(i + 1) % len(h)]
        a = math.atan2(y2 - y1, x2 - x1)
        c, s = math.cos(a), math.sin(a)
        us = [x * c + y * s for x, y in h]
        vs = [-x * s + y * c for x, y in h]
        w, l_ = max(us) - min(us), max(vs) - min(vs)
        if best is None or w * l_ < best[0]:
            az_u = math.degrees(math.atan2(c, s)) % 180
            best = (w * l_, w, l_, az_u) if w >= l_ else (w * l_, l_, w, (az_u + 90) % 180)
    return round(best[1], 1), round(best[2], 1), round(best[3])


def element_points(e: dict) -> list[tuple[float, float]]:
    """Egy Overpass-elem (``out geom``) pontjai: node, way vagy reláció külső gyűrűi."""
    if e["type"] == "node":
        return [(e["lat"], e["lon"])]
    if e["type"] == "way":
        return [(g["lat"], g["lon"]) for g in e.get("geometry", []) if g]
    ways = [m for m in e.get("members", []) if m["type"] == "way" and m.get("geometry")]
    outer = [m for m in ways if m.get("role") == "outer"] or ways
    return [(g["lat"], g["lon"]) for m in outer for g in m["geometry"] if g]


def footprint(e: dict) -> dict:
    pts = element_points(e)
    if not pts:
        return {}
    lat0 = sum(p[0] for p in pts) / len(pts)
    lon0 = sum(p[1] for p in pts) / len(pts)
    out = {"lat": round(lat0, 6), "lon": round(lon0, 6), "n_points": len(pts)}
    r = min_rect(to_xy(pts, lat0, lon0)) if len(pts) >= 3 else None
    if r:
        out.update(length_m=r[0], width_m=r[1], axis_deg=r[2])
    return out
