"""Part menti töltés (gát) és mobilgát geometriája (7. kör, a tulajdonos: „a gát nem ott
volt, és nem ilyen hosszú, és nem ilyen alakú … keresztmetszetében háromszög alakú volt, és
követte a partnak a vonalát”; a bontásnál „pillanatra kilátszanak ilyen dolgok a földből”).

A töltés egy nyomvonal (a part vonala) mentén kihúzott keresztmetszet (trapéz: talp, rézsű,
korona), szakaszokra bontva. Minden szakasznak két alakja van: a „lent” (minden pont a terep
alatt, `SINK_M`-mel) és a „fent” (a terepre ültetett keresztmetszet). A Blender ezt
alakkulccsal (shape key) animálja 0 → 1-ig: a töltés a saját nyomvonalán, a terepet követve
nő ki és süllyed vissza, nem mozgó dobozok bújnak ki a földből. Tiszta Python, tesztelhető.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

from .geo import densify
from .interp import smoothstep

Profile = list[tuple[float, float]]  # (keresztirányú eltolás m, magasság m), balról jobbra
SINK_M = 1.5  # a „lent” alak ennyivel a terep alatt (a terepháló és a mintavétel eltérése)
STEP_M = 6.0  # a nyomvonal mintavétele
BOUND_STEP_M = 1.0  # a szomszéd metszetek felé ilyen sűrűn nézi a terep magasságát (strip_mesh)


def trapezoid(height: float, base: float, crest: float) -> Profile:
    """Trapéz keresztmetszet: talpszélesség, koronaszélesség, magasság."""
    return [(-base / 2, 0.0), (-crest / 2, height), (crest / 2, height), (base / 2, 0.0)]


def wall_profile(height: float, thick: float) -> Profile:
    """Függőleges fal (mobilgát): téglalap keresztmetszet."""
    return [(-thick / 2, 0.0), (-thick / 2, height), (thick / 2, height), (thick / 2, 0.0)]


def sections(line: list[tuple[float, float]], step: float = STEP_M
             ) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """(pont, balra mutató egységnormális) a nyomvonal mentén; a töréspontokban a két
    szomszédos szakasz irányának átlaga (a keresztmetszet nem csavarodik meg)."""
    pts = densify(line, step)
    out = []
    for i, p in enumerate(pts):
        a, b = pts[max(i - 1, 0)], pts[min(i + 1, len(pts) - 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy) or 1.0
        out.append((p, (-dy / n, dx / n)))
    return out


@dataclass(frozen=True)
class StripMesh:
    up: list[tuple[float, float, float]]  # a kész alak
    down: list[tuple[float, float, float]]  # a terep alá süllyesztett alak (ugyanaz a topológia)
    faces: list[tuple[int, ...]]
    # a lap fajtája: "crest" (korona: sétány, a fal teteje), "neg" / "pos" (a negatív, illetve
    # pozitív eltolású oldal rézsűje: a nyomvonal irányától jobbra / balra), "cap" (a vége)
    kinds: list[str]


def strip_mesh(secs, profile: Profile,
               ground: Callable[[float, float], tuple[float, float]], *,
               scale_z: float = 1.0, sink: float = SINK_M) -> StripMesh:
    """A keresztmetszet kihúzva a `secs` metszetek között, a két végén lezárva. A
    magasságok `scale_z`-vel szorozva (a táj függőleges túlzása). A `ground` a terep (legalsó,
    legfelső) magassága a pontban (HeightGrid.sample_bounds; k19: a terepháló cellája bármelyik
    átlója mentén bomolhat háromszögre): a profil a legfelsőre ül, a talp és az elrejtett alak a
    legalsó alá kerül."""
    up, down, faces, kinds = [], [], [], []
    m = len(profile)
    for s, ((x, y), (nx, ny)) in enumerate(secs):
        for off, h in profile:
            px, py = x + nx * off, y + ny * off
            # a két szomszéd metszet felé eső szakaszon is (Codex k19 #2: a lap belsejében a
            # terep gerince átbökött): a lineáris lap így a teljes szakaszon fölötte/alatta marad
            reach = [(px, py)]
            for t in (s - 1, s + 1):
                if 0 <= t < len(secs):
                    (qx, qy), (mx, my) = secs[t]
                    qx, qy = qx + mx * off, qy + my * off
                    n = max(1, math.ceil(math.dist((px, py), (qx, qy)) / BOUND_STEP_M))
                    reach += [(px + (qx - px) * i / n, py + (qy - py) * i / n)
                              for i in range(1, n + 1)]
            bounds = [ground(*q) for q in reach]
            lo, hi = min(b[0] for b in bounds), max(b[1] for b in bounds)
            # a talppontok is kissé a terep alá: a lejtős parton se lebegjen a töltés széle
            up.append((px, py, hi + h * scale_z if h > 0 else lo - sink))
            down.append((px, py, lo - sink))
    for s in range(len(secs) - 1):
        for k in range(m - 1):
            a, b = s * m + k, s * m + k + 1
            faces.append((a, b, b + m, a + m))
            (o0, h0), (o1, h1) = profile[k], profile[k + 1]
            kinds.append("crest" if h0 > 0 and h1 > 0 else ("neg" if o0 + o1 < 0 else "pos"))
    last = (len(secs) - 1) * m
    faces += [tuple(range(m - 1, -1, -1)), tuple(range(last, last + m))]
    kinds += ["cap", "cap"]
    return StripMesh(up, down, faces, kinds)


def split_sections(secs, count: int) -> list[list]:
    """A metszetek `count` egymás utáni, egy metszetben átfedő darabra (hézag nélkül)."""
    count = max(1, min(count, len(secs) - 1))
    bounds = [round(i * (len(secs) - 1) / count) for i in range(count + 1)]
    return [secs[a:b + 1] for a, b in zip(bounds, bounds[1:], strict=False)]


def staged(k: int, count: int, start: float, end: float, *, overlap: float = 3.0
           ) -> tuple[float, float]:
    """A k-adik (0-tól) darab saját (kezdet, vég) ideje egy `start`–`end` közti, a nyomvonal
    egyik végétől a másikig haladó munkában; a darab `overlap` szomszédnyi ideig nő."""
    span = (end - start) / (count + overlap - 1)
    return start + k * span, start + (k + overlap) * span


def smooth01(u: float) -> float:
    """= interp.smoothstep (0..1-re szorítva; a régi név a hívók miatt marad)."""
    return smoothstep(u)


# a mobilgát-fejezet (`wall` effekt) szakaszai az effekt idejének arányában (kutatas-k7 2.4:
# 2012 októberétől bontják a Péter Pál–Bem utcai 333 m-t, 2013 márciusában próbaként, júniusban
# az árvízkor áll fel a mobilfal): bontás, a fal felállása, kitartás, lebontás
DYKE_HEIGHT_M, DYKE_BASE_M, DYKE_CREST_M = 3.0, 20.0, 7.5  # a töltés keresztmetszete
# a résfal fejgerendája és a korzó: a bontás és a fal lebontása után is ott marad, a töltés
# koronájával azonos szélességben (k14, #50: a 4 m-es gerenda a távolodásnál résnek látszott)
BEAM_HEIGHT_M, BEAM_WIDTH_M = 0.6, DYKE_CREST_M
DYKE_RISE_SHARE = 0.6  # a töltés az effekt idejének ennyi része alatt épül fel végig (8. kör:
# 0,8-nál a kamera közvetlenül a kész töltés után indult)
# k14 (#67, a tulajdonos: „mobilgát is” túl egyszerre a fotóval): korábban áll fel, hogy a fotó
# utána, a fal lebontása előtt jöjjön (0,45 / 0,55–0,68 volt)
DIG = (0.0, 0.35)
WALL_UP = (0.42, 0.52)
WALL_DOWN = (0.90, 1.0)


def wall_phases(start: float, end: float) -> dict[str, tuple[float, float]]:
    """A bontás, a fal felállása és lebontása képkockában (`start`–`end`: az effekt ideje)."""
    span = end - start
    return {name: (start + a * span, start + b * span)
            for name, (a, b) in (("dig", DIG), ("up", WALL_UP), ("down", WALL_DOWN))}


def near_line(point: tuple[float, float], line: list[tuple[float, float]], reach: float) -> bool:
    """A pont legfeljebb `reach` méterre van a vonaltól (a töltés mely darabjait bontják)."""
    px, py = point
    for (ax, ay), (bx, by) in zip(line, line[1:], strict=False):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / ((dx * dx + dy * dy) or 1.0)))
        if math.hypot(px - ax - t * dx, py - ay - t * dy) <= reach:
            return True
    return False


DYKE_PIECE_M = 30.0  # ilyen hosszú darabokban nő ki és bontják
DIG_REACH_M = 15.0  # a mobilgát vonalától ennyire eső töltésdarabokat bontják


def dyke_pieces(line):
    """A töltés darabjai (egyenként nőnek ki és bontják őket)."""
    from .rail import line_length

    return split_sections(sections(line), max(1, round(line_length(line) / DYKE_PIECE_M)))


def dug_pieces(pieces, wall_line) -> list[int]:
    """A mobilgát vonala menti (kibontott) darabok sorszáma, hézag nélkül az elsőtől az utolsóig
    (review k12: a fal – `wall_spine` – a köztes, ép darabokon is átfutott volna)."""
    near = [k for k, piece in enumerate(pieces)
            if near_line(piece[len(piece) // 2][0], wall_line, DIG_REACH_M)]
    return list(range(near[0], near[-1] + 1)) if near else []


def wall_spine(dyke_line, wall_line) -> list[tuple[float, float]]:
    """A mobilgát vonala: a kibontott töltésdarabok gerince (issue #21, a tulajdonos: „a
    mobilgátban rések vannak, meg a szélén is” – a fal a saját konfigvonalán futott, a két vége nem
    érte el a megmaradó töltést, és egy törésnél eltért tőle). Üres, ha nincs kibontott darab."""
    pieces = dyke_pieces(dyke_line)
    dug = dug_pieces(pieces, wall_line)
    if not dug:
        return []
    out: list[tuple[float, float]] = []
    for k in range(dug[0], dug[-1] + 1):  # a darabok egy metszetben átfednek: az ismétlés kimarad
        for point, _normal in pieces[k]:
            if not out or math.dist(out[-1], point) > 1e-9:
                out.append(tuple(point))
    return out
