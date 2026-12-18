"""A fejezet eseményének tárgya a képen: a súlypont a kép belső részén, a nyílfej távol a HUD-tól.

Városfüggetlen mérés, közös a plan_check-nek („a téma a kép belső részén”, „a nyílfej távol a
HUD-tól”) és a fejezetkép-optimalizálónak (citylapse.shot_search.Engine.quick). A szabályok
indoka és a mért esetek: wiki/decisions/2026-11-19-szekesfehervar-k4.md.

- **A tárgy pontjai** (`event_subject`): a front (army) nyilának csúcsai és a mentén égő házak
  lángjai (war.war_fires), a nyílfej külön; a tűz a saját körében (`radius`) az ablakában leégő
  házak (a front tüzei nélkül), ha nincs ilyen, a kör közepe és négy pontja a fél sugáron; az
  árvíz a köre. A súlypont a pontok képi helyének átlaga – frontnál a nyíl csúcsai a pontok
  többsége, így a súlypont gyakorlatilag a nyíl közepe.
- **Belső részek:** a súlypont a kép középső SUBJECT_BOX részében (k5 #475: 40%, a 60%-os doboz
  szélén, x = 0,21-en még átment a k4-es 1843-as tűz, amelynek gócai x 0,07–0,36 között égtek,
  a kép jobb 60%-a sötét volt), a nyílfej minden csúcsa a
  belső HEAD_BOX részében, és a nyílfej legalább HEAD_HUD_MARGIN-nyira (a képszélesség
  arányában) a HUD dobozaitól. A HUD-távolság a vetített nyílfej-sokszög és a doboz téglalapjának
  pontos távolsága (`poly_box_gap`: metszésnél vagy tartalmazásnál 0).
- **A címsáv alatt** (k7 #494): amíg a fejezetcím látszik, a tárgy minden pontja (tűznél az épp
  égő lángok csúcsa, `flame_tip`), amely a cím vagy az alcím szövegdobozának szélességébe esik,
  legalább SUBJECT_TITLE_GAP-pel (a képmagasság arányában) a doboz alatt.
"""

import math

SUBJECT_BOX = 0.4  # a tárgy súlypontja a kép középső ekkora részében (x, y: 0,3..0,7; k5 #475)
HEAD_BOX = 0.8  # a nyílfej minden csúcsa a kép belső ekkora részében (0,1..0,9)
HEAD_HUD_MARGIN = 0.05  # a nyílfej és a HUD dobozai között legalább ennyi (képszélesség)
SUBJECT_EVENTS = ("army", "fire", "flood")
# a nyíl kockánkénti ellenőrzéseinek (a fej a belső részen, a HUD-távolság, a frontnyíl
# gombsor- és fejméret-ellenőrzése) közös lépésköze, kockában
ARROW_SAMPLE_FRAMES = 3
# k7 (#494): a tárgy teteje legalább ennyivel (a képmagasság arányában) a cím és az alcím doboza
# alatt, amíg a cím látszik. A cím utáni lobbanást nem méri: az 1327-es tűz a cím vége után 3
# kockával már a sávba ér, és egyetlen póz sem javítja
# (wiki/decisions/2026-11-20-szekesfehervar-k7.md)
SUBJECT_TITLE_GAP = 0.05
# a ház lángja (blender/scenekit/effects.build_burning, közös képlet): a pont a ház magasságának
# FLAME_BASE-szeresén, a kúp szélessége a méret FLAME_WIDTH-szerese, a fél magassága ennek
# FLAME_DEPTH-szerese, a lobogás legfeljebb FLAME_FLICKER_MAX-szoros
FLAME_BASE = 0.8
FLAME_WIDTH = 0.32
FLAME_DEPTH = 1.9
FLAME_FLICKER_MAX = 1.1


def house_flame_size(b: dict) -> float:
    """A ház lángjának mérete (m): a `burn_size`, különben az alaprajz nagyobbik kiterjedésének
    0,45-szöröse 3 és 12 m között."""
    ring = b["footprint"]
    span = max(max(p[0] for p in ring) - min(p[0] for p in ring),
               max(p[1] for p in ring) - min(p[1] for p in ring))
    return b.get("burn_size", min(max(span * 0.45, 3.0), 12.0))


def flame_point(b: dict) -> tuple[float, float, float]:
    """A ház lángjának talppontja (az alaprajz csúcsainak átlaga, a ház FLAME_BASE magasságán)."""
    ring = b["footprint"]
    return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring),
            b["base_z"] + b["height"] * FLAME_BASE)


def flame_tip(b: dict) -> tuple[float, float, float]:
    """A ház legmagasabb lángcsúcsa (a teljes erejű, legjobban kinyúló lángnyelv)."""
    x, y, z = flame_point(b)
    return x, y, z + house_flame_size(b) * FLAME_WIDTH * FLAME_DEPTH * FLAME_FLICKER_MAX


# a lángnyelvek vízszintes eltolása a méret arányában (effects.build_burning `spread`), és a
# burok irányainak száma (k8 #501: a nyelv fázisa házanként véletlen, bármerre állhat)
FLAME_SPREAD = 0.35
FLAME_ENVELOPE_DIRS = 8


def flame_envelope(b: dict) -> list[tuple[float, float, float]]:
    """A ház lángjának konzervatív burka (k8 #501, Codex k7: a középvonal csúcsa nem elég): a
    nyelvek csúcsai a FLAME_SPREAD-nyi eltolás körén, teljes erővel és a legnagyobb lobogással,
    és a kúpok talpának pereme (eltolás + kúpsugár) a talp magasságán, FLAME_ENVELOPE_DIRS
    irányban. A kúp (effects.build_burning) a nyelv pontja körül ±fél magasságú."""
    x, y, z = flame_point(b)
    size = house_flame_size(b)
    width = size * FLAME_WIDTH
    half = width * FLAME_DEPTH * FLAME_FLICKER_MAX
    out = []
    for k in range(FLAME_ENVELOPE_DIRS):
        a = 2 * math.pi * k / FLAME_ENVELOPE_DIRS
        c, s = math.cos(a), math.sin(a)
        r = size * FLAME_SPREAD
        out.append((x + r * c, y + r * s, z + half))
        out.append((x + (r + width) * c, y + (r + width) * s, z - half))
    return out


def flame_alive(b: dict, year: float) -> bool:
    """Ég-e a ház lángja az évben (a gyulladástól az összedőlés utáni FLAME_TAIL-nyi
    elhalásig, mint az effects.build_burning `flame`-je)."""
    from .timeline import FLAME_TAIL

    a, g = b["burn_from"], b["gone_from"]
    return a <= year <= g + FLAME_TAIL * (g - a)


def box_bounds(share: float) -> tuple[float, float]:
    """A kép középső `share` részének határai (0..1, mindkét tengelyen)."""
    m = (1.0 - share) / 2
    return m, 1.0 - m


def inside_box(q, share: float) -> bool:
    """A képpont (0..1) a középső `share` részben van-e (None: a kamera mögött – nincs)."""
    lo, hi = box_bounds(share)
    return q is not None and lo <= q[0] <= hi and lo <= q[1] <= hi


def screen_centroid(qs: list) -> tuple[float, float] | None:
    """A képpontok átlaga (a kamera mögötti pontok nélkül; ha egy sincs, None)."""
    got = [q for q in qs if q is not None]
    if not got:
        return None
    return sum(q[0] for q in got) / len(got), sum(q[1] for q in got) / len(got)


def burning_houses(timeline, e, buildings: list[dict]) -> list[dict]:
    """A tűz saját házai: a körében (`radius`, az alaprajz súlypontja szerint – a ruins.fire_ruins
    is így választ) az ablakában leégők (`burn_from` a tűz órájának évei között), a front tüzében
    lerombolt házak nélkül (ruins.fire_ruined: `ruin_cause` „war”). Egy másik, egyidejű tűz vagy
    front házai így nem húzzák el a súlypontot."""
    from .geo import centroid
    from .ruins import fire_ruined
    from .timeline import fire_clock_span

    y_s, y_e = fire_clock_span(timeline, e)[2:]
    return [b for b in buildings if fire_ruined(b)
            and y_s - 1e-6 <= b["burn_from"] <= y_e + 1e-6
            and math.dist(centroid([tuple(p) for p in b["footprint"]]), (e.x, e.y)) <= e.radius]


def event_subject(index: int, e, timeline, grid, buildings: list[dict]) -> dict:
    """Az esemény (army, fire, flood) tárgya: `points` (3D pontok a képen tartáshoz és a
    súlyponthoz), `head` (a kész nyílfej csúcsai, csak frontnál; különben None)."""
    from .geo import centroid
    from .war import arrow_shape, arrow_z, war_fires

    g = grid.sample
    if e.kind == "army" and e.from_x is not None:
        polys = arrow_shape(e)
        z = arrow_z(e, grid)
        pts = [(x, y, z) for poly in polys for x, y in poly]
        pts += [(f["x"], f["y"], f["base_z"] + f["height"])
                for f in war_fires(index, e, timeline, buildings)]
        return {"points": pts, "head": [(x, y, z) for x, y in polys[-1]]}
    if e.kind == "fire" and (burnt := burning_houses(timeline, e, buildings)):
        pts = []
        for b in burnt:
            cx, cy = centroid([tuple(p) for p in b["footprint"]])
            pts.append((cx, cy, b["base_z"] + b["height"]))
        return {"points": pts, "head": None}
    r = 0.5 * e.radius
    ring = [(e.x + r * math.cos(a), e.y + r * math.sin(a))
            for a in (k * math.pi / 2 for k in range(4))]
    return {"points": [(x, y, g(x, y)) for x, y in [(e.x, e.y), *ring]], "head": None}


def hud_plane(qs: list, frame_half: tuple[float, float]) -> list[tuple[float, float]]:
    """A képpontok (0..1, y lefelé) a HUD 1 m-es síkján (a kép közepe 0,0, y felfelé; a
    blender_contract.Layout `frame_half`-jával); a kamera mögötti pontok nélkül."""
    hw, hh = frame_half
    return [((q[0] - 0.5) * 2 * hw, (0.5 - q[1]) * 2 * hh) for q in qs if q is not None]


def _segment_gap(p, q, a, b) -> float:
    """Két szakasz (p–q, a–b) távolsága a síkon (metszésnél 0)."""
    def cross(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])

    d1, d2, d3, d4 = cross(a, b, p), cross(a, b, q), cross(p, q, a), cross(p, q, b)
    if ((d1 > 0) != (d2 > 0) and d1 != 0 and d2 != 0
            and (d3 > 0) != (d4 > 0) and d3 != 0 and d4 != 0):
        return 0.0

    def point_seg(pt, s0, s1):
        dx, dy = s1[0] - s0[0], s1[1] - s0[1]
        n = dx * dx + dy * dy
        t = 0.0 if n == 0 else max(0.0, min(1.0, ((pt[0] - s0[0]) * dx + (pt[1] - s0[1]) * dy) / n))
        return math.hypot(pt[0] - s0[0] - t * dx, pt[1] - s0[1] - t * dy)

    return min(point_seg(p, a, b), point_seg(q, a, b), point_seg(a, p, q), point_seg(b, p, q))


def _inside_poly(pt, poly) -> bool:
    """A pont a (nem feltétlenül konvex) sokszög belsejében van-e (páros–páratlan szabály)."""
    x, y, inside = pt[0], pt[1], False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1], strict=True):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def poly_box_gap(poly: list[tuple[float, float]], box: tuple[float, float, float, float]
                 ) -> float:
    """A kitöltött sokszög és a téglalap (x0, y0, x1, y1) pontos távolsága a síkon: 0, ha
    metszik egymást, vagy az egyik tartalmazza a másikat; különben az élek legkisebb távolsága."""
    x0, y0, x1, y1 = box
    rect = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in poly):
        return 0.0
    if _inside_poly(rect[0], poly):
        return 0.0
    return min(_segment_gap(p, q, a, b)
               for p, q in zip(poly, poly[1:] + poly[:1], strict=True)
               for a, b in zip(rect, rect[1:] + rect[:1], strict=True))


def head_hud_gap(head_q: list, boxes: dict, frame_half: tuple[float, float]
                 ) -> tuple[float, str | None] | None:
    """A vetített nyílfej (a csúcsai képpontként, 0..1) és a HUD dobozainak (név → doboz a HUD
    síkján, plan_check.hud_boxes) legkisebb távolsága a képszélesség arányában, és a legközelebbi
    doboz neve; None, ha a fej egy csúcsa a kamera mögött van (nem mérhető). A perspektív vetítés
    egyenest egyenesbe visz, így a csúcsok vetülete pontosan a vetített sokszög."""
    if not head_q or any(q is None for q in head_q):
        return None
    plane = hud_plane(head_q, frame_half)
    best = (math.inf, None)
    for name, box in boxes.items():
        gap = poly_box_gap(plane, box) / (2 * frame_half[0])
        if gap < best[0]:
            best = (gap, name)
    return best


def dense_outline(poly: list[tuple[float, float]], steps: int = 8) -> list[tuple[float, float]]:
    """A sokszög körvonala sűrítve (egy képi tartomány, pl. a TikTok-gombsor sarkát az él közepe
    is érje)."""
    return [(x0 + (x1 - x0) * t / steps, y0 + (y1 - y0) * t / steps)
            for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1], strict=True)
            for t in range(steps)]
