"""A kora újkori ostromsereg térképjelei a frontnyíl mellett (Szfv k16, #549; rendező: „töröknél
legyenek török csapatok és/vagy járművek, állatok, eszközök, amiket használtak a háborúban”).

Csak forrásolt elem (docs/kutatas-szekesfehervar-k16.md 1.3–1.4): gyalogos oszlop (janicsár) és
lovas oszlop (szpáhi) külön színnel, ostromágyú-sor földsánccal, sáncolt tábor sátrakkal,
szekérsor, és a mocsár betöltése rőzsével, náddal (fascina) ott, ahol a nyíl tengelye a mocsáron
fut. Teve nincs: a városra nincs rá forrás. A színek és a ruha [általános].

Az `army.params.troops` a megjelenő elemek listája (TROOP_KINDS; alapból üres: a tankos front és a
Sydney-kimenet nem változik). Az oszlopok a harckocsik pályáján (war.tank_pose: a nyíl két oldalán,
a páros helyeken a gyalogság, a páratlanokon a lovasság), a többi elem a nyíl tengelyéhez mért
helyen áll (axis_point), a nyíl ablakának elején nő ki, és a nyíllal együtt tűnik el. Minden alak
egyszerű, kevés lapú, térképjelszerűen nagyított háló (madártávlat, mint a tank: war.tank_parts).

A Blender (blender/scenekit/effects.build_troops) és a plan_check (event_checks.check_front_troops)
ugyanezekből a tiszta függvényekből számol."""

import math
from dataclasses import dataclass

from .hashing import unit_hash
from .timeline import Effect

TROOP_KINDS = ("infantry", "cavalry", "guns", "camp", "wagons", "fascines")
COLUMN_KINDS = ("infantry", "cavalry")  # a war.tank_pose pályáján haladók

# a részek színe (lineáris RGB; a Blender anyagai). A janicsár kék kabátban, fehér süvegben
# (börk), a szpáhi vörösben, fehér turbánnal, barna lovon [általános]; a sötét alaplap (mint a
# tanké, war.TANK_OUTLINE_M) a házaktól és a nyíltól választja el felülről
TROOP_RGBS = {
    "outline": (0.012, 0.012, 0.010), "coat": (0.020, 0.045, 0.200), "cap": (0.80, 0.78, 0.70),
    "horse": (0.140, 0.065, 0.025), "rider": (0.420, 0.030, 0.020),
    "carriage": (0.180, 0.100, 0.045), "barrel": (0.060, 0.050, 0.030),
    "wheel": (0.050, 0.030, 0.015), "earth": (0.240, 0.170, 0.090),
    "tent": (0.78, 0.74, 0.62), "tent_red": (0.50, 0.050, 0.030),
    "canvas": (0.62, 0.56, 0.44), "fascine": (0.42, 0.33, 0.13),
}

# --- az oszlopok (a tankok helyén; war.tank_pose, war.tank_appear_frame) ---
# a gyalogos tömb: FILES × RANKS alak ALAK_M távolságra (25 × 20 m), a lovas: 3 × 3 ló (21 × 33 m);
# a madártávlatos képen (1543: ~1,2 px/m) egy alak 3–6 px, a tömb 25–40 px (TROOP_MIN_PX)
INF_FILES, INF_RANKS, INF_STEP_M = 5, 4, 5.0
CAV_FILES, CAV_RANKS, CAV_STEP_W_M, CAV_STEP_L_M = 3, 3, 7.0, 11.0
TROOP_OUTLINE_M = 2.0
TROOP_MIN_PX = 22.0  # a tömb vetített mérete 1080p-n legalább ennyi (mint a tanké, TANK_MIN_PX)


def troops_of(e: Effect) -> tuple[str, ...]:
    """A sereg megjelenő elemei (`army.params.troops`, TROOP_KINDS); alapból egy sem."""
    return tuple((e.params or {}).get("troops", ()))


def column_kind(k: int) -> str:
    """A k-adik oszlophely (war.tank_pose) fajtája: páros → gyalogság (a haladási iránytól
    jobbra), páratlan → lovasság (balra) – két oszlop, két szín."""
    return COLUMN_KINDS[k % 2]


def column_slots(e: Effect) -> list[int]:
    """Az oszlophelyek (war.TANK_COUNT-ból), amelyeken a sereg egy csapata halad; a vonuló
    menetoszlop (Szfv k17, citylapse.march) a tömbök helyett jön."""
    from .war import TANK_COUNT, army_kind

    if army_kind(e) == "column":
        return []
    kinds = troops_of(e)
    return [k for k in range(TANK_COUNT) if column_kind(k) in kinds]


def _box(cx: float, cy: float, z0: float, w: float, ln: float, h: float,
         top_scale: float = 1.0) -> tuple[list[tuple], list[tuple]]:
    """Téglatest (felfelé `top_scale`-lel szűkülő csonka gúla) a (cx, cy) közepű, `w` széles (x),
    `ln` hosszú (y) alapon, z0-tól h magasan."""
    a, b, ta, tb = w / 2, ln / 2, w / 2 * top_scale, ln / 2 * top_scale
    verts = [(cx - a, cy - b, z0), (cx + a, cy - b, z0), (cx + a, cy + b, z0), (cx - a, cy + b, z0),
             (cx - ta, cy - tb, z0 + h), (cx + ta, cy - tb, z0 + h), (cx + ta, cy + tb, z0 + h),
             (cx - ta, cy + tb, z0 + h)]
    faces = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return verts, faces


def _pyramid(cx: float, cy: float, z0: float, w: float, ln: float,
             h: float) -> tuple[list[tuple], list[tuple]]:
    """Négyoldalú gúla (sátortető) a (cx, cy) közepű alapon."""
    a, b = w / 2, ln / 2
    verts = [(cx - a, cy - b, z0), (cx + a, cy - b, z0), (cx + a, cy + b, z0), (cx - a, cy + b, z0),
             (cx, cy, z0 + h)]
    return verts, [(3, 2, 1, 0), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)]


def _merge(parts: dict[str, list]) -> list[tuple[str, list[tuple], list[tuple]]]:
    """{rész: [(csúcsok, lapok), …]} → [(rész, csúcsok, lapok)] (egy háló részenként)."""
    out = []
    for name, pieces in parts.items():
        verts, faces = [], []
        for v, f in pieces:
            base = len(verts)
            verts += v
            faces += [tuple(base + i for i in face) for face in f]
        out.append((name, verts, faces))
    return out


def unit_size(kind: str) -> tuple[float, float, float]:
    """A csapat (tömb) befoglaló mérete: szélesség (x), hossz (+Y, a haladás iránya), magasság."""
    if kind == "infantry":
        return INF_FILES * INF_STEP_M, INF_RANKS * INF_STEP_M, 7.6
    return CAV_FILES * CAV_STEP_W_M, CAV_RANKS * CAV_STEP_L_M, 9.4


def unit_parts(kind: str) -> list[tuple[str, list[tuple], list[tuple]]]:
    """A csapat hálója részenként (rész, csúcsok, lapok) a modell koordinátáiban: +Y a haladás
    iránya, az alja z = 0, a közepe az origó (mint a war.tank_parts). Gyalogság: kék test, fehér
    süveg; lovasság: barna ló (test, nyak és fej, két lábpár), vörös lovas, fehér turbán."""
    w, ln, _h = unit_size(kind)
    plate = [_box(0.0, 0.0, 0.0, w + 2 * TROOP_OUTLINE_M, ln + 2 * TROOP_OUTLINE_M, 0.15)]
    if kind == "infantry":
        coat, cap = [], []
        for i in range(INF_FILES):
            for j in range(INF_RANKS):
                x = (i - (INF_FILES - 1) / 2) * INF_STEP_M
                y = (j - (INF_RANKS - 1) / 2) * INF_STEP_M
                coat.append(_box(x, y, 0.15, 2.6, 2.0, 5.0, 0.8))
                cap.append(_box(x, y - 0.3, 5.15, 1.7, 1.7, 2.45, 0.55))
        return _merge({"outline": plate, "coat": coat, "cap": cap})
    horse, rider, cap = [], [], []
    for i in range(CAV_FILES):
        for j in range(CAV_RANKS):
            x = (i - (CAV_FILES - 1) / 2) * CAV_STEP_W_M
            y = (j - (CAV_RANKS - 1) / 2) * CAV_STEP_L_M
            horse += [_box(x, y + 2.3, 0.15, 1.6, 1.2, 2.5), _box(x, y - 2.3, 0.15, 1.6, 1.2, 2.5),
                      _box(x, y, 2.6, 2.3, 6.6, 2.6), _box(x, y + 3.9, 4.2, 1.3, 2.2, 2.6, 0.8)]
            rider.append(_box(x, y - 0.6, 5.2, 2.0, 1.8, 3.0, 0.8))
            cap.append(_box(x, y - 0.6, 8.2, 1.6, 1.6, 1.2, 0.7))
    return _merge({"outline": plate, "horse": horse, "rider": rider, "cap": cap})


def unit_footprint(pose, kind: str) -> list[tuple[float, float]]:
    """A csapat talpának négy sarka a térképen (pose: war.TankPose)."""
    return pose_footprint(pose, *unit_size(kind)[:2])


def pose_footprint(pose, w: float, ln: float) -> list[tuple[float, float]]:
    """A `w` széles, `ln` hosszú talp négy sarka a póz helyén és irányában."""
    fx, fy = -math.sin(pose.rot_z), math.cos(pose.rot_z)  # a modell +Y tengelye
    return [(pose.x + fx * a - fy * b, pose.y + fy * a + fx * b)
            for a, b in ((-ln / 2, -w / 2), (ln / 2, -w / 2), (ln / 2, w / 2), (-ln / 2, w / 2))]


def unit_z(grid, pose, e: Effect, kind: str) -> float:
    """A csapat aljának magassága: mint a tanké (war.tank_z) – a pálya legmagasabb terepe fölött
    war.TANK_ROOF_CLEAR_M-rel (a házak ne szúrják át, k23 #233), a saját talpa alatti terepnél
    nem lejjebb."""
    return clear_z(grid, pose, unit_footprint(pose, kind), e)


def clear_z(grid, pose, footprint: list[tuple[float, float]], e: Effect) -> float:
    from .war import TANK_LIFT_M, TANK_ROOF_CLEAR_M, path_top_z

    ground = max(grid.sample(x, y) for x, y in [(pose.x, pose.y), *footprint])
    return max(path_top_z(e, grid) + TANK_ROOF_CLEAR_M, ground + TANK_LIFT_M)


# --- az álló elemek: ágyúsor, tábor, szekérsor, fascinák ---
# a helyük a nyíl tengelyéhez mérve (axis_point: `along` a kiindulóponttól a cél felé, `side` a
# haladási iránytól balra pozitív), a 1543-as képen (1600 m, ~1,2 px/m) mérve. Az ágyúk két
# ütegben a kiindulópont mögött, az oszlopok sávján (war.TANK_SIDE_M ± a tömb fele) kívül, előttük
# földsánc; a tábor a nyíl elejének jobb oldalán, az oszlopok és az ágyúk sávján kívül (a mögötte
# lévő hely a fejezetképen a képen kívül esett: a nyíl a kép szélén indul); a szekérsor a tábor
# külső oldala mentén. Az `army.camp` pontja a tábor közepét (és vele a szekérsort) felülírja
GUN_ALONG_M = -70.0
GUN_SIDES_M = (125.0, 160.0, 195.0)  # mindkét oldalon: 6 ágyú
GUN_BANK_M = (16.0, 110.0, 7.0, 3.0)  # a sánc: a lövegek előtt ennyivel; hossz, szélesség, magasság
CAMP_ALONG_M, CAMP_SIDE_M = 40.0, -260.0
CAMP_SIZE_M = (130.0, 130.0)  # keresztben (oldalirány) és hosszában
CAMP_GRID = (4, 4)  # sátorhelyek (keresztben × hosszában), hash-eltolással
TENT_M = (10.0, 10.0, 2.6, 4.6)  # pavilonsátor: szélesség, hossz, fal, a tető csúcsa a fal fölött
CAMP_BANK_M = (6.0, 2.5)  # a tábor sánca: szélesség, magasság (elöl kapu)
WAGONS, WAGON_STEP_M = 8, 18.0
WAGON_M = (6.0, 11.0, 4.6)  # ponyvás (ökrös) szekér, térképjelként nagyítva
WAGON_OUT_M = 30.0  # a szekérsor a tábor külső széle (a sánc) mögött ennyivel
# a mocsár betöltése (1543: „faággal, rőzsével töltötték be napokig”, Bránya 2022; 1601: 50 000
# nádköteg): a tengely mentén FASCINE_STEP_M-enként, a nyíl szárának két oldalán (a szár széle
# után FASCINE_GAP_M-rel) FASCINE_ROWS-FASCINE_ROWS köteg, ahol a pont a mocsárban van; a köteg a
# nyíl hegyének elhaladásakor kerül le (az előrenyomulás útja)
FASCINE_STEP_M, FASCINE_ROWS, FASCINE_ROW_M, FASCINE_GAP_M = 6.0, 4, 9.0, 4.0
FASCINE_M = (9.0, 3.2)  # a köteg hossza (keresztben fekszik) és átmérője
ITEM_CLEAR_M = 6.0  # az álló elem széle és a legközelebbi ház alaprajza között legalább ennyi
ITEM_RISE_S = 0.6  # egy elem ennyi alatt nő ki
ITEM_SPREAD_S = 1.6  # az első és az utolsó álló elem kinövése között (tábor, ágyúk, szekerek)
FASCINE_RISE_S = 0.3


@dataclass(frozen=True)
class Item:
    kind: str  # gun | bank | tent | wagon | fascine
    x: float
    y: float
    heading: float  # a modell +Y tengelyének iránya (a Blender Z körüli elforgatása)
    rise: tuple[float, float]  # a kinövés kockái
    variant: int = 0  # a sátor színe (0 fehér, 1 vörös) / a sánc darabjának hossza (m)


def axis_point(e: Effect, along: float, side: float) -> tuple[float, float]:
    """A nyíl tengelyéhez mért pont a térképen (war.tank_pose jelölésével)."""
    from .war import column_axis

    sx, sy, ux, uy, _shaft = column_axis(e)
    return sx + ux * along - uy * side, sy + uy * along + ux * side


def heading_of(e: Effect) -> float:
    """A nyíl iránya a modell +Y tengelyének elforgatásaként (mint a TankPose.rot_z)."""
    from .war import column_axis

    _sx, _sy, ux, uy, _shaft = column_axis(e)
    return math.atan2(-ux, uy)


def standing_houses(buildings: list[dict], year: float):
    """Az évben álló házak alaprajzai rácsba gyűjtve: clear(x, y, r) igaz, ha egy ház alaprajzának
    befoglaló körén kívül van az r sugarú kör (ITEM_CLEAR_M ráhagyással) – a tábor és az ágyúk ne
    álljanak házban."""
    from .geo import centroid

    cell = 60.0
    grid: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    for b in buildings:
        gone, back = b.get("gone_from", math.inf), b.get("rebuild", math.inf)
        if b["year"] >= year or gone <= year < back:
            continue
        pts = [tuple(p) for p in b["footprint"]]
        cx, cy = centroid(pts)
        r = max(math.dist((cx, cy), p) for p in pts)
        grid.setdefault((int(cx // cell), int(cy // cell)), []).append((cx, cy, r))

    def clear(x: float, y: float, r: float) -> bool:
        reach = r + ITEM_CLEAR_M
        span = int(reach // cell) + 2
        i, j = int(x // cell), int(y // cell)
        for a in range(i - span, i + span + 1):
            for b in range(j - span, j + span + 1):
                for cx, cy, hr in grid.get((a, b), ()):
                    if math.dist((x, y), (cx, cy)) < hr + reach:
                        return False
        return True

    return clear


def ground_state(timeline, grid, water_level: float, exaggeration: float, year: float):
    """state(x, y) → "water" (a vízszint alatt), "marsh" (a mocsár felső éle alatt: marsh_relief,
    island_top, mint a plan_check _marsh_points-a, a házak száraz pereme nélkül) vagy "dry"."""
    from .marsh import island_extra, island_top, marsh_effects, marsh_relief, marsh_state

    k = exaggeration or 1.0
    tests = []
    for e in marsh_effects(timeline):
        top, amount = marsh_state(e, year, water_level)
        if amount > 0:
            tests.append((e, marsh_relief(grid, water_level, e, k), top,
                          island_extra(e, year)))

    def state(x: float, y: float) -> str:
        if grid.sample(x, y) <= water_level:
            return "water"
        for e, rel, top, extra in tests:
            if math.hypot(x - e.x, y - e.y) > e.radius:
                continue
            h = rel.sample(x, y)
            if h is not None and water_level < h < island_top(e, top, extra, x, y):
                return "marsh"
        return "dry"

    return state


def camp_centres(e: Effect) -> list[tuple[float, float]]:
    """A tábor(ok) közepe: az `army.camp` pontjai, alapból a nyíl tengelyéhez mért hely."""
    return [tuple(p) for p in e.camp] if e.camp else [axis_point(e, CAMP_ALONG_M, CAMP_SIDE_M)]


def _rise(start: float, share: float, timeline) -> tuple[float, float]:
    a = start + ITEM_SPREAD_S * timeline.fps * share
    return a, a + ITEM_RISE_S * timeline.fps


def siege_items(e: Effect, timeline, state, clear) -> list[Item]:
    """Az álló elemek (troops_of szerint) helye, iránya és kinövése: `state(x, y)` a talaj
    (ground_state), `clear(x, y, r)` a házak (standing_houses). Az ágyú, a sátor és a szekér csak
    száraz, háztól szabad helyen áll (különben elmarad), a fascina csak a mocsárban, a nyíl
    tengelyén a kiindulóponttól a hegyéig."""
    from .war import arrow_tip_frame, column_axis, column_frames, head_len, shaft_width

    kinds = troops_of(e)
    start = column_frames(e, timeline)[0]
    head = heading_of(e)
    out: list[Item] = []

    def dry(x, y, r):
        return state(x, y) == "dry" and clear(x, y, r)

    if "camp" in kinds:
        cw, cl = CAMP_SIZE_M
        centres = camp_centres(e)
        nx, ny = CAMP_GRID
        n = 0
        for c, (cx, cy) in enumerate(centres):
            # a közepéhez mért helyi tengelyek: a nyíl iránya (along) és rá merőleges (side)
            ux, uy = -math.sin(head), math.cos(head)
            for i in range(nx):
                for j in range(ny):
                    key = f"{c}/{i}/{j}"
                    s = (i + 0.5) / nx - 0.5 + 0.35 * (unit_hash("camp-s", key) - 0.5) / nx
                    a = (j + 0.5) / ny - 0.5 + 0.35 * (unit_hash("camp-a", key) - 0.5) / ny
                    x, y = cx + ux * a * cl - uy * s * cw, cy + uy * a * cl + ux * s * cw
                    if not dry(x, y, math.hypot(*TENT_M[:2]) / 2):
                        continue
                    share = 0.4 * n / max(nx * ny * len(centres) - 1, 1)
                    out.append(Item("tent", x, y, head + math.pi / 2 * (n % 2),
                                    _rise(start, share, timeline),
                                    int(unit_hash("camp-c", key) < 0.3)))
                    n += 1
            # a sánc: négy oldal, elöl (a nyíl felé) kapuval; a darab a hosszát viszi (variant)
            bw, _bh = CAMP_BANK_M
            for (pa, ps), length, turn in (((cl / 2, -cw / 4 - 10), cw / 2 - 20, True),
                                           ((cl / 2, cw / 4 + 10), cw / 2 - 20, True),
                                           ((-cl / 2, 0.0), cw, True),
                                           ((0.0, cw / 2), cl, False),
                                           ((0.0, -cw / 2), cl, False)):
                x, y = cx + ux * pa - uy * ps, cy + uy * pa + ux * ps
                out.append(Item("bank", x, y, head + (math.pi / 2 if turn else 0.0),
                                _rise(start, 0.0, timeline), round(length + bw)))
    if "guns" in kinds:
        bank_a, bank_l, _bw, _bh = GUN_BANK_M
        for sign in (1.0, -1.0):
            for n, side in enumerate(GUN_SIDES_M):
                x, y = axis_point(e, GUN_ALONG_M, sign * side)
                if dry(x, y, 7.0):
                    out.append(Item("gun", x, y, head, _rise(start, 0.45 + 0.1 * n, timeline)))
            x, y = axis_point(e, GUN_ALONG_M + bank_a, sign * GUN_SIDES_M[1])
            out.append(Item("bank", x, y, head + math.pi / 2, _rise(start, 0.4, timeline),
                            round(bank_l)))
    if "wagons" in kinds:
        sx, sy, ux, uy, _shaft = column_axis(e)
        cx, cy = camp_centres(e)[0]
        side = -(cx - sx) * uy + (cy - sy) * ux
        out_s = math.copysign(CAMP_SIZE_M[0] / 2 + WAGON_OUT_M, side or 1.0)
        for n in range(WAGONS):
            a = CAMP_SIZE_M[1] / 2 - WAGON_STEP_M * n  # a tábor elejétől hátrafelé
            x, y = cx + ux * a - uy * out_s, cy + uy * a + ux * out_s
            if dry(x, y, math.hypot(*WAGON_M[:2]) / 2):
                out.append(Item("wagon", x, y, head,
                                _rise(start, 0.7 + 0.3 * n / max(WAGONS - 1, 1), timeline)))
    if "fascines" in kinds:
        _sx, _sy, _ux, _uy, shaft = column_axis(e)
        tip = shaft + head_len(e)
        along = 0.0
        while along <= tip:
            passed = arrow_tip_frame(e, timeline, along)
            for r in range(2 * FASCINE_ROWS):
                side = ((shaft_width(e) / 2 + FASCINE_GAP_M + FASCINE_M[0] / 2
                         + FASCINE_ROW_M * (r // 2)) * (1 if r % 2 else -1))
                x, y = axis_point(e, along, side)
                if passed is not None and state(x, y) == "marsh":
                    out.append(Item("fascine", x, y, head + math.pi / 2,
                                    (passed, passed + FASCINE_RISE_S * timeline.fps)))
            along += FASCINE_STEP_M
    return out


def item_parts(kind: str, variant: int = 0) -> list[tuple[str, list[tuple], list[tuple]]]:
    """Az álló elem hálója részenként, a modell koordinátáiban (+Y az elem hossztengelye, az alja
    z = 0, a közepe az origó): ágyú (lafetta, cső, két kerék), sánc (`variant` m hosszú földhát),
    sátor (fal és gúlatető), szekér (szekrény, ponyva, kerekek), fascina (fekvő köteg)."""
    if kind == "gun":
        return _merge({"carriage": [_box(0, -1.0, 0.0, 4.0, 8.0, 2.2, 0.9)],
                       "barrel": [_box(0, 2.0, 2.0, 2.0, 13.0, 1.8, 0.85)],
                       "wheel": [_box(-2.6, 1.2, 0.0, 1.0, 4.0, 4.0),
                                 _box(2.6, 1.2, 0.0, 1.0, 4.0, 4.0)]})
    if kind == "bank":
        bw, bh = CAMP_BANK_M
        return _merge({"earth": [_box(0, 0, 0.0, bw, float(variant), bh, 0.45)]})
    if kind == "tent":
        w, ln, wall, roof = TENT_M
        colour = "tent_red" if variant else "tent"
        return _merge({"tent": [_box(0, 0, 0.0, w, ln, wall)],
                       colour: [_pyramid(0, 0, wall, w + 1.2, ln + 1.2, roof)]})
    if kind == "wagon":
        w, ln, h = WAGON_M
        return _merge({"carriage": [_box(0, 0, 1.4, w, ln, 1.4)],
                       "canvas": [_box(0, -0.5, 2.8, w * 0.95, ln * 0.75, h - 2.8, 0.7)],
                       "wheel": [_box(s * (w / 2 + 0.4), a * ln * 0.3, 0.0, 0.8, 2.6, 2.6)
                                 for s in (-1, 1) for a in (-1, 1)]})
    if kind == "fascine":
        length, d = FASCINE_M
        return _merge({"fascine": [_box(0, 0, 0.0, d, length, d * 0.8, 0.7)]})
    raise ValueError(f"ismeretlen ostromelem: {kind}")


ITEM_KINDS = ("gun", "bank", "tent", "wagon", "fascine")
ITEM_LIFT_M = 0.2  # az álló elem alja a talpa alatti legmagasabb terep fölött


def item_z(grid, item: Item) -> float:
    """Az álló elem aljának magassága: a közepe és a talpa sarkai alatti legmagasabb terep fölött
    ITEM_LIFT_M-rel (a lejtőn se süllyedjen a földbe)."""
    verts = [v for _n, vs, _f in item_parts(item.kind, item.variant) for v in vs if v[2] == 0.0]
    c, s = math.cos(item.heading), math.sin(item.heading)
    pts = [(item.x + c * x - s * y, item.y + s * x + c * y) for x, y, _z in verts]
    return max(grid.sample(x, y) for x, y in [(item.x, item.y), *pts]) + ITEM_LIFT_M
