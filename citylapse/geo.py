"""Koordináta-átváltások: WGS84 ↔ helyi méter, Web Mercator csempék, Terrarium-magasság."""

import math
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_008.8
_M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0


@dataclass(frozen=True)
class LocalProjection:
    """Ekvirektanguláris vetület egy középpont körül.

    Néhány km-es területen a hiba elhanyagolható, és a méterben mért x (kelet) /
    y (észak) közvetlenül Blender-egység lehet.
    """

    lat0: float
    lon0: float

    @property
    def _kx(self) -> float:
        return _M_PER_DEG * math.cos(math.radians(self.lat0))

    def to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self._kx, (lat - self.lat0) * _M_PER_DEG)

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        return (self.lat0 + y / _M_PER_DEG, self.lon0 + x / self._kx)


def lonlat_to_tile(lon: float, lat: float, zoom: int) -> tuple[float, float]:
    """Web Mercator csempekoordináta (törtrésszel: a csempén belüli helyzet)."""
    n = 2**zoom
    lat_r = math.radians(lat)
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n
    return (x, y)


def tile_to_lonlat(x: float, y: float, zoom: int) -> tuple[float, float]:
    n = 2**zoom
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    return (lon, lat)


def terrarium_elevation(r: int, g: int, b: int) -> float:
    """AWS Terrain Tiles „terrarium” kódolás → méter."""
    return r * 256.0 + g + b / 256.0 - 32768.0


def centroid(ring: list[tuple[float, float]]) -> tuple[float, float]:
    """A csúcsok átlaga (nem területi súlypont); feliratnak és távolságnak elég."""
    return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))


def point_in_ring(pt: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    """Páros-páratlan szabály (homorú sokszögre is jó)."""
    x, y = pt
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1], strict=True):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def distance_to_ring(pt: tuple[float, float], ring: list[tuple[float, float]]) -> float:
    """A pont távolsága a sokszögtől: belül 0, kívül a legközelebbi oldalig."""
    if point_in_ring(pt, ring):
        return 0.0
    px, py = pt
    best = math.inf
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1], strict=True):
        dx, dy = bx - ax, by - ay
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy)
                                               / (dx * dx + dy * dy)))
        best = min(best, math.hypot(px - ax - t * dx, py - ay - t * dy))
    return best


def _segment_distance(p, a, b) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy)
                                           / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


class SegmentIndex:
    """Töröttvonalak szakaszai rácsos térbeli indexben: a legközelebbi vonal távolsága
    egy ponttól, `reach` méteren belül (sok ház × sok útszakasz gyorsan)."""

    def __init__(self, polylines: list[list[tuple[float, float]]], cell: float):
        self.cell = cell
        self.cells: dict[tuple[int, int], list[tuple]] = {}
        for line in polylines:
            for a, b in zip(line, line[1:], strict=False):
                i0, i1 = sorted((int(a[0] // cell), int(b[0] // cell)))
                j0, j1 = sorted((int(a[1] // cell), int(b[1] // cell)))
                for i in range(i0, i1 + 1):
                    for j in range(j0, j1 + 1):
                        self.cells.setdefault((i, j), []).append((a, b))

    def distance(self, pt: tuple[float, float], reach: float) -> float | None:
        r = math.ceil(reach / self.cell)
        ci, cj = int(pt[0] // self.cell), int(pt[1] // self.cell)
        best = min((_segment_distance(pt, a, b)
                    for i in range(ci - r, ci + r + 1) for j in range(cj - r, cj + r + 1)
                    for a, b in self.cells.get((i, j), ())), default=math.inf)
        return best if best <= reach else None


def point_along(points: list[tuple[float, float]], dist: float) -> tuple[tuple, float]:
    """A vonal kezdetétől `dist` méterre lévő pont és a haladási irány (fok, 0 = észak,
    90 = kelet); a végén túl az utolsó pont."""
    for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
        n = math.hypot(bx - ax, by - ay)
        heading = math.degrees(math.atan2(bx - ax, by - ay))
        if dist <= n and n > 0:
            t = dist / n
            return (ax + (bx - ax) * t, ay + (by - ay) * t), heading
        dist -= n
    (ax, ay), (bx, by) = points[-2], points[-1]
    return (bx, by), math.degrees(math.atan2(bx - ax, by - ay))


def point_and_direction_along(points: list[tuple[float, float]], dist: float
                              ) -> tuple[tuple[float, float], tuple[float, float]]:
    """Mint a point_along, de a haladási irány egységvektorként (dx, dy) – a vonal mellé
    oldalra tolt tárgyakhoz (k22, Fowler k21 #11: a settlers saját másolata helyett)."""
    (x, y), heading = point_along(points, dist)
    h = math.radians(heading)
    return (x, y), (math.sin(h), math.cos(h))


def expand_bbox(bbox: dict, margin_m: float) -> dict:
    """A bbox kibővítése minden irányban `margin_m` méterrel (a domborzat a város körül
    tovább nyúlik, hogy ne látszódjon a széle)."""
    dlat = margin_m / _M_PER_DEG
    mid = math.radians((bbox["south"] + bbox["north"]) / 2)
    dlon = margin_m / (_M_PER_DEG * math.cos(mid))
    return {"south": bbox["south"] - dlat, "west": bbox["west"] - dlon,
            "north": bbox["north"] + dlat, "east": bbox["east"] + dlon}


def _polyline_length(line: list[tuple[float, float]]) -> float:
    return sum(math.dist(a, b) for a, b in zip(line, line[1:], strict=False))


def _samples(line: list[tuple[float, float]], step: float) -> list[tuple[float, float]]:
    n = max(int(_polyline_length(line) // step), 1)
    return [point_along(line, _polyline_length(line) * k / n)[0] for k in range(n + 1)]


def dedupe_parallel(lines: list[list[tuple[float, float]]], *, tol: float = 25.0,
                    min_length: float = 80.0, share: float = 0.5,
                    step: float = 10.0) -> list[list[tuple[float, float]]]:
    """Egy hálózat (pl. vasút) „egyvonalas” képe: a leghosszabbtól indulva csak az a vonal
    marad, amelynek pontjai többségükben (share) `tol` méternél messzebb vannak a már
    megtartottaktól – így a párhuzamos vágányok, kitérők és a remíz sínjei egyetlen
    pályává egyszerűsödnek; a `min_length`-nél rövidebb darabok kimaradnak."""
    kept: list[list[tuple[float, float]]] = []
    for line in sorted(lines, key=_polyline_length, reverse=True):
        if _polyline_length(line) < min_length:
            continue
        index = SegmentIndex(kept, cell=tol) if kept else None
        pts = _samples(line, step)
        near = sum(index is not None and index.distance(p, tol) is not None for p in pts)
        if near <= share * len(pts):
            kept.append(line)
    return kept


def main_network(lines: list[list[tuple[float, float]]], *, reach: float = 30.0,
                 seed: tuple[float, float] | None = None) -> list[list[tuple[float, float]]]:
    """A leghosszabb vonallal összefüggő vonalak (a végpontjuk `reach` méteren belül van
    egy már bekerült vonalhoz), hosszuk szerint csökkenő sorrendben: a külön álló
    darabok (pl. a skanzen kisvasútja) kimaradnak. `seed`: a leghosszabb helyett a ponthoz
    legközelebbi vonal hálózata (Szfv k16, #544: a végállomás csomópontja, ahol a sok vonal
    OSM-útjai nem egy összefüggő láncot adnak)."""
    rest = sorted(lines, key=_polyline_length, reverse=True)
    if not rest:
        return []
    if seed is not None:
        near = [(min(_segment_distance(seed, a, b) for a, b in zip(ln, ln[1:], strict=False)), i)
                for i, ln in enumerate(rest) if len(ln) > 1]
        if near:
            rest.insert(0, rest.pop(min(near)[1]))
    kept, rest = [rest[0]], rest[1:]
    grown = True
    while grown:
        grown = False
        index = SegmentIndex(kept, cell=reach)
        for line in list(rest):
            if any(index.distance(p, reach) is not None for p in (line[0], line[-1])):
                kept.append(line)
                rest.remove(line)
                grown = True
    return sorted(kept, key=_polyline_length, reverse=True)


def route_to(lines: list[list[tuple[float, float]]], goal: tuple[float, float], *,
             reach: float = 30.0) -> list[tuple[float, float]]:
    """Egy összefüggő útvonal, amely a céltól (pl. a végállomástól) legközelebb érő vonal
    végén ér véget: visszafelé mindig a leghosszabb csatlakozó (végpontja `reach` méteren
    belül) vonallal bővül, amíg van ilyen. A szerelvény ezen fut be a célba."""
    def nearest_end(line):
        return min(math.dist(line[0], goal), math.dist(line[-1], goal))

    rest = [list(map(tuple, ln)) for ln in lines]
    first = min(rest, key=nearest_end)
    rest.remove(first)
    route = first if math.dist(first[-1], goal) <= math.dist(first[0], goal) else first[::-1]
    while True:
        joins = [(ln if math.dist(ln[-1], route[0]) <= reach else ln[::-1]) for ln in rest
                 if min(math.dist(ln[0], route[0]), math.dist(ln[-1], route[0])) <= reach]
        if not joins:
            return route
        best = max(joins, key=_polyline_length)
        rest = [ln for ln in rest if ln not in (best, best[::-1])]
        route = best + route[1:] if best[-1] == route[0] else best + route


TRACK_START_TOL_M, TRACK_GOAL_TOL_M = 2.0, 50.0  # a track_path illesztési tűrése


def track_path(lines: list[list[tuple[float, float]]], start: tuple[float, float],
               goal: tuple[float, float], *, start_tol: float = TRACK_START_TOL_M,
               goal_tol: float = TRACK_GOAL_TOL_M) -> list[tuple[float, float]]:
    """A legrövidebb út a vágányhálózaton (a vonalak töréspontjai a csúcsok, a közös pont a
    csatlakozás) a `start`-hoz legközelebbi töréspontból az onnan elérhető, a `goal`-hoz
    legközelebbi töréspontig (k25, #281: a fővonal vége és a végállomás között a rövid
    vágánydarabokon át, nem egyenesen). Üres, ha a kezdő töréspont `start_tol`-nál, a cél
    `goal_tol`-nál messzebb van (Fowler/Google k25 #4: tűrés nélkül bármihez illesztett)."""
    import heapq

    key = lambda p: (round(p[0], 1), round(p[1], 1))  # noqa: E731
    graph: dict[tuple, list[tuple[float, tuple]]] = {}
    for line in lines:
        for a, b in zip(line, line[1:], strict=False):
            ka, kb = key(a), key(b)
            graph.setdefault(ka, []).append((math.dist(a, b), kb))
            graph.setdefault(kb, []).append((math.dist(a, b), ka))
    if not graph:
        return []
    src = min(graph, key=lambda p: math.dist(p, start))
    if math.dist(src, start) > start_tol:
        return []
    best, prev, todo = {src: 0.0}, {}, [(0.0, src)]
    while todo:
        d, p = heapq.heappop(todo)
        if d > best[p]:
            continue
        for w, q in graph[p]:
            if d + w < best.get(q, math.inf):
                best[q], prev[q] = d + w, p
                heapq.heappush(todo, (d + w, q))
    dst = min(best, key=lambda p: math.dist(p, goal))  # a `start`-ból elérhető részen
    if math.dist(dst, goal) > goal_tol:
        return []
    path = [dst]
    while path[-1] != src:
        path.append(prev[path[-1]])
    return path[::-1]


def densify(line: list[tuple[float, float]], step: float) -> list[tuple[float, float]]:
    """Közbülső pontok legfeljebb `step` méterenként (a töréspontok megmaradnak): a terepre
    fektetett szalag így nem bújik a domborzat alá a hosszú egyenes szakaszokon."""
    out = [tuple(line[0])]
    for a, b in zip(line, line[1:], strict=False):
        n = max(1, math.ceil(math.dist(a, b) / step))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
                for k in range(1, n + 1)]
    return out


def arrow_polygons(start: tuple[float, float], end: tuple[float, float], *, width: float,
                   head_len: float, head_width: float, segments: int) -> list[list[tuple]]:
    """Térképes nyíl (előrenyomulás): a szár `segments` egymás utáni téglalapja (sorban
    kirajzolhatók), majd a háromszög alakú fej, amelynek hegye az `end`."""
    (x0, y0), (x1, y1) = start, end
    length = math.hypot(x1 - x0, y1 - y0)
    dx, dy = (x1 - x0) / length, (y1 - y0) / length
    nx, ny = -dy, dx
    shaft = length - head_len
    polys = []
    for k in range(segments):
        a, b = shaft * k / segments, shaft * (k + 1) / segments
        polys.append([(x0 + dx * s + nx * o, y0 + dy * s + ny * o)
                      for s, o in ((a, -width / 2), (b, -width / 2), (b, width / 2),
                                   (a, width / 2))])
    bx, by = x0 + dx * shaft, y0 + dy * shaft
    polys.append([(bx - nx * head_width / 2, by - ny * head_width / 2), (x1, y1),
                  (bx + nx * head_width / 2, by + ny * head_width / 2)])
    return polys
