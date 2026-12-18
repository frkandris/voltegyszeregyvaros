"""Egyszerű RGBA-raszterező helyi méteres koordinátákban (észak felül): sokszögkitöltés
(páros-páratlan szabály) és vastag vonal. A felszínborítási textúrához; stdlib-only."""

import math
from dataclasses import dataclass, field

from .png import encode_png

Color = tuple[int, int, int, int]


@dataclass
class Raster:
    width: int
    height: int
    x0: float  # a terület nyugati széle (m)
    y0: float  # déli széle
    x1: float  # keleti széle
    y1: float  # északi széle
    fill: Color = (0, 0, 0, 0)
    data: bytearray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not (self.x1 > self.x0 and self.y1 > self.y0):
            raise ValueError("a terület (x0 < x1, y0 < y1) nem lehet üres vagy fordított")
        self.data = bytearray(bytes(self.fill) * (self.width * self.height))

    @property
    def m_per_px(self) -> float:
        return (self.x1 - self.x0) / self.width

    def _fx(self, x: float) -> float:
        return (x - self.x0) / (self.x1 - self.x0) * self.width

    def _fy(self, y: float) -> float:
        return (self.y1 - y) / (self.y1 - self.y0) * self.height

    def to_pixel(self, x: float, y: float) -> tuple[int, int]:
        return (min(max(int(self._fx(x)), 0), self.width - 1),
                min(max(int(self._fy(y)), 0), self.height - 1))

    def get(self, px: int, py: int) -> Color:
        i = (py * self.width + px) * 4
        return tuple(self.data[i:i + 4])

    def _span(self, py: int, xa: int, xb: int, color: Color) -> None:
        xa, xb = max(xa, 0), min(xb, self.width - 1)
        if xa > xb:
            return
        i = (py * self.width + xa) * 4
        self.data[i:i + (xb - xa + 1) * 4] = bytes(color) * (xb - xa + 1)

    def fill_polygon(self, ring: list[tuple[float, float]], color: Color, *,
                     frame: "Raster | None" = None, offset: tuple[int, int] = (0, 0)) -> None:
        """Páros-páratlan kitöltés pixelközéppontokra (homorú sokszögre is jó). A `frame`
        egy nagyobb raszter, amelynek pixelrácsán számolunk (alapból ez a raszter), az
        `offset` ennek a raszternek a bal felső pixele abban: így egy kivágat pixelre
        pontosan ugyanazt adja, mint a teljes raszter ugyanott."""
        f, (ox, oy) = frame or self, offset
        pts = [(f._fx(x), f._fy(y)) for x, y in ring]
        n = len(pts)
        ys = [p[1] for p in pts]
        for py in range(max(int(min(ys)), oy), min(int(max(ys)) + 1, oy + self.height)):
            cy = py + 0.5
            xs = []
            for k in range(n):
                (ax, ay), (bx, by) = pts[k], pts[(k + 1) % n]
                if (ay <= cy < by) or (by <= cy < ay):
                    xs.append(ax + (cy - ay) * (bx - ax) / (by - ay))
            xs.sort()
            for a, b in zip(xs[::2], xs[1::2], strict=False):
                self._span(py - oy, math.ceil(a - 0.5) - ox, math.floor(b - 0.5) - ox, color)

    def draw_line(self, points: list[tuple[float, float]], width: float,
                  color: Color) -> None:
        """Vastag töröttvonal: szakaszonként `width` méter széles téglalap + kerek ízület."""
        half = width / 2
        for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
            length = math.hypot(bx - ax, by - ay)
            if length == 0:
                continue
            nx, ny = -(by - ay) / length * half, (bx - ax) / length * half
            self.fill_polygon([(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny),
                               (ax - nx, ay - ny)], color)
        for x, y in points:  # kerek ízület, hogy a töréspontokban ne legyen rés
            steps = 8
            self.fill_polygon([(x + half * math.cos(2 * math.pi * k / steps),
                                y + half * math.sin(2 * math.pi * k / steps))
                               for k in range(steps)], color)

    def to_png(self) -> bytes:
        return encode_png(self.width, self.height, bytes(self.data))

    def coverage(self, polygons: list[list[list[tuple[float, float]]]], samples: int) -> None:
        """Élsimított kitöltés egycsatornás maszkként (RGBA = v, v, v, v; Sydney k3 P2-6: a
        bináris vízmaszk 20 m-es pixelein a part közelről lépcsős volt): a pixel értéke a
        sokszögek által fedett területaránya. Soronként `samples` alsor, az alsoron a fedett
        szakasz vízszintesen pontosan (törtpixellel) számít. Egy sokszög gyűrűi (külső gyűrű +
        szigetek) páros-páratlan szabállyal; a sokszögek fedése az alsoronként egyesített
        intervallumok uniója (a k3 review P2-1-ig összeadódott és 1-nél vágódott: két átfedő
        sokszög egy 30%-os pixelt 60%-nak számolt). Két szomszédos vízfelület közös élén így
        sincs félig száraz sor. A fedett pixeleket felülírja, a többit nem bántja."""
        from array import array

        w, h, inc = self.width, self.height, 1.0 / samples
        spans: dict[tuple[int, int], list[tuple[float, float]]] = {}
        for rings in polygons:
            edges = []
            for ring in rings:
                pts = [(self._fx(x), self._fy(y)) for x, y in ring]
                edges += [(a, b) for a, b in zip(pts, pts[1:] + pts[:1], strict=True)
                          if a[1] != b[1]]
            if not edges:
                continue
            ylo = min(min(a[1], b[1]) for a, b in edges)
            yhi = max(max(a[1], b[1]) for a, b in edges)
            for py in range(max(int(ylo), 0), min(int(yhi) + 1, h)):
                for s in range(samples):
                    cy = py + (s + 0.5) * inc
                    xs = sorted(ax + (cy - ay) * (bx - ax) / (by - ay)
                                for (ax, ay), (bx, by) in edges
                                if (ay <= cy < by) or (by <= cy < ay))
                    for a, b in zip(xs[::2], xs[1::2], strict=False):
                        a, b = max(a, 0.0), min(b, float(w))
                        if a < b:
                            spans.setdefault((py, s), []).append((a, b))
        acc = array("f", bytes(4 * w * h))  # a szakaszvégek törtpixelei
        diff = array("f", bytes(4 * (w + 1) * h))  # a teljes pixelek soronkénti különbségsora
        for (py, _s), raw in spans.items():
            row, drow = py * w, py * (w + 1)
            merged: list[list[float]] = []
            for a, b in sorted(raw):
                if merged and a <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            for a, b in merged:
                ia, ib = int(a), int(b)
                if ia == ib:
                    acc[row + ia] += (b - a) * inc
                    continue
                acc[row + ia] += (ia + 1 - a) * inc
                diff[drow + ia + 1] += inc
                diff[drow + ib] -= inc
                if ib < w:
                    acc[row + ib] += (b - ib) * inc
        out = self.data
        for py in range(h):
            run, row, drow = 0.0, py * w, py * (w + 1)
            for px in range(w):
                run += diff[drow + px]
                v = acc[row + px] + run
                if v > 1e-6:
                    c = 255 if v >= 1.0 else round(255 * v)
                    i = 4 * (row + px)
                    out[i:i + 4] = bytes((c, c, c, c))

    def draw_line_aa(self, points: list[tuple[float, float]], width: float) -> None:
        """Élsimított vastag vonal egycsatornás maszkként (RGBA = v, v, v, v): a pixel közepének
        távolsága a vonaltól, fél pixeles átmenettel; átfedésnél a nagyobb érték marad (k14,
        #60: a patakmaszk a 7 m-es pixeleken lépcsőt rajzolt)."""
        px, half = self.m_per_px, width / 2
        for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
            dx, dy = bx - ax, by - ay
            seg = dx * dx + dy * dy or 1e-9
            ix0, iy1 = self.to_pixel(min(ax, bx) - half - px, min(ay, by) - half - px)
            ix1, iy0 = self.to_pixel(max(ax, bx) + half + px, max(ay, by) + half + px)
            reach = half + px / 2  # ennél távolabb a v 0 (k10 #513: csak a sor érintett szakasza)
            for iy in range(iy0, iy1 + 1):
                cy = self.y1 - (iy + 0.5) * px
                span = _capsule_row(ax, ay, bx, by, reach, cy)
                if span is None:
                    continue
                lo = max(ix0, math.floor((span[0] - self.x0) / px - 0.5))
                hi = min(ix1, math.ceil((span[1] - self.x0) / px - 0.5))
                for ix in range(lo, hi + 1):
                    cx = self.x0 + (ix + 0.5) * px
                    t = max(0.0, min(1.0, ((cx - ax) * dx + (cy - ay) * dy) / seg))
                    d = math.hypot(cx - ax - t * dx, cy - ay - t * dy)
                    v = round(255 * min(max((half - d) / px + 0.5, 0.0), 1.0))
                    i = (iy * self.width + ix) * 4
                    if v > self.data[i]:
                        self.data[i:i + 4] = bytes((v, v, v, v))


def _capsule_row(ax: float, ay: float, bx: float, by: float, r: float, y: float
                 ) -> tuple[float, float] | None:
    """A szakasz `r` sugarú kapszulájának (konvex) metszete az `y` vízszintes egyenessel: (x_min,
    x_max) vagy None. A két végpont köre és a szakasszal párhuzamos két él metszéspontjai közül a
    két szélső."""
    xs = []
    for cx, cy in ((ax, ay), (bx, by)):
        if abs(y - cy) <= r:
            w = math.sqrt(r * r - (y - cy) ** 2)
            xs += [cx - w, cx + w]
    dx, dy = bx - ax, by - ay
    n = math.hypot(dx, dy)
    if n > 0 and dy != 0:
        ox, oy = -dy / n * r, dx / n * r
        for sx, sy in ((ax + ox, ay + oy), (ax - ox, ay - oy)):
            t = (y - sy) / dy
            if 0.0 <= t <= 1.0:
                xs.append(sx + t * dx)
    elif n > 0 and abs(y - ay) <= r:  # vízszintes szakasz: a sáv a két végpont közt
        xs += [min(ax, bx), max(ax, bx)]
    return (min(xs), max(xs)) if xs else None
