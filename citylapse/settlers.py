"""A telepesek (k21, konkurencia-k21 P3-4; k22-ig „arrival”, Google k21 #8: az „arrival” a kamera
érkezése): 1688–1691 között szekerek és sátrak jelennek meg az ősi úton (P2-1, a konfig
`ancient_road`), Buda felől a mai Fő tér felé, egyenként – a szerb település előtt a néző előbb azt
látja, hogy jön valaki. Illusztráció (forrás nélkül; a tulajdonos kérte). A tárgyak kinőnek a
földből (mint a házak), a helyükön állnak, amíg a 30 m-es körükben az első ház kinő, és előtte
elsüllyednek (a romok süllyesztőjének mintájára).

A darabok helyét és kockáit a prepare_scene számolja (a `settlers` effekt `items` mezője); a
Blender (scenekit.effects.build_settlers) és a render előtti ellenőrzés (plan_check.check_settlers)
ugyanezt olvassa. A kockák egészek (settler_frame): a Blender alakkulcsa, az item_level és az
ellenőrzés ugyanazt a kockát látja (Codex k21 #2)."""

import math

from .geo import centroid, point_and_direction_along
from .rail import line_length
from .style import brightest_roof
from .timeline import Effect, Timeline, grow_start_year

SETTLERS_ITEMS = 8  # a doc 6–10 tárgyat kér
SETTLERS_SPACING_M = 20.0  # két tárgy közepe az út hosszában
SETTLERS_SIDE_M = 6.0  # az út tengelyétől felváltva két oldalra (a 15 m-es sávon belül)
SETTLERS_BAND_M = 15.0  # a check_settlers sávja az ősi út körül
# szélesség, hossz, magasság (m) – a falu kunyhóihoz hasonlóan nagyítva (a nagytotálban is)
WAGON_M = (3.2, 6.5, 2.8)  # ponyvás szekér
TENT_M = (5.0, 5.5, 3.6)  # sátor
SETTLERS_LEAD_S = 2.0  # a fejezetcím (title_window, a lead_s-sel) előtt ennyivel már mind áll
SETTLERS_RISE_S = 0.5  # egy tárgy ennyi filmidő alatt nő ki
SETTLERS_SPREAD_S = 2.0  # az első és az utolsó tárgy megjelenése között (egyenként)
SETTLERS_SINK_S = 1.0  # … és ennyi alatt süllyed el
SETTLERS_CLEAR_M = 30.0  # a tárgy a körében álló első ház kinövésének kezdetére eltűnik
SETTLERS_STAY_S = 3.0  # legalább ennyi ideig áll (különben a tárgy elmarad)
# k6 (#486, kritika-szekesfehervar-k5 P2-1: 8 fehér pont állt már a cím előtt, mozdulatlanul –
# tábor, nem érkezés): a `params.march_m`-es effektnél a sor a fejezetcím alatt ennyit (m) halad az
# útján a cél felé. A cím elején (a lead_s-sel) a kiinduló helyén már áll, a cím vége előtt
# SETTLERS_ARRIVE_S-mal ér a helyére (lassulva: smoothstep), a mozgás kulcsai MARCH_KEY_FRAMES
# kockánként (a Blender ezek közt lineáris).
SETTLERS_ARRIVE_S = 0.8
MARCH_KEY_FRAMES = 3
SETTLERS_PARAMS = ("march_m", "label", "settle_s", "homes", "scale", "closing",
                   "campfire", "smoke")  # config.
# _check_settlers. Szfv k13 (#530, kritika-szekesfehervar-k12 P2-1, 1. kérdés: „a város egy
# táborból”): a `scale` a tárgyak méretszorzója (a nyitókép 1500 m-es képén az 5 m-es sátor 1,6 px
# volt a 480 px-es kritikus-képen), a `closing` (true) a visszatekerés végén újra kinő: a tárgy
# ott áll, ahol a visszatekert év a süllyedése kezdetének éve alá ér (a nyitókép tükre, a k12 zárása
# „a településből egy fehér pont”).
SETTLERS_SCALE_MAX = 4.0
# k7 (#493) → k8 (#499, kritika-szekesfehervar-k7 P2-2: a sor 1:22-re nyomtalanul eltűnt, a helyén
# 1993-ban sem volt ház): a k7-ben a tárgy a SETTLERS_SETTLE_M (120 m) körében elsőként kinövő házba
# „olvadt” – az 50–100 m-re, a képen máshol nőtt ki, a helyükön nem. Most a menetelő sor tárgyai a
# megérkezésük után SETTLERS_SETTLE_S-ig állnak, és akkor a helyükön (SETTLERS_HOME_M-en belül)
# SETTLERS_HOMES ház nő ki (settle_homes: a legközelebbi becsült évű házak ideje erre a pillanatra
# kerül); a tárgy ugyanazon a SETTLERS_MELT_S-on halványul el, amin a ház kinő
SETTLERS_SETTLE_S = 3.45  # a kritikus legalább 3,4 s-ot kért (1:19,1 → 1:22,5)
SETTLERS_STAY_MIN_S = 3.4  # a check_settlers határa: ennyit áll a tárgy a megérkezése után
SETTLERS_MELT_S = 0.5  # a tárgy süllyedése és a ház kinövése egyszerre, ennyi alatt
SETTLERS_HOME_M = 60.0  # a ház közepe legfeljebb ennyire a tárgy érkezési helyétől
SETTLERS_HOMES = (2, 4)  # legalább és legfeljebb ennyi ház nő ki a helyükön
SETTLERS_HOME_MAX_M2 = 600.0  # nagy épület (templom, csarnok) nem lesz telepesház
# k9 (#506, kritika-szekesfehervar-k8 P2-2: „ahol a telepesek álltak, nincs olvasható ház”): a k8
# legközelebbi két háza 24 és 122 m²-es volt, a 25%-os kritikus-képen 2 és 5 px-es tető. Most
# a telepesház legalább ekkora alapú, és a körében a legnagyobb (nem a legközelebbi) a választott;
# a vetített tető méretének határa a plan_check-ben (SETTLERS_HOME_MIN_PX, _settlers_stay)
SETTLERS_HOME_MIN_M2 = 200.0
SETTLERS_HOME_MIN_PX = 24.0  # a tető képterület-gyöke a teljes képen (6 px a 25%-os képen)
SETTLERS_HOME_READABLE = 1  # ennyi ház teteje legalább SETTLERS_HOME_MIN_PX (Szfv: a sor
# közepétől 60 m-en belül egy 200 m² fölötti, később épülő becsült évű ház van, 259 m²)
HOME_SOURCE = "telepesek"  # a telepesházak year_source-a (az évük a megérkezésükhöz igazítva)
# k10 (#512, kritika-szekesfehervar-k9 P2-2: „a tárgyak helyén 1994-ben sincs piros tető”): a k9
# olvasható 259 m²-es háza 28 m-re a legközelebbi tárgytól, a képen 15 px-re a helyüktől nőtt ki,
# a helyükön (11 m) csak egy 24 m²-es fészer. Most legalább egy SETTLERS_HOME_MIN_M2-es ház a
# tárgyak egyikétől SETTLERS_HOME_AT_M-en belül áll; ha a választott közeli ház kisebb, az alapja
# [illusztráció] SETTLERS_HOME_WIDE_M2-es téglalapra nő (a súlypontja és a leghosszabb oldala
# iránya marad, a szomszédoktól SETTLERS_HOME_GAP_M-re; a forrása `footprint_source`)
SETTLERS_HOME_AT_M = 20.0
SETTLERS_HOME_WIDE_M2 = 230.0
SETTLERS_HOME_WIDE_RATIO = 1.5  # hossz / szélesség
SETTLERS_HOME_GAP_M = 2.0
SETTLERS_HOME_PEER_SHARE = 1.0  # k11 (#520): az olvasható ház a képen legalább ekkora, mint a
# legnagyobb szomszéd telepesház (a check_settlers mércéje; settlers.peer_home_size)
SETTLERS_HOME_RED = 0.30  # a telepesház tetejének R − G-je (sRGB) legalább (style.brightest_roof)


def settler_lines(effect: Effect, ancient_paths) -> list[list[tuple[float, float]]]:
    """A telepesek útja (Fowler k5 P2-2: a prepare és a plan_check egy helyről): a saját `line`-juk
    (k5 #477: Effect.paths), ha van, különben az ősi út (`ancient_paths`, a scene.json
    meta.ancient_road.paths-a); legalább 2 pontú vonalak, (x, y) párokkal."""
    src = effect.paths or ancient_paths or []
    return [[tuple(p) for p in line] for line in src if len(line) >= 2]


def march_m(effect: Effect) -> float:
    """A sor útja a cím alatt (m; `params.march_m`), mozgás nélkül 0."""
    return float((effect.params or {}).get("march_m", 0.0))


def settle_s(effect: Effect) -> float:
    """k9 (Codex k8 P3, settlers.py:46): a megérkezés utáni állás (s; `params.settle_s`, alapból
    SETTLERS_SETTLE_S) – effektenként."""
    return float((effect.params or {}).get("settle_s", SETTLERS_SETTLE_S))


def home_range(effect: Effect) -> tuple[int, int]:
    """k9 (Codex k8 P3): a helyükön kinövő házak száma (legalább, legfeljebb; `params.homes`,
    alapból SETTLERS_HOMES) – effektenként."""
    lo, hi = (effect.params or {}).get("homes", SETTLERS_HOMES)
    return int(lo), int(hi)


def item_scale(effect: Effect) -> float:
    """Szfv k13 (#530): a tárgyak méretszorzója (`params.scale`, alapból 1)."""
    return float((effect.params or {}).get("scale", 1.0))


# Szfv k14 (#534, kritika-szekesfehervar-k13 P2-1: „a tábor egy sor fehér sátorfolt tűz, füst, alak
# nélkül”; javaslat: élő jel, füst vagy tűzfény): a `params.campfire` (true) tábor közepén tűz ég,
# fölötte füstoszlop száll [illusztráció]. A Blender (scenekit.effects.build_campfire) kockánként
# kulcsolja: a láng mérete a tábor szintjével (camp_level) és lobogással (flame_flicker), a
# pamacsok helye és mérete a smoke_puff szerint. A füst a nyitóképen (1500 m, 100 m ≈ 90 px a
# 1080p-s képen) is látszik.
# Szfv k15 (#538, kritika-szekesfehervar-k14 P2-1: „a tűz a tó szélén, a füst 8–10 egyforma fehér
# gömb egyenes sorban, kifut a kép tetején”): a pamacsok egyenlőtlen fázisban és kissé eltérő
# tempóval szállnak (_puff_phase, _puff_rate), felfelé lassulnak (CAMPFIRE_RISE_POW), a szél
# feljebb erősebben sodorja őket (CAMPFIRE_DRIFT_POW) és egyenként imbolyognak (CAMPFIRE_WANDER_M),
# a sugaruk nő, az áttetszőségük (alpha) fogy (CAMPFIRE_THIN_POW): a füst felfelé ritkul és
# halványul, és a kép teteje előtt eloszlik (plan_check „a tábortűz szárazon, a füst a képen”).
# A tűz a talajon ég (campfire_base: a nagyított terep magassága – a k14-ben a Blender még egyszer
# megszorozta a túlzással, így a tűz 118 m-rel a tábor fölött lebegett, és a képen a tó szélére
# vetült).
CAMPFIRE_PUFFS = 14
CAMPFIRE_CYCLE_S = 5.0  # egy pamacs (átlagosan) ennyi filmidő alatt száll fel és oszlik el
CAMPFIRE_RISE_M = 130.0
CAMPFIRE_RISE_POW = 1.6  # a pamacs magassága 1 − (1 − u)^ennyi: felfelé lassul
CAMPFIRE_DRIFT_M = (55.0, 25.0)  # a szél felőli sodródás egy ciklus végére (x, y)
CAMPFIRE_DRIFT_POW = 1.6  # a sodródás u^ennyi: feljebb erősebb a szél
CAMPFIRE_WANDER_M = 9.0  # a pamacsonkénti imbolygás legnagyobb kitérése (a magassággal nő)
CAMPFIRE_PUFF_M = (7.0, 30.0)  # a pamacs sugara a tűz fölött és a ciklus végén
CAMPFIRE_THIN_POW = 1.3  # az áttetszőség (1 − u)^ennyi: felfelé ritkul
CAMPFIRE_SHRINK_FROM = 0.85  # a ciklus ettől a részétől a (már halvány) pamacs össze is húzódik
CAMPFIRE_FLAME_M = 7.0  # a láng magassága (szélessége a fele)
# a pamacs ennél kisebb (relatív) áttetszőséggel a képen már nem látszik (a füst „teteje” a
# plan_check-ben a legmagasabb, ennél fedőbb pamacs felső széle)
SMOKE_VISIBLE_ALPHA = 0.15
_GOLDEN = 0.6180339887498949


def campfire(effect: Effect) -> bool:
    """Szfv k14 (#534): ég-e tűz a táborban (`params.campfire`)."""
    return bool((effect.params or {}).get("campfire"))


def campfire_smoke(effect: Effect) -> bool:
    """Szfv k16 (#552, rendező 2026-11-21: „a füstölés a nyitó jelenetben béna, ne legyen”): száll-e
    füst a tábortűz fölött (`params.smoke`, alapból igen – a többi város változatlan). `false`
    mellett a tűz ég, füst nincs (smoke_puffs üres, a Blender nem épít pamacsot)."""
    return campfire(effect) and bool((effect.params or {}).get("smoke", True))


def campfire_point(effect: Effect, grid=None) -> tuple[float, float]:
    """A tábortűz helye a tárgyak közt (nem egy sátor alatt). Rács nélkül a tárgyak helyének
    közepe; a jelenet rácsával (Szfv k15, #538: a k14-es tűz a tábor közepén a mocsár szélére
    esett) a szomszédos tárgyak közti felezőpontok közül a legmagasabb terepű – a víz lefelé
    gyűlik, a tábor legmagasabb pontja a legszárazabb (a plan_check „a tábortűz szárazon ég”
    ellenőrzi)."""
    pts = [centroid([tuple(p) for p in it["line"]]) for it in effect.items]
    mean = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    if grid is None or len(pts) < 2:
        return mean
    mids = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(pts, pts[1:], strict=False)]
    return max(mids, key=lambda p: (grid.sample(*p), -math.dist(p, mean)))


def campfire_base(effect: Effect, grid) -> tuple[float, float, float]:
    """Szfv k15 (#538): a tábortűz talppontja (x, y, z) a jelenet rácsán (campfire_point). A `grid`
    a Blender és a plan_check nagyított terepe (HeightGrid.exaggerated): a z a terep magassága,
    további túlzás nélkül – a k14-es `grid.sample(x, y) * exaggeration` a tüzet 118 m-rel a tábor
    fölé emelte. A Blender (scenekit.effects.build_campfire) és a plan_check ezt az egy pontot
    használja."""
    x, y = campfire_point(effect, grid)
    return x, y, grid.sample(x, y)


def camp_level(effect: Effect, frame: float) -> float:
    """A tábor szintje a kockán (0..1): a tárgyak szintjének (item_level) átlaga – a tűz és a füst
    a táborral nő ki és süllyed el."""
    if not effect.items:
        return 0.0
    return sum(item_level(it, frame) for it in effect.items) / len(effect.items)


def flame_flicker(frame: int) -> float:
    """A láng lobogása (0,6–1,1): két, egymáshoz nem illő szinusz – kockánként változik."""
    return 0.85 + 0.15 * math.sin(frame * 0.9) + 0.1 * math.sin(frame * 2.3 + 1.1)


def _puff_phase(k: int) -> float:
    """A `k`. pamacs fázis-eltolása (0..1): az aranymetszés szerint, nem egyenletes közzel (#538: a
    k14-es egyenletes eltolás „gyöngysort” adott)."""
    return (k * _GOLDEN) % 1.0


def _puff_rate(k: int) -> float:
    """A `k`. pamacs tempószorzója (0,85–1,15): a pamacsok kissé eltérő ütemben szállnak."""
    return 1.0 + 0.15 * math.sin(k * 2.1 + 0.4)


def smoke_puff(k: int, frame: int, fps: float) -> tuple[float, float, float, float, float]:
    """A `k`. füstpamacs a kockán: (dx, dy, dz a tűz fölötti láng tetejétől méterben, sugár
    méterben, relatív áttetszőség 0..1; a tábor szintje nélkül). Szfv k15 (#538): a pamacs
    felfelé lassul, a szél feljebb erősebben sodorja, egyenként imbolyog, a sugara nő, az
    áttetszősége fogy – a ciklus végére eloszlik (és a már halvány pamacs össze is húzódik: a
    következő ciklus a tűz fölött kicsiből indul, nem ugrik)."""
    from .interp import smoothstep

    u = (_puff_phase(k) + frame / (CAMPFIRE_CYCLE_S * fps) * _puff_rate(k)) % 1.0
    r0, r1 = CAMPFIRE_PUFF_M
    grow = smoothstep(min(u / 0.08, 1.0))  # a tűz fölött kicsiből nő (nem ugrik be)
    shrink = 1.0 - smoothstep((u - CAMPFIRE_SHRINK_FROM) / (1.0 - CAMPFIRE_SHRINK_FROM))
    alpha = smoothstep(min(u / 0.06, 1.0)) * (1.0 - u) ** CAMPFIRE_THIN_POW
    wind = u ** CAMPFIRE_DRIFT_POW
    wx = CAMPFIRE_WANDER_M * u * math.sin(2.0 * math.pi * 1.5 * u + k * 1.9)
    wy = CAMPFIRE_WANDER_M * u * math.cos(2.0 * math.pi * 1.2 * u + k * 2.7)
    return (CAMPFIRE_DRIFT_M[0] * wind + wx, CAMPFIRE_DRIFT_M[1] * wind + wy,
            CAMPFIRE_RISE_M * (1.0 - (1.0 - u) ** CAMPFIRE_RISE_POW),
            (r0 + (r1 - r0) * math.sqrt(u)) * grow * shrink, alpha)


def smoke_puffs(effect: Effect, base: tuple[float, float, float], frame: int, timeline: Timeline
                ) -> list[tuple[tuple[float, float, float], float, float]]:
    """Szfv k15 (#538): a tábortűz füstpamacsai a kockán, ahogy a Blender kulcsolja: (középpont a
    világban, sugár m, relatív áttetszőség) – a sugár és az áttetszőség a tábor szintjével
    (camp_level) szorozva, a fázis a zárásban a nyitóé (campfire_phase)."""
    if not campfire_smoke(effect):
        return []
    x, y, z = base
    level = camp_level(effect, frame)
    phase = campfire_phase(frame, timeline)
    out = []
    for k in range(CAMPFIRE_PUFFS):
        dx, dy, dz, r, alpha = smoke_puff(k, phase, timeline.fps)
        out.append(((x + dx, y + dy, z + CAMPFIRE_FLAME_M + dz), r * level, alpha * level))
    return out


def campfire_phase(frame: int, timeline: Timeline) -> int:
    """A tűz és a füst fázisának kockája: a filmen önmaga, a prológusban (a zárás táborában) úgy
    eltolva, hogy a zárókocka fázisa a nyitókockáé legyen – a zárókép a nyitókép (#536/3: a
    zárókocka legfeljebb 1 szintre a nyitótól; a füst más fázisa a pamacsok helyén eltérne)."""
    if frame <= timeline.frame_end:
        return frame
    return frame - timeline.last_frame + timeline.frame_start


def campfire_frames(effect: Effect, timeline: Timeline) -> list[int]:
    """A kockák, amelyeken a tábor (és így a tűz) legalább részben áll – a Blender ezeken
    kulcsol, előttük és utánuk 0-s mérettel."""
    return [f for f in range(timeline.frame_start, timeline.last_frame + 1)
            if camp_level(effect, f) > 0.0]


def closing_rise(item: dict, timeline: Timeline) -> list[int] | None:
    """Szfv k13 (#530): a `closing` effekt tárgyának újbóli kinövése a visszatekerésben ([kezdő,
    záró kocka]): az első prológuskocka, ahol a visszatekert év a süllyedés kezdetének éve alá ér,
    onnan SETTLERS_RISE_S filmidő alatt (legfeljebb a prológus utolsó kockájáig); None, ha nincs
    prológus, vagy a visszatekerés nem ér vissza ide."""
    if not timeline.prologue_frames:
        return None
    year = timeline.year_at(item["sink"][0])
    last = timeline.last_frame
    start = next((f for f in range(timeline.frame_end + 1, last + 1)
                  if timeline.year_at(f) <= year), None)
    if start is None:
        return None
    end = min(settler_frame(start + SETTLERS_RISE_S * timeline.fps), last)
    # Szfv k14 (#537, Codex k13 P2, settlers.py:127): ha a visszatekerés csak az utolsó kockán ér a
    # süllyedés évére, a kinövés nulla hosszú ([last, last]) volt, és a tábor a zárókockán sem
    # látszott (a shape_keys a 0-s kulcsot tartotta meg, az item_level 0-t adott). A kinövés
    # legalább egy kocka: egy kockával korábban indul (a film utolsó kockája előtt még nem a
    # kezdőév, de a tábor a zárókockán áll)
    if end <= start:
        start = max(timeline.frame_end + 1, end - 1)
    return [start, end]


def ready_frame(effect: Effect, window: tuple[float, float], fps: float) -> float:
    """A határidő, amikorra minden tárgy áll (a prepare és a plan_check közös mércéje): álló
    sornál SETTLERS_LEAD_S-mal a cím előtt; menetelő sornál (march_m) a cím elején, a kiinduló
    helyén (a cím előtt még nincs ott: kritika-szekesfehervar-k5 P2-1)."""
    return window[0] - (0.0 if march_m(effect) > 0 else SETTLERS_LEAD_S) * fps


def item_position(item: dict, frame: float) -> tuple[float, float]:
    """A tárgy közepe a kockán: a menet kulcsai (`track`: [kocka, x, y]) között lineárisan (mint
    a Blenderben), előtte az első, utána az utolsó helyén; menet nélkül a `line` közepe."""
    track = item.get("track")
    if not track:
        return centroid([tuple(p) for p in item["line"]])
    if frame <= track[0][0]:
        return track[0][1], track[0][2]
    for (f0, x0, y0), (f1, x1, y1) in zip(track, track[1:], strict=False):
        if frame <= f1:
            t = (frame - f0) / max(f1 - f0, 1e-9)
            return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
    return track[-1][1], track[-1][2]


def settler_frame(frame: float) -> int:
    """A tárgy kulcskockája: egészre lefelé (Codex k21 #2: a két tizedesre kerekített kinövés vége
    a határidő mögé csúszhatott, és a Blender is egészre kerekít). Lefelé: a kinövés a cím előtti
    határidőig, a süllyedés a ház kinövésének kezdetéig kész."""
    return math.floor(frame + 1e-9)


def _nearest_along(lines, x: float, y: float) -> tuple[int, float]:
    """(a vonal sorszáma, a legközelebbi pont távolsága a vonal elejétől) a (x, y)-hoz."""
    best = (math.inf, 0, 0.0)
    for i, line in enumerate(lines):
        s = 0.0
        for a, b in zip(line, line[1:], strict=False):
            n = math.dist(a, b)
            if n > 0:
                t = max(0.0, min(1.0, ((x - a[0]) * (b[0] - a[0]) + (y - a[1]) * (b[1] - a[1]))
                                 / (n * n)))
                d = math.dist((x, y), (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
                if d < best[0]:
                    best = (d, i, s + t * n)
            s += n
    return best[1], best[2]


def settlers_title_window(effect: Effect, timeline: Timeline) -> tuple[float, float] | None:
    """A telepesek fejezetcímének (az effekt idejébe eső legkorábbi látható cím,
    Timeline.visible_captions) látszási ablaka a lead_s-sel együtt (title_window; Codex k21 #3:
    a caption_window a cím korábbi megjelenését nem látta), vagy None."""
    caps = timeline.visible_captions(effect.year, effect.year + effect.years)
    if not caps:
        return None
    return timeline.title_window(min(caps, key=lambda c: c.year))


def _slots(effect: Effect, lines) -> tuple[list[tuple[float, float]], list[float]]:
    """A cél (az effekt helye) előtti ősi útszakasz és rajta a tárgyak helye (a vonal elejétől,
    SETTLERS_SPACING_M-enként dél felé; a vonalak a déli végüktől futnak: scene.chain_ways)."""
    i, s0 = _nearest_along(lines, effect.x, effect.y)
    line = lines[i]
    slots = [s0 - k * SETTLERS_SPACING_M for k in range(SETTLERS_ITEMS)]
    return line, [s for s in slots if 0.0 <= s <= line_length(line)]


def _schedule(effect: Effect, timeline: Timeline) -> tuple[float, float, float]:
    """(az első és az utolsó tárgy kinövésének kezdete, a süllyedés legkésőbbi vége): a
    fejezetcímhez kötve filmidőben (a gyors 17. században az effekt évei a cím előtt egy kockára
    esnének), cím nélkül az effekt éveiben."""
    fps = timeline.fps
    end = timeline.frame_at(effect.year + effect.years)
    window = settlers_title_window(effect, timeline)
    if window is not None:
        last = window[0] - (SETTLERS_LEAD_S + SETTLERS_RISE_S) * fps
        if last < timeline.frame_start:
            # k4 (#459): a fejezetcím a film elején (a határidő a film előtt) – az érkezésre nincs
            # idő – a film első kockáján már mind áll (a kinövés a film előtt ér véget)
            done = timeline.frame_start - SETTLERS_RISE_S * fps
            return done, done, max(end, window[1])
        if march_m(effect) > 0:  # k6 (#486): a cím elejére mind kinő (a kiinduló helyén)
            last = ready_frame(effect, window, fps) - SETTLERS_RISE_S * fps
        first = max(last - SETTLERS_SPREAD_S * fps, timeline.frame_start)
        end = max(end, window[1])  # a cím alatt még állnak
    else:
        first, last = timeline.frame_at(effect.year), end
    return first, max(last, first), end


def _clear_frame(at: tuple[float, float], houses, default: float) -> float:
    """A süllyedés vége: a SETTLERS_CLEAR_M-es körben álló első ház kinövésének kezdete (szigorúbb,
    mint a vége: a növő ház se lógjon bele), legfeljebb `default`. `houses`: (közép, kezdőkocka)."""
    return min([default, *(start for c, start in houses
                           if math.dist(c, at) <= SETTLERS_CLEAR_M)])


def settler_items(effect: Effect, lines, buildings: list[dict], timeline: Timeline
                  ) -> list[dict]:
    """A szekerek és sátrak az ősi úton (_slots), felváltva az út két oldalán, a fajta párosával
    váltakozik (Google k21 #12: két sátor, két szekér – így mindkét oldalon van mindkettő). A
    legtávolabbi jelenik meg először (Buda felől érkeznek), SETTLERS_SPREAD_S alatt egyenként, az
    utolsó is SETTLERS_LEAD_S-sel a fejezetcím előtt; a tárgy a körében álló első ház kinövésének
    kezdetére elsüllyed (nincs egymásba lógó test). Kimarad, ahol ehhez nincs idő (a környéke
    már beépült). Eredmény: {kind, line: [[x, y], [x, y]], width, height, rise: [kocka, kocka],
    sink: [kocka, kocka]} egész kockákkal (settler_frame)."""
    lines = [[tuple(p) for p in line] for line in lines if len(line) >= 2]
    if not lines:
        return []
    line, slots = _slots(effect, lines)
    if not slots:
        return []
    fps = timeline.fps
    first, last, default_end = _schedule(effect, timeline)
    houses = [(centroid([tuple(p) for p in b["footprint"]]), timeline.frame_at(grow_start_year(b)))
              for b in buildings]
    march = march_m(effect)
    window = settlers_title_window(effect, timeline) if march > 0 else None
    out = []
    n = len(slots)
    for k, s in enumerate(slots):
        cx, cy, dx, dy = _slot_place(line, s, k)
        kind = "tent" if k // 2 % 2 == 0 else "wagon"
        w, length, h = (v * item_scale(effect) for v in (TENT_M if kind == "tent" else WAGON_M))
        # a legtávolabbi (a sor vége) jelenik meg először
        rise_start = settler_frame(first + (last - first) * ((n - 1 - k) / (n - 1) if n > 1
                                                             else 0.0))
        rise_end = settler_frame(rise_start + SETTLERS_RISE_S * fps)
        sink_end = settler_frame(_clear_frame((cx, cy), houses, default_end))
        track = None
        if window is not None:  # k6 (#486): a menet a cím alatt (a kiinduló helyről a slotra)
            if s - march < 0.0:
                continue  # a vonal eleje előtt: nincs honnan érkeznie
            track = _march_track(line, s, k, march, window, fps)
            # k8 (#499): a megérkezés után SETTLERS_SETTLE_S-ig áll, majd a helyén kinövő házba
            # olvad (a süllyedés és a kinövés ugyanazon a SETTLERS_MELT_S-on); az addig kinövő
            # ház 30 m-es köre továbbra is korábbra hozza
            settle = settle_frame(track, timeline, settle_s(effect))
            if not any(settle - 1 <= start <= settle + SETTLERS_MELT_S * fps + 1
                       and math.dist(c, (track[-1][1], track[-1][2])) <= SETTLERS_HOME_M
                       for c, start in houses):
                continue  # a helyén nem nő ki ház (settle_homes): nyomtalanul tűnne el
            sink_end = settler_frame(_clear_frame(
                (cx, cy), [h for h in houses if h[1] < settle], settle + SETTLERS_MELT_S * fps))
            # a menet útján álló ház körében sem halad át (a süllyedés a kinövés kezdetére); a
            # megérkezés utáni ház nem az útján nő (a helyén a fenti kör, k8 #499)
            early = [h for h in houses if h[1] <= track[-1][0]]
            sink_end = min(sink_end, *(settler_frame(_clear_frame((x, y), early, sink_end))
                                       for _f, x, y in track))
            if sink_end <= track[-1][0]:
                continue  # a menet közben nőne ki egy ház a sor útjába
        if sink_end - rise_end < SETTLERS_STAY_S * fps:
            continue
        sink_s = SETTLERS_MELT_S if track is not None else SETTLERS_SINK_S
        sink_start = max(rise_end, settler_frame(sink_end - sink_s * fps))
        hl = length / 2
        item = {"kind": kind,
                "line": [[round(cx - dx * hl, 2), round(cy - dy * hl, 2)],
                         [round(cx + dx * hl, 2), round(cy + dy * hl, 2)]],
                "width": w, "height": h,
                "rise": [rise_start, rise_end], "sink": [sink_start, sink_end]}
        if track is not None:
            item["track"] = track
        if (effect.params or {}).get("closing") and \
                (back := closing_rise(item, timeline)) is not None:
            item["back"] = back
        out.append(item)
    return out


def settle_frame(track: list, timeline: Timeline, settle: float = SETTLERS_SETTLE_S) -> int:
    """k8 (#499): a menetelő tárgy eltűnésének (és a helyén kinövő házaknak) kezdete: a
    megérkezés (a `track` utolsó kulcsa) után `settle` (alapból SETTLERS_SETTLE_S) s-mal, vagy ha
    ott az év áll (a cím tartása), az első kocka, ahonnan a SETTLERS_MELT_S alatt halad – a ház
    évben nő ki."""
    fps = timeline.fps
    melt = SETTLERS_MELT_S * fps
    f = settler_frame(track[-1][0] + settle * fps)
    while (f < timeline.last_frame
           and timeline.year_at(f + melt) - timeline.year_at(f) < MELT_MIN_YEARS):
        f += 1
    return f


MELT_MIN_YEARS = 0.05  # a házak kinövése legalább ennyi év (különben a Grow node nem mozdul)


def arrival_places(effect: Effect, lines, timeline: Timeline) -> tuple[float, list] | None:
    """(a megérkezés kockája, a tárgyak érkezési helyei) a menetelő sornál, vagy None (nincs
    menet, cím vagy út). A settler_items helyei, a házak kiszűrése nélkül."""
    lines = [[tuple(p) for p in line] for line in lines if len(line) >= 2]
    window = settlers_title_window(effect, timeline)
    if not lines or window is None or march_m(effect) <= 0:
        return None
    line, slots = _slots(effect, lines)
    tracks = [_march_track(line, s, k, march_m(effect), window, timeline.fps)
              for k, s in enumerate(slots) if s - march_m(effect) >= 0.0]
    if not tracks:
        return None
    return tracks[0][-1][0], [(t[-1][1], t[-1][2]) for t in tracks]


def settle_homes(effect: Effect, lines, buildings: list[dict], timeline: Timeline,
                 ground=None) -> list[dict]:
    """k8 (#499): a menetelő telepesek háza – a tárgyak érkezési helyeitől SETTLERS_HOME_M-en
    belül álló, becsült évű (year_source „proxy”), később épülő, legfeljebb SETTLERS_HOME_MAX_M2-es,
    a `year_floor` évkorlátját tartó házak. k9 (#506): előbb a sor közepétől SETTLERS_HOME_M-en
    belüli legnagyobb, legalább SETTLERS_HOME_MIN_M2-es házak (home_range()[0]-ig), aztán a nem
    fedett helyeken tárgyanként a legközelebbi, legfeljebb home_range()[1]. A kinövésük a
    settle_frame-en kezdődik, SETTLERS_MELT_S alatt (a `year` és a `grow_years` átírva,
    year_source = HOME_SOURCE). A prepare a raszterrétegek (udvarok) előtt hívja, hogy az udvar is
    a házzal jöjjön. k10 (#512): ha a tárgyak helyén (SETTLERS_HOME_AT_M) nincs legalább
    SETTLERS_HOME_MIN_M2-es ház, a legközelebbi választott (vagy onnan vett) ház alapja
    widened_home-mal nő; a `ground(ring)` (a prepare-ben HeightGrid.min_under) a talpszintje.
    Eredmény: a módosított sorok."""
    from .osm import signed_area

    got = arrival_places(effect, lines, timeline)
    if got is None:
        return []
    arrive, places = got
    fps = timeline.fps
    start = settle_frame([[arrive, 0.0, 0.0]], timeline, settle_s(effect))
    y0 = timeline.year_at(start)
    y1 = timeline.year_at(start + SETTLERS_MELT_S * fps)
    if y1 <= y0:
        return []
    pool = []
    for b in buildings:
        area = abs(signed_area([tuple(p) for p in b["footprint"]]))
        # k9 (Codex k8 P2, settlers.py:285): a korábbra hozott ház a helyi évkorlátját (year_floor:
        # történeti zóna, feltöltés, a bazilika alaprajza) nem lépheti át
        if (b.get("year_source") != "proxy" or b["year"] <= y1
                or y1 < b.get("year_floor", -math.inf) or area > SETTLERS_HOME_MAX_M2):
            continue
        c = centroid([tuple(p) for p in b["footprint"]])
        if any(math.dist(c, p) <= SETTLERS_HOME_M for p in places):
            pool.append((c, b, area))
    lo, hi = home_range(effect)
    # k9 (#506, kritika k8 P2-2): előbb a helyek körében álló legnagyobb, legalább
    # SETTLERS_HOME_MIN_M2-es házak (a képen olvasható tető; a k8 két háza 24 és 122 m²-es volt) …
    # a sor közepétől SETTLERS_HOME_M-en belül: a sor végének helye a menet miatt elmaradhat
    # (settler_items), az ott álló ház a tárgyaktól messze nőne ki
    mid = centroid(places)
    big = sorted((i for i, (c, _b, a) in enumerate(pool)
                  if a >= SETTLERS_HOME_MIN_M2 and math.dist(c, mid) <= SETTLERS_HOME_M),
                 key=lambda i: -pool[i][2])[:lo]
    homes: list[tuple[tuple[float, float], dict]] = [pool[i][:2] for i in big]
    pool = [x for i, x in enumerate(pool) if i not in big]
    # … aztán a nem fedett helyeken tárgyanként a legközelebbi (k8 #499), hogy egy tárgy se
    # tűnjön el ház nélkül
    for place in places:
        if len(homes) >= hi:
            break
        if any(math.dist(c, place) <= SETTLERS_HOME_M for c, _b in homes):
            continue
        near = [(math.dist(c, place), i) for i, (c, _b, _a) in enumerate(pool)
                if math.dist(c, place) <= SETTLERS_HOME_M]
        if near:
            homes.append(pool.pop(min(near)[1])[:2])
    # k10 (#512): legalább egy olvasható ház a tárgyak egyikének helyén (SETTLERS_HOME_AT_M)
    def at_place(c) -> float:
        return min(math.dist(c, p) for p in places)

    ready = sorted((at_place(c), k) for k, (c, b) in enumerate(homes)
                   if abs(signed_area([tuple(p) for p in b["footprint"]])) >= SETTLERS_HOME_MIN_M2
                   and at_place(c) <= SETTLERS_HOME_AT_M)
    target = homes[ready[0][1]][1] if ready else None
    if target is None:
        near = sorted((at_place(c), k) for k, (c, _b) in enumerate(homes)
                      if at_place(c) <= SETTLERS_HOME_AT_M)
        if not near and len(homes) < hi:
            spare = sorted((at_place(c), i) for i, (c, _b, _a) in enumerate(pool)
                           if at_place(c) <= SETTLERS_HOME_AT_M)
            if spare:
                homes.append(pool.pop(spare[0][1])[:2])
                near = [(spare[0][0], len(homes) - 1)]
        if near:
            target = homes[near[0][1]][1]
    if target is not None:
        # k11 (#520): a szomszéd telepesházakkal azonos (befoglaló) méretű. Szfv k12 (#529, Codex
        # k11 settlers.py:362): a kész, legalább SETTLERS_HOME_MIN_M2-es célház is – a k11-ben
        # megkerülte a szélesítést, és a nála jóval nagyobb szomszéd mellett a check_settlers bukott
        area, ratio = peer_home_size([[tuple(p) for p in o["footprint"]]
                                      for _c, o in homes if o is not target])
        length, width = outline_rect(target["footprint"])
        if length * width < area * SETTLERS_HOME_PEER_SHARE - 1e-6:
            b = target
            others = [[tuple(p) for p in o["footprint"]] for o in buildings if o is not b]
            if (ring := widened_home(b["footprint"], others, area, ratio)) is not None:
                b["footprint_source"] = {"from": HOME_SOURCE,
                                         "area_m2": round(abs(signed_area(
                                             [tuple(p) for p in b["footprint"]])), 1)}
                b["footprint"] = [[round(x, 2), round(y, 2)] for x, y in ring]
                if ground is not None:
                    b["base_z"] = round(min(b["base_z"], ground(ring)), 2)
    if target is not None:
        # a teteje az év legpirosabb cserépszíne (style.brightest_roof): a sorsolt tompa szín a
        # 25%-os képen nem piros. k11 (#518, Codex k10 P2, settlers.py:360): a méretnöveléstől
        # függetlenül – a már elég nagy közeli ház tompa teteje is bukná a check_settlers-t
        target["roof_rgb"] = list(brightest_roof(y1))
    # Szfv k16 (3. kör): a kerekített év és hossz kinövési kezdete (year − grow_years) nem eshet a
    # settle_frame elé – a round(y1 − y0) felfelé kerekítve 2288,9993-ra tette a 2289-es kezdetet,
    # és a settler_items a tárgyat egy kockával a megérkezés + SETTLERS_SETTLE_S előtt süllyesztette
    # (1700: 2,9 s < 3,4 s). A hossz lefelé kerekítve: a kezdet ≥ y0.
    year = round(y1, 4)
    grow = math.floor((year - y0) * 1e4) / 1e4
    for _c, b in homes:
        b["year"], b["grow_years"] = year, grow
        b["year_source"] = HOME_SOURCE
    return [b for _c, b in homes]


def outline_rect(ring) -> tuple[float, float]:
    """k11 (#520): a gyűrű legkisebb területű, valamelyik oldalával párhuzamos befoglaló
    téglalapjának (hossz, szélesség) mérete méterben – egy ház „látszó mérete” (az L alakú ház
    a képen a befoglalójánál alig kisebb)."""
    ring = [tuple(p) for p in ring]
    best = None
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1], strict=True):
        n = math.dist((ax, ay), (bx, by))
        if n < 1e-9:
            continue
        ux, uy = (bx - ax) / n, (by - ay) / n
        s = [x * ux + y * uy for x, y in ring]
        t = [-x * uy + y * ux for x, y in ring]
        a, b = max(s) - min(s), max(t) - min(t)
        if best is None or a * b < best[0] * best[1]:
            best = (a, b)
    if best is None:
        return 0.0, 0.0
    return max(best), min(best)


def peer_home_size(peers) -> tuple[float, float]:
    """k11 (#520, kritika k10: a szélesített 230 m²-es ház tetején 16 piros pixel, a szomszéd
    telepesházén 25): a szélesített ház területe és aránya – a legnagyobb szomszéd telepesház
    befoglaló téglalapjáé (outline_rect), legalább SETTLERS_HOME_WIDE_M2, legfeljebb
    SETTLERS_HOME_MAX_M2; szomszéd nélkül SETTLERS_HOME_WIDE_M2 és SETTLERS_HOME_WIDE_RATIO."""
    dims = [outline_rect(p) for p in peers if len(p) >= 3]
    length, width = max(dims, key=lambda d: d[0] * d[1], default=(0.0, 0.0))
    if length * width <= SETTLERS_HOME_WIDE_M2 or width <= 0:
        return SETTLERS_HOME_WIDE_M2, SETTLERS_HOME_WIDE_RATIO
    return min(length * width, SETTLERS_HOME_MAX_M2), length / width


def widened_home(footprint, others: list[list[tuple[float, float]]],
                 area: float = SETTLERS_HOME_WIDE_M2, ratio: float = SETTLERS_HOME_WIDE_RATIO
                 ) -> list[tuple[float, float]] | None:
    """k10 (#512) [illusztráció]: a kis telepesház helyén egy `area` m²-es (alapból
    SETTLERS_HOME_WIDE_M2; legalább SETTLERS_HOME_MIN_M2-es) téglalap a régi súlypontjával és
    leghosszabb oldalának irányával, `ratio` (hossz / szélesség) arányban, ami a többi épülettől
    (`others`) legalább SETTLERS_HOME_GAP_M-re marad; None, ha ekkora sem fér el. k11 (#520): a
    settle_homes a szomszéd telepesház méretét adja (peer_home_size)."""
    ring = [tuple(p) for p in footprint]
    cx, cy = centroid(ring)
    (ax, ay), (bx, by) = max(zip(ring, ring[1:] + ring[:1], strict=True),
                             key=lambda e: math.dist(*e))
    n = math.dist((ax, ay), (bx, by)) or 1.0
    ux, uy = (bx - ax) / n, (by - ay) / n
    # k11 (#518, Codex k10 P2, settlers.py:403): a szűrés a befoglaló téglalapon (a k10 csak a
    # 80 m-en belüli csúcsokat nézte: a távoli csúcsú hosszú épület kimaradt), a döntés pontos
    # poligonmetszés és -távolság (_rings_closer)
    reach = math.sqrt(area) * (1 + ratio) + SETTLERS_HOME_GAP_M
    near = [o for o in others if o and _bbox_dist((cx, cy), o) <= reach]
    while area >= SETTLERS_HOME_MIN_M2:
        half_l = math.sqrt(area * ratio) / 2
        half_w = math.sqrt(area / ratio) / 2
        out = [(cx + sl * half_l * ux - sw * half_w * uy, cy + sl * half_l * uy + sw * half_w * ux)
               for sl, sw in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        if not any(_rings_closer(out, o, SETTLERS_HOME_GAP_M) for o in near):
            return out
        area -= 10.0
    return None


def _bbox_dist(p: tuple[float, float], ring) -> float:
    """A pont távolsága a gyűrű befoglaló téglalapjától (0, ha benne van)."""
    xs, ys = [q[0] for q in ring], [q[1] for q in ring]
    dx = max(min(xs) - p[0], 0.0, p[0] - max(xs))
    dy = max(min(ys) - p[1], 0.0, p[1] - max(ys))
    return math.hypot(dx, dy)


def _segments_cross(a, b, c, d) -> bool:
    """Az ab és a cd szakasz belül metszi egymást (az érintést a távolság fogja meg)."""
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return (side(c, d, a) * side(c, d, b) < 0) and (side(a, b, c) * side(a, b, d) < 0)


def _rings_closer(a: list, b: list, gap: float) -> bool:
    """A két poligon (gyűrű) metszi egymást, egyik a másikban van, vagy a határuk `gap`-nél
    közelebb fut. Pontos: a nem metsző szakaszpárok legkisebb távolsága egy végpontnál van, a
    distance_to_ring a belső pontra 0."""
    from .geo import distance_to_ring

    ea = list(zip(a, a[1:] + a[:1], strict=True))
    eb = list(zip(b, b[1:] + b[:1], strict=True))
    if any(_segments_cross(p, q, r, s) for p, q in ea for r, s in eb):
        return True
    return (min(distance_to_ring(p, b) for p in a) < gap
            or min(distance_to_ring(p, a) for p in b) < gap)


def _slot_place(line, s: float, k: int) -> tuple[float, float, float, float]:
    """A `k`. tárgy közepe és iránya (cx, cy, dx, dy) a vonal `s` pontjánál, felváltva az út két
    oldalán (SETTLERS_SIDE_M)."""
    (px, py), (dx, dy) = point_and_direction_along(line, s)
    side = SETTLERS_SIDE_M * (1 if k % 2 == 0 else -1)
    return px - dy * side, py + dx * side, dx, dy  # balra (+) vagy jobbra (−) az úttól


def _march_track(line, s: float, k: int, march: float, window: tuple[float, float],
                 fps: float) -> list[list[float]]:
    """A `k`. tárgy menetének kulcsai [kocka, x, y]: a cím elejétől (window[0]) a cím vége előtti
    SETTLERS_ARRIVE_S-ig a vonalon `s - march`-ból `s`-be, lassulva (smoothstep), MARCH_KEY_FRAMES
    kockánként; a pont a tárgy oldalra tolt helye (_slot_place)."""
    from .interp import smoothstep

    f0 = settler_frame(window[0])
    f1 = max(f0 + 1, settler_frame(window[1] - SETTLERS_ARRIVE_S * fps))
    frames = [*range(f0, f1, MARCH_KEY_FRAMES), f1]
    out = []
    for f in frames:
        t = smoothstep((f - f0) / (f1 - f0))
        x, y, _dx, _dy = _slot_place(line, s - march * (1.0 - t), k)
        out.append([f, round(x, 2), round(y, 2)])
    return out


def item_level(item: dict, frame: float) -> float:
    """A tárgy alakszintje (0: a föld alatt, 1: áll) a kockán – a Blender alakkulcsaival azonos
    lineáris kulcsokon."""
    (a, b), (c, d) = item["rise"], item["sink"]
    if (back := item.get("back")) and frame > back[0]:  # Szfv k13: a zárás tábora
        return min((frame - back[0]) / max(back[1] - back[0], 1e-6), 1.0)
    if back and back[1] <= back[0] and frame >= back[0]:  # Szfv k14: nulla hosszú kinövés
        return 1.0
    if frame <= a or frame >= d:
        return 0.0
    if frame < b:
        return (frame - a) / max(b - a, 1e-6)
    if frame > c:
        return (d - frame) / max(d - c, 1e-6)
    return 1.0


def shape_keys(item: dict, frame_start: int) -> list[tuple[int, float]]:
    """A tárgy alakkulcsai a Blendernek (kocka, szint), a `frame_start`-tól növekvő kockákkal,
    az item_level-lel azonos lineáris szakaszokkal. Szfv k13 (#530): a film előtt kinőtt tárgy
    (rise a frame_start előtt) a film első kockáján már áll – a régi kulcssor (frame_start, 0) után
    a film előtti kulcsot is beírta, és a tábor a nyitókockán rejtve volt; a `back` a zárás
    tábora."""
    (a, b), (c, d) = item["rise"], item["sink"]
    pts = [(a, 0.0), (b, 1.0), (c, 1.0), (d, 0.0)]
    if back := item.get("back"):
        # Szfv k14 (#537): a nulla hosszú kinövés (back[0] == back[1]) a kockáján már áll – a
        # 0-s kulcs egy kockával korábbra kerül (a 0-s kulcs nem nyomhatja el az 1-est)
        pts += [(min(back[0], back[1] - 1), 0.0), (back[1], 1.0)]
    out = [(frame_start, item_level(item, frame_start))]
    for f, v in pts:
        if f > frame_start and f > out[-1][0]:
            out.append((f, v))
    return out
