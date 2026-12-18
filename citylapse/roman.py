"""A város előtörténete (7. kör, a tulajdonos: „Szentendre létezett már a szerb bevándorlás
előtt … római korból itt dolgokat”): a római tábor (Ulcisia Castra) és a középkori falu
(Szent András falva) alaprajza tiszta Pythonban; a Blender (blender/scenekit/effects.py)
ezeket a töltésnél is használt alakkulcsos darabokként (citylapse.embankment) építi fel.

Források: docs/kutatas-k7.md 1. (a tábor sarkai, 205 × 134 m, ÉNy–DK tengely, kapuk; a
középkori falu a Templomdomb körül). A belső beépítés a római táborok szokásos rendje
(principia középen, a barakkok sorai a via principalis két oldalán), nem feltárási adat.
"""

import math
import zlib
from dataclasses import dataclass

from .geo import centroid
from .interp import smoothstep

Point = tuple[float, float]


@dataclass(frozen=True)
class Block:
    """Egy hasáb: a `line` mentén (két pont: a hossztengely két vége) `width` széles,
    `height` magas; `kind`: wall | tower | principia | barrack | house | church."""

    kind: str
    line: list[Point]
    width: float
    height: float
    ridge: float = 0.0  # k23 (#230): a nyeregtető gerince (0: lapos tetejű hasáb)


WALL_H_M, WALL_W_M = 5.0, 3.5  # kőfal (a valódi ~4–5 m magas, 1,5–2 m vastag; vastagítva)
TOWER_M, TOWER_H_M = 9.0, 8.5  # sarok- és közbenső tornyok
GATE_GAP_M = 12.0  # a kapunyílás a fal közepén
CORNER_R = 0.12  # a sarkok lekerekítése az oldalhossz arányában
PRINCIPIA_M = (34.0, 44.0, 6.5)  # parancsnoki épület (szélesség, hossz, magasság)
BARRACK_W_M, BARRACK_H_M = 9.0, 4.5
BARRACK_ROWS = 4  # soronként ennyi barakk a via principalis mindkét oldalán


def _lerp(a: Point, b: Point, t: float) -> Point:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _rounded_ring(corners: list[Point], r: float, steps: int = 3) -> list[Point]:
    """A sokszög sarkai lekerekítve (a római tábor „kártyalap” alakja)."""
    out = []
    n = len(corners)
    for i, c in enumerate(corners):
        prev, nxt = corners[i - 1], corners[(i + 1) % n]
        a = _lerp(c, prev, r / max(math.dist(c, prev), 1e-6))
        b = _lerp(c, nxt, r / max(math.dist(c, nxt), 1e-6))
        for k in range(steps + 1):  # másodfokú Bézier a sarokpont körül
            t = k / steps
            p1, p2 = _lerp(a, c, t), _lerp(c, b, t)
            out.append(_lerp(p1, p2, t))
    return out


def castrum(corners: list[Point]) -> list[Block]:
    """A tábor alaprajza a négy sarokból (bármely körüljárással): lekerekített sarkú fal,
    kapunyílással minden oldal közepén; tornyok a sarkokon, a kapuk két oldalán és az oldalak
    negyedeiben; középen a principia, körülötte a barakkok."""
    blocks: list[Block] = []
    side = min(math.dist(a, b) for a, b in zip(corners, corners[1:] + corners[:1], strict=True))
    ring = _rounded_ring(corners, CORNER_R * side)
    n = len(ring)
    per = len(ring) // len(corners)  # gyűrűpont oldalanként (sarokív + egyenes)
    for s in range(len(corners)):  # oldalanként a sarokív végétől a következő sarokív elejéig
        a, b = ring[s * per + per - 1], ring[((s + 1) * per) % n]
        length = math.dist(a, b)
        gap = GATE_GAP_M / 2 / max(length, 1e-6)
        blocks.append(Block("wall", [a, _lerp(a, b, 0.5 - gap)], WALL_W_M, WALL_H_M))
        blocks.append(Block("wall", [_lerp(a, b, 0.5 + gap), b], WALL_W_M, WALL_H_M))
        for t in (0.5 - gap - 0.02, 0.5 + gap + 0.02, 0.25, 0.75):  # kapu- és közbenső tornyok
            blocks.append(_tower(_lerp(a, b, t), a, b))
    for s in range(len(corners)):  # a lekerekített sarkok fala és saroktornya
        arc = ring[s * per:s * per + per]
        for p, q in zip(arc, arc[1:], strict=False):
            blocks.append(Block("wall", [p, q], WALL_W_M, WALL_H_M))
        blocks.append(_tower(arc[len(arc) // 2], arc[0], arc[-1]))
    blocks += _interior(corners)
    return blocks


def _tower(p: Point, a: Point, b: Point) -> Block:
    d = math.dist(a, b) or 1.0
    ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d
    h = TOWER_M / 2
    return Block("tower", [(p[0] - ux * h, p[1] - uy * h), (p[0] + ux * h, p[1] + uy * h)],
                 TOWER_M, TOWER_H_M)


def _interior(corners: list[Point]) -> list[Block]:
    """Principia középen (a hossztengely irányában), a barakkok a rövid oldallal
    párhuzamosan, a via principalis (a rövid tengely) két oldalán."""
    c = centroid(corners)
    sides = list(zip(corners, corners[1:] + corners[:1], strict=True))
    (la, lb) = max(sides, key=lambda ab: math.dist(*ab))  # egy hosszú oldal
    length = math.dist(la, lb)
    ux, uy = (lb[0] - la[0]) / length, (lb[1] - la[1]) / length  # a hossztengely iránya
    vx, vy = -uy, ux
    short = min(math.dist(*ab) for ab in sides)
    pw, pl, ph = PRINCIPIA_M
    blocks = [Block("principia", [(c[0] - ux * pl / 2, c[1] - uy * pl / 2),
                                  (c[0] + ux * pl / 2, c[1] + uy * pl / 2)], pw, ph)]
    span = short * 0.30  # a barakk hossza a rövid tengely mentén
    for side in (-1, 1):  # a principia két oldalán, a hossztengely mentén sorban
        for k in range(BARRACK_ROWS):
            along = side * (pl / 2 + 10.0 + k * (BARRACK_W_M + 7.0) + BARRACK_W_M / 2)
            for across in (-1, 1):  # a via praetoria két oldalán
                mx = c[0] + ux * along + vx * across * (span / 2 + 6.0)
                my = c[1] + uy * along + vy * across * (span / 2 + 6.0)
                blocks.append(Block("barrack", [(mx - vx * span / 2, my - vy * span / 2),
                                                (mx + vx * span / 2, my + vy * span / 2)],
                                    BARRACK_W_M, BARRACK_H_M))
    return blocks


VILLAGE_HOUSES = 34
# k23 (#230, a tulajdonos: „a templomnak legalább tornya legyen, a házaknak meg teteje”;
# docs/kutatas-k23-anyagok.md 3.1–3.2): szélesség, hossz, eresz, gerinc (m, nagyítva). A ház
# meszelt sövény- vagy sárfal 50°-os nádtetővel (a gerinc 2,8 + 3,5 · tan 50°); a templom
# hajója 52°-os zsindelytetővel, a nyugati végén négyzetes kőtorony (≈ 2× a hajó gerince; a
# mai Szent János-torony 28,91 m). Low-poly: minden tető nyeregtető (gable_profile), a torony
# sisakja is – a kutatás gúlasisakja helyett egy 6 m-es nyeregsisak
HOUSE_M = (7.0, 11.0, 2.8, 7.0)
# k24 (#245, a tulajdonos: „a szent andrás templom túl karcsú”): a kutatás valódi méretei (hajó
# 10 × 20 m, torony 6 × 6 m, 26 m) a táj 2×-es függőleges nagyításával 52 m-es, 6 m széles
# tornyot adtak (8,7 : 1). Mint a házakét, a templom alaprajzát is nagyítjuk (hajó 12 × 26 m, a
# ház 77 m²-ének ~4×-e), a tornyot pedig szélesítjük és alacsonyítjuk: 9,5 m széles, 15,5 m-es
# kőtest (3 m-rel a hajó gerince fölött) és 4 m-es sisak – a képen 39 m magas, ~4 : 1, ahogy a
# valódi, nagyítás nélküli falusi torony (26 : 6 m) látszik. A hajó eresze 5,5 m, a tető 49°-os.
CHURCH_M = (12.0, 26.0, 5.5, 12.5)  # a kis középkori templom hajója
BELFRY_M = (9.5, 9.5, 15.5, 19.5)  # a torony: 15,5 m-es kőtest, 4 m-es nyeregsisak
VILLAGE_MIN_R = 32.0  # a templom közepétől a ház legalább ennyire


def gable_profile(width: float, eave: float, ridge: float) -> list[tuple[float, float]]:
    """A nyeregtetős hasáb keresztmetszete (eltolás, magasság): fal az ereszig, onnan a
    gerincig (citylapse.embankment.strip_mesh: a két tetősík „crest”, a vége oromfal)."""
    return [(-width / 2, 0.0), (-width / 2, eave), (0.0, ridge), (width / 2, eave),
            (width / 2, 0.0)]


def _u(seed: str) -> float:
    return zlib.crc32(seed.encode()) / 0xFFFFFFFF


VILLAGE_SPACING_M = 13.0  # két ház közepe legalább ennyire
VILLAGE_MAX_DROP_M = 3.5  # a ház sarkai közti szintkülönbség (a nagyított terepen) legfeljebb

# k24 (#246, a tulajdonos: „teljesen random vannak lerakva a házak, és ráadásul ilyen távol
# egymástól … tudsz egy pici falut rögtönözni itt, úttal, térrel? … 3 nagyon szabályos sugárút
# volt, az is fura”): orsós útifalu. A főutca enyhén ívelő másodfokú Bézier-görbe (a pontok a
# templom közepétől, m; x kelet, y észak): a Templomdomb gerincén nyugatról jön, a templom előtt
# (délre) orsós térré tágul, és keletre, a Duna felé lejt; a dűlőút a tér nyugati végétől
# délnek, a földek felé fut. Az utca a kamera (25°-os irány) képén keresztben áll, így a falu
# kitölti a kép szélességét (plan_check „a falu mérete”), és a templom mögötti (északi) rész –
# ahol a címke áll – üres marad.
VILLAGE_STREET = ((-200.0, -40.0), (0.0, -15.0), (195.0, -110.0))
VILLAGE_LANE_FROM_T = 0.36  # a dűlőút a főutca ennyiedénél ágazik le …
VILLAGE_LANE = ((-80.0, -105.0), (-62.0, -185.0))  # … és ezeken át fut (Bézier-pontok)
VILLAGE_STREET_HALF_M, VILLAGE_LANE_HALF_M = 3.5, 2.5  # a földút félszélessége
# a tér: a főutca ilyen hosszan (m) tágul ki, a templom felé ennyivel, a túloldalra ennyivel
VILLAGE_SQUARE_M = (110.0, 28.0, 7.0)
VILLAGE_LANE_STEP_M = 4.0  # a földút középvonalának pontjai ennyire
VILLAGE_PLOT_M = (16.0, 22.0)  # a telek utcafrontja (a házak közti távolság az utca mentén)
VILLAGE_SETBACK_M = (1.5, 7.5)  # az út széle és a ház közti előkert
VILLAGE_ALONG_SHARE = 0.25  # a házak ekkora része áll hosszában az utcán (a többi oromfallal)
VILLAGE_TURN_DEG = 10.0  # a ház tengelye legfeljebb ennyivel tér el az utcára merőlegestől
VILLAGE_SHIFT_M = 3.0  # a ház legfeljebb ennyivel csúszik el a telek közepétől az utca mentén
VILLAGE_EMPTY_SHARE = 0.12  # a telkek ekkora része üres (kert, rét) – ne legyen merev sor


@dataclass(frozen=True)
class Lane:
    """A falu földútja: a középvonal pontjai (VILLAGE_LANE_STEP_M-enként) és pontonként a bal és a
    jobb oldali félszélesség (a téren kiszélesedik); `kind`: street | lane."""

    kind: str
    line: tuple[Point, ...]
    left: tuple[float, ...]
    right: tuple[float, ...]


def _bezier(p0: Point, p1: Point, p2: Point, t: float) -> Point:
    a, b, c = (1 - t) ** 2, 2 * t * (1 - t), t * t
    return (a * p0[0] + b * p1[0] + c * p2[0], a * p0[1] + b * p1[1] + c * p2[1])


def _resample(pts: list[Point], step: float) -> list[Point]:
    """A töröttvonal pontjai egyenlő (`step`) ívhosszanként."""
    out, carry = [pts[0]], 0.0
    for a, b in zip(pts, pts[1:], strict=False):
        d = math.dist(a, b)
        s = step - carry
        while s <= d:
            out.append(_lerp(a, b, s / d))
            s += step
        carry = d - (s - step)
    if math.dist(out[-1], pts[-1]) > step / 2:
        out.append(pts[-1])
    return out


def _curve(p0: Point, p1: Point, p2: Point) -> list[Point]:
    return _resample([_bezier(p0, p1, p2, k / 200) for k in range(201)], VILLAGE_LANE_STEP_M)


def _normal(line, i: int) -> Point:
    """A középvonal bal oldali egységnormálisa az `i`. pontban."""
    a, b = line[max(i - 1, 0)], line[min(i + 1, len(line) - 1)]
    d = math.dist(a, b) or 1.0
    return (-(b[1] - a[1]) / d, (b[0] - a[0]) / d)


def _dry_run(line: list[Point], ok, keep: int) -> list[Point]:
    """A vonal leghosszabb száraz (`ok`) szakasza a `keep`. pont körül (az út a Duna partján
    véget ér)."""
    a = b = keep
    while a > 0 and ok(*line[a - 1]):
        a -= 1
    while b < len(line) - 1 and ok(*line[b + 1]):
        b += 1
    return line[a:b + 1]


def village_lanes(center: Point, *, ok=lambda x, y: True) -> list[Lane]:
    """A falu földútjai (a főutca a térrel, és a dűlőút) a templom közepe (`center`) körül, a
    száraz (`ok`) szakaszukon. Determinisztikus; a village (a házak telkei), a Blender
    (effects.build_village_lanes), a fák foglalói és a plan_check is ebből."""
    cx, cy = center
    p0, p1, p2 = ((cx + x, cy + y) for x, y in VILLAGE_STREET)
    raw = _curve(p0, p1, p2)
    # Google k24 #7: a templomhoz legközelebbi SZÁRAZ pont körüli szakasz (vizes középpontnál
    # eddig a teljes, szűretlen utca maradt, a vízen át; a dűlőút ilyenkor üres volt); ha az
    # utcának nincs száraz pontja, a falunak nincs útja
    dry = [i for i, p in enumerate(raw) if ok(*p)]
    if not dry:
        return []
    near = min(dry, key=lambda i: math.dist(raw[i], center))
    street = _dry_run(raw, ok, near)
    if len(street) < 2:
        return []
    mid = min(range(len(street)), key=lambda i: math.dist(street[i], center))
    n = _normal(street, mid)
    toward = 1.0 if (center[0] - street[mid][0]) * n[0] + (center[1] - street[mid][1]) * n[1] > 0 \
        else -1.0  # a templom a bal (+1) vagy a jobb oldalon
    length, near_bulge, far_bulge = VILLAGE_SQUARE_M
    left, right = [], []
    for i in range(len(street)):
        s = (i - mid) * VILLAGE_LANE_STEP_M
        bump = math.cos(math.pi * s / length) ** 2 if abs(s) < length / 2 else 0.0  # orsó
        a, b = near_bulge * bump, far_bulge * bump
        left.append(VILLAGE_STREET_HALF_M + (a if toward > 0 else b))
        right.append(VILLAGE_STREET_HALF_M + (b if toward > 0 else a))
    lanes = [Lane("street", tuple(street), tuple(left), tuple(right))]
    fork = _bezier(p0, p1, p2, VILLAGE_LANE_FROM_T)
    q1, q2 = ((cx + x, cy + y) for x, y in VILLAGE_LANE)
    side = _dry_run(_curve(fork, q1, q2), ok, 0) if ok(*fork) else []
    if len(side) >= 2:
        half = (VILLAGE_LANE_HALF_M,) * len(side)
        lanes.append(Lane("lane", tuple(side), half, half))
    return lanes


def lane_gap(p: Point, lane: Lane) -> float:
    """A pont távolsága a földút szélétől (m; negatív: az úton áll): a középvonal legközelebbi
    szakaszától mérve, az ottani (bal vagy jobb oldali) félszélességgel."""
    best = math.inf
    for i in range(len(lane.line) - 1):
        (ax, ay), (bx, by) = lane.line[i], lane.line[i + 1]
        dx, dy = bx - ax, by - ay
        t = min(max(((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy or 1.0), 0.0), 1.0)
        qx, qy = ax + dx * t, ay + dy * t
        d = math.dist(p, (qx, qy))
        on_left = dx * (p[1] - ay) - dy * (p[0] - ax) > 0
        widths = lane.left if on_left else lane.right
        best = min(best, d - (widths[i] * (1 - t) + widths[i + 1] * t))
    return best


VILLAGE_RIBBON_ACROSS = 4  # a földsáv egy oldalán ennyi rész (a lejtőn kövesse a terepet)
VILLAGE_LANE_SOFT_M = 2.0  # a földút széle ennyi alatt olvad a fűbe
VILLAGE_LANE_TAPER_M = 14.0  # a földút két vége ennyi alatt fogy el


def lane_ribbon(lane: Lane) -> tuple[list[Point], list[tuple[int, int, int, int]], list[float]]:
    """A földút sávhálója (a Blender build_village_lanes ráteszi a terepre): pontonként
    2·VILLAGE_RIBBON_ACROSS + 1 csúcs keresztben (jobbról balra), négyszöglapok, és csúcsonként
    az „edge” (0 a szélén és a két végén, befelé VILLAGE_LANE_SOFT_M, a végeken
    VILLAGE_LANE_TAPER_M alatt 1-re nő)."""
    m = VILLAGE_RIBBON_ACROSS
    n = len(lane.line)
    verts, edge = [], []
    for i, (x, y) in enumerate(lane.line):
        nx, ny = _normal(lane.line, i)
        end = min(i, n - 1 - i) * VILLAGE_LANE_STEP_M / VILLAGE_LANE_TAPER_M
        for k in range(-m, m + 1):
            w = (lane.left[i] if k > 0 else lane.right[i]) * abs(k) / m
            off = math.copysign(w, k)
            verts.append((x + nx * off, y + ny * off))
            rim = (lane.left[i] if k > 0 else lane.right[i]) - w
            edge.append(min(rim / VILLAGE_LANE_SOFT_M, end, 1.0))
    across = 2 * m + 1
    faces = [(i * across + k, i * across + k + 1, (i + 1) * across + k + 1, (i + 1) * across + k)
             for i in range(n - 1) for k in range(across - 1)]
    return verts, faces, edge


def block_corners(line: list[Point], width: float) -> list[Point]:
    """A `line` tengelyű, `width` széles hasáb (Block) alaprajzának négy sarka."""
    (x0, y0), (x1, y1) = line
    d = math.dist(line[0], line[1]) or 1.0
    nx, ny = -(y1 - y0) / d * width / 2, (x1 - x0) / d * width / 2
    return [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)]


def _plots(lanes: list[Lane]) -> list[tuple[Point, float, str]]:
    """A telkek az utak két oldalán: (a ház közepe, a tengely iránya, a magja), az utcafront
    mentén VILLAGE_PLOT_M-enként; a ház többnyire oromfallal az utcára (merőleges), néha
    hosszában, kis szög-, előkert- és frontszórással, néhány üres telekkel (nem merev sor)."""
    hw, hl, _hh, _hr = HOUSE_M
    out = []
    for li, ln in enumerate(lanes):
        steps = [0.0]  # ívhossz a pontokhoz
        for a, b in zip(ln.line, ln.line[1:], strict=False):
            steps.append(steps[-1] + math.dist(a, b))
        for side in (1, -1):
            k, s = 0, VILLAGE_PLOT_M[0] * _u(f"s{li}{side}")
            while s < steps[-1]:
                seed = f"{li}{side}{k}"
                i = min(range(len(ln.line)), key=lambda j: abs(steps[j] - s))
                (x, y), (nx, ny) = ln.line[i], _normal(ln.line, i)
                tx, ty = ny, -nx  # az utca iránya
                along = _u(f"o{seed}") < VILLAGE_ALONG_SHARE
                depth = hw if along else hl
                half = ln.left[i] if side > 0 else ln.right[i]
                d = half + VILLAGE_SETBACK_M[0] + (VILLAGE_SETBACK_M[1] - VILLAGE_SETBACK_M[0]) \
                    * _u(f"b{seed}") + depth / 2
                shift = VILLAGE_SHIFT_M * (2 * _u(f"f{seed}") - 1)
                c = (x + side * nx * d + tx * shift, y + side * ny * d + ty * shift)
                axis = math.atan2(ty, tx) if along else math.atan2(ny, nx)
                axis += math.radians(VILLAGE_TURN_DEG) * (2 * _u(f"t{seed}") - 1)
                if _u(f"g{seed}") >= VILLAGE_EMPTY_SHARE:
                    out.append((c, axis, seed))
                k += 1
                s += VILLAGE_PLOT_M[0] + (VILLAGE_PLOT_M[1] - VILLAGE_PLOT_M[0]) * _u(f"p{seed}")
    return out


def village(center: Point, radius: float, *, ok=lambda x, y: True,
            height=None) -> list[Block]:
    """A középkori falu: középen kis templom (a Templomdomb középkori Szent András-temploma,
    docs/kutatas-k7.md 1.6), előtte orsós tér, és egy kis útifalu – a házak a főutca és a
    dűlőút telkein, a templomhoz legközelebbiek (k24, #246; a k14–k23 véletlen halmazfaluja és a
    k9–k13 három szabályos utcája helyett). Determinisztikus; `ok(x, y)`: a hely beépíthető (pl.
    nem víz) – a ház minden sarkára; `height(x, y)`: a terep, a ház sarkai közt legfeljebb
    VILLAGE_MAX_DROP_M esés. A házak a templomtól `radius`-on belül."""
    cx, cy = center
    w, length, h, ridge = CHURCH_M
    tower_w, tower_l, tower_h, tower_ridge = BELFRY_M
    # a torony a hajó nyugati végén, vele egy tengelyen, a hajóba ágyazva (a nyugati homlokzat
    # tornya, nem külön harangláb)
    west = cx - length / 2
    blocks = [Block("church", [(west, cy), (cx + length / 2, cy)], w, h, ridge),
              Block("belfry", [(west, cy), (west + tower_l, cy)], tower_w, tower_h,
                    tower_ridge)]
    lanes = village_lanes(center, ok=ok)
    hw, hl, hh, hr = HOUSE_M
    plots = sorted(_plots(lanes), key=lambda p: math.dist(p[0], center))
    for (x, y), axis, _seed in plots:
        if len(blocks) == VILLAGE_HOUSES + 2:
            break
        dx, dy = math.cos(axis) * hl / 2, math.sin(axis) * hl / 2
        line = [(x - dx, y - dy), (x + dx, y + dy)]
        corners = block_corners(line, hw)
        if not VILLAGE_MIN_R <= math.dist((x, y), center) <= radius \
                or not all(ok(*p) for p in [*corners, (x, y)]) \
                or min(lane_gap(p, ln) for p in corners for ln in lanes) < 1.0 \
                or any(math.dist((x, y), centroid(b.line)) < VILLAGE_SPACING_M
                       for b in blocks[2:]):
            continue
        if height is not None and (max(zs := [height(*p) for p in corners]) - min(zs)
                                   > VILLAGE_MAX_DROP_M):
            continue
        blocks.append(Block("house", line, hw, hh, hr))
    return blocks


def house_order(blocks: list[Block], center: Point) -> list[float]:
    """0..1 sorrend a falu épüléséhez és pusztulásához: a templom (0) és a közeli házak
    előbb épülnek és később pusztulnak. k24 (#246): a távolság szerinti rang, egyenletesen (a
    távolság arányában az orsós tér mögötti templomtól a legközelebbi ház is 0,4 lett, és a
    falumag – VILLAGE_CORE_SHARE – a cím alatt nem nőtt ki)."""
    dists = [math.dist(centroid(b.line), center) for b in blocks]
    ranks = sorted(range(len(blocks)), key=lambda k: dists[k])
    out = [0.0] * len(blocks)
    for r, k in enumerate(ranks):
        out[k] = r / max(len(blocks) - 1, 1)
    return out


PAST_BUILD_S = 3.0  # a falu magja legalább ennyi idő alatt nő ki (a tábor a k18 óta kész)
# a falu magja a fejezete előtt ennyivel kezd nőni (k15, #73; k16, #84: 2,5 → 4,5, a tábor
# felől érkező út alatt se legyen üres rét)
VILLAGE_LEAD_S = 4.5


def village_build_end(timeline, year: float) -> float:
    """A falumag kinövésének vége: legalább PAST_BUILD_S a kezdete után, de a fejezetcím végéig
    tart (k17, #100, a tulajdonos: „megáll az építkezés, amíg a táblát nézzük – ne álljon meg”);
    a Blender build_village és a plan_check is ebből."""
    end = village_start(timeline, year) + PAST_BUILD_S * timeline.fps
    # a látható fejezetcím (Fowler k17 #9: a rejtett nem „tábla”)
    caps = [c for c in timeline.captions if c.year == year and c.show]
    return max([end, *(timeline.caption_window(c)[1] for c in caps)])


# k18 (#124, kritika-k17 P2-3: a gyors szakaszon a 4,5 s-os előfutás ~450 év volt, és 689-től egy
# templom állt a réten a „népvándorlás kora” alatt): a templom legfeljebb ennyivel a fejezet előtt;
# k19 (#146, kritika-k18 P3-6: a kunyhók 433 évvel – 713-ban – indultak): az egész mag
# (village_start)
VILLAGE_LEAD_MAX_YEARS = 45.0


def village_start(timeline, year: float) -> float:
    """A falu kinövésének kezdő kockája: a fejezete előtt VILLAGE_LEAD_S-sel, hogy a
    fejezetcímre a mag álljon, és a kamera odaútján se legyen üres a kép (k15, #73; a Blender
    build_village és a plan_check is ebből számol), de legfeljebb VILLAGE_LEAD_MAX_YEARS-szel
    a fejezet előtt (k19, #146)."""
    return max(timeline.frame_at(year) - VILLAGE_LEAD_S * timeline.fps, timeline.frame_start,
               timeline.frame_at(year - VILLAGE_LEAD_MAX_YEARS))


# a falu magja (a templom és a hozzá legközelebbi házak) a fejezetben nő ki, a többi ház utána
# évszázadokon át, belülről kifelé (kritika-k12 P1-1, issue #27: 1146–1541 mozdulatlan volt)
# k15 (#73, kritika-k14 P2-3: a cím alatt csak a templom és két kunyhó): a mag a házak 45%-a
VILLAGE_CORE_SHARE, VILLAGE_GROW_YEARS = 0.45, 250.0


def village_built(u: float, founded: float) -> float:
    """A falusi ház (`u`: 0 a templomnál, 1 a falu szélén) elkészülésének éve."""
    if u <= VILLAGE_CORE_SHARE:
        return founded
    return founded + VILLAGE_GROW_YEARS * (u - VILLAGE_CORE_SHARE) / (1.0 - VILLAGE_CORE_SHARE)


def village_rise(u: float, start: float, end: float, *, frame_at,
                 founded: float) -> tuple[float, float]:
    """Egy falusi ház kinövésének (kezdő, záró) kockája: a mag (VILLAGE_CORE_SHARE) a fejezetben
    (`start`–`end`), a templomhoz közeliek előbb; a többi ház a saját évében (village_built).
    A Blender (build_village) és a render előtti ellenőrzés is ebből számol."""
    piece = 0.2 * (end - start) + 1
    if u > VILLAGE_CORE_SHARE:
        a = max(frame_at(village_built(u, founded)), end)
        return a, a + piece
    a = start + (end - start) * 0.8 * u / VILLAGE_CORE_SHARE
    return a, a + piece


# az előtörténet építményeinek állapota évszám szerint (0: nincs, 1: áll), hogy a film és a
# visszafelé futó prológus/epilógus ugyanazt mutassa (8. kör, kritika-k8 P1-2, P2-6: a nyitás
# után és a zárásban üres mező; a tábor romként, a falu 1690-ig maradjon a képen)
RUIN_LEVEL = 0.3  # a feladott tábor rommá omlik: ekkora marad a falakból
CASTRUM_DECAY_YEARS = 30.0  # a feladás előtt ennyi évvel kezd omlani
# a romok a középkoron át látszanak (8. kör, a tulajdonos: „egy-kettő rom … ne legyen
# ennyire unalmas az első 10 másodperc”) … k28 (#335, a tulajdonos 2026-11-06: „a római kori
# emlék nem marad ott ennyire erősen, most mindkét videóban ráépülnek dolgok és még látszik”):
# 1690 → 1600, a szerb betelepülés (1690) előtt eltűnnek
RUIN_UNTIL = 1600.0
# … utána nem süllyednek a föld alá (9. kör, a tulajdonos: „fura, ha a romok … bemennek a
# földbe”), hanem darabonként elhalványulnak – a köveket elhordják, benövi a növényzet
RUIN_FADE_YEARS = 40.0
VILLAGE_END = 1690.0  # a falu utolsó házai a szerb betelepülésig állnak
def _ramp(year: float, a: float, b: float, v0: float, v1: float) -> float:
    u = (year - a) / (b - a) if b > a else float(year >= b)
    return v0 + (v1 - v0) * smoothstep(u)  # Fowler k19-2: az egyetlen smoothstep


def roof_share(level: float) -> float:
    """Mennyire cseréptető a tábor elemének teteje az alakszint szerint (k14, #62, kritika-k13
    P3-8: a romon ép, vörös tető maradt): álló táborban 1, a romszinten (RUIN_LEVEL) és alatta 0
    – ott a korona a kő színe."""
    return min(max((level - RUIN_LEVEL) / (1.0 - RUIN_LEVEL), 0.0), 1.0)


CASTRUM_STAND_S = 3.0  # a visszatekerés végén legalább ennyi ideig teljesen áll (k18, #121)
CASTRUM_FALL_S = 3.0  # a rom ↔ álló tábor átmenete legalább ennyi (kritika-k10 P1-1; k11 P2-5);
# a k18 óta a prológus végén nem bomlik le, de a visszatekerés rétegórája (landuse.rewind_tail)
# ennyi ideig fut le


CASTRUM_VISIBLE_LEVEL = 0.35  # ez alatt a (lapos) barakk a terepbe süllyed (kritika-k13 P2-3)


def castrum_prologue_level(frame: float, timeline, abandoned: float) -> float:
    """A tábor alakja a prológus (a nyitás visszatekerése, az epilógus) kockáján. A gyors
    visszatekerésben az évszám szerinti átmenet 1–3 kockára sűrűsödne (kritika-k10 P1-1: a rom
    egy kockán állóvá ugrott), ezért a rom → álló tábor átmenet kockaszám szerint, CASTRUM_FALL_S
    alatt, a feladás körüli kockán történik; utána a visszatekerés végéig áll (k18, #121: a kész
    táboron ér véget, a film első kockáján is áll). A Blender (effects.build_castrum) és a render
    előtti ellenőrzés (plan_check.check_castrum_continuity) is ezt használja."""
    span = CASTRUM_FALL_S * timeline.fps
    turn = _prologue_frame_at(timeline, abandoned - CASTRUM_DECAY_YEARS / 2)
    # a tábor a lebomlás előtt legalább CASTRUM_STAND_S-ig teljesen áll (kritika-k12 P2-2: az
    # elemek szerinti visszatekerésben a rámpa átfedte a lebomlást, a szint csúcsa 0,31 volt)
    turn = min(turn, timeline.last_frame - CASTRUM_STAND_S * timeline.fps - span / 2)
    return _ramp(frame, turn - span / 2, turn + span / 2, RUIN_LEVEL, 1.0)


CASTRUM_ROOF_IN_S = 0.4  # a visszatekerésben a tető ennyi alatt jön vissza (k15, #79)


def castrum_prologue_roof(frame: float, timeline, abandoned: float) -> float:
    """A tábor elemének cseréptetője (0..1) a prológus kockáján: az alakszint szerint
    (roof_share), de csak ha a visszafelé futó év már a feladás előtt jár – a lebomlás előtti
    álló szakasz (castrum_prologue_level) a rommá vált évekre is átnyúlik, ott a korona kő (k15,
    #79, kritika-k14 P3-9: 1690-nél ép, vörös tetős tábor, a filmben rom)."""
    level = castrum_prologue_level(frame, timeline, abandoned)
    turn = _prologue_frame_at(timeline, abandoned)
    back = min(max((frame - turn) / (CASTRUM_ROOF_IN_S * timeline.fps), 0.0), 1.0)
    return roof_share(level) * back


def castrum_decay_frames(timeline, abandoned: float) -> tuple[float, float]:
    """A filmben a tábor omlásának (álló → rom) kezdő és záró kockája: az évszám szerint, de
    legalább CASTRUM_FALL_S hosszan, a közepe körül (a római kor gyors idejében 4 kocka volt)."""
    a = timeline.frame_at(abandoned - CASTRUM_DECAY_YEARS)
    b = timeline.frame_at(abandoned)
    half = max(b - a, CASTRUM_FALL_S * timeline.fps) / 2
    return (a + b) / 2 - half, (a + b) / 2 + half


def castrum_film_standing(frame: float, timeline, abandoned: float) -> float:
    """A filmben a tábor alakja az omlás körül (1: áll, RUIN_LEVEL: rom), castrum_decay_frames
    szerint – mint a Blender kulcsai."""
    a, b = castrum_decay_frames(timeline, abandoned)
    return _ramp(frame, a, b, 1.0, RUIN_LEVEL)


def _prologue_frame_at(timeline, year: float) -> float:
    """A prológus kockája, ahol az évszám (visszafelé haladva) eléri a `year`-t."""
    lo, hi = timeline.frame_end + 1, timeline.last_frame
    while hi - lo > 1:  # a prológusban az év csökken
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if timeline.year_at(mid) > year else (lo, mid)
    return float(hi)


# a tábor romjait a középkorban széthordták (építőkő): a darabok QUARRY_SHARE része ekkor tűnik el
# (11. kör, kritika-k10 P2-4: 443 és 1127 között 6 s-ig semmi nem változott a képen)
QUARRY_YEARS, QUARRY_SHARE = (480.0, 1100.0), 0.5


def ruin_fade_window(u: float, quarry: bool = False) -> tuple[float, float]:
    """A `u` sorszámú (0..1) romdarab elhalványulásának (kezdő, záró) éve: RUIN_UNTIL után
    lépcsőzve, a RUIN_FADE_YEARS végéig mind (a Blender és a plan_check is ebből számol).
    `quarry` (a tábor): a darabok QUARRY_SHARE része már QUARRY_YEARS alatt eltűnik."""
    if quarry and u < QUARRY_SHARE:
        a0, a1 = QUARRY_YEARS
        a = a0 + (a1 - a0) * 0.8 * u / QUARRY_SHARE
        return a, a + (a1 - a0) * 0.2
    if quarry:
        u = (u - QUARRY_SHARE) / (1.0 - QUARRY_SHARE)
    a = RUIN_UNTIL + RUIN_FADE_YEARS * 0.8 * u
    return a, a + RUIN_FADE_YEARS * 0.2


def ruin_alpha(year: float, u: float, quarry: bool = False,
               window: tuple[float, float] | None = None) -> float:
    """A rom láthatósága (1: látszik, 0: eltűnt) a `ruin_fade_window` (vagy a megadott
    `window`, pl. village_ruin_window) szerint."""
    a, b = window or ruin_fade_window(u, quarry)
    return _ramp(year, a, b, 1.0, 0.0)


RUIN_MIN_S = 0.5  # a visszatekerésben egy romdarab legalább ennyi alatt bukkan fel


def ruin_prologue_alpha(frame: float, timeline, u: float, quarry: bool = False,
                        window: tuple[float, float] | None = None) -> float:
    """A romdarab láthatósága a prológus kockáján: a `ruin_fade_window` évei szerint, de legalább
    RUIN_MIN_S alatt (review k11: 1690 → 1650 csak 4 kocka, a darabok egy kocka alatt bukkantak
    fel – a P1-1 hibaosztálya). A Blender (effects._fade_ruin) ezt kulcsolja."""
    a, b = window or ruin_fade_window(u, quarry)
    fa, fb = _prologue_frame_at(timeline, b), _prologue_frame_at(timeline, a)  # visszafelé
    half = max(fb - fa, RUIN_MIN_S * timeline.fps) / 2
    mid = (fa + fb) / 2
    return _ramp(frame, mid - half, mid + half, 0.0, 1.0)


def piece_order(n: int, seed: str) -> list[float]:
    """0..1 közti, kevert sorrend n darabra (a romok eltűnése ne egy irányba haladjon)."""
    ranks = sorted(range(n), key=lambda k: _u(f"{seed}{k}"))
    out = [0.0] * n
    for r, k in enumerate(ranks):
        out[k] = r / max(n - 1, 1)
    return out


def village_level(year: float, u: float, founded: float, decline: float) -> float:
    """Egy falusi ház (`u`: 0 a templomnál, 1 a falu szélén) alakja az évben: az alapítás után
    áll; a török kortól (`decline`) kívülről befelé néptelenedik el – rommá omlik
    (RUIN_LEVEL), az utolsó (a templom) VILLAGE_END-re. Utána rom (eltűnése: `ruin_alpha`)."""
    if year < village_built(u, founded):
        return 0.0
    a, b = village_collapse(u, decline)
    return _ramp(year, a, b, 1.0, RUIN_LEVEL)


def village_roof(year: float, u: float, founded: float, decline: float) -> float:
    """A falusi ház tetejének aránya (1: ép, 0: tető nélküli rom; roof_share): az összeomlásig
    ép, utána a magasság szerint fogy – k23 (#230; docs/kutatas-k23-anyagok.md 3.1: előbb a
    tető szakad be, a fal csonkja marad)."""
    if year < village_collapse(u, decline)[0]:
        return 1.0
    return roof_share(village_level(year, u, founded, decline))


def village_collapse(u: float, decline: float) -> tuple[float, float]:
    """A falusi ház összeomlásának (kezdő, záró) éve: a török kortól (`decline`) kívülről
    befelé, az utolsók VILLAGE_END-re (village_level; a Blender build_village is ebből)."""
    span = VILLAGE_END - decline
    a = decline + span * (1.0 - u) * 0.8
    return a, a + span * 0.2


VILLAGE_RUIN_FADE_YEARS = 12.0  # a kunyhó romja az összeomlása után ennyi év alatt eltűnik (#92)


VILLAGE_DRY_M = 2.0  # a falu háza legalább ennyivel a víz fölött áll (Fowler k16 #5)


def village_blocks(e, sample, water_level: float) -> list:
    """A falu házai (village) a száraz terepen – a Blender (effects.build_village) és a
    plan_check is ezt hívja (Fowler k16 #5: négy helyen állt ugyanez a feltétel)."""
    return village((e.x, e.y), e.radius, ok=village_dry(sample, water_level), height=sample)


def village_dry(sample, water_level: float):
    """A falu beépíthető (száraz) helye: legalább VILLAGE_DRY_M-rel a víz fölött – a házak és
    a földutak (village_lanes) is ebből."""
    return lambda x, y: sample(x, y) > water_level + VILLAGE_DRY_M


def village_lanes_of(e, sample, water_level: float) -> list[Lane]:
    """A falu (village effekt) földútjai a száraz terepen (a Blender, a plan_check és a fák
    foglalói is ezt hívják, mint a village_blocks-ot)."""
    return village_lanes((e.x, e.y), ok=village_dry(sample, water_level))


@dataclass(frozen=True)
class VillageHouse:
    """A falu egy háza az ütemezésével: `u` a sorrend (house_order: 0 a templomnál, 1 a falu
    szélén), `rise` a kinövés (kezdő, záró) kockája (village_rise)."""

    block: Block
    u: float
    rise: tuple[float, float]


def church_and_belfry(houses: list[VillageHouse]) -> tuple[VillageHouse, VillageHouse]:
    """A falu templomhajója és tornya a házak közül a fajtájuk szerint (Fowler k24 #15: a
    „houses[0] a templom, [1] a torony” sorrendi konvenció három modulban élt)."""
    by_kind = {h.block.kind: h for h in houses if h.block.kind in ("church", "belfry")}
    return by_kind["church"], by_kind["belfry"]


def village_label(lb, e) -> bool:
    """A címke a falu (`e`, village effekt) templomáé: `anchor: "village"`, és a falu fejezete
    a címke fejezetei közt (Fowler k24 #6: a scene a horgonyt, a plan_check a 60 m-es
    távolságot nézte). `lb`: a scene.json-címke (dict) vagy a timeline.Label."""
    get = lb.get if isinstance(lb, dict) else (lambda k: getattr(lb, k, None))
    return get("anchor") == "village" and e.year in (get("chapters") or ())


def belfry_top(e, timeline, grid, water_level: float,
               exaggeration: float) -> tuple[float, float, float, float]:
    """A falu tornyának sisakcsúcsa és a templom elkészülése: (x, y, z, kocka) – az x, y a torony
    alaprajzának közepe, a z a nagyított terep legmagasabb pontja a torony alatt + a gerinc ×
    `exaggeration` (a Blender build_village ültetése), a kocka a hajó és a torony kinövésének
    vége. A címke horgonyzása (scene.anchor_village_labels) és az ellenőrzése
    (plan_check.check_village_label) is ebből (Fowler k24 #6). `grid`: a nagyított terep."""
    church, belfry = church_and_belfry(village_houses(e, timeline, grid.sample, water_level))
    x, y = centroid(belfry.block.line)
    foot = [*block_corners(belfry.block.line, belfry.block.width), (x, y)]
    top = max(grid.sample_bounds(*p)[1] for p in foot) + belfry.block.ridge * exaggeration
    return x, y, top, max(church.rise[1], belfry.rise[1])


def lane_points(lane: Lane, every: int) -> list[Point]:
    """A földút sávhálójának (lane_ribbon) csúcsai minden `every`-edik keresztmetszetben, és az
    utolsóban (Fowler k24 #15: a vegetation a csúcslista hosszából fejtette vissza a
    keresztmetszet szélességét)."""
    verts, _faces, _edge = lane_ribbon(lane)
    across = 2 * VILLAGE_RIBBON_ACROSS + 1
    rows = [i for i in range(len(lane.line)) if i % every == 0 or i == len(lane.line) - 1]
    return [verts[i * across + k] for i in rows for k in range(across)]


def village_houses(e, timeline, sample, water_level: float) -> list[VillageHouse]:
    """A falu házai a sorrendjükkel és a kinövésük kockáival (village_blocks → house_order →
    village_rise a village_start–village_build_end ablakban). A Blender (effects.build_village),
    a plan_check és a fák foglalói (vegetation.prehistory_sites) is ezt hívják (Fowler k20-3 #11:
    háromszor állt ugyanez a lánc)."""
    blocks = village_blocks(e, sample, water_level)
    start, end = village_start(timeline, e.year), village_build_end(timeline, e.year)
    return [VillageHouse(b, u, village_rise(u, start, end, frame_at=timeline.frame_at,
                                            founded=e.year))
            for b, u in zip(blocks, house_order(blocks, (e.x, e.y)), strict=True)]


def village_ruin_window(u: float, decline: float) -> tuple[float, float]:
    """A falusi ház romjának elhalványulása (kezdő, záró év): az összeomlás végétől
    VILLAGE_RUIN_FADE_YEARS alatt (k16, #92, kritika-k15 P3-9: a kunyhóromok 1690-ig a réten
    álltak, deszkahalomnak hatottak; a Blender build_village és a plan_check is ebből)."""
    _a, b = village_collapse(u, decline)
    return b, b + VILLAGE_RUIN_FADE_YEARS


def village_yard_window(u: float, decline: float) -> tuple[float, float]:
    """A falusi udvarfolt elhalványulásának (kezdő, záró) éve: a ház összeomlásával (a rom csak
    utána tűnik el, village_ruin_window; a Blender film-kulcsai és a plan_check ground_patches is
    ebből – Fowler k15 #4, k16 #3)."""
    return village_collapse(u, decline)


def village_yard_alpha(year: float, u: float, founded: float, decline: float) -> float:
    """A falusi ház udvarfoltja: a házzal jelenik meg, és az összeomlásával együtt halványul el
    (k15, #77, kritika-k14 P3-7: a kunyhók eltűntek, az udvarfolt a réten maradt)."""
    if year < village_built(u, founded):
        return 0.0
    a, b = village_yard_window(u, decline)
    return _ramp(year, a, b, 1.0, 0.0)


GROUND_FADE_YEARS = 30.0  # a lakott hely földtalaja ennyi év alatt jelenik meg / tűnik el
SETTLEMENT_END = 1720.0  # utána a város udvarai (a terep évszámos földrétege) veszik át
# a tábor földje a romok halványulása előtt tűnik el (k16, #91, kritika-k15 P3-8: a
# templomfejezetben 1720-ig kontrasztosan állt; k28, #335: 1570–1600); a romok utána a réten
# halványulnak el (1600–1640)
CASTRUM_GROUND_UNTIL = RUIN_UNTIL
CASTRUM_GROUND_M = 190.0  # a tábor (205 × 134 m) és a mellette álló házak földjének sugara (8. kör:
# 330 m-nél a próbaképeken a folt az egész hegyoldalt beterítette)
VILLAGE_GROUND_EXTRA_M = 12.0  # a falu földje a házak sugaránál ennyivel nagyobb


def castrum_ground_since(year: float) -> float:
    """A tábor földjének „kezdőéve”: GROUND_FADE_YEARS-szel a tábor éve előtt, így a film első
    kockáján (a kész táborral, k18 #121) már teljes; a visszatekerés végén a
    ground_prologue_alpha(before_film=True) tartja meg. A Blender és a plan_check is innen veszi."""
    return year - GROUND_FADE_YEARS


def ground_level(year: float, since: float, until: float = SETTLEMENT_END) -> float:
    """A lakott hely (tábor és vicus, falu) földtalajának láthatósága az évben (0..1): a
    tulajdonos kérésére (8. kör) ahol korábban laktak, ne üres mező legyen."""
    if year < since:
        return 0.0
    return min(_ramp(year, since, since + GROUND_FADE_YEARS, 0.0, 1.0),
               _ramp(year, until - GROUND_FADE_YEARS, until, 1.0, 0.0))


GROUND_MIN_S = 0.5  # a visszatekerésben a földfolt legalább ennyi alatt tűnik el (k15 render)


def ground_prologue_alpha(frame: float, timeline, since: float,
                          until: float = SETTLEMENT_END, *, before_film: bool = False) -> float:
    """A lakott hely földfoltja a prológus kockáján: az év szerint (ground_level), de mindkét
    átmenete (a SETTLEMENT_END körüli visszatérés és a kezdő événél, `since`, az eltűnése)
    kockaszám szerint, legalább GROUND_MIN_S alatt fut le (k15 render, 300,7 s: a tábor foltja a
    100 → 130-as éveken, 2–3 kocka alatt úszott be)."""
    least = GROUND_MIN_S * timeline.fps
    # visszafelé: az `until` événél kezd visszatérni, `until - GROUND_FADE_YEARS`-re teljes
    a = _prologue_frame_at(timeline, until)
    b = max(_prologue_frame_at(timeline, until - GROUND_FADE_YEARS), a + least)
    back = min(max((frame - a) / (b - a), 0.0), 1.0) if timeline.year_at(frame) < until else 0.0
    # … és a kezdő événél tűnik el
    if before_film:  # a film előtt már meglévő föld (a kész tábor, k18 #121) a végén is megmarad
        return back
    end = _prologue_frame_at(timeline, since)
    begin = min(_prologue_frame_at(timeline, since + GROUND_FADE_YEARS), end - least)
    gone = min(max((end - frame) / (end - begin), 0.0), 1.0)
    return min(back, gone)


def blob(center: tuple[float, float], radius: float, seed: str, *, sides: int = 28,
         ok=None) -> list[tuple[float, float]]:
    """Szabálytalan, de sima szélű folt (a lakott hely földtalaja): a sugár néhány alacsony
    frekvenciájú hullámmal ±30%-ban ingadozik (9. kör, kritika-k9 P2-6: a pontonként véletlen
    sugár csillag alakú, kemény szélű lapot adott). `ok(x, y)` esetén (pl. nem víz) a szél
    befelé húzódik, amíg a pont rendben nincs."""
    cx, cy = center
    waves = [(n, amp, 2 * math.pi * _u(f"{seed}{n}"))
             for n, amp in ((2, 0.16), (3, 0.09), (5, 0.05))]
    out = []
    for k in range(sides):
        a = 2 * math.pi * k / sides
        r = radius * (1.0 + sum(amp * math.sin(n * a + ph) for n, amp, ph in waves))
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        while ok is not None and not ok(x, y) and r > radius * 0.15:
            r *= 0.92
            x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        out.append((x, y))
    return out


GROUND_LIFT_M = 0.8  # a földfolt a terep fölött (a terepháló és a mintavétel eltérése ne villogjon)
LIFT_STEP_M = 0.15  # az egymást fedő foltok emelése ennyivel tér el (különben villognak, mint a
# 2026-10-26-os vízcsíkok)
# k21 (kritika-k21 P3-10: 0:42–0:56 minden kunyhó körül 30–40 px-es homályos, világos bézs folt, a
# közeli kép „ragyog”): 11 → 8,5 m, a széle 2,5 m alatt halványul (eddig 3,3 m), és sötétebb, mint
# a városi udvarok döngölt földje (landuse.YARD_RGB) – az udvar területe a házénak legfeljebb 3×
# (plan_check „a falu udvarai”)
YARD_PATCH_M = 8.5  # a falusi ház körüli udvarfolt sugara
# taposott, nedvesebb föld a kunyhók körül (sRGB 0..1, mint a többi *_RGB; Fowler k21 #13: 0–255
# volt, az átváltás a hívásnál)
VILLAGE_YARD_RGB = (128 / 255, 116 / 255, 84 / 255)
VILLAGE_YARD_SOFT_M = 2.5  # a fű és a föld közti átmenet szélessége
BLOB_MAX = 1.3  # a `blob` sugara legfeljebb ennyiszerese a megadottnak


# k24 (#246): a falu földútja (village_lanes) a tábor földje fölött egy szinttel, az udvarfoltok
# alatt (az út mellé épült ház udvara az út szélére is átér)
VILLAGE_LANE_LIFT_M = GROUND_LIFT_M + LIFT_STEP_M
VILLAGE_LANE_RGB = (140 / 255, 126 / 255, 94 / 255)  # poros földút, az udvarnál világosabb


def yard_lifts(centres: list[tuple[float, float]]) -> list[float]:
    """A falu udvarfoltjainak emelése: egymás között különböző szinten (patch_lifts), és két
    szinttel a tábor földje (GROUND_LIFT_M) fölött – k14 (#47): a falu házai a tábor földjére is
    jutnak, ott azonos magasságon villogtak volna; k24 (#246): köztük a földút
    (VILLAGE_LANE_LIFT_M)."""
    return [z + 2 * LIFT_STEP_M for z in patch_lifts([(c, YARD_PATCH_M) for c in centres])]


def patch_lifts(circles: list[tuple[tuple[float, float], float]], fixed: dict[int, int] = None
                ) -> list[float]:
    """Emelés földfoltonként (középpont, sugár): az egymást (a `blob` legnagyobb sugaráig)
    fedő foltok különböző szintre kerülnek (mohó gráfszínezés); `fixed`: sorszám → szint."""
    fixed = fixed or {}
    levels: list[int] = []
    for i, (c, r) in enumerate(circles):
        if i in fixed:
            levels.append(fixed[i])
            continue
        used = {levels[j] for j, (c2, r2) in enumerate(circles[:i])
                if math.dist(c, c2) < (r + r2) * BLOB_MAX}
        levels.append(next(level for level in range(len(circles) + 1) if level not in used))
    return [GROUND_LIFT_M + LIFT_STEP_M * level for level in levels]



def polygon_area(pts: list[Point]) -> float:
    """Sokszög területe (m², a csúcsok sorrendjében; shoelace)."""
    return abs(sum(ax * by - bx * ay for (ax, ay), (bx, by)
                   in zip(pts, pts[1:] + pts[:1], strict=True))) / 2


def village_yard_ratios(blocks: list[Block], name: str) -> list[float]:
    """Házanként az udvarfolt (a Blender build_house_yards foltja: blob(…, YARD_PATCH_M,
    f"{name}{k}", sides=12)) háznál nagyobb része a ház alaprajzához mérve (k21, kritika-k21
    P3-10); a templom nem számít."""
    from .geo import centroid

    out = []
    for k, b in enumerate(blocks):
        if b.kind != "house":
            continue
        house = b.width * math.dist(*b.line[:2])
        yard = polygon_area(blob(centroid(b.line), YARD_PATCH_M, f"{name}{k}", sides=12))
        out.append(max(yard - house, 0.0) / house)
    return out
