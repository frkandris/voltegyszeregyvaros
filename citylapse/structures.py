"""Különleges szerkezetek eljárásos modellje (Sydney k2, #351): a Harbour Bridge íve és az
operaház héjai. A dobozépület (OSM-alaprajz × magasság) ezeket nem adja vissza: az 1932-es
fejezetben híd nem látszott (a `bridges` lista üres, a pilonok becsült éve 2001 és 2013), az
operaház egy 17,5 m-es piros doboz volt (felhős állóképek, 2026-11-08).

A `structure` effekt (`shape`: `arch_bridge` | `opera_shells`) darabokra (`Piece`) bomlik: minden
darab egy háromszögháló helyi méterben, és egy építési ablak (`grow`: kezdő és befejező év). A
darab az ablak alatt alulról felfelé nő (`rise`) vagy egyben jelenik meg (`appear`). A Blender
(scenekit.effects.build_structure) és a render előtti ellenőrzés (plan_check: események a képen)
ugyanezt a `pieces` számítást használja.

Méretek: docs/sydney-muemlekek.json (Harbour Bridge: fő nyílás 503 m, az ív csúcsa 134 m, a
pálya 49 m a víz felett, szélesség 48,8 m, pilonok 89 m, az ív 1928 végétől 1930. aug. 19-ig
épült két oldalról; operaház: a legmagasabb héj 67 m, a pódium kb. 15 m, a héjak egy 75,2 m
sugarú gömb szeletei, 1959–1973).
"""

import math
from dataclasses import dataclass
from typing import NamedTuple

from .blast import COLLAPSE_YEARS, collapse_frame
from .interp import smoothstep

Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class Piece:
    verts: list[Vec3]
    faces: list[tuple[int, ...]]
    grow: tuple[float, float]  # (kezdő év, befejező év)
    mode: str  # "rise": alulról nő az ablak alatt; "appear": az ablak végén jelenik meg
    material: str  # "steel" | "granite" | "shell" | "podium" | "concrete" | …
    # Székesfehérvár k2 (#426, #427): a kész darab későbbi sorsa – (év, szint 0..1) töréspontok a
    # `grow` vége után, köztük lineárisan (a leégett tető 0-ra esik és újra kinő, a bazilika fala
    # rommá süllyed, a palánk elkorhad); üresen a darab a film végéig áll (a régi viselkedés)
    later: tuple[tuple[float, float], ...] = ()
    # a darabon égő lángok (a tűz óráján, ruins.burn_clock): (burn_from, gone_from) évpárok;
    # a Blender a lángokat a házakéval együtt rajzolja (structure_flames)
    burns: tuple[tuple[float, float], ...] = ()
    blast: float | None = None  # a saját szerkezete robbanásának éve (a leomlás órája, key_frame)

    def top(self) -> float:
        return max(v[2] for v in self.verts)


def _box(verts: list, faces: list, a: Vec3, b: Vec3, w: float, h: float) -> None:
    """Hasáb az `a`–`b` szakasz mentén, `w` széles (vízszintesen) és `h` magas keresztmetszettel."""
    dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    horiz = math.hypot(dx, dy)
    if horiz > 1e-6:  # vízszintes oldalirány
        sx, sy, sz = -dy / horiz * w / 2, dx / horiz * w / 2, 0.0
    else:
        sx, sy, sz = w / 2, 0.0, 0.0
    ln = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
    # a „fel” irány merőleges a szakaszra és az oldalirányra
    ux, uy, uz = (dx / ln, dy / ln, dz / ln)
    px, py, pz = (sy * uz - sz * uy, sz * ux - sx * uz, sx * uy - sy * ux)
    pn = math.sqrt(px * px + py * py + pz * pz) or 1.0
    px, py, pz = px / pn * h / 2, py / pn * h / 2, pz / pn * h / 2
    if pz < 0:
        px, py, pz = -px, -py, -pz
    start = len(verts)
    for (cx, cy, cz) in (a, b):
        for s, p in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            verts.append((cx + s * sx + p * px, cy + s * sy + p * py, cz + s * sz + p * pz))
    q = [start + k for k in range(8)]
    box = [(q[0], q[3], q[2], q[1]), (q[4], q[5], q[6], q[7]),
           (q[0], q[1], q[5], q[4]), (q[1], q[2], q[6], q[5]),
           (q[2], q[3], q[7], q[6]), (q[3], q[0], q[4], q[7])]
    # Fowler k2 #3: a függőleges szakaszon (oszlop, függesztőrúd) a hasáb kifordult
    faces += box if signed_volume(verts, box) >= 0 else [f[::-1] for f in box]


def signed_volume(verts: list, faces: list) -> float:
    """A zárt háló előjeles térfogata (pozitív: a lapok normálisa kifelé néz)."""
    vol = 0.0
    for f in faces:
        a = verts[f[0]]
        for i in range(1, len(f) - 1):
            b, c = verts[f[i]], verts[f[i + 1]]
            vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                    + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return vol


def _column(verts: list, faces: list, x: float, y: float, z0: float, z1: float,
            w: float, d: float, heading: float) -> None:
    """Álló hasáb (pilon): `w` × `d` alaprajz, `heading` irányban."""
    c, s = math.cos(heading), math.sin(heading)
    ring = [(x + c * u - s * v, y + s * u + c * v) for u, v in
            ((-d / 2, -w / 2), (d / 2, -w / 2), (d / 2, w / 2), (-d / 2, w / 2))]
    start = len(verts)
    verts += [(px, py, z0) for px, py in ring] + [(px, py, z1) for px, py in ring]
    faces += [(start + 3, start + 2, start + 1, start),
              (start + 4, start + 5, start + 6, start + 7)]
    faces += [(start + i, start + (i + 1) % 4, start + 4 + (i + 1) % 4, start + 4 + i)
              for i in range(4)]


# --- Harbour Bridge ---

ARCH_SPAN_M = 503.0
ARCH_TOP_M = 134.0  # a felső öv csúcsa a víz felett
ARCH_LOWER_TOP_M = 118.0  # az alsó öv csúcsa (becslés: a rácsozat kb. 18 m magas a csúcson)
ARCH_END_TOP_M = 60.0  # a felső öv a végeken (a pilonok közelében)
ARCH_PIN_M = 4.0  # az alsó öv a sarupontokon (a víz felett)
DECK_M = 49.0  # a pálya a víz felett
DECK_WIDTH_M = 48.8
RIB_GAP_M = 30.0  # a két ívtartó távolsága
PANELS = 28  # rácsmezők száma az ív mentén
CHORD_M = (5.0, 6.0)  # az öv keresztmetszete (szélesség, magasság)
PYLON_M = (89.0, 24.0, 30.0)  # magasság, szélesség, mélység
APPROACH_M = 320.0  # a felhajtók hossza a pilonokon túl


def _arch_z(t: float, end: float, top: float) -> float:
    """Parabola az ív mentén (t = 0..1): a végeken `end`, középen `top`."""
    return end + (top - end) * (1.0 - (2.0 * t - 1.0) ** 2)


def arch_bridge(south: tuple[float, float], north: tuple[float, float], water: float,
                *, start: float = 1925.0, arch_from: float = 1928.8, closed: float = 1930.63,
                deck_until: float = 1931.6, done: float = 1932.0) -> list[Piece]:
    """A Harbour Bridge: két rácsos ívtartó a két parti sarupont (`south`, `north`, a két
    pilonpár közepe) között, függesztett pálya, felhajtók és négy pilon. Az ív két oldalról
    mezőnként nő (`arch_from` → `closed`), a pálya utána a végektől a közép felé (`deck_until`)."""
    (sx, sy), (nx, ny) = south, north
    length = math.dist(south, north)
    ux, uy = (nx - sx) / length, (ny - sy) / length  # tengely (dél → észak)
    vx, vy = -uy, ux  # oldalirány
    heading = math.atan2(uy, ux)
    # a sarupontok a tengelyen, a fő nyílás a két pilonpár közepén
    mid = ((sx + nx) / 2, (sy + ny) / 2)
    half = ARCH_SPAN_M / 2

    def at(t: float, side: float, z: float) -> Vec3:
        s = -half + ARCH_SPAN_M * t
        return (mid[0] + ux * s + vx * side, mid[1] + uy * s + vy * side, water + z)

    pieces: list[Piece] = []
    # az ív: mezőnként külön darab, a két végtől a közép felé haladó megjelenéssel
    for k in range(PANELS):
        t0, t1 = k / PANELS, (k + 1) / PANELS
        verts: list[Vec3] = []
        faces: list[tuple[int, ...]] = []
        for side in (-RIB_GAP_M / 2, RIB_GAP_M / 2):
            u0, u1 = at(t0, side, _arch_z(t0, ARCH_END_TOP_M, ARCH_TOP_M)), \
                at(t1, side, _arch_z(t1, ARCH_END_TOP_M, ARCH_TOP_M))
            l0, l1 = at(t0, side, _arch_z(t0, ARCH_PIN_M, ARCH_LOWER_TOP_M)), \
                at(t1, side, _arch_z(t1, ARCH_PIN_M, ARCH_LOWER_TOP_M))
            _box(verts, faces, u0, u1, *CHORD_M)
            _box(verts, faces, l0, l1, *CHORD_M)
            _box(verts, faces, l1, u1, 2.5, 2.5)  # oszlop
            if k < PANELS / 2:  # átló
                _box(verts, faces, l0, u1, 2.0, 2.0)
            else:
                _box(verts, faces, u0, l1, 2.0, 2.0)
        # szélrács a két ívtartó között (a felső övön)
        _box(verts, faces, at(t1, -RIB_GAP_M / 2, _arch_z(t1, ARCH_END_TOP_M, ARCH_TOP_M)),
             at(t1, RIB_GAP_M / 2, _arch_z(t1, ARCH_END_TOP_M, ARCH_TOP_M)), 1.5, 1.5)
        steps = PANELS / 2
        rank = min(k, PANELS - 1 - k)  # a végtől számolt mező: a két fél egyszerre nő
        y = arch_from + (closed - arch_from) * (rank + 1) / steps
        pieces.append(Piece(verts, faces, (y - 0.05, y), "appear", "steel"))
    # a pálya: a felhajtókkal együtt, szakaszonként a végektől a közép felé
    total = ARCH_SPAN_M + 2 * APPROACH_M
    n_deck = 16
    span = [k for k in range(n_deck)  # a fő nyílás szakaszai (Fowler k2 #14: a rang ezekből)
            if abs(-total / 2 + total * (k + 0.5) / n_deck) < half]
    for k in range(n_deck):
        s0, s1 = -total / 2 + total * k / n_deck, -total / 2 + total * (k + 1) / n_deck
        verts, faces = [], []
        a = (mid[0] + ux * s0, mid[1] + uy * s0, water + DECK_M)
        b = (mid[0] + ux * s1, mid[1] + uy * s1, water + DECK_M)
        _box(verts, faces, a, b, DECK_WIDTH_M, 3.0)
        on_span = abs((s0 + s1) / 2) < half
        if on_span:  # függesztőrudak a pálya fölött / oszlopok alatta az ívhez
            t = ((s0 + s1) / 2 + half) / ARCH_SPAN_M
            low = _arch_z(t, ARCH_PIN_M, ARCH_LOWER_TOP_M)
            for side in (-RIB_GAP_M / 2, RIB_GAP_M / 2):
                p = at(t, side, DECK_M)
                q = at(t, side, low)
                if abs(low - DECK_M) > 2:
                    _box(verts, faces, p, q, 1.2, 1.2)
            i = span.index(k)
            rank = min(i, len(span) - 1 - i)
            y = closed + (deck_until - closed) * (rank + 1) / ((len(span) + 1) // 2)
            pieces.append(Piece(verts, faces, (y - 0.05, y), "appear", "steel"))
        else:  # a felhajtó pillérekkel, a pilonokkal együtt épül
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            for side in (-DECK_WIDTH_M / 3, DECK_WIDTH_M / 3):
                _column(verts, faces, mx + vx * side, my + vy * side, water - 2.0,
                        water + DECK_M - 1.5, 6.0, 6.0, heading)
            pieces.append(Piece(verts, faces, (start, arch_from), "rise", "granite"))
    # a négy pilon a fő nyílás két végén (a pálya két oldalán)
    for end in (-1, 1):
        for side in (-1, 1):
            verts, faces = [], []
            s = end * (half + PYLON_M[2] / 2)
            px = mid[0] + ux * s + vx * side * (DECK_WIDTH_M / 2 + PYLON_M[1] / 2)
            py = mid[1] + uy * s + vy * side * (DECK_WIDTH_M / 2 + PYLON_M[1] / 2)
            _column(verts, faces, px, py, water - 2.0, water + PYLON_M[0], PYLON_M[1],
                    PYLON_M[2], heading)
            pieces.append(Piece(verts, faces, (start + 1.0, done - 0.4), "rise", "granite"))
    return pieces


# --- Gladesville Bridge (Sydney k3, #353) ---
# docs/sydney-muemlek-referenciak.md: 580 m hosszú, a fő nyílás 305 m (betonív, akkor a világ
# leghosszabb betonívhídja), a pálya kb. 61 m-re a víz felett, 22 m széles; építése 1959 dec. –
# 1964. okt. 2. Az ív négy párhuzamos, üreges betonbordából állt, zsaluállványon, a két végtől
# szakaszonként (a részletes ütemezés becslés: pillérek 1960–1962,5, ív 1962,5–1963,7, pálya
# 1963,7–1964,6)

DECK_ARCH_SPAN_M = 305.0
DECK_ARCH_CROWN_M = 56.0  # az ív teteje a víz felett (a pálya alatt)
DECK_ARCH_SPRING_M = 3.0  # az ív a sarupontokon
DECK_ARCH_DECK_M = 61.0
DECK_ARCH_WIDTH_M = 22.0
DECK_ARCH_RIBS = 4
DECK_ARCH_RIB_M = (4.0, 7.0)  # egy borda keresztmetszete (szélesség, magasság)
DECK_ARCH_SEGMENTS = 20  # az ív szakaszai (a két végtől a közép felé jelennek meg)


def deck_arch(a_end: tuple[float, float], b_end: tuple[float, float], water: float, *,
              start: float = 1960.0, arch_from: float = 1962.5, closed: float = 1963.7,
              deck_until: float = 1964.6) -> list[Piece]:
    """Felső pályás betonívhíd (Gladesville Bridge) az `a_end`–`b_end` hídfők között: a
    felhajtók pillérei alulról nőnek (`start` → `arch_from`), a négy borda szakaszonként a két
    végtől a közép felé jelenik meg (`arch_from` → `closed`), utána a pálya az oszlopaival
    (`closed` → `deck_until`). Anyag: az ív `concrete`, a pálya `concrete_deck`, a felhajtó
    `concrete_pier` (egy szín; a plan_check témája így csak az ívet nézheti)."""
    (ax, ay), (bx, by) = a_end, b_end
    length = math.dist(a_end, b_end)
    ux, uy = (bx - ax) / length, (by - ay) / length
    vx, vy = -uy, ux
    heading = math.atan2(uy, ux)
    mid = ((ax + bx) / 2, (ay + by) / 2)
    half = DECK_ARCH_SPAN_M / 2

    def at(s: float, side: float, z: float) -> Vec3:
        return (mid[0] + ux * s + vx * side, mid[1] + uy * s + vy * side, water + z)

    def arch_z(s: float) -> float:
        t = (s + half) / DECK_ARCH_SPAN_M
        return _arch_z(t, DECK_ARCH_SPRING_M, DECK_ARCH_CROWN_M)

    sides = [DECK_ARCH_WIDTH_M * (i / (DECK_ARCH_RIBS - 1) - 0.5) * 0.8
             for i in range(DECK_ARCH_RIBS)]
    pieces: list[Piece] = []
    n = DECK_ARCH_SEGMENTS
    for k in range(n):
        s0, s1 = -half + DECK_ARCH_SPAN_M * k / n, -half + DECK_ARCH_SPAN_M * (k + 1) / n
        verts: list[Vec3] = []
        faces: list[tuple[int, ...]] = []
        for side in sides:
            _box(verts, faces, at(s0, side, arch_z(s0)), at(s1, side, arch_z(s1)),
                 *DECK_ARCH_RIB_M)
        rank = min(k, n - 1 - k)
        y = arch_from + (closed - arch_from) * (rank + 1) / (n / 2)
        pieces.append(Piece(verts, faces, (y - 0.05, y), "appear", "concrete"))
    # a pálya szakaszai a teljes hosszon; a fő nyíláson oszlopokkal az ívre, kívül pillérekkel
    n_deck = 14
    span = [k for k in range(n_deck)
            if abs(-length / 2 + length * (k + 0.5) / n_deck) < half]
    for k in range(n_deck):
        s0, s1 = -length / 2 + length * k / n_deck, -length / 2 + length * (k + 1) / n_deck
        sm = (s0 + s1) / 2
        verts, faces = [], []
        _box(verts, faces, at(s0, 0.0, DECK_ARCH_DECK_M), at(s1, 0.0, DECK_ARCH_DECK_M),
             DECK_ARCH_WIDTH_M, 3.0)
        if k in span:
            low = arch_z(sm)
            for side in (sides[0], sides[-1]):
                if DECK_ARCH_DECK_M - low > 3:
                    _box(verts, faces, at(sm, side, DECK_ARCH_DECK_M - 1.5), at(sm, side, low),
                         2.5, 2.5)
            i = span.index(k)
            rank = min(i, len(span) - 1 - i)
            y = closed + (deck_until - closed) * (rank + 1) / ((len(span) + 1) // 2)
            pieces.append(Piece(verts, faces, (y - 0.05, y), "appear", "concrete_deck"))
        else:  # a felhajtó: a pillérei a parton alulról nőnek, a pálya velük együtt
            cx, cy = mid[0] + ux * sm, mid[1] + uy * sm
            for side in (sides[0], sides[-1]):
                _column(verts, faces, cx + vx * side, cy + vy * side, water - 2.0,
                        water + DECK_ARCH_DECK_M - 1.5, 4.0, 4.0, heading)
            pieces.append(Piece(verts, faces, (start, arch_from), "rise", "concrete_pier"))
    return pieces


# --- Operaház ---

SHELL_TOP_M = 67.0  # a legmagasabb héj a tengerszint felett
PODIUM_M = 15.0
SHELL_STEPS = (10, 8)  # a héj hálója: keresztben, felfelé


def _shell(verts: list, faces: list, base: tuple[float, float], axis: float, width: float,
           lean: float, height: float, z0: float) -> None:
    """Egy héj: a talpvonala `width` széles, a csúcsa `lean` méterrel előre dől és `height`
    magas; a felülete kifelé domborodik (vitorla). Kétoldalú lap: a két oldal felülete külön."""
    cx, cy = base
    ax, ay = math.cos(axis), math.sin(axis)  # előre (a csúcs felé)
    sx, sy = -ay, ax  # oldalra
    nu, nv = SHELL_STEPS
    grid: list[list[int]] = []
    for j in range(nv + 1):
        v = j / nv
        row = []
        for i in range(nu + 1):
            u = 2 * i / nu - 1
            half_w = width / 2 * (1 - v) ** 0.9
            fwd = lean * v ** 1.6 + 0.12 * width * (1 - u * u) * math.sin(math.pi * v)
            z = z0 + height * math.sin(v * math.pi / 2)
            row.append(len(verts))
            verts.append((cx + sx * u * half_w + ax * fwd, cy + sy * u * half_w + ay * fwd, z))
        grid.append(row)
    for j in range(nv):
        for i in range(nu):
            # egy lap (Fowler k2 #4: a kétirányú lappár z-fightingot adott; az EEVEE kétoldalas)
            faces.append((grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i]))


# (oldalirányú eltolás a tengelytől m, előre m, talpszélesség m, dőlés m, magasság m, irány ±1)
# két nagy terem egymás mellett (Concert Hall nyugaton, Joan Sutherland keleten), a héjak a
# kikötő felé (előre) nőnek és dőlnek; a déli végen a kis éttermi héjpár hátrafelé néz
OPERA_SHELLS = (
    (-28, 55, 40, 30, 40, 1), (-28, 25, 46, 34, SHELL_TOP_M - PODIUM_M, 1),
    (-28, -5, 42, 30, 44, 1), (-28, -30, 34, 24, 30, -1),
    (28, 50, 34, 26, 32, 1), (28, 22, 40, 30, 46, 1), (28, -6, 36, 26, 36, 1),
    (28, -30, 30, 20, 24, -1),
    (0, -75, 22, 14, 18, 1), (0, -90, 20, 12, 14, -1),
)
PODIUM_SIZE_M = (120.0, 180.0)  # szélesség (kelet–nyugat), hossz (a tengely mentén)


def opera_shells(center: tuple[float, float], heading_deg: float, ground: float, water: float,
                 *,
                 podium: tuple[float, float] = (1959.0, 1963.0),
                 shells: tuple[float, float] = (1963.0, 1967.0)) -> list[Piece]:
    """Az operaház: pódium (`podium` évek alatt nő), rajta a héjak egyenként (`shells`
    ablakban, a kikötő felőli nagy héjakkal kezdve). `heading_deg`: a tengely iránya (a
    kikötő felé), keletről az óramutatóval ellentétesen."""
    axis = math.radians(heading_deg)
    ax, ay, sx, sy = math.cos(axis), math.sin(axis), -math.sin(axis), math.cos(axis)
    out: list[Piece] = []
    verts: list[Vec3] = []
    faces: list[tuple[int, ...]] = []
    w, ln = PODIUM_SIZE_M
    top = water + PODIUM_M  # a pódium teteje kb. 15 m a tengerszint felett
    _column(verts, faces, center[0], center[1], min(ground, top) - 1.0, top, w, ln, axis)
    out.append(Piece(verts, faces, podium, "rise", "podium"))
    order = sorted(range(len(OPERA_SHELLS)), key=lambda k: -OPERA_SHELLS[k][4])
    for rank, k in enumerate(order):
        side, fwd, width, lean, height, facing = OPERA_SHELLS[k]
        verts, faces = [], []
        base = (center[0] + sx * side + ax * fwd, center[1] + sy * side + ay * fwd)
        _shell(verts, faces, base, axis if facing > 0 else axis + math.pi, width, lean,
               height, top)
        a = shells[0] + (shells[1] - shells[0]) * rank / len(order)
        b = a + (shells[1] - shells[0]) * 2 / len(order)
        out.append(Piece(verts, faces, (a, min(b, shells[1])), "rise", "shell"))
    return out


LANDFILL_TOP_M = 3.0  # a feltöltött terület a víz felett (a reptér és a kikötő lapos)
LANDFILL_BED_M = 2.0  # a tábla alja a víz alatt (a kivájt meder alá ér)


def landfill_boxes(cells: list[list[float]], water: float, start: float,
                   done: float) -> list[Piece]:
    """A feltöltés táblája téglalapokból (`scene.landfill_cells`: a körvonalon belüli mai
    szárazföld), egy darabban; tető és oldalak, alj nélkül."""
    z0, z1 = water - LANDFILL_BED_M, water + LANDFILL_TOP_M
    verts: list[Vec3] = []
    faces: list[tuple[int, ...]] = []
    for x0, y0, x1, y1 in cells:
        b = len(verts)
        verts += [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                  (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
        faces += [(b + 4, b + 5, b + 6, b + 7)]
        faces += [(b + i, b + (i + 1) % 4, b + 4 + (i + 1) % 4, b + 4 + i) for i in range(4)]
    return [Piece(verts, faces, (start, done), "rise", "fill")] if verts else []


def landfill(ring: list[tuple[float, float]], water: float, start: float,
             done: float) -> list[Piece]:
    """Feltöltött terület (Sydney k2, kritika-sydney-k2 P1-5: a reptér kifutói és a Port
    Botany 1788-ban is álltak): a körvonal hasábja a meder alól a víz fölé nő (`rise`) a
    feltöltés éveiben. A terep a körvonalon belül végig meder (scene.water_mask), ez a tábla
    adja a szárazföldet."""
    pts = ring[:-1] if len(ring) > 1 and tuple(ring[0]) == tuple(ring[-1]) else ring
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1], strict=True))
    if area < 0:  # Fowler k2 #1: az óramutató irányú körvonal kifordult táblát adott
        pts = pts[::-1]
    n = len(pts)
    z0, z1 = water - LANDFILL_BED_M, water + LANDFILL_TOP_M
    verts = [(x, y, z0) for x, y in pts] + [(x, y, z1) for x, y in pts]
    faces = [tuple(range(n - 1, -1, -1)), tuple(range(n, 2 * n))]
    faces += [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    return [Piece(verts, faces, (start, done), "rise", "fill")]


# --- Székesfehérvár k2: közös segédek (#426, #427) ---


def _ring_prism(verts: list, faces: list, ring: list[tuple[float, float]], z0: float,
                z1: float) -> None:
    """Álló hasáb tetszőleges (konvex vagy enyhén homorú) alaprajzzal, tetővel, alj nélkül."""
    pts = list(ring)
    if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1], strict=True)) < 0:
        pts = pts[::-1]  # óramutatóval ellentétes: a lapok kifelé néznek
    n, start = len(pts), len(verts)
    verts += [(x, y, z0) for x, y in pts] + [(x, y, z1) for x, y in pts]
    faces.append(tuple(range(start + n, start + 2 * n)))
    faces += [(start + i, start + (i + 1) % n, start + n + (i + 1) % n, start + n + i)
              for i in range(n)]


def _gable(verts: list, faces: list, c: tuple[float, float], u: tuple[float, float],
           length: float, width: float, z_eave: float, z_ridge: float) -> None:
    """Nyeregtető (háromszög keresztmetszetű hasáb) a `c` közepű, `u` tengelyű téglalap fölött."""
    vx, vy = -u[1], u[0]
    hl, hw = length / 2, width / 2
    start = len(verts)
    for s in (-hl, hl):
        bx, by = c[0] + u[0] * s, c[1] + u[1] * s
        verts += [(bx - vx * hw, by - vy * hw, z_eave), (bx + vx * hw, by + vy * hw, z_eave),
                  (bx, by, z_ridge)]
    q = [start + k for k in range(6)]
    box = [(q[0], q[2], q[1]), (q[3], q[4], q[5]), (q[0], q[3], q[5], q[2]),
           (q[1], q[2], q[5], q[4])]
    faces += box if signed_volume(verts, box + [(q[0], q[1], q[4], q[3])]) >= 0 \
        else [f[::-1] for f in box]


def _rect(c: tuple[float, float], u: tuple[float, float], s0: float, s1: float, w0: float,
          w1: float) -> list[tuple[float, float]]:
    """Téglalap alaprajz a `c` pontból az `u` tengely mentén [s0, s1] × oldalt [w0, w1]."""
    vx, vy = -u[1], u[0]
    return [(c[0] + u[0] * s + vx * w, c[1] + u[1] * s + vy * w)
            for s, w in ((s0, w0), (s1, w0), (s1, w1), (s0, w1))]


def _half_disc(c: tuple[float, float], u: tuple[float, float], r: float,
               steps: int = 8) -> list[tuple[float, float]]:
    """Félkör alaprajz (szentély, karéj): a `c` közép, a domború oldal az `u` irányába."""
    base = math.atan2(u[1], u[0])
    return [(c[0] + r * math.cos(base - math.pi / 2 + math.pi * k / steps),
             c[1] + r * math.sin(base - math.pi / 2 + math.pi * k / steps))
            for k in range(steps + 1)]


def _ground_min(ground, ring: list[tuple[float, float]]) -> float:
    return min(ground(x, y) for x, y in ring)


# --- Géza palánkvára és a négykaréjos templom (#426) ---
# docs/kutatas-szekesfehervar-tortenet.md 2.1 (Kralovánszky 1967): 5–10 m magas cölöpfal, talán
# árokkal, a mai Belváros déli kétharmadán (a Liszt F. u.–Szabadság tér–Hősök tere–Petőfi u.
# vonalon belül), toronykapu a Szabadság tér felől; benne kőtemplom (négykaréjos) – az alapjai a
# mai székesegyház főbejárata előtt. A cölöpfal vastagsága és a templom méretei becslés, a légi
# kamera miatt (mint a római tábor falai, citylapse.roman) a valódinál vastagabbak.

PALISADE_HEIGHT_M = 8.0  # a forrás 5–10 m-e közepén
PALISADE_THICK_M = 1.6  # a valódi cölöpsor ~0,4 m; a 600–1100 m-es nézetben is látszódjon
PALISADE_SINK_M = 1.0  # a darab talpa a terep alatt (a 30 m-es rács és a lejtő miatt)
PALISADE_PIECE_M = 45.0  # ennyi hosszú szakaszonként nő körbe a fal
GATE_TOWER_M = (9.0, 9.0, 15.0)  # a toronykapu (szélesség, mélység, magasság) [becslés]
# a négykaréjos templom [becslés]: középső négyzet (oldal, falmagasság, a sátortető csúcsa) és a
# négy félköríves karéj (sugár, magasság)
QUATREFOIL_CORE_M = (8.0, 10.0, 14.0)
QUATREFOIL_LOBE_M = (3.6, 7.0)


def palisade(ring: list[tuple[float, float]], church: tuple[float, float] | None, ground, *,
             start: float, done: float, height: float = PALISADE_HEIGHT_M,
             until: tuple[float, float] | None = None, gate: int = 0,
             church_until: tuple[float, float] | None = None,
             heading: float = 0.0) -> list[Piece]:
    """A palánkvár: a zárt `ring` (helyi méter) mentén cölöpfal-szakaszok, amelyek a `start` →
    `done` ablakban egymás után, körbe haladva nőnek ki; a `gate`-edik csúcsnál toronykapu; a
    `church` pontban a négykaréjos kőtemplom (a fal után, az ablak második felében). Az `until`
    (tól, ig) ablakban a fal elkorhad (a 13. századi kőfal váltja), a `church_until`-ban a
    templom pusztul el; nélkülük a film végéig állnak. `heading`: a templom tengelye (fok,
    északtól az óramutatóval)."""
    pts = ring[:-1] if len(ring) > 1 and tuple(ring[0]) == tuple(ring[-1]) else list(ring)
    if len(pts) < 3:
        raise ValueError("palisade: legalább 3 pontú körvonal kell")
    later = ((until[0], 1.0), (until[1], 0.0)) if until else ()
    # a körvonal egyenletes szakaszokra (a csúcsok közt is törve)
    edges = list(zip(pts, pts[1:] + pts[:1], strict=True))
    total = sum(math.dist(a, b) for a, b in edges)
    n = max(3, round(total / PALISADE_PIECE_M))
    marks = [total * k / n for k in range(n + 1)]

    def at(dist: float) -> tuple[float, float]:
        for a, b in edges:
            ln = math.dist(a, b)
            if dist <= ln or (a, b) == edges[-1]:
                t = min(dist / ln, 1.0) if ln > 0 else 0.0
                return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
            dist -= ln
        return pts[0]

    corners = [0.0]
    for a, b in edges[:-1]:
        corners.append(corners[-1] + math.dist(a, b))
    out: list[Piece] = []
    span = done - start
    for k in range(n):
        d0, d1 = marks[k], marks[k + 1]
        # a szakasz pontjai: a két vége és a közé eső csúcsok (a fal a sarkon is zárt)
        ds = [d0, *(c for c in corners if d0 < c < d1), d1]
        verts: list[Vec3] = []
        faces: list[tuple[int, ...]] = []
        for e0, e1 in zip(ds, ds[1:], strict=False):
            a, b = at(e0), at(e1)
            _strip(verts, faces, a, b, ground, PALISADE_THICK_M, height, PALISADE_SINK_M)
        a = start + 0.6 * span * k / n
        out.append(Piece(verts, faces, (a, a + 0.4 * span), "rise", "wood", later=later))
    gx, gy = pts[gate % len(pts)]
    gw, gd, gh = GATE_TOWER_M
    verts, faces = [], []
    z0 = ground(gx, gy) - PALISADE_SINK_M
    _column(verts, faces, gx, gy, z0, ground(gx, gy) + gh, gw, gd, 0.0)
    out.append(Piece(verts, faces, (start, start + 0.5 * span), "rise", "wood", later=later))
    if church is not None:
        out += quatrefoil(church, ground, heading=heading,
                          grow=(start + 0.4 * span, done), until=church_until)
    return out


def _strip(verts: list, faces: list, a: tuple[float, float], b: tuple[float, float], ground,
           thick: float, height: float, sink: float) -> None:
    """Falszakasz az `a`–`b` vonalon: a talpa és a teteje a két végén a terepet követi."""
    ln = math.dist(a, b)
    if ln < 1e-6:
        return
    sx, sy = -(b[1] - a[1]) / ln * thick / 2, (b[0] - a[0]) / ln * thick / 2
    start = len(verts)
    for (x, y) in (a, b):
        g = ground(x, y)
        verts += [(x - sx, y - sy, g - sink), (x + sx, y + sy, g - sink),
                  (x + sx, y + sy, g + height), (x - sx, y - sy, g + height)]
    q = [start + k for k in range(8)]
    box = [(q[0], q[3], q[2], q[1]), (q[4], q[5], q[6], q[7]),
           (q[0], q[1], q[5], q[4]), (q[1], q[2], q[6], q[5]),
           (q[2], q[3], q[7], q[6]), (q[3], q[0], q[4], q[7])]
    faces += box if signed_volume(verts, box) >= 0 else [f[::-1] for f in box]


def quatrefoil(c: tuple[float, float], ground, *, heading: float = 0.0,
               grow: tuple[float, float], until: tuple[float, float] | None = None
               ) -> list[Piece]:
    """A négykaréjos kőtemplom: középső négyzetes tömb sátortetővel és négy félköríves karéj a
    négy oldalán; a karéjok előbb, a középső tömb utána nő ki."""
    side, wall, peak = QUATREFOIL_CORE_M
    r, lobe_h = QUATREFOIL_LOBE_M
    h = math.radians(heading)
    u = (math.sin(h), math.cos(h))
    later = ((until[0], 1.0), (until[1], 0.0)) if until else ()
    core = _rect(c, u, -side / 2, side / 2, -side / 2, side / 2)
    z0 = _ground_min(ground, core) - PALISADE_SINK_M
    a, b = grow
    out: list[Piece] = []
    verts: list[Vec3] = []
    faces: list[tuple[int, ...]] = []
    for k in range(4):  # a négy karéj
        ang = h + k * math.pi / 2
        d = (math.sin(ang), math.cos(ang))
        _ring_prism(verts, faces, _half_disc((c[0] + d[0] * side / 2, c[1] + d[1] * side / 2),
                                             d, r), z0, ground(*c) + lobe_h)
    out.append(Piece(verts, faces, (a, a + 0.5 * (b - a)), "rise", "stone", later=later))
    verts, faces = [], []
    _ring_prism(verts, faces, core, z0, ground(*c) + wall)
    start = len(verts)  # sátortető a középső tömbön
    verts += [(x, y, ground(*c) + wall) for x, y in core] + [(c[0], c[1], ground(*c) + peak)]
    faces += [(start + i, start + (i + 1) % 4, start + 4) for i in range(4)]
    out.append(Piece(verts, faces, (a + 0.3 * (b - a), b), "rise", "stone", later=later))
    return out


# --- A királyi bazilika (#427) ---
# docs/szekesfehervar-muemlek-referenciak.md (Romkert, way/217328830): a 11. századi bazilika
# háromhajós, kb. 60 × 30 m, kb. 30 m belmagasságú, nyugaton két toronnyal; 1016 körül kezdik,
# 1038 körül szentelik fel; 1327-ben leég (Károly Róbert boltoztatja), 1426-ban Ozorai Pipó
# gótikusan újjáépíti a délnyugati tornyot (65–70 m), Mátyás 30 m-es keleti szentéllyel bővíti (a
# templom 100 m fölé nő); 1601-ben a lőporrobbanásban a Pipó-torony összeomlik, a templom leég;
# 1688 után a köveiből épül a barokk város (docs/kutatas-szekesfehervar-tortenet.md 2.4); ma
# 0,5–2 m-es falmaradványok. A tagolás (hajók szélessége, tornyok, tetők) becslés.

BASILICA_M = (60.0, 30.0)  # hossz (a nyugati tornyokkal), szélesség
BASILICA_NAVE_M = (12.0, 26.0, 35.0)  # a főhajó szélessége, falmagassága, gerince
BASILICA_AISLE_M = (13.0, 18.0)  # a mellékhajók falmagassága és gerince
BASILICA_TOWER_M = (10.0, 45.0, 10.0)  # a nyugati tornyok oldala, teste, sisakja
BASILICA_PIPO_M = 68.0  # a Pipó-torony teljes magassága (a forrás 65–70 m-e)
BASILICA_CHOIR_M = (30.0, 14.0, 24.0, 32.0)  # Mátyás szentélye: hossz, szélesség, fal, gerinc
BASILICA_RUIN_M = 2.5  # a mai falmaradványok magassága (0,5–2 m; a légi kamerának kicsit több)
BASILICA_DECLINE = 0.85  # 1543 után a tető megroggyan (a dzsámivá, lőporraktárrá vált templom)


class Tower(NamedTuple):
    """A bazilika egyik nyugati tornyának mérete (a basilica építi, a blast_tower a helyét adja)."""
    ring: list[tuple[float, float]]
    centre: tuple[float, float]
    body: float  # a toronytest teteje (magasság)
    spire: float  # … és a sisakja csúcsa
    pipo: float  # Ozorai Pipó gótikus tornyának teteje
    pipo_spire: float


def _tower(c: tuple[float, float], u: tuple[float, float], g: float, south: bool,
           scale: float) -> Tower:
    (length, width), (side, body, spire) = BASILICA_M, BASILICA_TOWER_M
    west, w0 = -length / 2, -width / 2 if south else width / 2 - side
    ring = _rect(c, u, west, west + side, w0, w0 + side)
    top, pipo = g + body * scale, g + (BASILICA_PIPO_M - spire) * scale
    return Tower(ring, (sum(p[0] for p in ring) / 4, sum(p[1] for p in ring) / 4), top,
                 top + spire * scale, pipo, pipo + spire * 1.6 * scale)


def basilica(c: tuple[float, float], heading: float, ground, *, start: float, done: float,
             fires: list[dict] = (), pipo: tuple[float, float] | None = None,
             choir: tuple[float, float] | None = None, decline: tuple[float, float] | None = None,
             ruin: tuple[float, float] | None = None, tower_scale: float = 1.0,
             blast: float | None = None) -> list[Piece]:
    """A bazilika darabjai a `c` középpontú (helyi méter), `heading` tengelyű (fok, északtól az
    óramutatóval) alaprajzon. Az építés `start` → `done`: a mellékhajók és a szentély, a főhajó,
    a nyugati tornyok, végül a tetők. A `fires` elemei {"burn": [a lángok kezdete, kialvása] a
    tűz óráján, "rebuild": [tól, ig] (opcionális)}: a tetőkön lángok égnek (Piece.burns), a
    kialvásra a tető beomlik, a `rebuild` alatt újra kinő; az újjáépítés nélküli tűz (1601) a
    tetőt végleg elviszi, és a délnyugati torony összeomlik. `pipo`: a délnyugati torony gótikus
    újjáépítése (a régi sisak helyén magasabb torony), `choir`: a keleti szentély, `decline`: a
    tető megroggyan (BASILICA_DECLINE), `ruin`: a falak a BASILICA_RUIN_M-es romig süllyednek, a
    maradék tető és sisak eltűnik. `tower_scale`: a toronymagasság nagyítása (mint a
    műemléktornyoké, style.LANDMARK_TOWER_SCALE). `blast` (Szfv k17, citylapse.blast): tűz nélküli
    robbanás éve – a délnyugati torony és a tetők COLLAPSE_YEARS alatt végleg leomlanak."""
    length, width = BASILICA_M
    h = math.radians(heading)
    u = (math.sin(h), math.cos(h))  # a tengely (x kelet, y észak)
    nave_w, nave_wall, nave_ridge = BASILICA_NAVE_M
    aisle_wall, aisle_ridge = BASILICA_AISLE_M
    side = BASILICA_TOWER_M[0]
    west, east = -length / 2, length / 2
    hall0 = west + side  # a hajók a tornyok mögött kezdődnek
    apse_r = nave_w / 2
    hall1 = east - apse_r
    g = ground(*c)
    z0 = _ground_min(ground, _rect(c, u, west, east, -width / 2, width / 2)) - PALISADE_SINK_M
    span = done - start
    burns = tuple((float(f["burn"][0]), float(f["burn"][1])) for f in fires)
    last = next((f for f in reversed(list(fires)) if not f.get("rebuild")), None)
    blast_at, fall = blast, COLLAPSE_YEARS
    if blast is None and last:
        blast_at, fall = last["burn"][0] + 0.15 * (last["burn"][1] - last["burn"][0]), 0.05

    def roof_later(after: float = -math.inf) -> tuple[tuple[float, float], ...]:
        keys: list[tuple[float, float]] = []
        for f in fires:
            b0, b1 = f["burn"]
            if b0 <= after:
                continue
            keys += [(b0 + 0.6 * (b1 - b0), 1.0), (b1, 0.0)]  # a kialvás felé beomlik
            if not f.get("rebuild"):
                return _declined(keys, decline)  # leégett, nem épül újra
            keys += [(f["rebuild"][0], 0.0), (f["rebuild"][1], 1.0)]
        if blast is not None:
            return _declined([*keys, (blast, 1.0), (blast + fall, 0.0)], decline)
        if ruin:  # a romosodás elején a maradék tető is beomlik
            keys += [(ruin[0], 1.0), (ruin[0] + 1.0, 0.0)]
        return _declined(keys, decline)

    def wall_later(top: float) -> tuple[tuple[float, float], ...]:
        return ((ruin[0], 1.0), (ruin[1], min(BASILICA_RUIN_M / (top - z0), 1.0))) if ruin else ()

    def vanish(at: float | None) -> tuple[tuple[float, float], ...]:
        if at is None:
            return ()
        return ((at, 1.0), (at + (fall if at == blast_at else 0.05), 0.0))

    out: list[Piece] = []

    def add(build, grow, material, later=(), mode="rise", burn=()):
        verts: list[Vec3] = []
        faces: list[tuple[int, ...]] = []
        build(verts, faces)
        out.append(Piece(verts, faces, (float(grow[0]), float(grow[1])), mode, material,
                         later=tuple(later), burns=burn, blast=blast))

    t_aisle = (start, start + 0.55 * span)
    t_nave = (start + 0.1 * span, start + 0.75 * span)
    t_tower = (start + 0.2 * span, start + 0.9 * span)
    t_roof = (start + 0.75 * span, done)
    for w0, w1 in ((nave_w / 2, width / 2), (-width / 2, -nave_w / 2)):  # a két mellékhajó
        add(lambda v, f, w0=w0, w1=w1: _ring_prism(v, f, _rect(c, u, hall0, hall1, w0, w1), z0,
                                                    g + aisle_wall),
            t_aisle, "stone", wall_later(g + aisle_wall))
        mid = (w0 + w1) / 2
        cc = (c[0] - u[1] * mid + u[0] * (hall0 + hall1) / 2,
              c[1] + u[0] * mid + u[1] * (hall0 + hall1) / 2)
        w = abs(w1 - w0)
        add(lambda v, f, cc=cc, w=w: _gable(v, f, cc, u, hall1 - hall0, w,
                                                        g + aisle_wall, g + aisle_ridge),
            t_roof, "roof", roof_later(), burn=burns)
    add(lambda v, f: _ring_prism(v, f, _rect(c, u, hall0, hall1, -nave_w / 2, nave_w / 2), z0,
                                 g + nave_wall), t_nave, "stone", wall_later(g + nave_wall))
    mid_c = (c[0] + u[0] * (hall0 + hall1) / 2, c[1] + u[1] * (hall0 + hall1) / 2)
    add(lambda v, f: _gable(v, f, mid_c, u, hall1 - hall0, nave_w, g + nave_wall, g + nave_ridge),
        t_roof, "roof", roof_later(), burn=burns)
    apse_c = (c[0] + u[0] * hall1, c[1] + u[1] * hall1)
    apse_top = g + 0.75 * nave_wall
    if not choir:  # a Mátyás-kori szentély ennek a helyére épül
        add(lambda v, f: _ring_prism(v, f, _half_disc(apse_c, u, apse_r), z0, apse_top),
            t_aisle, "stone", wall_later(apse_top))
    else:
        add(lambda v, f: _ring_prism(v, f, _half_disc(apse_c, u, apse_r), z0, apse_top),
            t_aisle, "stone", ((choir[0], 1.0), (choir[0] + 0.5, 0.0)))
    # a két nyugati torony: az északi (bal) és a déli (jobb; 1426-tól a Pipó-torony)
    towers = {south: _tower(c, u, g, south, tower_scale) for south in (False, True)}
    top = towers[True].body
    stump = min(max(BASILICA_RUIN_M / (top - z0), 0.3), 1.0)  # a robbanás után a toronycsonk
    ruin_level = BASILICA_RUIN_M / (top - z0)
    for south, t in towers.items():
        ring = t.ring
        if south and blast_at is not None:  # 1601: a robbanásban összeomlik, csonkja is romlik
            body_later = ((blast_at, 1.0), (blast_at + fall, stump),
                          *(((ruin[0], stump), (ruin[1], ruin_level)) if ruin else ()))
        else:
            body_later = ((ruin[0], 1.0), (ruin[1], ruin_level)) if ruin else ()
        add(lambda v, f, ring=ring: _ring_prism(v, f, ring, z0, top), t_tower, "stone",
            body_later)
        # a régi sisak: a délin a Pipó-torony váltja, különben a robbanás vagy a romlás viszi el
        old_end = pipo[0] if (south and pipo) else (blast_at if south else None)
        if old_end is None and ruin:
            old_end = ruin[0]
        add(lambda v, f, t=t: _pyramid(v, f, t.ring, top, t.spire, t.centre),
            (t_tower[1], done), "roof", vanish(old_end), mode="appear")
        if south and pipo:  # Ozorai Pipó gótikus tornya a régi toronytest fölé
            inner = _shrink_ring(ring, 0.85)
            end = blast_at if blast_at is not None else (ruin[0] if ruin else None)
            add(lambda v, f, inner=inner, t=t: _ring_prism(v, f, inner, top - 0.5, t.pipo),
                pipo, "stone", vanish(end))
            add(lambda v, f, inner=inner, t=t: _pyramid(
                v, f, inner, t.pipo, t.pipo_spire, t.centre),
                (pipo[1] - 0.2, pipo[1]), "roof", vanish(end), mode="appear")
    if choir:  # Mátyás keleti szentélye a régi apszis helyén, kelet felé
        c_len, c_w, c_wall, c_ridge = BASILICA_CHOIR_M
        ring = _rect(c, u, hall1, hall1 + c_len, -c_w / 2, c_w / 2)
        add(lambda v, f: _ring_prism(v, f, ring, z0, g + c_wall), choir, "stone",
            wall_later(g + c_wall))
        cc = (c[0] + u[0] * (hall1 + c_len / 2), c[1] + u[1] * (hall1 + c_len / 2))
        add(lambda v, f: _gable(v, f, cc, u, c_len, c_w, g + c_wall, g + c_ridge),
            (choir[1] - 0.5, choir[1]), "roof", roof_later(after=choir[1]),
            burn=tuple(b for b in burns if b[0] > choir[1]))
    return out


def _level(keys, year: float, first: float = 1.0) -> float:
    """A (év, szint) töréspontok szerinti szint az évben (előttük `first`, köztük lineáris)."""
    prev_y, prev_v = -math.inf, first
    for y, v in keys:
        if year < y:
            if prev_y == -math.inf:
                return prev_v
            return prev_v + (v - prev_v) * (year - prev_y) / (y - prev_y) if y > prev_y else v
        prev_y, prev_v = y, v
    return prev_v


def _declined(keys, decline) -> tuple[tuple[float, float], ...]:
    """A töréspontok évrendben; a `decline` (tól, ig) ablakban a szint BASILICA_DECLINE-
    szorosára fogy, és utána is így marad (a későbbi töréspontokat is szorozza)."""
    keys = sorted(keys)
    if decline:
        d0, d1 = decline

        def factor(y: float) -> float:
            return 1.0 - (1.0 - BASILICA_DECLINE) * min(max((y - d0) / (d1 - d0), 0.0), 1.0)
        keys = sorted([(y, v * factor(y)) for y, v in keys if not d0 < y < d1]
                      + [(d0, _level(keys, d0)), (d1, _level(keys, d1) * factor(d1))])
    return tuple((round(y, 3), round(v, 4)) for y, v in keys)


def _pyramid(verts: list, faces: list, ring: list[tuple[float, float]], z0: float, z1: float,
             apex: tuple[float, float]) -> None:
    """Gúla (toronysisak) a `ring` fölött, csúcsa az `apex` pont fölött `z1`-ben."""
    pts = list(ring)
    if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1], strict=True)) < 0:
        pts = pts[::-1]
    start, n = len(verts), len(pts)
    verts += [(x, y, z0) for x, y in pts] + [(apex[0], apex[1], z1)]
    faces += [(start + i, start + (i + 1) % n, start + n) for i in range(n)]


def _shrink_ring(ring: list[tuple[float, float]], k: float) -> list[tuple[float, float]]:
    cx = sum(p[0] for p in ring) / len(ring)
    cy = sum(p[1] for p in ring) / len(ring)
    return [(cx + (x - cx) * k, cy + (y - cy) * k) for x, y in ring]


def pieces(effect, ground, water: float) -> list[Piece]:
    """A `structure` effekt darabjai (`effect.shape`); `ground(x, y)`: a terep magassága."""
    params = effect.params or {}
    if effect.shape == "arch_bridge":
        return arch_bridge((effect.from_x, effect.from_y), (effect.x, effect.y), water,
                           **{k: params[k] for k in ("start", "arch_from", "closed",
                                                     "deck_until", "done") if k in params})
    if effect.shape == "deck_arch":
        return deck_arch((effect.from_x, effect.from_y), (effect.x, effect.y), water,
                         **{k: params[k] for k in ("start", "arch_from", "closed", "deck_until")
                            if k in params})
    if effect.shape == "opera_shells":
        return opera_shells((effect.x, effect.y), params.get("heading", 90.0),
                            ground(effect.x, effect.y), water)
    if effect.shape == "landfill":
        if "cells" in params:  # a prepare kiszámolta (scene.landfill_cells)
            return landfill_boxes(params["cells"], water, effect.year, effect.year + effect.years)
        ring = [tuple(p) for p in (effect.paths or [[]])[0]]
        return landfill(ring, water, effect.year, effect.year + effect.years)
    if effect.shape == "palisade":  # #426: a körvonal a `line`, a templom az effekt pontja
        ring = [tuple(p) for p in (effect.paths or [[]])[0]]
        return palisade(ring, (effect.x, effect.y) if params.get("church", True) else None,
                        ground, start=effect.year, done=effect.year + effect.years,
                        height=params.get("height", PALISADE_HEIGHT_M),
                        until=_pair(params.get("until")), gate=params.get("gate", 0),
                        church_until=_pair(params.get("church_until")),
                        heading=params.get("heading", 0.0))
    if effect.shape == "basilica":  # #427: az effekt pontja a hajók közepe
        from .style import LANDMARK_TOWER_SCALE

        return basilica((effect.x, effect.y), params.get("heading", 90.0), ground,
                        start=effect.year, done=effect.year + effect.years,
                        fires=params.get("fires", []), pipo=_pair(params.get("pipo")),
                        choir=_pair(params.get("choir")), decline=_pair(params.get("decline")),
                        ruin=_pair(params.get("ruin")),
                        tower_scale=params.get("tower_scale", LANDMARK_TOWER_SCALE),
                        blast=params.get("blast"))
    raise ValueError(f"ismeretlen structure shape: {effect.shape}")


def blast_tower(effect, ground) -> tuple[float, float, float, float]:
    """A robbanás helye (Szfv k17): a délnyugati torony közepe, a talaja és a csúcsa magassága."""
    from .style import LANDMARK_TOWER_SCALE

    params, g = effect.params or {}, ground(effect.x, effect.y)
    h = math.radians(params.get("heading", 90.0))
    t = _tower((effect.x, effect.y), (math.sin(h), math.cos(h)), g, True,
               params.get("tower_scale", LANDMARK_TOWER_SCALE))
    return *t.centre, g, t.pipo_spire if params.get("pipo") else t.spire


def _pair(v) -> tuple[float, float] | None:
    return (float(v[0]), float(v[1])) if v else None


def grown(piece: Piece, year: float) -> float:
    """0..1: a darab szintje az évben (`appear`: 0 vagy 1); a `grow` vége után a `later`
    töréspontjai szerint (#426, #427: leég, újra kinő, rommá süllyed)."""
    a, b = piece.grow
    if piece.later and year > b:
        return _level(piece.later, year)
    if piece.mode == "appear":
        return 1.0 if year >= b else 0.0
    return min(max((year - a) / (b - a), 0.0), 1.0) if b > a else float(year >= b)


# a `later` szakaszainak mintavétele a Blender kulcsaihoz (az év → kocka nem lineáris)
LATER_STEPS = 6
LATER_FRAME_STEP = 6  # … és a hosszú szakaszon legalább ennyi kockánként
HIDDEN_LEVEL = 0.02  # ennél alacsonyabb szinten a darab rejtett (a lapított tető ne villogjon)
GONE_LEVEL = 0.05  # a plan_check „dolga” eddig a szintig látszik (standing_until)


def key_frame(timeline, year: float, blast: float | None = None) -> float:
    """A kocka, amelyen a szerkezet az `year` szintjét mutatja: a saját robbanása (`blast`: az
    éve) leomlásában a filmidőben (blast.collapse_frame), utána sosem korábban a leomlás végénél;
    egy tűz ablakában a tűz óráján (timeline.burn_frame; a lángok ruins.burn_clock-ja is ezt
    járja, így a tető a lángok kialvásakor omlik be), máshol az évszám szerint (frame_at)."""
    if (got := collapse_frame(timeline, blast, year)) is not None:
        return got
    frame = _clock_frame(timeline, year)
    if blast is not None and year > blast:
        end = collapse_frame(timeline, blast, blast + COLLAPSE_YEARS)
        return frame if end is None else max(frame, end)
    return frame


def _clock_frame(timeline, year: float) -> float:
    from .timeline import burn_frame, fire_clock_span
    from .war import burns_houses

    for e in timeline.effects:
        if not burns_houses(e) or not timeline.keys[0][1] <= e.year \
                <= timeline.keys[-1][1]:
            continue
        _start, _end, y_s, y_e = fire_clock_span(timeline, e)
        if y_s <= year <= y_e:
            return burn_frame(timeline, e, year, y_e)
    return timeline.frame_at(year)


def later_keys(piece: Piece, timeline) -> list[tuple[int, float]]:
    """(kocka, szint) kulcsok a `later` szakaszra a filmben és a nyitó visszatekerésben
    (prológus: a kockán, ahol az év visszafelé átlépi a töréspontot, timeline.prologue_gone_frame).
    A Blender (effects.build_structure) ezt kulcsolja a darab függőleges méretére, lineáris
    kulcsokkal: a filmben a kulcsok közti lineáris szint kockánként a grown(év) (a tűz ablakán
    kívül; a lépcső az előtte lévő kockától egy kocka alatt)."""
    if not piece.later:
        return []
    b = piece.grow[1]
    knots = [b, *(y for y, _v in piece.later)]
    lo, hi = timeline.keys[0][1], timeline.keys[-1][1]
    years: list[float] = []
    for y0, y1 in zip(knots, knots[1:], strict=False):
        # a hosszú szakaszon (a 32 éves romlás több száz kocka) LATER_FRAME_STEP kockánként is
        # (az év → kocka nem lineáris: a lineáris kulcsok közt a szint így legfeljebb ~1%-ot tér el)
        flat = len({grown(piece, y) for y in (y0, (y0 + y1) / 2, y1)}) == 1
        span = 0.0 if flat else abs(key_frame(timeline, min(max(y1, lo), hi), piece.blast)
                                    - key_frame(timeline, min(max(y0, lo), hi), piece.blast))
        steps = max(LATER_STEPS, math.ceil(span / LATER_FRAME_STEP))
        years += [y0 + (y1 - y0) * k / steps for k in range(steps)]
    years.append(knots[-1])
    film: list[tuple[int, float]] = [
        (round(key_frame(timeline, y, piece.blast)), round(grown(piece, y), 4))
        for y in years if lo <= y <= hi]
    out: dict[int, float] = {}
    stepped: set[int] = set()  # a kockák, amelyekre lépcső esik (az előttük lévő szint f−1-en)
    first = None  # az azonos kockára eső minták közül az első szintje
    for k, (f, v) in enumerate(film):
        same = k > 0 and film[k - 1][0] == f
        first = first if same else v
        out[f] = v
        # Székesfehérvár k2 review P1: ha több töréspont esik egy kockára (a 0,05 éves eltűnés
        # 1424,0–1424,05-e a 769,2-es kockán), a későbbi felülírta az előzőt, és a darab az
        # előző kulcstól (704) lineárisan, másodpercekig zsugorodott – a lépés előtti szint az
        # f−1-es kockára kerül, így a lépcső egy kocka alatt megy végbe
        if same and v != first and f - 1 not in stepped:
            out[f - 1] = first
            stepped.add(f)
    rewind = [(f, y) for y in years
              if y > lo and (f := timeline.prologue_gone_frame(y)) is not None]
    if film and rewind:  # a film végéig tartja a szintjét: a kulcsok közti érték különben a
        # visszatekerés első kulcsa felé nőne (a Blender rejti az eltűnt darabot, a vázlat nem)
        out.setdefault(timeline.frame_end, round(grown(piece, hi), 4))
    for f, y in rewind:
        out.setdefault(f, round(grown(piece, y - 1e-6), 4))
    return sorted(out.items())


# Sydney k4 próbafilm (2026-11-22, check_render villanás 1:10,4 és 1:20,3): az `appear` darab (a
# kontyolt tető, a nyeregtető, a sisak) az építési ablaka végén egy kocka alatt ült a kész
# falra – a „fehér tömb, aztán hirtelen tető”. Most a láthatóság kockájától APPEAR_GROW_S alatt
# (a smoothstep szerint, kockánként) nő ki a darab alja fölött, mint a ház teteje a falon
# (timeline.house_growth).
APPEAR_GROW_S = 0.5
APPEAR_FLOOR = 1e-3  # a kinövés első kockáján (a Blender skálája nem lehet 0)


def appear_keys(piece: Piece, timeline) -> list[tuple[int, float]]:
    """(kocka, szint) kulcsok az `appear` darab kinövésére: a grow-ablak végének kockájától
    (ott válik láthatóvá, effects.build_structure) APPEAR_GROW_S-en át minden kockán; a
    `rise` darabnak és az idővonal előtt kész darabnak üres."""
    if piece.mode != "appear" or piece.grow[1] <= timeline.keys[0][1]:
        return []
    first = round(timeline.frame_at(piece.grow[1]))
    n = max(1, round(APPEAR_GROW_S * timeline.fps))
    return [(first + k, max(smoothstep(k / n), APPEAR_FLOOR)) for k in range(n + 1)]


def later_keys_after_appear(piece: Piece, timeline) -> list[tuple[int, float]]:
    """A later_keys, a kinövés kockáira eső kulcsok nélkül (a later_keys a grow végén már 1-et
    kulcsol, ez a kinövést egy kockára vágná vissza)."""
    keys = later_keys(piece, timeline)
    if not (grow := appear_keys(piece, timeline)):
        return keys
    lo, hi = grow[0][0], grow[-1][0]
    return [(f, v) for f, v in keys if not lo <= f <= hi]


def standing_until(piece: Piece) -> float:
    """Az év, amelytől a darab már nem látszik (a `later` végén GONE_LEVEL alá süllyed); ha áll
    marad (a rom is áll), végtelen."""
    if not piece.later or piece.later[-1][1] >= GONE_LEVEL:
        return math.inf
    gone = piece.later[-1][0]
    for y, v in reversed(piece.later):
        if v >= GONE_LEVEL:
            break
        gone = y
    return gone


STRUCTURE_FLAME_ID = 50_000_000  # a szerkezetek lángjainak (negatív) azonosítója ettől
STRUCTURE_FLAMES_PER_PIECE = 3  # a tető gerince mentén ennyi láng
STRUCTURE_FLAME_SIZE_M = 14.0  # a láng mérete (a nagy tetőn messziről is látsszon)
STRUCTURE_FLAME_SMOKE = 0.6  # a lángok ennyi része füstöl (a házakénál több: nagy tűz)
# az azonosító számjegyei: effektenként 10 000, ezen belül darabonként 100, tüzenként 10 (a láng
# sorszáma < 10); a határokon túl ütközne (Székesfehérvár k2 review P3) – a config.py a tüzek
# számát, a structure_flame_id a többit ellenőrzi
STRUCTURE_FLAME_MAX_PIECES = 100
STRUCTURE_MAX_FIRES = 10


def structure_flame_id(index: int, piece: int, fire: int, flame: int) -> int:
    """A szerkezet lángjának (negatív) azonosítója: az `index`-edik effekt `piece`-edik
    darabjának `fire`-adik tüzében a `flame`-edik láng; ütközésmentes, a határokon túl
    ValueError."""
    if not (0 <= piece < STRUCTURE_FLAME_MAX_PIECES and 0 <= fire < STRUCTURE_MAX_FIRES
            and 0 <= flame < 10 and index >= 0):
        raise ValueError(f"structure_flame_id: a(z) {index}. effekt {piece}. darabjának "
                         f"{fire}. tüze ({flame}. láng) túl van a határon (legfeljebb "
                         f"{STRUCTURE_FLAME_MAX_PIECES} darab, {STRUCTURE_MAX_FIRES} tűz, 10 láng)")
    return -(STRUCTURE_FLAME_ID + index * 10_000 + piece * 100 + fire * 10 + flame)


def structure_flames(index: int, pcs: list[Piece]) -> list[dict]:
    """A szerkezet égő darabjainak lángjai (Piece.burns): ál-épületek csak a lángokhoz (mint a
    front tüzei, war.war_fires), a darab gerince (a legmagasabb pontjai) mentén; a Blender
    build_burning-je és a tűz órája (ruins.burn_clock) a házakéval együtt kezeli őket."""
    out = []
    for n, piece in enumerate(pcs):
        if not piece.burns:
            continue
        top = piece.top()
        ridge = [v for v in piece.verts if v[2] >= top - 0.01]
        a, b = max(((p, q) for p in ridge for q in ridge),
                   key=lambda pq: math.dist(pq[0][:2], pq[1][:2]))
        for m, (burn_from, gone) in enumerate(piece.burns):
            for k in range(STRUCTURE_FLAMES_PER_PIECE):
                t = (k + 0.5) / STRUCTURE_FLAMES_PER_PIECE
                x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
                h = STRUCTURE_FLAME_SIZE_M / 2
                out.append({
                    "id": structure_flame_id(index, n, m, k),
                    "x": round(x, 1), "y": round(y, 1),
                    "footprint": [[x - h, y - h], [x + h, y - h], [x + h, y + h], [x - h, y + h]],
                    # a láng a ház magasságának 0,8-énél ül (effects.build_burning): a gerincen
                    "base_z": top - 4.0, "height": 5.0, "burn_from": burn_from,
                    "gone_from": gone, "burn_size": STRUCTURE_FLAME_SIZE_M,
                    "tongues": 4, "smoke_share": STRUCTURE_FLAME_SMOKE})
    return out


def structure_flames_of(timeline, grid, water: float) -> list[dict]:
    """Az idővonal minden szerkezetének lángjai (structure_flames; `grid`: a nagyított terep,
    amelyen a Blender a darabokat építi)."""
    return [f for i, e in enumerate(timeline.effects) if e.kind == "structure" and e.shape
            for f in structure_flames(i, pieces(e, grid.sample, water))]


def outline(effect) -> list[tuple[float, float]]:
    """A szerkezet alaprajza helyi méterben (scene: a ráépülő becsült évű házak ideje,
    `params.clear_until`): a bazilikáé a hosszával és szélességével, a többié a `line`."""
    params = effect.get("params") or {}
    if effect.get("shape") == "basilica":
        length, width = BASILICA_M
        h = math.radians(params.get("heading", 90.0))
        u = (math.sin(h), math.cos(h))
        c = (effect["x"], effect["y"])
        if params.get("choir"):
            return _rect(c, u, -length / 2, length / 2 - BASILICA_NAVE_M[0] / 2
                         + BASILICA_CHOIR_M[0], -width / 2, width / 2)
        return _rect(c, u, -length / 2, length / 2, -width / 2, width / 2)
    return [tuple(p) for p in (effect.get("paths") or [[]])[0]]


SHAPES = ("arch_bridge", "opera_shells", "landfill", "deck_arch", "palisade", "basilica")


def landfill_rings(effects: list[dict]) -> list[tuple[list[tuple[float, float]], float]]:
    """(körvonal helyi méterben, a feltöltés vége) a scene.json-ba kerülő effektekből: a vízmaszk
    és a ráépült házak éve (scene.build_document) ebből dolgozik."""
    return [([tuple(p) for p in e["paths"][0]], e["year"] + e.get("years", 0.0))
            for e in effects if e.get("kind") == "structure" and e.get("shape") == "landfill"
            and e.get("paths")]
