"""Töréspontos (szakaszonként lineáris) interpoláció; a proxy-évszám és az idővonal közös alapja."""

import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence

Keys = Sequence[tuple[float, float]]


def smoothstep(t: float) -> float:
    """Lágy átmenet 0..1 között (a végeken nulla meredekséggel); a bemenet 0..1-re szorítva. A
    projekt egyetlen számoló smoothstepje (Fowler k14: hat másolat volt; Fowler k19-2: a roman,
    a rail, a photos és a years másolata is ezt hívja); a node-gráfoké a formulas.smooth01, a
    blender_contract-é a sajátja (az csak stdlib-et használhat, és nem importálhat a
    csomagból)."""
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def validate_keys(keys: Keys) -> None:
    if len(keys) < 2:
        raise ValueError("legalább két töréspont kell")
    xs = [x for x, _ in keys]
    if any(b <= a for a, b in zip(xs, xs[1:], strict=False)):
        raise ValueError("a töréspontok szigorúan növekvő sorrendben legyenek")


def piecewise(keys: Keys, x: float, ease: Callable[[float], float] | None = None) -> float:
    """A töréspontok között lineáris (vagy `ease`-szel lágyított) átmenet, kívül a szélső érték."""
    xs = [k for k, _ in keys]
    if x <= xs[0]:
        return keys[0][1]
    if x >= xs[-1]:
        return keys[-1][1]
    i = bisect_right(xs, x)
    (x0, y0), (x1, y1) = keys[i - 1], keys[i]
    t = (x - x0) / (x1 - x0)
    return y0 + (y1 - y0) * (ease(t) if ease else t)


FIRST_BISECT_STEPS = 60  # a Timeline.frame_at felezésének lépésszáma (a #446 előtti algoritmus)


class PiecewiseTable:
    """Előkészített keresőtábla a `piecewise`-hoz (#446): a töréspontok x- és y-listája egyszer,
    nem hívásonként. Az `at` bitre ugyanazt adja, mint a `piecewise`; a `first_at_least` a
    régi teljes felezés lépéseit szimulálja, de csak a célt tartalmazó szakaszon számol."""

    def __init__(self, keys: Keys):
        self.keys = [tuple(k) for k in keys]
        self.xs = [x for x, _ in self.keys]
        self.ys = [y for _, y in self.keys]
        self.monotone = all(b >= a for a, b in zip(self.ys, self.ys[1:], strict=False))

    def at(self, x: float, ease: Callable[[float], float] | None = None) -> float:
        xs, keys = self.xs, self.keys
        if x <= xs[0]:
            return keys[0][1]
        if x >= xs[-1]:
            return keys[-1][1]
        i = bisect_right(xs, x)
        (x0, y0), (x1, y1) = keys[i - 1], keys[i]
        t = (x - x0) / (x1 - x0)
        return y0 + (y1 - y0) * (ease(t) if ease else t)

    def first_at_least(self, y: float, ease: Callable[[float], float] | None = None,
                       steps: int = FIRST_BISECT_STEPS) -> float:
        """Mint a #446 előtti Timeline.frame_at: [xs[0], xs[-1]] `steps` lépéses felezése az
        `at(x) < y` feltételre, a végén a két határ átlaga; a széleken a szélső x (a legkorábbi
        megfelelő hely, álló szakasznál az eleje). A célt tartalmazó szakaszon kívüli
        felezőpontokról a monoton táblából dönt, így az eredmény bitre a régi."""
        keys = self.keys
        lo, hi = float(self.xs[0]), float(self.xs[-1])
        if y <= keys[0][1]:
            return lo
        if y >= keys[-1][1]:
            return hi
        j = bisect_left(self.ys, y) if self.monotone else -1
        # a szakasz előtti kulcsok kerekített értéke se érhesse el a célt (néhány ulp-nyi
        # biztonsági köz); ha ez nincs meg, vagy nem monoton a tábla: a teljes régi felezés
        if j < 1 or not y - self.ys[j - 1] > 8 * math.ulp(max(abs(y), abs(self.ys[j - 1]))):
            for _ in range(steps):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if self.at(mid, ease) < y else (lo, mid)
            return (lo + hi) / 2
        (x0, y0), (x1, y1) = keys[j - 1], keys[j]
        dx, dy = x1 - x0, y1 - y0
        for _ in range(steps):
            mid = (lo + hi) / 2
            if mid <= x0:  # a szakasz előtt: az érték legfeljebb y0 < y
                below = True
            elif mid >= x1:  # a szakasz végén és utána: legalább y1 >= y
                below = False
            else:  # a szakaszon belül: a piecewise képlete betű szerint
                t = (mid - x0) / dx
                below = y0 + dy * (ease(t) if ease else t) < y
            lo, hi = (mid, hi) if below else (lo, mid)
        return (lo + hi) / 2
