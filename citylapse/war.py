"""A front (`army` effekt) képi megfelelője: a frontnyíl állandói, alakja és ütemezése, a kép
deszaturálása a front idejére (kritika-1: „a front alatt semmi nem történik a képen”), a
harckocsioszlop alakja és mozgása, és a front mentén égő házak. A becsapódások (láng, füst) a 8.
körben kimaradtak; k19 (#159, a tulajdonos: „nekem hiányzik a tűz a frontnál, jöjjön vissza,
csak sűrű füst nélkül”): néhány gócban égő ház a nyíl mentén, füst nélkül (`war_fires`).

A Blender (blender/scenekit/effects.build_front_arrow, build_tanks; blender/build_scene) és a
render előtti ellenőrzés (citylapse.plan_check) ugyanezekből a tiszta függvényekből számol."""

import math
from dataclasses import dataclass

from .osm import signed_area
from .timeline import Effect, fire_clock_year

# a térképes hadmozdulat-nyíl (blender/scenekit/effects.build_front_arrow)
ARROW_RGB = (0.75, 0.003, 0.002)  # lineáris; tiszta vörös (a támadó), a szürkítés után is telített
# sűrűn: a fej és a szár ne váljon el; a fej 400 → 280 m (kritika-k8 P2-4: a kép negyede volt)
ARROW_WIDTH_M, ARROW_HEAD_M, ARROW_SEGMENTS = 60.0, 280.0, 48
# a fej (háromszög) szélessége a tövénél; TikTok-k4 (#297, kritika-tiktok-k3 P3-2): 1,1 → 0,8 –
# a 308 m-es fej a tengelytől 154 m-ig minden lángot letakart, amíg áthaladt, és a végén rajtuk állt
ARROW_HEAD_WIDTH_M = ARROW_HEAD_M * 0.8
ARROW_LIFT_M = 25.0  # a tetők fölött (kritika-ej1 P1-5)
# a front alatti szürkítés mélysége (scripts/compose.py); 0,5-nél a nyíl lazacszínű maradt
# (kritika-k8 P2-4, plan_check.check_front_arrow)
WAR_DESAT_DEPTH = 0.35
ARROW_DRAW = 0.45  # az effekt idejének ennyi része alatt rajzolódik ki a nyíl


def is_front(timeline, e: Effect) -> bool:
    """Frontnyíl-e az effekt: kiindulóponttal megadott sereg az idővonal évein belül."""
    return (e.kind == "army" and e.from_x is not None
            and timeline.keys[0][1] <= e.year <= timeline.keys[-1][1])


def army_kind(e: Effect) -> str | None:
    """A sereg fajtája: "tanks" (alapból: a 20. századi front harckocsikkal), "column" (vonuló
    menetoszlop, `params.column`; Szfv k17, #573, citylapse.march), "troops" (`params.tanks:
    false`: a harckocsi előtti korok csapatai, k3, #437); más effektnél None."""
    if e.kind != "army":
        return None
    params = e.params or {}
    if params.get("column") is not None:
        return "column"
    return "tanks" if params.get("tanks", True) is not False else "troops"


def has_tanks(e: Effect) -> bool:
    """A frontnyíl mellett harckocsik haladnak-e."""
    return army_kind(e) == "tanks"


def burns_houses(e: Effect) -> bool:
    """Gyújt-e házat az effekt: a tűzvész és a sereg – a vonuló menetoszlop nem, és romot sem
    hagy."""
    return e.kind == "fire" or army_kind(e) in ("tanks", "troops")


def armies(timeline) -> list[tuple[int, Effect]]:
    """A frontnyilak (az effekt sorszámával): a Blender (build_scene, effects) és a plan_check
    ugyanezt a szűrést használja (Fowler k19-2 #10)."""
    return [(i, e) for i, e in enumerate(timeline.effects) if is_front(timeline, e)]


def burning_fronts(timeline) -> list[tuple[int, Effect]]:
    """A házakat gyújtó frontok (burns_houses)."""
    return [(i, e) for i, e in armies(timeline) if burns_houses(e)]


def desaturation_expr(*, base: float, depth: float, windows: list[tuple[float, float]],
                      ramp: float = 1.0) -> str:
    """ffmpeg-kifejezés a telítettségre (eq=saturation=…:eval=frame): az ablakokban
    `depth`-tel kevesebb, `ramp` másodperces lágy átmenettel."""
    terms = "+".join(f"clip((t-{a})/{ramp},0,1)*clip(({b}-t)/{ramp},0,1)" for a, b in windows)
    return f"{base}-{depth}*({terms or '0'})"


def arrow_window(e: Effect, timeline) -> tuple[float, float]:
    """A frontnyíl látható ideje (kocka): az effekt ideje, de legfeljebb a fejezetcím végéig
    (a nyíl a címmel és a szürkítéssel együtt tűnik el, ne maradjon ott színesen)."""
    start, end = timeline.effect_frames(e)
    cap = next((c for c in timeline.captions if c.year == e.year), None)
    if cap is not None:
        end = min(end, timeline.caption_window(cap)[1])
    return start, end


ARROW_FADE_FRAMES = 18  # a nyíl és a tankok a végén elhalványulnak (6. kör: hirtelen tűntek el)


SHAFT_SCALE_RANGE = (0.3, 1.0)  # az army.params.shaft_scale tartománya (config._check_army)


def shaft_width(e: Effect) -> float:
    """A nyíl szárának szélessége (m): ARROW_WIDTH_M, az `army.params.shaft_scale`-lel szorozva
    (SHAFT_SCALE_RANGE; #463, wiki/features/esemenyeffektek.md). Csak a szár keskenyedik: a fej,
    a tüzek tengelytávja (FRONT_FIRE_AXIS_MIN_M) és a nyíl időzítése változatlan."""
    return ARROW_WIDTH_M * float((e.params or {}).get("shaft_scale", 1.0))


# Szfv k16 (#549, rendező: „nyilak szélessége azonos legyen”): a fej is méretezhető, hogy a
# különböző távolságú fejezetképeken a nyilak a képen egyformák legyenek (plan_check „a
# frontnyilak egyformák a képen”); a tüzek tengelytávja (FRONT_FIRE_AXIS_MIN_M) nem változik
HEAD_SCALE_RANGE = (0.3, 1.0)  # az army.params.head_scale tartománya (config._check_army)


def head_len(e: Effect) -> float:
    """A nyíl fejének hossza (m): ARROW_HEAD_M, az `army.params.head_scale`-lel szorozva."""
    return ARROW_HEAD_M * float((e.params or {}).get("head_scale", 1.0))


def head_width(e: Effect) -> float:
    """A nyíl fejének szélessége a tövénél (m): ARROW_HEAD_WIDTH_M a `head_scale`-lel."""
    return ARROW_HEAD_WIDTH_M * float((e.params or {}).get("head_scale", 1.0))


def arrow_shape(e: Effect) -> list[list[tuple[float, float]]]:
    """A nyíl sokszögei a térképen: a szár ARROW_SEGMENTS darabja (sorban rajzolódnak ki), az
    utolsó a fej háromszöge (a töve két sarka és a hegye) – Fowler k19-2 #5."""
    from .geo import arrow_polygons

    return arrow_polygons((e.from_x, e.from_y), (e.x, e.y), width=shaft_width(e),
                          head_len=head_len(e), head_width=head_width(e),
                          segments=ARROW_SEGMENTS)


def path_top_z(e: Effect, grid) -> float:
    """A front pályájának (a nyíl sokszögeinek) legmagasabb terepe: a nyíl és a tankok síkja
    ehhez képest (Fowler/Google k23 #10)."""
    return max(grid.sample(x, y) for poly in arrow_shape(e) for x, y in poly)


def arrow_z(e: Effect, grid) -> float:
    """A nyíl vízszintes síkjának magassága: a pálya legmagasabb pontja fölött ARROW_LIFT_M-rel
    (6. kör: a terepet követő szár és a fej perspektívában elvált)."""
    return path_top_z(e, grid) + ARROW_LIFT_M


def arrow_shape_at(e: Effect, timeline, frame: float) -> list[list[tuple[float, float]]]:
    """A nyíl a kockán látható része (a Blender kulcsai szerint): a szár addig kirajzolt
    darabjai és a fej, amelynek töve a kirajzolt szár végén halad; az ablakon kívül üres."""
    start, draw_end, _rest, end = column_frames(e, timeline)
    if not start <= frame < end:
        return []
    polys = arrow_shape(e)
    shaft, head = polys[:-1], polys[-1]
    seen = [p for k, p in enumerate(shaft)
            if frame >= start + (draw_end - start) * k / len(shaft)]
    _sx, _sy, ux, uy, length = column_axis(e)
    back = length - (arrow_tip_along(e, timeline, frame) - head_len(e))  # a fej még ennyit megy
    return seen + [[(x - ux * back, y - uy * back) for x, y in head]]


# --- a harckocsioszlop (blender/scenekit/effects.build_tanks; plan_check.check_front_tanks) ---
# a tulajdonos (k5): „annyi tank jöjjön, amennyi a valóságban volt”. A szentendrei szakaszon
# a 78. lövészhadosztály és a 10. gárda-lovashadosztály (Pomáz → Izbég, Clio 2019/1); a
# harckocsik számát forrás nem adja: becslés ~30 páncélos, két oszlopban
# (docs/szentendre-esemenyek-web.md)
TANK_COUNT = 30
TANK_SPACING_M = 95.0  # menet közben (kritika-k6 P2-16: 55 m-nél a két oszlop sávnak látszott)
TANK_FADE_IN = 10  # a tank ennyi kocka alatt úszik be
# k19 (#160, a tulajdonos: „fura, hogy ennyire picik a tankok, legyenek nagyobbak”): 18 → 40 m
# (a front 1,85–2,5 km-es felvételén ~14 px helyett ~30 px hosszú), a löveggel együtt
TANK_LENGTH_M = 40.0
# a T-34/85 arányai (8,15 m hosszú a löveggel, 3,0 m széles, 2,72 m magas a torony tetejéig)
TANK_WIDTH_M, TANK_HEIGHT_M = TANK_LENGTH_M * 3.0 / 8.15, TANK_LENGTH_M * 2.72 / 8.15
TANK_MIN_PX = 22.0  # a tank vetített mérete 1080p-n legalább ennyi (a 18 m-es 10–17 px volt)
# k19-2 (#160, a helyi állókép: a tankok „ablakok egy piros csíkon”): a tankok nem a lebegő nyíl
# sávjában, hanem a két oldalán, a földön haladnak. A nyíl a terep fölött 25–60 m-rel lebeg, és a
# front felvételén (55°-os rálátás) a képen ~40 m-rel a kamerától elfelé tolódik: a tengelytől
# 75 m-re a tank a nyíl mögött is látszik (plan_check.check_front_tanks: „takarja a nyíl”)
TANK_SIDE_M = 75.0
TANK_LIFT_M = 0.3  # a tank alja a terep fölött (a talpa alatti legmagasabb pontjától)
# k19 (#160, a tulajdonos: „fura, hogy mozognak egy darabig, aztán megállnak”): az oszlop a nyíl
# kiemelésének teljes ideje alatt halad, a végén lassulva (ease-out) áll meg. Az első sor a nyíl
# fejének töve mögött áll meg TANK_HEAD_GAP_M-rel (a fej háromszöge a szár mellé is kinyúlik, ne
# takarja), mögötte összezárkózva (TANK_REST_SPACING_M); indulás ugyanennyivel a nyíl töve mögül,
# így az oszlop a kirajzolódó fejet sem előzi meg
TANK_REST_SPACING_M = 50.0
TANK_HEAD_GAP_M = 20.0
TANK_BEHIND_M = TANK_LENGTH_M / 2 + TANK_HEAD_GAP_M  # a tank közepe a fej töve mögött


@dataclass(frozen=True)
class TankPose:
    x: float
    y: float
    rot_z: float  # a modell +Y tengelyének iránya (a Blender Z körüli elforgatása)
    along: float  # a nyíl tengelyén a kiindulóponttól (m; negatív: még a nyíl előtt, rejtve)
    side: float  # a tengelytől oldalra (m; pozitív: a haladási iránytól balra)


def column_axis(e: Effect) -> tuple[float, float, float, float, float]:
    """A nyíl tengelye: (kiindulópont x, y, egységirány x, y, a szár hossza a fej tövéig)."""
    sx, sy = e.from_x, e.from_y
    total = math.hypot(e.x - sx, e.y - sy) or 1.0
    return sx, sy, (e.x - sx) / total, (e.y - sy) / total, max(total - head_len(e), 0.0)


def column_frames(e: Effect, timeline) -> tuple[float, float, float, float]:
    """(a nyíl ablakának eleje, a kirajzolás vége, az oszlop megállása, az ablak vége) kockában:
    az oszlop a kiúszás (ARROW_FADE_FRAMES) kezdetéig mozog."""
    start, end = arrow_window(e, timeline)
    return start, start + ARROW_DRAW * (end - start), max(end - ARROW_FADE_FRAMES, start + 1), end


def column_ease(x: float) -> float:
    """Az oszlop haladása (0..1) az idő arányában: másodfokú ease-out – a sebesség egyenletesen
    fogy, és csak a megálláskor éri el a nullát (nem áll meg hirtelen)."""
    x = min(max(x, 0.0), 1.0)
    return 1.0 - (1.0 - x) ** 2


def column_ease_rate(x: float) -> float:
    """A column_ease deriváltja (a sebesség a teljes úthoz és időhöz mérve): 2 → 0."""
    return 2.0 * (1.0 - min(max(x, 0.0), 1.0))


def column_ease_inverse(p: float) -> float:
    """A column_ease inverze: az idő aránya, amikor a haladás `p` (0..1)."""
    return 1.0 - math.sqrt(1.0 - min(max(p, 0.0), 1.0))


def _side(k: int) -> float:
    return 1.0 if k % 2 else -1.0  # két oszlop, a nyíl két oldalán


def tank_start(k: int) -> tuple[float, float]:
    """A k-adik tank helye az ablak elején: (tengely menti m, oldalirányú m) – soronként
    TANK_SPACING_M-rel a nyíl kiindulópontja mögött (onnan gördül be)."""
    return -TANK_BEHIND_M - TANK_SPACING_M * (k // 2), _side(k) * TANK_SIDE_M


def tank_rest(k: int, shaft: float) -> tuple[float, float]:
    """A k-adik tank megállóhelye: az első sor a fej töve mögött (TANK_BEHIND_M), a többi
    TANK_REST_SPACING_M-rel mögötte, a nyíl mellett."""
    return shaft - TANK_BEHIND_M - TANK_REST_SPACING_M * (k // 2), _side(k) * TANK_SIDE_M


def tank_pose(e: Effect, timeline, k: int, frame: float) -> TankPose:
    """A k-adik tank helye és iránya a kockán: a kezdő- és a megállóhely között az oszlop
    közös ease-out haladásával (column_ease), a nyíl irányába nézve."""
    sx, sy, ux, uy, shaft = column_axis(e)
    start, _draw, rest, _end = column_frames(e, timeline)
    (a0, side), (a1, _s1) = tank_start(k), tank_rest(k, shaft)
    along = a0 + (a1 - a0) * column_ease((frame - start) / (rest - start))
    return TankPose(sx + ux * along - uy * side, sy + uy * along + ux * side,
                    math.atan2(-ux, uy), along, side)


def tank_appear_frame(e: Effect, timeline, k: int) -> float | None:
    """A kocka, amelyen a k-adik tank a nyíl kiindulópontjához ér (addig rejtve); None, ha
    meg sem érkezik."""
    start, _draw, rest, _end = column_frames(e, timeline)
    a0, a1 = tank_start(k)[0], tank_rest(k, column_axis(e)[4])[0]
    if a0 >= 0:
        return start
    if a1 <= 0:
        return None
    return start + column_ease_inverse(-a0 / (a1 - a0)) * (rest - start)


def tank_footprint(pose: TankPose) -> list[tuple[float, float]]:
    """A tank talpának négy sarka a térképen (a löveggel együtt TANK_LENGTH_M hosszú)."""
    fx, fy = -math.sin(pose.rot_z), math.cos(pose.rot_z)  # a modell +Y tengelye
    half_l, half_w = TANK_LENGTH_M / 2, TANK_WIDTH_M / 2
    return [(pose.x + fx * a - fy * b, pose.y + fy * a + fx * b)
            for a, b in ((-half_l, -half_w), (half_l, -half_w), (half_l, half_w),
                         (-half_l, half_w))]


def tank_world(pose: TankPose, z: float) -> list[tuple[float, float, float]]:
    """A tank hálójának (tank_parts) összes csúcsa a világban: a `pose` helyén és irányában,
    az alja `z` magasságban (a Blender objektumának transzformációja)."""
    c, s = math.cos(pose.rot_z), math.sin(pose.rot_z)
    return [(pose.x + c * x - s * y, pose.y + s * x + c * y, z + h)
            for _name, verts, _faces in tank_parts() for x, y, h in verts]


def tank_ground_z(grid, pose: TankPose) -> float:
    """A tank aljának magassága: a teljes modell alapterülete (a TANK_OUTLINE_M-rel kilógó
    körvonal-lappal együtt; Codex k19-3 #6: a névleges talpról mintázva 0,3-as lejtőn a körvonal
    0,45 m-re a földbe ért) alatti legmagasabb terep fölött TANK_LIFT_M-rel."""
    base = [(x, y) for x, y, h in tank_world(pose, 0.0) if h == 0.0]
    return max(grid.sample(x, y) for x, y in [(pose.x, pose.y), *base]) + TANK_LIFT_M


# k23 (#233, a tulajdonos: „tankok időnként beleolvadnak az épületekbe, legyenek nagyobb
# zindexxel”): a 40 m-es térképjel a földön a 8–15 m-es házakba lógott – a tetők fölötti közös
# síkon halad, a front pályájának legmagasabb terepe fölött ennyivel
TANK_ROOF_CLEAR_M = 20.0


def tank_z(grid, pose: TankPose, e: Effect) -> float:
    """A tank aljának magassága: a pálya legmagasabb terepe (path_top_z) fölött
    TANK_ROOF_CLEAR_M-rel – a házak tetői fölött, de a saját talpa alatti terepnél nem lejjebb.
    Az alja a nyíl síkja (ARROW_LIFT_M) alatt van; a ~13 m-es teste a sík fölé érhet, ez nem
    cél: a tank a nyíl mellett, TANK_SIDE_M-re halad, nem alatta (a plan_check
    check_front_tanks „takarja a frontnyíl” ezt őrzi)."""
    return max(path_top_z(e, grid) + TANK_ROOF_CLEAR_M, tank_ground_z(grid, pose))


# a tank alakja (k19-2, #160: a 18 m-es kész modell 2 km-ről szürke téglalap volt): térképjel-
# szerűen egyszerűsített test (ferde orrú, a sarkain letört doboz), kisebb, kerekded torony és
# előre néző, a valóságosnál vastagabb löveg; alatta a testnél TANK_OUTLINE_M-rel nagyobb sötét
# lap, amely felülről vékony körvonalként választja el a házaktól és a nyíltól
TANK_OUTLINE_M = 2.5
TANK_HULL_SHARE = 0.76  # a test hossza a teljes (löveges) hosszhoz
TANK_HULL_HEIGHT_SHARE = 0.5  # a test magassága a teljes magassághoz
TANK_PARTS = ("outline", "hull", "turret", "gun")  # a Blender anyagai ebben a sorrendben


def _loft(bottom: list[tuple[float, float]], top: list[tuple[float, float]], z0: float,
          z1: float) -> tuple[list[tuple], list[tuple]]:
    """Zárt test két (azonos csúcsszámú, konvex, óramutatóval ellentétes) gyűrű között."""
    n = len(bottom)
    verts = [(x, y, z0) for x, y in bottom] + [(x, y, z1) for x, y in top]
    faces = [tuple(reversed(range(n))), tuple(range(n, 2 * n))]
    faces += [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    return verts, faces


def _chamfered(x0: float, x1: float, y0: float, y1: float, front: float,
               back: float) -> list[tuple[float, float]]:
    """Letört sarkú téglalap (óramutatóval ellentétesen; +Y az orr): elöl `front`, hátul
    `back` méteres letöréssel."""
    return [(x0 + back, y0), (x1 - back, y0), (x1, y0 + back), (x1, y1 - front),
            (x1 - front, y1), (x0 + front, y1), (x0, y1 - front), (x0, y0 + back)]


def tank_parts() -> list[tuple[str, list[tuple], list[tuple]]]:
    """A tank hálója részenként (TANK_PARTS: név, csúcsok, lapok) a modell koordinátáiban: a
    hossztengely +Y (az orr), az alja z = 0, a közepe az origó; a teljes hossz a löveggel
    TANK_LENGTH_M, a szélesség TANK_WIDTH_M, a magasság TANK_HEIGHT_M."""
    length, w, h = TANK_LENGTH_M, TANK_WIDTH_M, TANK_HEIGHT_M
    hull_len, hull_h = length * TANK_HULL_SHARE, h * TANK_HULL_HEIGHT_SHARE
    y0, y1 = -length / 2, -length / 2 + hull_len  # a test hátulja és orra
    # az alján a teljes talp, a tetején elöl ferde homloklemez (az orr hátrébb), letört sarkok
    hull = _loft(_chamfered(-w / 2, w / 2, y0, y1, w * 0.22, w * 0.08),
                 _chamfered(-w * 0.44, w * 0.44, y0 + w * 0.04, y1 - hull_len * 0.18,
                            w * 0.18, w * 0.06), 0.0, hull_h)
    # a torony a test közepénél kicsit előrébb, nyolcszögletű, felfelé szűkül
    ty, r = y0 + hull_len * 0.55, w * 0.31
    ring = [(r * math.cos(math.pi / 8 + k * math.pi / 4),
             ty + r * math.sin(math.pi / 8 + k * math.pi / 4)) for k in range(8)]
    turret = _loft(ring, [(x * 0.78, ty + (y - ty) * 0.78) for x, y in ring], hull_h, h)
    # a löveg a torony elejétől a teljes hossz végéig (+Y), a torony félmagasságában
    gw, gz = w * 0.13, hull_h + (h - hull_h) * 0.45
    bar = [(-gw / 2, ty + r * 0.6), (gw / 2, ty + r * 0.6), (gw / 2, length / 2),
           (-gw / 2, length / 2)]
    gun = _loft(bar, bar, gz - gw / 2, gz + gw / 2)
    # a sötét körvonal: a test talpa TANK_OUTLINE_M-rel nagyobban, vékony lapként a föld fölött
    o = TANK_OUTLINE_M
    edge = _chamfered(-w / 2 - o, w / 2 + o, y0 - o, y1 + o, w * 0.22 + o * 0.6,
                      w * 0.08 + o * 0.6)
    outline = _loft(edge, edge, 0.0, 0.15)
    return [("outline", *outline), ("hull", *hull), ("turret", *turret), ("gun", *gun)]


def arrow_tip_along(e: Effect, timeline, frame: float) -> float:
    """A nyíl hegyének helye a tengelyen (m): a fej a kirajzolással együtt halad
    (effects.build_front_arrow), a hegye a fej töve előtt a fej hosszával (head_len)."""
    start, draw_end, _rest, _end = column_frames(e, timeline)
    share = min(max((frame - start) / max(draw_end - start, 1e-9), 0.0), 1.0)
    return head_len(e) + column_axis(e)[4] * share


def arrow_tip_frame(e: Effect, timeline, along: float) -> float | None:
    """Az arrow_tip_along inverze: a kocka, amelyen a nyíl hegye a tengely `along` méteréhez ér
    (a kezdeti hegy mögötti pontra az ablak eleje); None, ha a hegy oda sosem jut el."""
    start, draw_end, _rest, _end = column_frames(e, timeline)
    shaft = column_axis(e)[4]
    head = head_len(e)
    if along > head + shaft + 1e-9:
        return None
    return start + (draw_end - start) * min(max((along - head) / max(shaft, 1e-9), 0.0),
                                            1.0)


# --- a front mentén égő házak (k19, #159) ---
# a nyíl tengelyének ezen arányainál, felváltva a két oldalán FRONT_FIRE_SIDE_M-re, egy-egy gócban
# a legközelebbi FRONT_FIRE_HOUSES ház ég (FRONT_FIRE_REACH_M-en belül; ahol nincs ház – a Dunán –,
# a góc elmarad). k19-2: 75 → 130 m, a nyíl mellett haladó tankoszlopon (TANK_SIDE_M) túl
FRONT_FIRE_FOCI = (0.3, 0.48, 0.64, 0.8, 0.94)
FRONT_FIRE_SIDE_M, FRONT_FIRE_REACH_M, FRONT_FIRE_HOUSES = 130.0, 70.0, 5
# a ház a nyíl hegyének elhaladása után (a saját, a tengelyre vetített helyénél; Codex k19-2 #6)
# FRONT_FIRE_LAG_S-mal gyullad (kritika-k7: „a robbanások megelőzik a nyilat”), a gócon belül
# házanként FRONT_FIRE_STAGGER_S-mal később; a lángok a nyíl kiúszásának kezdetéig
# (ARROW_FADE_FRAMES) lassan kialszanak (FLAME_TAIL; fire_out_year)
FRONT_FIRE_LAG_S, FRONT_FIRE_STAGGER_S = 0.4, 0.3
# a láng mérete és lángnyelveinek száma (k19-2, #159: 16 m-en 3 nyelvvel apró sárga folt volt; a
# házaké legfeljebb 12 m és 3 nyelv – effects.build_burning)
FRONT_FIRE_SIZE_M, FRONT_FIRE_TONGUES = 26.0, 6
FRONT_FIRE_SMOKE = 0.0  # füst nélkül (a tulajdonos: „csak sűrű füst nélkül”)
# TikTok-k4 (#297): a láng háza legalább ennyire a nyíl tengelyétől – a fej fele, a láng fele és
# FRONT_FIRE_AXIS_MARGIN_M ráhagyás (Fowler 9: képletből, a fej szélességével együtt változik): a
# nyíl egyik lángot sem takarja (plan_check „a nyíl nem takarja a lángokat”; a k3-ban a TikTokon 4,
# a hosszú filmben 10 láng, több teljesen); most 112 + 13 + 3 = 128 m
FRONT_FIRE_AXIS_MARGIN_M = 3.0
FRONT_FIRE_AXIS_MIN_M = ARROW_HEAD_WIDTH_M / 2 + FRONT_FIRE_SIZE_M / 2 + FRONT_FIRE_AXIS_MARGIN_M


def front_fire_out_frame(e: Effect, timeline) -> float:
    """A kocka, amelyre a front utolsó lángja is kialszik: a nyíl kiúszásának kezdete."""
    return column_frames(e, timeline)[3] - ARROW_FADE_FRAMES


def fire_out_year(e: Effect, timeline, out_frame: float | None = None) -> float:
    """A tűz órájának éve (ruins.burn_clock) a front lángjainak kialvásakor (`out_frame`,
    alapból front_fire_out_frame; Fowler k19-2 #4: a plan_check a Blender lángjainak óráján
    méri; Fowler k19-3 #12: a war_fires egyszer számolja)."""
    if out_frame is None:
        out_frame = front_fire_out_frame(e, timeline)
    return fire_clock_year(timeline, e, out_frame, 0.0)


def front_fire_id(index: int, focus: int, house: int) -> int:
    """A front tüzének (negatív) azonosítója: az effekt sorszáma, a góc és a gócon belüli ház
    sorszáma szerint ütközésmentesen – a lépésköz a lehetséges tüzek száma effektenként
    (Fowler k19-3 #11: a régi 1000/10-es kódolás csak 10 háznál és 100 gócnál kevesebbre volt
    jó)."""
    if not (0 <= focus < len(FRONT_FIRE_FOCI) and 0 <= house < FRONT_FIRE_HOUSES):
        raise ValueError(f"góc {focus}, ház {house}: a FRONT_FIRE_FOCI/HOUSES tartományán kívül")
    per_effect = len(FRONT_FIRE_FOCI) * FRONT_FIRE_HOUSES
    return -(index * per_effect + focus * FRONT_FIRE_HOUSES + house + 1)


@dataclass(frozen=True)
class _Candidate:
    dist: float
    x: float
    y: float
    row: dict


def fire_candidates(rows: list[dict], year: float) -> list[tuple[tuple[float, float], dict]]:
    """A front tüzeinek jelöltjei (war_fires, tools/front_probe; Fowler/Google k3 P2-3): az év
    előtt épült, akkor álló (nem leégett, nem lebontott vagy már újjáépült), nem templom és nem
    műemlék ház – (alaprajz-súlypont, sor) párokként."""
    from .geo import centroid
    from .style import is_church

    out = []
    for b in rows:
        gone, back = b.get("gone_from", math.inf), b.get("rebuild", math.inf)
        if (b["year"] >= year or gone <= year < back or b.get("landmark")
                or is_church(b.get("kind", "yes"), b.get("name"))):
            continue
        out.append((centroid([tuple(p) for p in b["footprint"]]), b))
    return out


def front_foci(sx: float, sy: float, ux: float, uy: float,
               total: float) -> list[tuple[float, float]]:
    """A front tűzgócainak helye: a nyíl tengelyén (kiindulópont `sx`, `sy`, egységirány `ux`,
    `uy`, a nyíl teljes hossza `total`) a FRONT_FIRE_FOCI arányainál, felváltva FRONT_FIRE_SIDE_M-re
    a tengely két oldalán (war_fires, tools/front_probe; Fowler/Google k3 P2-3)."""
    out = []
    for n, share in enumerate(FRONT_FIRE_FOCI):
        side = FRONT_FIRE_SIDE_M * (1 if n % 2 else -1)
        out.append((sx + ux * total * share - uy * side, sy + uy * total * share + ux * side))
    return out


def focus_candidates(candidates: list[tuple[tuple[float, float], dict]],
                     focus: tuple[float, float], sx: float, sy: float, ux: float, uy: float,
                     used: set) -> list[_Candidate]:
    """Egy góc jelöltjei távolság szerint: FRONT_FIRE_REACH_M-en belül, a tengelytől legalább
    FRONT_FIRE_AXIS_MIN_M-re (a láng ne a nyíl alatt égjen), a `used` azonosítók nélkül."""
    return sorted((_Candidate(math.dist(c, focus), *c, b) for c, b in candidates
                   if b["id"] not in used and math.dist(c, focus) <= FRONT_FIRE_REACH_M
                   and abs((c[0] - sx) * uy - (c[1] - sy) * ux) >= FRONT_FIRE_AXIS_MIN_M),
                  key=lambda t: t.dist)


def war_fires(index: int, e: Effect, timeline, buildings: list[dict]) -> list[dict]:
    """Égő házak a front mentén: ál-épületek (csak a lángokhoz: blender build_burning) a valódi,
    1944-ben álló házak (templom és műemlék nélkül) tetején, góconként, a nyíl hegye mögött.
    Az azonosító negatív és az effekt sorszámát (`index`) is tartalmazza (ne ütközzön valódi
    házzal és egy másik front tüzével; Fowler k19-2 #10); `focus`: a góc sorszáma, `rank`: a ház
    sorszáma a gócon belül (a gyulladás sorrendje; Fowler/Google k25 #9), `x`, `y`: a láng
    közepe, `source`: a ház azonosítója, amelyen ég. A ház maga csak góconként az első
    FRONT_RUIN_HOUSES-nál dől össze (k25, #284, front_ruins), a többi áll marad (a tulajdonos
    k19-ben: a tűz ne borítsa be a várost). A vonuló menetoszlopos sereg (Szfv k17, #573, #570)
    nem gyújt házat."""
    from .timeline import FLAME_TAIL

    if not burns_houses(e):
        return []
    sx, sy, ux, uy, shaft = column_axis(e)
    out_frame = front_fire_out_frame(e, timeline)
    out_year = fire_out_year(e, timeline, out_frame)
    standing = fire_candidates(buildings, e.year)
    fires, used = [], set()
    for n, focus in enumerate(front_foci(sx, sy, ux, uy, shaft + head_len(e))):
        near = focus_candidates(standing, focus, sx, sy, ux, uy, used)
        j = 0
        for cand in near:
            if j == FRONT_FIRE_HOUSES:
                break
            # a hegy a ház saját, a tengelyre vetített helyén halad el (nem a góc közepén)
            passed = arrow_tip_frame(e, timeline, (cand.x - sx) * ux + (cand.y - sy) * uy)
            if passed is None:
                continue  # a hegy sosem ér oda
            lit = passed + (FRONT_FIRE_LAG_S + FRONT_FIRE_STAGGER_S * j) * timeline.fps
            if lit >= out_frame:
                continue
            used.add(cand.row["id"])
            burn_from = fire_clock_year(timeline, e, lit, 0.0)
            # a láng a kiúszás kezdetére hal el (ruins.flame_out_year == out_year)
            gone = burn_from + (out_year - burn_from) / (1.0 + FLAME_TAIL)
            h = FRONT_FIRE_SIZE_M / 2
            fires.append({"id": front_fire_id(index, n, j), "focus": n, "rank": j,
                          "x": cand.x, "y": cand.y, "source": cand.row["id"],
                          "footprint": [[cand.x - h, cand.y - h], [cand.x + h, cand.y - h],
                                        [cand.x + h, cand.y + h], [cand.x - h, cand.y + h]],
                          "base_z": cand.row["base_z"], "height": cand.row["height"],
                          "burn_from": burn_from, "gone_from": gone,
                          "burn_size": FRONT_FIRE_SIZE_M, "tongues": FRONT_FIRE_TONGUES,
                          "smoke_share": FRONT_FIRE_SMOKE})
            j += 1
    return fires


# --- a front tüzeinél lerombolt, a front után újjáépülő házak (k25, #284) ---
# a tulajdonos: „a frontnál, ahol égett a tűz, ott rombolódjon el pár ház, amik épüljenek újra a
# front után, mint a tűzvésznél”. Góconként az első FRONT_RUIN_HOUSES égő ház (a legközelebbiek,
# a legkorábban gyulladók) leég – a lángja kialvásakor dől össze, mint a tűzvész háza (Grow
# `burnt`, a tűz órája) –, és a front vége (az effekt ablakának vége) után GROW_YEARS + 2–12 év
# alatt, de a film vége előtt épül újra (ruins.rebuild_delay; Codex k25 C3). A többi égő ház áll
# marad (k19, a tulajdonos: a tűz ne borítsa be a várost). A rajta égő láng a front tüze (26 m,
# füst nélkül); a Blender a ház saját lángját nem rajzolja (Fowler/Google k25 #11).
FRONT_RUIN_HOUSES = 3


def _area(row: dict) -> float:
    """Az alaprajz valódi területe (Codex TikTok-k3 re-review: a befoglaló téglalap az elforgatott
    házat nagyobbnak mérte)."""
    return abs(signed_area([tuple(p) for p in row["footprint"]]))


def ruin_choice(fires: list[dict], rows: dict[int, dict]) -> set[int]:
    """A lerombolt házak (forrás-azonosító) góconként: a góc égő házai közül a FRONT_RUIN_HOUSES
    legnagyobb alaprajzú (TikTok-k3, #291, kritika-tiktok-k2 P3-4: a 2800 m-es TikTok-frontképen
    a legközelebbi, kis házak romjai nem látszottak; holtversenyben a korábban gyulladó)."""
    by_focus: dict[int, list[dict]] = {}
    for f in fires:
        by_focus.setdefault(f["focus"], []).append(f)
    return {f["source"] for group in by_focus.values()
            for f in sorted(group, key=lambda f: (-_area(rows[f["source"]]), f["rank"]))
            [:FRONT_RUIN_HOUSES]}


def front_ruins(index: int, e: Effect, timeline, buildings: list[dict]) -> dict[int, dict]:
    """ház-azonosító → a pusztulás mezői (`burn_from`, `gone_from`, `rebuild`, `ruin_cause`) a
    front tüzeinél (war_fires) lerombolt házakra; a gyulladás és az eltűnés a ház lángjáé, így a
    láng és a ház összedőlése egy órán jár. A sornak egy pusztulása lehet: a már tűzvész-, árvíz-
    vagy elhagyás-romos ház kimarad."""
    from .ruins import RUIN_WAR, rebuild_delay
    from .timeline import GROW_YEARS

    end, last = timeline.effect_window_years(e)[1], timeline.keys[-1][1]
    rows = {b["id"]: b for b in buildings}
    fires = war_fires(index, e, timeline, buildings)
    chosen = ruin_choice(fires, rows)
    out = {}
    for f in fires:
        row = rows[f["source"]]
        if f["source"] not in chosen or (row.get("gone_from") is not None
                                         and row.get("ruin_cause") != RUIN_WAR):
            continue
        rebuild = max(end, f["gone_from"]) + GROW_YEARS + rebuild_delay(f["source"], index)
        out[f["source"]] = {
            # kerekítés nélkül: a láng órája (ruins.burn_clock) a front tüzével azonos marad
            "burn_from": f["burn_from"], "gone_from": f["gone_from"],
            "rebuild": round(min(rebuild, last), 2), "ruin_cause": RUIN_WAR}
    return out


def flaming_houses(buildings: list[dict], front: list[dict]) -> list[dict]:
    """A lángoló házak listája (a Blender build_burning-je és a tűz órája, a plan_check
    check_front_fires-a is ebből; Codex k25 T2): a házak a front romja nélkül – azon a front tüze
    ég (Fowler/Google k25 #11: különben kétszer égne) –, és a front tüzei (war_fires)."""
    from .ruins import RUIN_WAR

    return [b for b in buildings if b.get("ruin_cause") != RUIN_WAR] + front


def scene_flames(timeline, grid, water: float, buildings: list[dict]) -> list[dict]:
    """A jelenet minden lángja, ahogy a Blender build_burning-je kapja (k8 #501, Codex k7: a
    plan_check is ebből): a házak, a frontok tüzei (war_fires) és a szerkezetek égő darabjai
    (structures.structure_flames_of), a front romjai nélkül (flaming_houses)."""
    from .structures import structure_flames_of

    front = [f for i, e in armies(timeline) for f in war_fires(i, e, timeline, buildings)]
    return flaming_houses(buildings, front + structure_flames_of(timeline, grid, water))


def scene_burn_clock(timeline, frames: list[int], flaming: list[dict]) -> list[float]:
    """A lángok órája (ruins.burn_clock) a `frames` kockáin, a scene_flames házaival: a Blender
    ezt kulcsolja a lángok „Year” bemenetére, a plan_check ugyanezt méri (k8 #501)."""
    from .ruins import burn_clock
    from .timeline import SMOKE_TAIL

    return burn_clock(timeline, frames, [(b["burn_from"], b["gone_from"]) for b in flaming
                                         if "burn_from" in b], tail=SMOKE_TAIL)
