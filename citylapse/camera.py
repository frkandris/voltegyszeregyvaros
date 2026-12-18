"""Kameratúra (a Latos-videók mintájára): fejezetenként egy beállítás (célpont, irány,
dőlés, távolság); a kamera odarepül, kitart, amíg a cím olvasható, majd továbbrepül,
vágás nélkül. Az egymást követő áttekintő képek között lassan sodródik."""

import math
from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cache, lru_cache
from typing import NamedTuple

from .interp import smoothstep
from .photos import MATCH_OUT

Vec3 = tuple[float, float, float]
Pose = tuple[Vec3, Vec3]  # (kamera helye, célpont)


@dataclass(frozen=True)
class CameraKey:
    frame: int
    location: Vec3
    target: Vec3


@dataclass(frozen=True)
class Shot:
    """Kamerabeállítás: a célpontot (x, y, a terep fölött `lift` méterrel) `heading`
    irányból (fok, 0 = észak felé néz, 90 = kelet felé), `pitch` fokkal lefelé nézve,
    `distance` méterről mutatja."""

    x: float
    y: float
    heading: float = 20.0
    pitch: float = 35.0
    distance: float = 1500.0
    lift: float = 15.0
    from_xy: tuple[float, float] | None = None  # fotó nézőpontja: a kamera itt áll
    eye: float = 1.7  # a nézőpont talaja fölötti szemmagasság (from_xy esetén)


def shot_pose(shot: Shot, ground_z: float, from_ground_z: float | None = None) -> Pose:
    """A kamera helye és célpontja. `from_xy` esetén (illesztett fotó) a kamera pontosan
    a fotó nézőpontjában áll, a saját talaja (`from_ground_z`) fölött `eye` méterrel, és a
    célpontra néz; különben irány/dőlés/távolság a célponttól."""
    target = (shot.x, shot.y, ground_z + shot.lift)
    if shot.from_xy is not None:
        base = ground_z if from_ground_z is None else from_ground_z
        return (shot.from_xy[0], shot.from_xy[1], base + shot.eye), target
    h, p = math.radians(shot.heading), math.radians(shot.pitch)
    horizontal = shot.distance * math.cos(p)
    location = (target[0] - horizontal * math.sin(h), target[1] - horizontal * math.cos(h),
                target[2] + shot.distance * math.sin(p))
    return location, target


PATH_SAMPLES = 64  # a pálya görbéjének mintái csomópont-szakaszonként (ívhossz-táblázat)


def _centripetal(p0: Vec3, p1: Vec3, p2: Vec3, p3: Vec3, u: float) -> Vec3:
    """Centripetális Catmull–Rom-ív a `p1`–`p2` szakaszon (`u` 0..1): nem hurkol, nem
    lő túl a közeli csomópontoknál (a pálya lassú, rövid nézési szakaszai)."""
    def knot(t: float, a: Vec3, b: Vec3) -> float:
        return t + max(math.dist(a, b), 1e-6) ** 0.5
    t0 = 0.0
    t1 = knot(t0, p0, p1)
    t2 = knot(t1, p1, p2)
    t3 = knot(t2, p2, p3)
    t = t1 + (t2 - t1) * u

    def mix(a: Vec3, b: Vec3, ta: float, tb: float) -> Vec3:
        w = (t - ta) / (tb - ta)
        return tuple(x + (y - x) * w for x, y in zip(a, b, strict=True))
    a1, a2, a3 = mix(p0, p1, t0, t1), mix(p1, p2, t1, t2), mix(p2, p3, t2, t3)
    b1, b2 = mix(a1, a2, t0, t2), mix(a2, a3, t1, t3)
    return mix(b1, b2, t1, t2)


def _pchip(xs: list[float], ys: list[float]) -> "Callable[[float], float]":
    """Monoton, folytonos meredekségű köbös interpoláció (Fritsch–Carlson), a két végén 0
    meredekséggel (a pálya nyugalomból indul és oda érkezik): a haladás sosem fordul vissza."""
    n = len(xs)
    if any(b <= a for a, b in zip(xs, xs[1:], strict=False)):  # Fowler k29 P3-7: nullával osztott
        raise ValueError(f"a pálya csomópontjai egy kockára esnek: {xs}")
    sec = [(ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i]) for i in range(n - 1)]
    d = [0.0] * n
    for i in range(1, n - 1):
        if sec[i - 1] * sec[i] > 0:
            w1 = 2 * (xs[i + 1] - xs[i]) + (xs[i] - xs[i - 1])
            w2 = (xs[i + 1] - xs[i]) + 2 * (xs[i] - xs[i - 1])
            d[i] = (w1 + w2) / (w1 / sec[i - 1] + w2 / sec[i])

    def at(x: float) -> float:
        if x <= xs[0]:
            return ys[0]
        if x >= xs[-1]:
            return ys[-1]
        i = bisect_right(xs, x) - 1
        h = xs[i + 1] - xs[i]
        t = (x - xs[i]) / h
        t2, t3 = t * t, t * t * t
        return ((2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * d[i]
                + (-2 * t3 + 3 * t2) * ys[i + 1] + (t3 - t2) * h * d[i + 1])
    return at


def path_track(path: dict, frames: Iterable[int], frame_at: "Callable[[float], float]",
               ground: "Callable[[float, float], float]") -> dict[int, Pose]:
    """k29 (#344, rendező 2026-11-06: „végigviheted egy úton a kamerát … a templomoknál mindig
    arra néz, ahol épp kinő a templom, de közben folyamatosan megy az úton”, „nem kell
    megállnia”): megállás nélküli pálya a felvétel `path`-jén. A csomópontok (`knots`: év,
    célpont x/y, irány, dőlés, távolság – mint egy felvétel) kamerahelyein centripetális
    Catmull–Rom-görbe megy át; a kamera ezen az évükre ér a csomópontokhoz, a haladása (az
    ívhossz) monoton, folytonos sebességű (`_pchip`; a két végén nyugalomból indul, oda érkezik:
    a be- és kivezető út folytonos). A célpont a nézési ablakokban (`looks`: x, y, magasság,
    from–until év) a templom félmagassága; két ablak között a kamera haladásával együtt csúszik
    át (smoothstep), így a kamera és a célpont együtt mozdul, a kép nem fordul el hirtelen; az
    első ablak előtt és az utolsó után a csomópont célpontja (ha az ablak a pálya végéig ér: a
    templom). Kocka → (hely, célpont)."""
    knots = path["knots"]
    kf = [frame_at(k["year"]) for k in knots]
    poses = [shot_pose(Shot(x=k["x"], y=k["y"], heading=k["heading"], pitch=k["pitch"],
                            distance=k["distance"], lift=k.get("lift", 15.0)),
                       ground(k["x"], k["y"])) for k in knots]
    locs = [p[0] for p in poses]
    n = len(locs)
    ext = [locs[0], *locs, locs[-1]]
    curve: list[Vec3] = [locs[0]]
    for i in range(n - 1):
        p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
        if p0 == p1:  # a végeken a tükrözött szomszéd (egyenes indulás)
            p0 = tuple(2 * a - b for a, b in zip(p1, p2, strict=True))
        if p3 == p2:
            p3 = tuple(2 * a - b for a, b in zip(p2, p1, strict=True))
        curve += [_centripetal(p0, p1, p2, p3, j / PATH_SAMPLES)
                  for j in range(1, PATH_SAMPLES + 1)]
    arc = [0.0]
    for a, b in zip(curve, curve[1:], strict=False):
        arc.append(arc[-1] + math.dist(a, b))
    at_knot = [arc[i * PATH_SAMPLES] for i in range(n)]
    progress = _pchip(kf, at_knot)

    def location_at(s: float) -> Vec3:
        i = min(max(bisect_right(arc, s) - 1, 0), len(arc) - 2)
        span = arc[i + 1] - arc[i]
        return _lerp(curve[i], curve[i + 1], (s - arc[i]) / span if span > 0 else 0.0)

    looks = [((lk["x"], lk["y"], ground(lk["x"], lk["y"]) + lk["height"] / 2),
              frame_at(lk["from"]), frame_at(lk["until"])) for lk in path.get("looks", [])]
    # a célpont menetrendje: (kocka, pont) – a nézési ablakok két vége, és a pálya két vége
    # – a végeken a csomópont célpontja, hacsak egy nézési ablak odáig nem ér: akkor a templom
    # (rendező 2026-11-06, próbaklip: a kerekített utolsó kockán a célpont kb. 25 m-t ugrott)
    stops = [] if looks and looks[0][1] <= kf[0] else [(kf[0], poses[0][1])]
    for point, a, b in looks:
        stops += [(a, point), (b, point)]
    if not (looks and looks[-1][2] >= kf[-1]):
        stops.append((kf[-1], poses[-1][1]))

    def target(f: float) -> Vec3:
        for (f0, p0), (f1, p1) in zip(stops, stops[1:], strict=False):
            if f <= f1:
                if f1 <= f0 or p0 == p1:
                    return p1
                s0, s1 = progress(f0), progress(f1)  # a kamera haladásával együtt
                u = (progress(f) - s0) / (s1 - s0) if s1 - s0 > 1e-6 else (f - f0) / (f1 - f0)
                return _lerp(p0, p1, smoothstep(u))
        return stops[-1][1]

    return {f: (location_at(progress(f)), target(f)) for f in frames}


# a kamera a fejezet (a cím) végéig áll a felvételen (kritika-k8: 0,75-nél a cím alatt indult el)
CAMERA_HOLD_FRACTION = 1.0
VIEWPOINT_RISE_M = 120.0  # a fotós nézőpontja fölött ennyiről ereszkedik le / emelkedik fel
VIEWPOINT_RISE = (0.30, 0.45)  # a fejezet idejének arányai: emelkedés a fotó takarása alatt
VIEWPOINT_DESCENT_S = 1.5
VIEWPOINT_BACK, VIEWPOINT_UP = 1.8, 1.5  # a fotó utáni állás: ennyi × rise_m hátra és fel


def viewpoint_sequence(*, arrive: int, window: float, street: Pose, rise_m: float,
                       fps: int, descend: bool = True,
                       rise: bool = True) -> list[tuple[int, Pose]]:
    """Illesztett fotó (utcaszint): a kamera a nézőpont fölötti pontból függőlegesen
    ereszkedik le (nem repül át a házakon), érkezéskor beúszik a fotó; amíg a fotó teljesen
    takar (citylapse.photos.match_alpha), függőlegesen felemelkedik, és a fotó a magasból
    nézett városra tűnik vissza – onnan csak akkor indul tovább a túra, amikor a fotó már
    teljesen eltűnt (MATCH_OUT), különben a kép alatt elúszna a háttér."""
    (x, y, z), target = street
    # a fotó alatt (nem látszik) hátrébb és feljebb áll: utána nem meredeken a háztetőkre
    # néz, hanem ferdén a helyszínre (kritika-2 utáni próba: a Pestiskereszt felülnézete)
    dx, dy = target[0] - x, target[1] - y
    n = math.hypot(dx, dy) or 1.0
    back = VIEWPOINT_BACK * rise_m
    risen = ((x - dx / n * back, y - dy / n * back, z + VIEWPOINT_UP * rise_m), target)
    a, b = (arrive + round(f * window) for f in VIEWPOINT_RISE)
    gone = max(b, arrive + math.ceil(MATCH_OUT * window))
    # láncolt fotóknál (photos.match_chains) az első után nincs emelkedés, a második előtt
    # nincs leereszkedés: a kamera a takarás alatt utcaszinten megy át (kritika-4)
    # a leereszkedés is ferdén, hátulról-felülről indul (mint az emelkedés vége): függőlegesen
    # fölülről a fotó beúszása előtt óriás tetőlapok látszottak (kritika-ej3 P1-2)
    keys = [(arrive - round(VIEWPOINT_DESCENT_S * fps), risen)] if descend else []
    keys += [(arrive, street), (a, street)]
    return keys + ([(b, risen), (gone, risen)] if rise else [])


DRIFT_M = 300.0  # ennél kisebb elmozdulás: egyenletes sodródás; nagyobb: lágy utazás
# … de csak ha a célponttól mért távolsághoz képest is kicsi (6. kör: két közeli templomfelvétel
# közt a 250 m-es út lineárisan, egy kocka alatt indult és állt meg – rántás)
DRIFT_REL = 0.15
AERIAL_MIN_M = 200.0  # ennél távolabbi célpont: légi felvétel
SMOOTH_SIGMA_S = 0.35  # a kész pálya Gauss-simítása: a szakaszhatárok sebességtörései ellen


CRUISE_RAMP = 0.25  # a hosszú út elején és végén ennyi része gyorsít / lassít
# Szfv k16 (#542, a vágások nélkül: az 1788 → 1843-as és a záró út indulása 0,49–0,60 1/s²-tel
# gyorsult, legfeljebb 0,45): a `camera.eased_ramp_s` gyorsítása az út legfeljebb ennyi része
# (a CRUISE_RAMP helyett; eased_ramp_s nélkül nincs hatása)
RAMP_IN_MAX = 0.45
# k19 (#152, konkurencia-k18 P2-2): a megállás előtti érkezés lassulása legalább ennyi ideig tart …
# (k19, arXiv-k19 P1-1: 3,5 → 4,5 s – a folytonos pályán a látszó ívhossz szerinti lassulás a
# Püspökmajor és a HÉV előtt az utolsó másodpercben 2,7–2,8-szorosára ejtette a képmozgást)
EASE_OUT_S = 4.5
EASE_OUT_MAX = 0.6  # … de legfeljebb az út ennyi része (a gyorsításnak is maradjon)
# … és a sebesség a lassulás alatt exponenciálisan fogy: a végére a csúcs e^−EASE_DECAY-ed
# része marad (ln 6: 3,5 s alatt másodpercenként kb. 0,6-szorosára; 3 s-nál a templom- és a
# művésztelep-érkezés 2,6–2,9-szeresére esett; k19 P1-1: 4,5 s alatt kb. 0,65-szörösére), így
# a kép mozgása
# másodpercről másodpercre legfeljebb a felére esik, nem egy másodperc alatt áll meg (a lineáris
# lassítás az utolsó másodpercben a harmadára, a koszinuszos a hatodára ejtette) …
EASE_DECAY = math.log(5.0)
EASE_LAND = 0.15  # … az utolsó ennyi részén a maradék sebesség simán (smoothstep) nullázódik,
EASE_LAND_S = 0.7  # … de legalább ennyi idő alatt (a rövid, EASE_OUT_MAX-szal levágott úton is),
EASE_LAND_MAX = 0.5  # … és legfeljebb a lassulás ennyi részén
# k19 (#161, arXiv-k19 P2-3): a lassulás üteme (a log-sebesség meredeksége) az első ennyi részen
# smoothstep-pel fut fel – enélkül a gyorsulás egy kocka alatt 0-ról −ln 6 · v / t_tail-re ugrott
EASE_ONSET = 0.15
EASE_TABLE = 512  # a lassuló szakasz útjának táblázata (a sebesség integrálja) ennyi lépésben
# a megérkezés ennyivel a fejezetcím előtti állásba (camera_plan.ARRIVE_LEAD_S) csúszik: a lassuló
# utazás ideje ebből jön, nem a film hosszából
ARRIVE_SETTLE_S = 1.25
# a lassuló érkezés legalább az út ennyi része (mint a koszinuszos lassítás: a `_cruise` rámpája)
EASE_MIN_SHARE = CRUISE_RAMP
# a gyorsítás és a leghosszabb lassuló érkezés közt marad egyenletes haladás (Fowler k19 #4)
assert CRUISE_RAMP + EASE_OUT_MAX < 1
# k19 (arXiv-k19 P1-1): a folytonos pályán (`chain_track`) a rövid út lassuló érkezése az út
# legfeljebb ennyi része – a gyorsítás ehhez legfeljebb RAMP_MIN-ig rövidül, és CRUISE_MIN
# egyenletes haladás marad (0,6-del a rövid utak a cím előtti utolsó másodpercben
# 2,6–2,9-ről 1 alá fékeztek, check_arrival_ease); a régi, kulcsról kulcsra menő pálya (a
# prológus leszállása) az EASE_OUT_MAX-nál marad
CHAIN_EASE_MAX = 0.75
# k20 (`_fit_arrival`): a lassuló érkezés másodpercenként legfeljebb ennyiszeresére lassít (a
# check_arrival_ease határa 2,5, a cél 2,2 alatt a kockázás és a simítás tartalékával) …
ARRIVE_RATIO = 2.0
# … ARRIVE_V_LAND látszó sebességig (1/s; a képmozgás-becslés itt kb. 1–1,5, a megállás szintje)
ARRIVE_V_LAND = 0.02
ARRIVE_DECAY_MIN = math.log(2.0)  # a lassulás legalább ennyi (log-arány)
ARRIVE_RAMP_S = 1.2  # a lassuló érkezés előtti gyorsítás legalább ennyi (`_fit_arrival`)
# … az alap lassuló érkezésé (`_eased_arrival`) a `camera.eased_ramp_s` kulccsal (alapból nincs, a
# régi filmek pályája bitre a régi – tests/test_cuts_invariance.py; Székesfehérvár k2: 0,8 s-mal a
# rövid út rántása 0,50 → 0,43 1/s³; Szentendrén az 1718-as irányváltás 53 → 58 °/s lett volna,
# 1,0 s-tól 60 fölött)
ARRIVE_FIT_PASSES = 4  # a lassulás hossza és az egyenletes sebesség kölcsönös illesztése
CHAIN_EASE_DECAY = math.log(6.0)  # a lassuló érkezés kiinduló mértéke (`_fit_arrival` illeszti)
RAMP_MIN, CRUISE_MIN = 0.15, 0.1
assert RAMP_MIN + CRUISE_MIN + CHAIN_EASE_MAX <= 1


def _onset_decay(y: float, onset: float) -> float:
    """A lassulás eltelt `y` (0..1) részéig felgyűlt log-csökkenés (egységnyi ütemmel): az első
    `onset` részen az ütem smoothstep-pel fut fel (∫ smoothstep = x³ − x⁴/2), utána állandó."""
    if onset <= 0.0 or y >= onset:
        return y - onset / 2
    x = y / onset
    return onset * (x ** 3 - x ** 4 / 2)


@cache
def _ease_table(k: float, land: float, onset: float, n: int
                ) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """A lassuló szakasz `_ease_dist` útja és sebessége a hátralévő rész `i/n` pontjain (az út
    Simpson-szabállyal)."""
    rate = k / (1.0 - onset / 2)  # a teljes csökkenés így is k (a végén a csúcs e^−k-ad része)

    def speed(x: float) -> float:
        return math.exp(-rate * _onset_decay(1.0 - x, onset)) * smoothstep(x / land)
    dist, acc = [0.0], 0.0
    for i in range(1, n + 1):
        a, b = (i - 1) / n, i / n
        acc += (speed(a) + 4 * speed((a + b) / 2) + speed(b)) / (6 * n)
        dist.append(acc)
    return tuple(dist), tuple(speed(i / n) for i in range(n + 1))


def _ease_dist(x: float, land: float = EASE_LAND, decay: float = EASE_DECAY) -> float:
    """A lassuló szakasz hátralévő útja (a csúcssebesség és a szakasz hosszának egységében),
    ha a szakaszból még `x` (0..1) van hátra: a sebesség a szakasz elején a csúcs, utána
    exponenciálisan fogy (a végére e^−EASE_DECAY-ed részére; az üteme az első EASE_ONSET részen
    simán fut fel), és az utolsó `land` (EASE_LAND) részen simán nullára fogy."""
    dist, speed = _ease_table(decay, round(land, 3), EASE_ONSET, EASE_TABLE)
    i = min(int(x * EASE_TABLE), EASE_TABLE - 1)
    t, h = x * EASE_TABLE - i, 1.0 / EASE_TABLE
    # köbös Hermite a táblázat pontjainak útjával és sebességével (arXiv-k19 P2-3: lineárisan a
    # sebesség lépcsős lett, a gyorsulás cellánként ugrált)
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * dist[i] + (t3 - 2 * t2 + t) * h * speed[i]
            + (-2 * t3 + 3 * t2) * dist[i + 1] + (t3 - t2) * h * speed[i + 1])


def _ramp_area(x: float) -> float:
    """A koszinuszos lépcső (S(x) = (1 − cos πx)/2) integrálja 0..x-ig (0..1)."""
    return x / 2 - math.sin(math.pi * x) / (2 * math.pi)


def _cruise_level(start: float, end: float, ramp_in: float, out_weight: float) -> float:
    """A `_profile`/`_eased_profile` egyenletes sebessége (c, az átlag egységében), hogy az út
    egésze 1 legyen: a kezdő rámpa `start`-ról, a záró szakasz (súlya `out_weight`: a
    koszinuszos rámpánál ramp_out/2, a lassuló érkezésnél tail·(1 − ∫E)) `end`-re visz.
    Negatív érték: a profil visszafelé haladna (`_Progress` ezt kerüli, Codex k19-3 #1)."""
    return (1.0 - start * ramp_in / 2 - end * out_weight) / (1.0 - ramp_in / 2 - out_weight)


def _ramp_head(u: float, start: float, c: float, ri: float) -> float:
    """A kezdő koszinuszos rámpa útja `u`-ig (u ≤ ri), illetve a rámpa végéig."""
    if u <= ri:
        return c * u + (start - c) * (u - ri * _ramp_area(u / ri))
    return c * ri + (start - c) * ri / 2 + c * (u - ri)


def _profile(u: float, start: float = 0.0, end: float = 0.0, ramp_in: float = CRUISE_RAMP,
             ramp_out: float = CRUISE_RAMP) -> float:
    """Általános haladásprofil (0..1 → 0..1; k19, #155, arXiv-k19 P1-1): a sebesség (az átlag
    egységében) a `start` értékről `ramp_in` rész alatt koszinuszos lépcsővel áll át az
    egyenletes c-re (`_cruise_level`: az út egésze 1), és az út végén `ramp_out` rész alatt az
    `end`-re. A gyorsulás mindenhol folytonos (a lépcsők végein nulla), így két szakasz a közös
    sebességű kulcsban rántás nélkül csatlakozik; nulla `start`/`end` mellett ez a `_cruise`.
    A lassuló érkezés: `_eased_profile`."""
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    c = _cruise_level(start, end, ramp_in, ramp_out / 2)
    head = _ramp_head(min(u, 1.0 - ramp_out), start, c, ramp_in)
    if u >= 1.0 - ramp_out:
        x = (u - (1.0 - ramp_out)) / ramp_out
        return head + c * (u - (1.0 - ramp_out)) + (end - c) * ramp_out * _ramp_area(x)
    return head


def _eased_profile(u: float, start: float = 0.0, end: float = 0.0,
                   ramp_in: float = CRUISE_RAMP, *, tail: float, land: float = EASE_LAND,
                   decay: float = EASE_DECAY) -> float:
    """Mint a `_profile`, de az út vége a `tail` részen át exponenciálisan lassul (`_ease_dist`,
    `land`, `decay`) az `end` sebességre; nulla `start`/`end` mellett ez az `_eased_cruise`."""
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    dist = _ease_dist(1.0, land, decay)
    c = _cruise_level(start, end, ramp_in, tail * (1.0 - dist))
    if u >= 1.0 - tail:
        x = (1.0 - u) / tail
        return 1.0 - tail * (end * x + (c - end) * _ease_dist(x, land, decay))
    return _ramp_head(u, start, c, ramp_in)


def _cruise(u: float, ramp: float = CRUISE_RAMP) -> float:
    """Utazóprofil: koszinuszos gyorsítás, egyenletes haladás, koszinuszos lassítás (0..1 →
    0..1, a végeken nulla sebességgel). A csúcssebesség az átlag 1/(1−ramp)-szorosa (0,25-nél
    1,33×; a smootherstepé 1,875×): ugyanaz az út kisebb csúcssebességgel (8. kör, kritika-k8
    P1-1: a gyors átlendülés a csúcson rántott). A lassuló érkezés: `_eased_cruise`."""
    return _profile(u, ramp_in=ramp, ramp_out=ramp)


def _eased_cruise(u: float, tail: float, ramp: float = CRUISE_RAMP) -> float:
    """Mint a `_cruise`, de a lassítás az út `tail` részén át tartó, exponenciálisan lassuló
    szakasz (`_ease_dist`; k19, #152, konkurencia-k18 P2-2: a koszinuszos lassítás egy
    másodperc alatt állt meg)."""
    return _eased_profile(u, ramp_in=ramp, tail=tail)


def _lerp(a: Vec3, b: Vec3, t: float) -> Vec3:
    return tuple(p + (q - p) * t for p, q in zip(a, b, strict=True))


def turn_deg(a: Pose, b: Pose) -> float:
    """Két beállítás közti fordulás (fok): a kamera célponthoz viszonyított irányának
    (vízszintes azimut) változása, a rövidebb úton."""
    az = [math.degrees(math.atan2(loc[1] - tgt[1], loc[0] - tgt[0])) for loc, tgt in (a, b)]
    return abs((az[1] - az[0] + 180.0) % 360.0 - 180.0)


# az átlagos utazósebesség felső határa a célponttól mért távolsághoz képest (1/s; a `_cruise`
# profillal a csúcs 1,33×): a nézőnek a látszó mozgás számít, közelképen ez lassabb utat ad
TRAVEL_MAX_REL = 0.27  # kritika-k8 P1-1: 0,35-nél (smootherstep-csúccsal) a kép túl gyorsan mozgott
# a bejárt pálya csúcsainak határa (a plan_check 0,85 1/s és 15 °/s korlátja alatt, a simítás
# és a kockázás tartalékával)
PEAK_REL = 0.75
PEAK_TURN_DEG_S = 13.0
PEAK_SAMPLES = 120


def apparent_change(l0, t0, l1, t1, ref: float | None = None) -> float:
    """A kép látszó változása két póz közt: a kamera oldalirányú elmozdulása a (záró, vagy a
    megadott `ref`) célponttávolsághoz mérve, és a közelítés/távolodás aránya logaritmikusan
    (a kétszeresre hátrálás ugyanannyi, akárhonnan indul), ezek eredője. Egyetlen forrás a
    `travel_frames`, a `path_peaks` és a plan_check.apparent_speed számára (review k8)."""
    r0, r1 = max(math.dist(l0, t0), 1.0), max(math.dist(l1, t1), 1.0)
    move = [q - p for p, q in zip(l0, l1, strict=True)]
    look = [t - c for t, c in zip(t1, l1, strict=True)]
    n = math.sqrt(sum(x * x for x in look)) or 1.0
    along = sum(m * x / n for m, x in zip(move, look, strict=True))
    side = math.sqrt(max(sum(m * m for m in move) - along * along, 0.0))
    return math.hypot(side / (ref or r1), math.log(r1 / r0))


def travel_frames(a: Pose, b: Pose, *, fps: int, base_s: float, max_deg_s: float,
                  max_rel: float = TRAVEL_MAX_REL, peak_deg_s: float = PEAK_TURN_DEG_S,
                  peak_rel: float = PEAK_REL, width_share: float = 1.0,
                  pace: float = 1.0, dive_ratio: float | None = None) -> int:
    """Legalább ennyi kocka jusson az útra: `base_s`, nagy fordulásnál annyi, hogy a kamera
    legfeljebb `max_deg_s` fok/másodperccel forduljon (kritika-3), és hosszú útnál annyi,
    hogy a látszó átlagsebesség `max_rel` alatt maradjon (kritika-k7 P1-1: a 2–2,5 s
    alatti 1–2 km-es átlendülések rántásnak hatottak), és a bejárt pálya csúcsai (`path_peaks`)
    `peak_deg_s`, illetve `peak_rel` alatt maradjanak. A `width_share` a kép szélességének
    látószöge a fekvő (16:9) képéhez mérve: az álló képen ugyanaz a mozgás a képszélesség
    nagyobb részét futja be, a korlátok ennyivel kisebbek (8. kör, TikTok). A `pace` a kamera
    tempója (`camera.pace`, TikTok-k5 #306; camera_plan.pace): a négy sebességkorlát
    ennyiszerese – a gyorsabb tempó rövidebb utat ad; a képarány és a tempó külön paraméter
    (review Fowler P2-1), csak a korlátok szorzójában találkoznak."""
    # a látszó elmozdulás (`apparent_change`) a két célponttávolság mértani közepéhez mérve:
    # a közeli beállítás felé húz
    ra, rb = max(math.dist(*a), 1.0), max(math.dist(*b), 1.0)
    if is_far(a, b) and is_fast(a[1], b[1], ra, rb, dive_ratio):
        # Sydney k2 (#350): a felemelkedő út látszó hossza a bejárt pályán (fel, át, le), saját
        # átlagsebességgel; a pálya a látszó ívhossz szerint halad (`_Chain`), a csúcs így az
        # átlag ~1,33-szorosa (CRUISE_RAMP), a plan_check MAX_REL_SPEED-je alatt
        turn = max(turn_deg(a, b) / max_deg_s, path_peaks(a, b)[0] / peak_deg_s)
        rel = HOP_MAX_REL if is_hop(a[1], b[1], ra, rb) else DIVE_MAX_REL
        return round(max(base_s, turn / (width_share * pace),
                         hop_length(a, b) / (rel * width_share * pace)) * fps)
    apparent = apparent_change(a[0], a[1], b[0], b[1], ref=math.sqrt(ra * rb))
    path_turn, path_rel = path_peaks(a, b)
    limits = ((turn_deg(a, b), max_deg_s), (apparent, max_rel), (path_turn, peak_deg_s),
              (path_rel, peak_rel))
    return round(max(base_s, *(v / (lim * width_share * pace) for v, lim in limits)) * fps)


HOP_MAX_REL = 0.55  # a felemelkedő út átlagos látszó sebessége (1/s; a csúcs ~0,73 < 0,85)
# a lebukás (felemelkedés nélkül) rövidebb, a csúcsa az átlag ~1,56-szorosa: a szentendrei
# 6,8 km → 520 m-es lebukás 0,55-tel 0,86 1/s-ot adott a plan_check 0,85-ös korlátja fölött
DIVE_MAX_REL = 0.5


def hop_length(a: Pose, b: Pose, samples: int = 96) -> float:
    """A felemelkedő út látszó hossza: az `apparent_change` összege a bejárt pályán."""
    pts = [_path_point(a, b, i / samples, True) for i in range(samples + 1)]
    return sum(apparent_change(p[0], p[1], q[0], q[1]) for p, q in zip(pts, pts[1:],
                                                                       strict=False))


def path_peaks(a: Pose, b: Pose, samples: int = PEAK_SAMPLES) -> tuple[float, float]:
    """A bejárt pálya (`travel_pose`: íves út, utazóprofil) csúcsai egységnyi idejű úton: a
    nézési irány fordulása (fok) és a látszó mozgás (mint a plan_check.apparent_speed: a
    végpont célponttávolságához mérve). Az átlagból becsült idő nem elég: az ív és a
    dőlésváltozás út közben jobban fordít, mint a két végpont különbsége (8. kör: 17 °/s-os
    fordulás 5,5 °/s-os átlag mellett)."""
    turn = rel = 0.0
    prev = travel_pose(a, b, 0.0)
    for i in range(1, samples + 1):
        cur = travel_pose(a, b, i / samples)
        (l0, t0), (l1, t1) = prev, cur
        d0 = [t - c for t, c in zip(t0, l0, strict=True)]
        d1 = [t - c for t, c in zip(t1, l1, strict=True)]
        n0 = math.sqrt(sum(x * x for x in d0)) or 1.0
        n1 = math.sqrt(sum(x * x for x in d1)) or 1.0
        dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(d0, d1, strict=True)) / (n0 * n1)))
        turn = max(turn, math.degrees(math.acos(dot)) * samples)
        rel = max(rel, apparent_change(l0, t0, l1, t1) * samples)
        prev = cur
    return turn, rel


def with_holds(poses: Iterable[tuple[int, Pose]], hold_frames: "int | Callable[[int], int]",
               min_travel: "int | Callable[[Pose, Pose], int]",
               push: "Callable[[int], float] | None" = None,
               drift_deg: "float | Callable[[int], float]" = 0.0,
               min_hold: "Callable[[int], int] | None" = None,
               holds: "set[int] | None" = None,
               max_wait: "Callable[[int], int] | None" = None,
               waits: "set[int] | None" = None,
               wait_drift: "Callable[[Pose], float] | None" = None,
               still: "Callable[[int], int] | None" = None,
               split: "Callable[[int], float] | None" = None,
               split_push: "Callable[[int], float] | None" = None
               ) -> list[tuple[int, Pose]]:
    """Megállás a beállításoknál (Latos: a kamera odaér, és kitart, amíg a cím olvasható):
    minden beállítás után egy indulási kulcs ugyanazzal a pózzal `hold_frames` kockával
    később; ha így nem marad `min_travel` kocka az utazásra, a megállás rövidül, szükség
    esetén elmarad (a fordulás legfeljebb ~45°/s legyen; kritika-4, Codex r37). A `push`
    (érkezési kockánként) a megállás végére a célponthoz közelebbi pózt ad: a kamera lassan
    rázoomol (end_rise < 1 szorzóval). Az egymást követő azonos pózok egyetlen hosszú
    megállássá olvadnak. A `hold_frames` és a `min_travel` lehet érkezési kockánként, illetve
    pózpáronként más, a `drift_deg` érkezési kockánként (k14, #54: lassan mozgó tág nézet). A
    `min_hold` (érkezési kockánként) annyi megállás, ami az út miatt sem rövidül (7. kör:
    1965-nél a kamera megérkezett, és a cím alatt már tovább is indult). A `max_wait`
    (érkezési kockánként, kockában; alapból nincs): az út legfeljebb ennyivel rövidebb a köznél – a
    kamera a megállás után gyorsabban átrepül, korábban érkezik, és a következő beállításon vár,
    de a sebességkorlátnál (`min_travel`) sosem gyorsabban (TikTok-k7, #324: „kitart, aztán
    gyorsan átrepül”; a cím utáni megállás nem nyúlik, így a kamera a cím után nem torpan meg); a
    várakozás kezdőkockái a `waits`-be kerülnek. A várakozás alatt a kamera a beállítás körül
    `wait_drift(póz)` fokot fordul kockánként (camera_plan.wait_drift_deg: a nézőnek éppen látható
    mozgás; alapból WAIT_DRIFT_DEG_PER_FRAME). A `still` (érkezési kockánként, kockában; alapból
    0): a megállás eleje ennyi ideig áll, a sodródás és a közelítés csak utána indul (k5 #479: a
    cím alatt a fejezetkép a mért póz, a mozgás a cím után jön). A `split` (érkezési kockánként;
    alapból nincs, 0,5): a sodródás és a közelítés ekkora része jut a megállás első felére –
    Szfv k12 (#527, kritika-szekesfehervar-k11 ritmus 3.: a 20 s-os fejezetekben egyenletes
    úszás), a felénél tempóváltás. A `split_push` (érkezési kockánként; alapból 1, Szfv k14 #535,
    kritika-szekesfehervar-k13 P2-2: a k13-as KERTVÁROSOK második fele csak lassult, a szemnek nem
    volt váltás) a második félben a célpont felé közelít (end_rise-szorzó a megállás végi pózra):
    a mozgás iránya a felénél fordul (oldalazás → rázoomolás)."""
    hold_for = hold_frames if callable(hold_frames) else (lambda _f: hold_frames)
    drift_for = drift_deg if callable(drift_deg) else (lambda _f: drift_deg)
    travel_for = min_travel if callable(min_travel) else (lambda _a, _b: min_travel)
    spans: list[tuple[int, int, Pose]] = []  # (érkezés, utolsó előfordulás, póz)
    for f, pose in sorted(poses, key=lambda p: p[0]):
        if spans and spans[-1][2] == pose:
            spans[-1] = (spans[-1][0], f, pose)
        else:
            spans.append((f, f, pose))
    keys: list[tuple[int, Pose]] = []
    for i, (arrive, last, pose) in enumerate(spans):
        keys.append((arrive, pose))
        if last != arrive:
            keys.append((last, pose))
        hold = hold_for(last)  # összevont pózoknál az utolsó fejezet ideje számít
        if i + 1 < len(spans):
            gap = spans[i + 1][0] - last
            travel = travel_for(pose, spans[i + 1][2])
            floor = min(min_hold(last) if min_hold else 0, hold, gap - 1)
            hold = min(hold, max(gap - travel, floor))  # az út (fordulás) ideje elsőbb
            if hold > 0:  # megállás alatt lassú sodródás: körpálya (`drift_deg`) és közelítés
                # rövidre vágott megállásnál arányosan kisebb, ne rántson (Codex iter1 #6)
                share = min(hold / max(hold_for(last), 1), 1.0)
                factor = 1.0 + ((push(last) if push else 1.0) - 1.0) * share
                # k19 (#155): a sodródás a következő beállítás felé kering (_drift_sign)
                nxt = spans[i + 1][2]
                moved = orbit(pose, drift * share * _drift_sign(pose, nxt)) \
                    if (drift := drift_for(last)) else pose
                if still is not None and 0 < (rest := min(still(last), hold - 1)):
                    keys.append((last + rest, pose))  # k5 #479: eddig áll, onnan mozog
                if holds is not None:  # a megállás mozgásának kezdőkulcsa (Codex k19-3 #2)
                    holds.add(len(keys) - 1)
                # Szfv k12 (#527): a megállás felénél tempóváltás – a mozgás `split` része az
                # első felére jut (0,5: egyenletes, a régi pálya)
                if split is not None and ((part := split(last)) != 0.5 or (
                        split_push is not None and split_push(last) != 1.0)):
                    begin = last + max(min(still(last), hold - 1), 0) if still else last
                    mid = (begin + last + hold) // 2
                    if begin < mid < last + hold:
                        half = orbit(pose, drift * share * part * _drift_sign(pose, nxt)) \
                            if drift else pose
                        keys.append((mid, half if factor == 1.0
                                     else end_rise(half, 1.0 + (factor - 1.0) * part)))
                        # Codex k12 (P2, camera.py:553): a második fél is a megállás mozgása
                        # (egyenletes), nem út – különben gyorsul és lassul, és a tempóváltás
                        # elmosódik (a k12 KERTVÁROSOK-a a videón 0,64 → 0,56)
                        if holds is not None:
                            holds.add(len(keys) - 1)
                final = moved if factor == 1.0 else end_rise(moved, factor)
                # Szfv k14 (#535): a második fél közelít (a félkulcs után, a megállás végére)
                if split is not None and split_push is not None and (
                        zoom := split_push(last)) != 1.0:
                    final = end_rise(final, 1.0 + (zoom - 1.0) * share)
                keys.append((last + hold, final))
            if max_wait is not None:  # #324: a következő beállításon vár (legfeljebb ennyit)
                nxt = spans[i + 1][2]
                if (wait := min(max_wait(last), gap - max(hold, 0) - travel)) > 0:
                    # a várakozás alatt nem fagy meg: az út irányában lassan ráfordul a képre
                    rate = wait_drift(nxt) if wait_drift else WAIT_DRIFT_DEG_PER_FRAME
                    turn = rate * wait * _drift_sign(nxt, pose)
                    keys.append((spans[i + 1][0] - wait, orbit(nxt, turn)))
                    if waits is not None:  # az út vége (camera_plan.travel_spans)
                        waits.add(spans[i + 1][0] - wait)
    return keys


# TikTok-k7 (#324): a `max_wait` várakozása alatt a kamera a célpont körül fordul. A tervezés
# (camera_plan.wait_drift_deg) a beállítás lencséjéből, távolságából és dőléséből vezeti le, hogy a
# kép rácspontjainak mediánmozgása WAIT_FLOW legyen: a nézőnek nem áll (plan_check.VISIBLE_FLOW
# 1,5-szerese), de a cím alatti határnál (TITLE_FLOW, 0,002) lassabb. Az ára: az út a beállításhoz
# képest ennyivel elforgatott pózba érkezik (5 s-os várakozásnál a 2100 m-es képen kb. 2–4°), és
# a várakozás alatt is mozog a kép. Levezetés nélkül (a `with_holds` közvetlen hívása) kockánként
# WAIT_DRIFT_DEG_PER_FRAME (24 fps-en 0,6°/s; TikTok-k7 review, Fowler P2-4)
WAIT_FLOW = 0.0009  # képszélesség/kocka (1,5 × plan_check.VISIBLE_FLOW)
WAIT_DRIFT_DEG_PER_FRAME = 0.025
WAIT_DRIFT_MAX_DEG_PER_FRAME = 0.1  # a levezetett fordulás legfeljebb ennyi (2,4°/s)
DRIFT_SIGN_MIN = 0.1  # e szög koszinuszánál merőlegesebb sodródás: a fordulás iránya dönt


def _drift_sign(a: Pose, b: Pose) -> float:
    """A megállás sodródásának iránya (+1: az `orbit` pozitív iránya): amerre a kamera helye a
    következő beállítás (`b`) felé mozdul; ha a sodródás arra merőleges (vagy helyben fordul),
    a fordulás iránya (`_turn_sign`). k19 (#155, arXiv-k19 P1-1): az azonos irányból nézett
    templomoknál a fordulás iránya nem mond semmit, és a sodródás a következő úttal szemben
    indult – a pálya ott visszafordult."""
    loc = a[0]
    step = [p - q for p, q in zip(orbit(a, 1.0)[0], loc, strict=True)]
    chord = [p - q for p, q in zip(b[0], loc, strict=True)]
    dot = sum(x * y for x, y in zip(step, chord, strict=True))
    norm = math.sqrt(sum(x * x for x in step) * sum(x * x for x in chord))
    if norm <= 0.0 or abs(dot) < DRIFT_SIGN_MIN * norm:
        return _turn_sign(a, b)
    return 1.0 if dot > 0 else -1.0


def _turn_sign(a: Pose, b: Pose) -> float:
    """+1, ha az `a` → `b` úton a kamera a célpont körül (felülről nézve) az óramutatóval
    ellentétesen fordul (az `orbit` pozitív iránya), különben −1 (k19, #155: a megállás
    sodródása ne az induló úttal szemben keringjen)."""
    az = [math.atan2(loc[1] - tgt[1], loc[0] - tgt[0]) for loc, tgt in (a, b)]
    return 1.0 if (az[1] - az[0] + math.pi) % (2 * math.pi) - math.pi >= 0 else -1.0


def _spherical(loc: Vec3, tgt: Vec3) -> tuple[float, float, float]:
    dx, dy, dz = (a - b for a, b in zip(loc, tgt, strict=True))
    r = max(math.sqrt(dx * dx + dy * dy + dz * dz), 1e-6)
    return r, math.atan2(dy, dx), math.asin(max(-1.0, min(1.0, dz / r)))


# hosszú úton a kamera út közben ennyivel (látótávonként) messzebb húzódik …
# k19 (#155, a tulajdonos: „időnként vannak erős irányváltások a kameramozgásban, tipikusan
# nagytotálba felmentünk, sodródunk, majd meglódulunk valamerre”): 0,9-nél az ív kifelé-befelé
# húzása az út elején és végén uralta a mozgást, a sebességvektor az indulás után 1–1,5 s-mal
# 100–130 °/s-mal fordult; 0,15-tel legfeljebb 45 °/s-mal (plan_check.check_direction_change)
ARC_PULL = 0.15
# … és ennyivel meredekebben néz le (kritika-k8 P1-1: a tetők fölötti alacsony átlendülésnél a
# közeli házak suhantak; így a kép lassabban mozog); k19 (#161, a tulajdonos: „amikor most
# kamera dőlést váltasz, az is picit hirtelen van”): 20°-nál az ív billentett a leggyorsabban
ARC_LIFT_DEG = 5.0
ARC_SPAN_MAX = 2.0  # … legfeljebb két látótávnyi útig arányosan (9. kör: a 2–2,6 km-es utak
# 400–600 m magasan suhantak át a tetők fölött)
ARC_SHAPE = 1.25  # az ív sin^ARC_SHAPE πs alakú (`_arc_bump`)
ARC_EL_MAX_DEG = 80.0  # az ív emelése ennél meredekebbre nem dönti a kamerát


# Sydney k2 (#350, rendező 2026-11-08: „felemelkedés”): a nagyvárosban a fejezetek 20–40 km-re
# vannak egymástól; a fenti ív (legfeljebb 1,3× távolság) mellett a kamera alacsonyan húzott át,
# a sebességkorlát és a képmozgás-fék fejezetugrásonként 4–11 percet kért (96 perces film). A
# „felemelkedő út” (hop): ha a célpont a látótávolság HOP_SPAN-szorosánál messzebb kerül, a
# kamera előbb felemelkedik (a távolsága a célpontok távolságának HOP_REACH-szerese, legfeljebb
# HOP_MAX_M), fent áthúz, és leszáll; a célpont a felemelkedés után indul (`_hop_shift`), és a
# kamera fent meredekebben néz le (HOP_EL_DEG), mint egy térkép fölött.
HOP_SPAN = 3.0
HOP_MIN_M = 3000.0
HOP_REACH = 0.5  # a 2·ln(R/r) + d/R látszó úthossz minimuma R = d/2-nél
HOP_MAX_M = 12000.0  # a pára miatt (a FAR clip 20 km × camera.haze_scale)
HOP_RISE = 0.4  # az út ennyi része alatt emelkedik (és ennyi alatt száll le); Sydney k3: 0,3 → 0,4
HOP_EL_DEG = 55.0


def is_hop(t0: Vec3, t1: Vec3, r0: float, r1: float) -> bool:
    """Felemelkedő út: a két célpont messzebb van egymástól, mint a két látótávolság mértani
    közepének HOP_SPAN-szorosa (és legalább HOP_MIN_M)."""
    sep = math.dist(t0[:2], t1[:2])
    return sep >= HOP_MIN_M and sep >= HOP_SPAN * math.sqrt(max(r0, 1.0) * max(r1, 1.0))


DIVE_RATIO = 4.0  # lebukás / kiemelkedés: a két látótávolság aránya legalább ennyi (Sydney)


def is_fast(t0: Vec3, t1: Vec3, r0: float, r1: float, dive_ratio: float | None = None) -> bool:
    """A felemelkedő út vagy a nagytotálból lebukó (onnan kiemelkedő) út: a látszó hossza a
    pillanatnyi távolsághoz mért, és saját átlagsebessége van (HOP_MAX_REL; Sydney k2,
    #350: a nagytotál az alapállás, onnan bukik le a kamera az eseményekre)."""
    if is_hop(t0, t1, r0, r1):
        return True
    # a lebukás városonként kapcsolható (`camera.dive_ratio`, camera_plan.dive_ratio): a
    # Szentendre-film 6,8 km → 520 m-es útja lebukásként gyorsabb lett (0,86 1/s > 0,85)
    lo, hi = sorted((max(r0, 1.0), max(r1, 1.0)))
    return dive_ratio is not None and hi / lo >= dive_ratio


def _hop_bump(s: float) -> float:
    """A felemelkedés aránya az út `s` részénél: 0 a végeken, HOP_RISE-tól 1 (fent áthúz)."""
    return smoothstep(min(s, 1.0 - s) / HOP_RISE)


def _hop_shift(s: float) -> float:
    """A célpont haladása a felemelkedő úton: a felemelkedés harmadától a leszállás utolsó
    harmadáig (Sydney k3: a felétől 1,5-szer gyorsabban fordult a mozgás)."""
    lo = HOP_RISE / 3
    return smoothstep((s - lo) / (1.0 - 2 * lo))


def _hop_radius(t0: Vec3, t1: Vec3, r0: float, r1: float, s: float) -> float:
    """A kamera távolsága a felemelkedő út `s` részénél: a saját látótáv és a tető
    (HOP_REACH × a célpontok távolsága, legfeljebb HOP_MAX_M) közt logaritmikusan, a
    felemelkedés arányában (`_hop_bump`). A saját látótáv a kiindulóé (`r0`) és a célé (`r1`)
    közt a végeken lapos átmenettel változik (k3 review: az egyenletes átmenet a leszállás végén
    a cél látótávja alá ejtette a kamerát, és a végén visszahúzta; a tetőre szorított átmenet
    1974-ben a 2,6 → 42 km-es úton 124 °/s-mal fordította). Ha a
    kamera a tetőnél messzebb jár (pl. a nagytotál felé), a tető `r`-be simul (`_soft_max`;
    Codex k3: a `top <= r` ág a sebességben törést adott). Sydney k3: előtte szorzó volt
    (tető / a két végpont mértani közepe), így fent a kamera a 700 m → 2600 m látótávval együtt
    tovább emelkedett (10 → 14,6 km), és a végén meredeken zuhant (1789: 245 °/s-os
    irányváltás, 2,9 1/s³-es rántás)."""
    top = math.log(min(HOP_REACH * math.dist(t0[:2], t1[:2]), HOP_MAX_M))
    lo, hi = math.log(max(r0, 1.0)), math.log(max(r1, 1.0))
    own = lo + (hi - lo) * smoothstep(s)
    b = _hop_bump(s)
    return math.exp((1.0 - b) * own + b * _soft_max(own, top))


HOP_TOP_SOFT = 6.0  # a tető simítása (log-térben): egyenlő értéknél legfeljebb ln 2 / 6 ≈ 12%


def _soft_max(a: float, b: float) -> float:
    m = max(a, b)
    return m + math.log(math.exp(HOP_TOP_SOFT * (a - m)) + math.exp(HOP_TOP_SOFT * (b - m))) \
        / HOP_TOP_SOFT


def _hop_el(el: float, s: float) -> float:
    return el + max(math.radians(HOP_EL_DEG) - el, 0.0) * _hop_bump(s)


def _hop_no_retreat_el(el: float, r: float, ground0: float, ground1: float, s: float) -> float:
    """A felemelkedő út dőlése úgy, hogy a kamera ne hátráljon (Sydney k3, plan_check
    „hirtelen irányváltás”): a célponttól mért vízszintes távolsága (`ground`) a célpont
    haladásával (`_hop_shift`) arányosan változik a két végéé (`ground0`, `ground1`) közt, és
    ennél csak a célpont haladásának közepe felé lehet nagyobb. Amíg a célpont áll, a kamera
    függőlegesen emelkedik, amikor megérkezett, függőlegesen száll le (legfeljebb
    ARC_EL_MAX_DEG-ig). Előtte a 4,2 km → 12 km-es emelés 4 km-t hátrált, és a célpont
    indulásakor előre fordult (215–241 °/s, 7 helyen); Codex k3: a leszállás a haladás
    irányában álló kamerával 0,9 km-t hátrált."""
    g = _hop_shift(s)
    line = ground0 * (1.0 - g) + ground1 * g
    want = r * math.cos(el)
    if want <= line:
        return el
    allowed = line + (want - line) * 2.0 * g * (1.0 - g)
    return max(el, min(math.acos(min(allowed / r, 1.0)), math.radians(ARC_EL_MAX_DEG)))


def _hop_offset(t0: Vec3, t1: Vec3, end0: tuple[float, float], end1: tuple[float, float],
                el: float, s: float) -> tuple[float, float]:
    """A felemelkedő út távolsága és dőlése (`_orbit` és `_Chain` közös lépései, ebben a
    sorrendben): a tetőre emelés, a lenézés, majd a hátrálás tilalma (az előző kettő
    eredményéből). `end0`, `end1`: a két végpont (távolság, dőlés), `el` a pálya saját dőlése."""
    (r0, el0), (r1, el1) = end0, end1
    r = _hop_radius(t0, t1, r0, r1, s)
    return r, _hop_no_retreat_el(_hop_el(el, s), r, r0 * math.cos(el0), r1 * math.cos(el1), s)


def _arc_bump(s: float) -> float:
    """Az ív magassága az út `s` (0..1) részénél: sin^ARC_SHAPE πs, 0 a végeken, 1 középen.
    k19 (#155): az 1 − (1 − sin πs)² („előbb emelkedjen, utána induljon oldalra”, 9. kör) az út
    elején hamar felemelt, középen vízszintesen sodort, a végén meredeken leeresztett – a
    tulajdonos ezt látta irányváltásnak; a szimmetrikus ív egyenletesen fordul át. A kitevő 1
    fölött: a végein laposabb, a lassuló érkezés végén nem ereszkedik (sin-nel a mesterséges
    érkezés képmozgása az utolsó másodpercben 2,55-ödére esett). A sin^0,35 végtelen
    meredeksége érkezéskor 65 m-es ugrást adott (tests/test_camera.py)."""
    return math.sin(math.pi * s) ** ARC_SHAPE


def _orbit(l0: Vec3, t0: Vec3, l1: Vec3, t1: Vec3, s: float, tgt: Vec3,
           tilt: float | None = None, arc: bool = True) -> Vec3:
    """Gömbi interpoláció: a kamera célponthoz viszonyított távolsága (logaritmikusan),
    iránya (a rövidebb úton) és dőlése külön-külön változik, a célpont lineárisan. Hosszú
    úton (a célpont messzebb kerül, mint a látótávolság) ívben: út közben hátrébb és
    magasabbra húzódik, az út végére visszaér (`arc`). A `tilt` (0..1) a dőlés haladása, ha
    más, mint az útté (`travel_pose`: smoothstep a teljes úton)."""
    r0, az0, el0 = _spherical(l0, t0)
    r1, az1, el1 = _spherical(l1, t1)
    daz = (az1 - az0 + math.pi) % (2 * math.pi) - math.pi
    r = math.exp(math.log(r0) + (math.log(r1) - math.log(r0)) * s)
    az, el = az0 + daz * s, el0 + (el1 - el0) * (s if tilt is None else tilt)
    if arc and is_hop(t0, t1, r0, r1):  # Sydney k2 (#350): felemelkedő út
        r, el = _hop_offset(t0, t1, (r0, el0), (r1, el1), el, s)
        return (tgt[0] + r * math.cos(el) * math.cos(az),
                tgt[1] + r * math.cos(el) * math.sin(az), tgt[2] + r * math.sin(el))
    # az út a pillanatnyi látótávhoz mérve (kritika-k10 P1-2: a 8 km → 0,5 km-es leszállást a
    # kisebbik távolsághoz mérve hosszú útnak vette, és a kamerát 11,7 km-re emelte – a pára
    # fehér villanásként borította a képet); azonos távolságú úton ugyanaz, mint eddig
    span = min(math.dist(t0, t1) / max(r, 1.0), ARC_SPAN_MAX)  # 0: helyben, 1: egy látótáv
    bump = _arc_bump(s) if arc else 0.0
    r *= 1.0 + ARC_PULL * bump * span
    # a dőlés legfeljebb egy látótávnyi út szerint (a prológus nagytotálból leszálló útján a
    # nagyobb dőlés 18 °/s-os fordulást adott)
    el += min(math.radians(ARC_LIFT_DEG) * bump * min(span, 1.0),
              max(math.radians(ARC_EL_MAX_DEG) - el, 0.0))
    return (tgt[0] + r * math.cos(el) * math.cos(az), tgt[1] + r * math.cos(el) * math.sin(az),
            tgt[2] + r * math.sin(el))


def with_clearance(keys: list[CameraKey], *, ground: Callable[[float, float], float],
                   min_m: float, exempt: Iterable[tuple[int, int]] = ()) -> list[CameraKey]:
    """A kamera utazás közben legalább `min_m` méterrel a terep fölött marad (kritika-2:
    ütközésvizsgálat); az `exempt` képkocka-tartományokban (utcaszintű fotó) nem."""
    spans = list(exempt)
    out = []
    for k in keys:
        x, y, z = k.location
        if not any(a <= k.frame <= b for a, b in spans):
            z = max(z, ground(x, y) + min_m)
        out.append(CameraKey(k.frame, (x, y, z), k.target))
    return out


def orbit(pose: Pose, deg: float) -> Pose:
    """A kamera elforgatása a célpont körül (függőleges tengely, `deg` fok, a távolság és a
    magasság marad)."""
    (x, y, z), tgt = pose
    a = math.radians(deg)
    dx, dy = x - tgt[0], y - tgt[1]
    return (tgt[0] + dx * math.cos(a) - dy * math.sin(a),
            tgt[1] + dx * math.sin(a) + dy * math.cos(a), z), tgt


def end_rise(pose: Pose, factor: float) -> Pose:
    """A záró kép: a kamera a célponttól `factor`-szor messzebbre húzódik (hátra és fel)."""
    loc, tgt = pose
    return tuple(t + (c - t) * factor for c, t in zip(loc, tgt, strict=True)), tgt


def is_far(a: Pose, b: Pose) -> bool:
    """Lágy utazás (`_cruise`, a célpont körüli íven), nem egyenletes sodródás: a `DRIFT_M`-nél
    nagyobb, vagy légi felvételen a célponttávolsághoz képest is nagy elmozdulás."""
    (l0, t0), (l1, t1) = a, b
    moved = max(math.dist(l0, l1), math.dist(t0, t1))
    reach = min(math.dist(l0, t0), math.dist(l1, t1))
    # utcaszintű le-/felszállásnál (közeli célpont) a régi szabály marad
    return moved >= DRIFT_M or (reach >= AERIAL_MIN_M and moved >= DRIFT_REL * reach)


# k19 (#161, arXiv-k19 P2-3): a dőlés koszinuszos rámpája az út ennyi részén gyorsít és lassít –
# a csúcssebesség kisebb (1,33×, a smoothstepé 1,5×), és a gyorsulás a végeken nulla (a
# smoothstepé ±6 Δ/T²: az út elején és végén „rántott”); 1/3-nál a sebességkorlát (travel_frames)
# egy úton 9 kockával hosszabb utat kért (travel_pads), 0,25-nél egyet sem
TILT_RAMP = CRUISE_RAMP


def _tilt(u: float) -> float:
    """A dőlés haladása az út `u` (0..1) idejénél. k19 (#161, a tulajdonos: „amikor most kamera
    dőlést váltasz, az is picit hirtelen van, lehet lassabb, nyugisabb”): a teljes út alatt, nem
    a bejárt úttal (az a lassuló érkezés miatt az út első felében billentett, a k19-es pályán
    11,7 °/s-mal és 12 °/s²-tel; plan_check.check_pitch_change), koszinuszos rámpával
    (TILT_RAMP)."""
    return _profile(u, ramp_in=TILT_RAMP, ramp_out=TILT_RAMP)


def _path_point(a: Pose, b: Pose, s: float, far: bool, tilt: float | None = None,
                arc: bool = True) -> Pose:
    """Az út `s` (0..1) részénél a póz: sodródás és függőleges út egyenesen, a lágy utazás a
    célpont körüli gömbön."""
    (l0, t0), (l1, t1) = a, b
    hop = far and arc and is_hop(t0, t1, math.dist(l0, t0), math.dist(l1, t1))
    tgt = _lerp(t0, t1, _hop_shift(s) if hop else s)
    if not far or math.dist(l0[:2], l1[:2]) < 1.0:  # sodródás; függőleges út
        return _lerp(l0, l1, s), tgt
    return _orbit(l0, t0, l1, t1, s, tgt, tilt, arc), tgt  # a célpont körüli gömbön


APPARENT_SAMPLES = 96  # a látszó úthossz táblázata ennyi lépésben
APPARENT_FROM = 0.5  # az út e része után a lassuló érkezés egyre inkább a látszó úthosszt lassítja


@lru_cache(maxsize=512)
def _apparent_table(a: Pose, b: Pose) -> tuple[float, ...] | None:
    """A lágy út „érkezési hossza” az út `i/n` pontjaiig, 0..1-re normálva: az út elején a
    bejárt pálya (mint eddig, a `travel_frames` sebességkorlátja ezt méri), APPARENT_FROM után
    simán (smoothstep) átváltva a látszó hosszra (`apparent_change`). Ha az út nem látszik,
    None."""
    pts = [_path_point(a, b, i / APPARENT_SAMPLES, True) for i in range(APPARENT_SAMPLES + 1)]
    steps = [apparent_change(p[0], p[1], q[0], q[1]) for p, q in zip(pts, pts[1:], strict=False)]
    total = sum(steps)
    if total <= 1e-9:
        return None
    acc, out = 0.0, [0.0]
    for i, step in enumerate(steps):
        w = smoothstep(((i + 0.5) / APPARENT_SAMPLES - APPARENT_FROM) / (1 - APPARENT_FROM))
        acc += (1.0 - w) * total / APPARENT_SAMPLES + w * step
        out.append(acc)
    return tuple(v / acc for v in out)


def _apparent_inverse(a: Pose, b: Pose, share: float) -> float:
    """Az út azon része (0..1), ameddig a látszó hossz `share` része telik el: így a lassuló
    érkezés a látszó sebességet lassítja (közelítő úton a kamera a cél felé haladva
    ugyanakkora úton egyre többet mozdít a képen; k19, #152)."""
    table = _apparent_table(a, b)
    if table is None:
        return share
    i = min(max(bisect_right(table, share) - 1, 0), APPARENT_SAMPLES - 1)
    span = table[i + 1] - table[i]
    frac = (share - table[i]) / span if span > 0 else 0.0
    return (i + min(max(frac, 0.0), 1.0)) / APPARENT_SAMPLES


def _view_inverse(a: Pose, b: Pose, share: float) -> float:
    """Az út azon része (0..1), ameddig a kép változásának (`view_change`, a pillanatnyi
    távolsághoz mérve) `share` része telik el: a lebukás (nagytotál → közeli) így egyenletes
    látszó sebességgel halad, nem a végén gyorsul fel (Sydney k2: a záró visszatekerés
    leszállása 55 km-ről 4,2 km-re 0,88 1/s-mal ment a 0,85-ös korlát fölött)."""
    pts = [_path_point(a, b, i / APPARENT_SAMPLES, True) for i in range(APPARENT_SAMPLES + 1)]
    table = [0.0]
    for p, q in zip(pts, pts[1:], strict=False):
        table.append(table[-1] + view_change(p, q, None))
    if table[-1] <= 1e-9:
        return share
    want = share * table[-1]
    i = min(max(bisect_right(table, want) - 1, 0), APPARENT_SAMPLES - 1)
    span = table[i + 1] - table[i]
    frac = (want - table[i]) / span if span > 0 else 0.0
    return (i + min(max(frac, 0.0), 1.0)) / APPARENT_SAMPLES


def travel_pose(a: Pose, b: Pose, u: float, tail: float | None = None,
                fast: bool = False) -> Pose:
    """A két beállítás közti út `u` (0..1) idejű pontja (a `camera_tour` pályája). A `tail`
    (a lassuló érkezés része az útból, `_cruise`) megadásával a profil a látszó úthosszra
    vonatkozik (`_apparent_inverse`), nem a bejárt pályára."""
    if u <= 0.0:
        return a
    far = is_far(a, b)
    if not far:
        return _path_point(a, b, u, False)
    tilt = _tilt(u)
    if fast and not is_hop(a[1], b[1], math.dist(*a), math.dist(*b)):
        # lebukás (`camera.dive_ratio`): a látszó ívhossz szerint, lágy indulással és (a
        # lassuló érkezésnél `tail`) lassuló érkezéssel
        share = _cruise(u) if tail is None else _eased_cruise(u, tail)
        return _path_point(a, b, _view_inverse(a, b, share), True, tilt)
    if tail is None:
        return _path_point(a, b, _cruise(u), True, tilt)
    return _path_point(a, b, _apparent_inverse(a, b, _eased_cruise(u, tail)), True, tilt)


def ease_arrivals(keys: list[tuple[int, Pose]], *, settle: int, tail: int,
                  exempt: Iterable[tuple[int, int]] = (), late: dict[int, int] | None = None
                  ) -> tuple[list[tuple[int, Pose]], dict[int, int]]:
    """Lassuló érkezés a megállásokhoz (k19, #152, konkurencia-k18 P2-2: a kamera hét
    fejezetcímnél egy másodperc alatt fékezett le, a kép változása 8–18-ról 1 alá esett): a
    `with_holds` kulcsaiban minden lágy utazás (`is_far`) utáni megállás (a következő kulcs
    célpontja ugyanaz: sodródás, közelítés) útjának vége legalább `tail` kockás, exponenciálisan
    lassuló szakasz, és ha a megállás 2 × `settle` kockánál hosszabb, az érkezés `settle`
    kockával később van – a megállás elejéből; a rövidebb megállás érkezése marad, de az út vége
    ott is lassul (Fowler k19 #3). A kimenet: az új kulcsok és a `camera_tour` `ease`-e (az
    érkezés kockája → `tail`). Az `exempt` tartományok (utcaszintű fotó: saját ütemezés)
    érintetlenek. A `late` (eredeti érkezési kocka → kocka) a `settle` helyett: ott később érkezik
    (k20: a túl rövid úton a lassulásnak így több ideje marad, camera_plan.plan_tracks)."""
    spans, late = list(exempt), late or {}
    out, ease = list(keys), {}
    for i in range(1, len(out) - 1):
        (_f0, p0), (f1, p1), (f2, p2) = out[i - 1], out[i], out[i + 1]
        if p0 == p1 or p2[1] != p1[1] or not is_far(p0, p1) or \
                any(a <= f1 <= b for a, b in spans):
            continue
        shift, room = late.get(f1, settle), f2 - f1
        if room > 2 * shift:  # a kért (esetleg késői) érkezés
            frame = f1 + shift
        elif room > 2 * settle:  # a késői érkezésnek nincs helye: a szokásos
            frame = f1 + settle
        else:  # túl rövid szakasz: nincs lassuló érkezés eltolása
            frame = f1
        out[i] = (frame, p1)
        ease[frame] = tail
    return out, ease


def _segment_tail(ease: dict[int, int], f0: float, f1: float,
                  cap: float = EASE_OUT_MAX) -> float | None:
    """Az `f0` → `f1` út lassuló érkezésének része (`ease_arrivals`; legfeljebb `cap`), vagy
    None."""
    if f1 not in ease:
        return None
    return min(max(ease[f1] / (f1 - f0), EASE_MIN_SHARE), cap)


def camera_tour(poses: Iterable[tuple[int, Pose]], frames: Iterable[int],
                ease: dict[int, int] | None = None,
                dive_ratio: float | None = None) -> list[CameraKey]:
    """Képkockánkénti kamerakulcsok a kulcspózok között, kulcsról kulcsra (a `chain_track`
    ezt csak az utcaszintű szakaszokon használja): hosszabb úton lágy gyorsítás,
    egyenletes haladás és lassítás (`_cruise`: a kulcsoknál megáll, nincs túllövés), a
    célpont körüli gömbön (nagy fordulásnál sem vág át alacsonyan); rövid elmozdulásnál
    (`DRIFT_M` alatt)
    egyenletes sodródás, a függőleges le- és felszállás egyenes. Az első kulcs előtt és az
    utolsó után áll. Az `ease` (érkezési kocka → kocka; `ease_arrivals`) útjai a végén
    legalább ennyi kockán át lassulnak (legfeljebb az út EASE_OUT_MAX részén)."""
    poses = sorted(poses, key=lambda p: p[0])
    key_frames = [f for f, _ in poses]
    ease = ease or {}
    return [CameraKey(f, *(tuple(v) for v in _tour_pose(poses, key_frames, ease, f, dive_ratio)))
            for f in frames]


def _tour_pose(poses: list[tuple[int, Pose]], key_frames: list[int], ease: dict[int, int],
               f: float, dive_ratio: float | None = None) -> Pose:
    """A `camera_tour` póza az `f` kockán."""
    if f <= key_frames[0]:
        return poses[0][1]
    if f >= key_frames[-1]:
        return poses[-1][1]
    i = bisect_right(key_frames, f) - 1
    (f0, a), (f1, b) = poses[i], poses[i + 1]
    fast = is_fast(a[1], b[1], math.dist(*a), math.dist(*b), dive_ratio)
    return travel_pose(a, b, (f - f0) / (f1 - f0), tail=_segment_tail(ease, f0, f1), fast=fast)


# --- k19 (#155, #156, arXiv-k19 P1-1, P1-2): folytonos pálya és külön haladásgörbe ---
#
# A tulajdonos (#155): „nagytotálba felmentünk, sodródunk, majd meglódulunk valamerre”. A
# kulcsról kulcsra épülő pályán (`camera_tour`) a megállás sodródása egyenes, állandó sebességű
# szakasz volt, az utána induló út egy másik görbe, nulláról induló sebességgel: a k19-es pályán
# a sebességvölgyekben a kamera 19 helyen 80–177°-kal fordult meg (docs/arxiv-kutatas-k19.md,
# „Mérés”). Most a megállástól a következő megállásig egyetlen sima pálya fut (a kulcspózokon
# át, centripetális Catmull–Rom, Yuksel et al. 2011), és az időzítést külön, monoton
# haladásgörbe adja a látszó ívhossz szerint (Joubert et al. 2015; Gebhardt et al. 2018): a
# kamera nem tud visszafordulni, és a sebesség egy egydimenziós függvény.

# a nézési irány fordulása (radián) ennyi súllyal számít a látszó ívhosszba (`view_change`):
# helyben forduló kamera; a körpályán a fordulás és az oldalmozgás ugyanaz a mozgás
VIEW_TURN_WEIGHT = 0.5
CHAIN_SAMPLES = 32  # a pálya kulcsok közti szakaszainak ívhossz-táblázata ennyi lépésben
# a kulcsban ennél nagyobb szögben forduló kamerahely (a két szomszédos húr iránya) ott megáll
# (= plan_check.REVERSAL_MAX_DEG: kisebb fordulásnál a pálya íve megállás nélkül fordul)
KNOT_REVERSE_DEG = 60.0
KNOT_TURN_SHARE = 0.25  # … a kulcs körüli ívdarabok (a szomszédos szakaszok ennyi része) szerint
# a megállás mozgása (sodródás, közelítés) a visszaforduló megállásnál a hossza ennyi részén áll
# meg (rövidebb lassítással a megfordulás sebességvölgye V alakú: check_apparent_jerk) …
HOLD_RAMP = 0.5
# … máshol ennyi alatt áll át a saját sebességére (a cím alatti sodródás ne gyorsuljon,
# check_still_under_titles; a megállás eleji közelítés ne késsen, check_meadow)
HOLD_EDGE = 0.05
HOLD_STOP_SPEED = 0.5  # (a záró sebesség, az átlag egységében, ez alatt: megálló vég)
# a haladás szakaszainak egyenletes sebessége legalább ennyi (a kulcssebességek ehhez
# csökkennek: a profil nem fordulhat vissza)
PROGRESS_MARGIN = 0.05
# a dőlés a láncon a kulcsok közti idő szerint, ekkora koszinuszos rámpával (mint a `_tilt`)
CHAIN_TILT_RAMP = TILT_RAMP


def view_change(a: Pose, b: Pose, ref: float | None = None) -> float:
    """A kép változása két póz közt (a látszó ívhossz eleme): a kamera látszó elmozdulása
    (`apparent_change`, az oldalmozgás a `ref` távolsághoz mérve), vagy ha az nagyobb, a nézési
    irány fordulása (radián, VIEW_TURN_WEIGHT súllyal) – a helyben forduló kamera is halad, amit
    az `apparent_change` nem lát."""
    (l0, t0), (l1, t1) = a, b
    d0 = [t - c for t, c in zip(t0, l0, strict=True)]
    d1 = [t - c for t, c in zip(t1, l1, strict=True)]
    n0 = math.sqrt(sum(x * x for x in d0)) or 1.0
    n1 = math.sqrt(sum(x * x for x in d1)) or 1.0
    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(d0, d1, strict=True)) / (n0 * n1)))
    return max(apparent_change(l0, t0, l1, t1, ref=ref), VIEW_TURN_WEIGHT * math.acos(dot))


def _shape_rule(sl: float, sr: float, v: float) -> float:
    """Alakhű (Fritsch–Carlson) érintő: ahol a két szomszédos húr előjele eltér vagy nulla, 0,
    különben legfeljebb a kisebbik húr meredekségének háromszorosa – egy kulcson át állandó
    komponens (a sodródás célpontja) állandó marad, és a pálya nem lő túl (Codex k19-2 #3)."""
    if sl * sr <= 0.0:
        return 0.0
    lim = 3.0 * min(abs(sl), abs(sr))
    return math.copysign(min(abs(v), lim), sl) if v * sl > 0 else 0.0


def _offset_rule(sl: float, sr: float, v: float) -> float:
    """A kamera célponthoz viszonyított helyének érintője: nulla húrnál a Catmull–Rom érintő,
    előjelváltásnál legfeljebb a kisebbik húr háromszorosa, máshol alakhű – nullázva az érintő
    ott is nulla lett, ahol csak egy-egy komponens fordul vissza (a sodródás azimutja a
    következő, azonos irányú beállításnál), és a pálya a kulcsban megtört."""
    if sl * sr == 0.0:
        return v
    if sl * sr < 0.0:
        lim = 3.0 * min(abs(sl), abs(sr))
        return max(-lim, min(lim, v))
    return _shape_rule(sl, sr, v)


def _cr_tangents(points: list[tuple[float, ...]], knots: list[float],
                 rule: Callable[[float, float, float], float]) -> list[tuple[float, ...]]:
    """A nem egyenletes (centripetális csomópontú) Catmull–Rom érintői a csomópontokban
    (Barry–Goldman alak: (P_k − P_k−1)/Δ_k−1 − (P_k+1 − P_k−1)/(Δ_k−1 + Δ_k) + (P_k+1 − P_k)/Δ_k),
    komponensenként a `rule` szerint korlátozva; a végeken a szomszéd tükrözött pontjával (a
    húr meredeksége)."""
    n, out = len(points), []
    for k in range(n):
        if k == 0 or k == n - 1:
            j = 0 if k == 0 else n - 2
            dt = knots[j + 1] - knots[j]
            out.append(tuple((q - p) / dt for p, q in zip(points[j], points[j + 1], strict=True)))
            continue
        dl, dr = knots[k] - knots[k - 1], knots[k + 1] - knots[k]
        out.append(tuple(rule((p1 - p0) / dl, (p2 - p1) / dr,
                              (p1 - p0) / dl - (p2 - p0) / (dl + dr) + (p2 - p1) / dr)
                         for p0, p1, p2 in zip(points[k - 1], points[k], points[k + 1],
                                               strict=True)))
    return out


def _shape_tangents(points, knots) -> list[tuple[float, ...]]:
    """A célpont érintői (`_shape_rule`: a megállás alatt állandó célpont állandó marad)."""
    return _cr_tangents(points, knots, _shape_rule)


def _offset_tangents(points, knots) -> list[tuple[float, ...]]:
    """A kamera célponthoz viszonyított helyének érintői (`_offset_rule`)."""
    return _cr_tangents(points, knots, _offset_rule)


def _hermite(p0, m0, p1, m1, u: float, dt: float) -> tuple[float, ...]:
    u2, u3 = u * u, u * u * u
    h00, h10, h01, h11 = 2 * u3 - 3 * u2 + 1, u3 - 2 * u2 + u, -2 * u3 + 3 * u2, u3 - u2
    return tuple(h00 * a + h10 * dt * b + h01 * c + h11 * dt * d
                 for a, b, c, d in zip(p0, m0, p1, m1, strict=True))


class _Chain:
    """Egy megállástól a következőig tartó pálya (a kulcspózokon át): a célpont (x, y, z) és a
    kamera célponthoz viszonyított helye (log távolság, kitekert azimut, dőlés) külön-külön
    alakhű Catmull–Rom görbe ugyanazokkal a centripetális csomópontokkal (a kulcsok közti
    `view_change` gyöke), a hosszú utakon a régi ívvel (`ARC_PULL`, `ARC_LIFT_DEG`; az ív a
    szakasz végein vízszintesen fut be, a csatlakozás sima marad). A pálya paramétere a
    látszó ívhossz (`s`)."""

    def __init__(self, poses: list[Pose], flat: Iterable[int] = (),
                 dive_ratio: float | None = None):
        self.poses = poses
        steps = [view_change(a, b) for a, b in zip(poses, poses[1:], strict=False)]
        self.knots = [0.0]
        for d in steps:
            self.knots.append(self.knots[-1] + math.sqrt(max(d, 1e-12)))
        self.targets = [tuple(p[1]) for p in poses]
        offsets, prev = [], None
        for loc, tgt in poses:
            r, az, el = _spherical(loc, tgt)
            if prev is not None:  # kitekert azimut: a rövidebb úton fordul
                az = prev + (az - prev + math.pi) % (2 * math.pi) - math.pi
            offsets.append((math.log(r), az, el))
            prev = az
        self.offsets = offsets
        self.t_tan = _shape_tangents(self.targets, self.knots)
        self.o_tan = _offset_tangents(self.offsets, self.knots)
        # a hosszú út íve (mint az `_orbit`): csak a lágy utazáson, a függőleges úton nem, és a
        # `flat` szakaszokon sem (a kamera ott megállás nélkül halad át a kulcson: az ív végei a
        # kulcsban le- és felívelő törést adnának)
        flat = set(flat)
        self.arcs = [is_far(a, b) and math.dist(a[0][:2], b[0][:2]) >= 1.0 and k not in flat
                     for k, (a, b) in enumerate(zip(poses, poses[1:], strict=False))]
        # Sydney k2 (#350): a felemelkedő utak (`is_hop`) a régi ív helyett
        self.hops = [arc and is_hop(a[1], b[1], math.dist(*a), math.dist(*b))
                     for arc, (a, b) in zip(self.arcs, zip(poses, poses[1:], strict=False),
                                            strict=True)]
        self.fast = [arc and is_fast(a[1], b[1], math.dist(*a), math.dist(*b), dive_ratio)
                     for arc, (a, b) in zip(self.arcs, zip(poses, poses[1:], strict=False),
                                            strict=True)]
        sig, s, last = [0.0], [0.0], poses[0]
        for k in range(len(poses) - 1):
            # az oldalmozgás a szakasz két végének mértani közepes távolságához mérve (mint a
            # `travel_frames`): a hosszú út eleje és vége egyenletesen halad
            ref = math.sqrt(max(math.dist(*poses[k]), 1.0) * max(math.dist(*poses[k + 1]), 1.0))
            if self.fast[k]:  # a felemelkedő/lebukó út a pillanatnyi távolsághoz mérve
                ref = None
            steps = []
            for i in range(1, CHAIN_SAMPLES + 1):
                x = self.knots[k] + (self.knots[k + 1] - self.knots[k]) * i / CHAIN_SAMPLES
                cur = self.pose_at(x)
                sig.append(x)
                steps.append(view_change(last, cur, ref=ref))
                last = cur
            for d in steps:
                s.append(s[-1] + d)
        self.sig, self.s = sig, s
        self.key_s = [s[k * CHAIN_SAMPLES] for k in range(len(poses))]
        # a σ(s) inverz meredeksége a táblázat pontjaiban (Fritsch–Carlson: monoton, köbös
        # Hermite-tel C1 – lineárisan a kamera sebessége a táblázat pontjainál lépcsőzött, és a
        # megfordulás utáni induláskor 0,99 1/s³-es rántást adott, check_apparent_jerk)
        slopes = [(b1 - a1) / (b0 - a0) if b0 > a0 else 0.0
                  for a0, b0, a1, b1 in zip(s, s[1:], sig, sig[1:], strict=False)]
        self.dsig = [slopes[0]] + [_harmonic(p, q) for p, q in zip(slopes, slopes[1:],
                                                                    strict=False)] + [slopes[-1]]

    def _segment(self, x: float) -> tuple[int, float]:
        k = min(max(bisect_right(self.knots, x) - 1, 0), len(self.knots) - 2)
        dt = self.knots[k + 1] - self.knots[k]
        return k, min(max((x - self.knots[k]) / dt, 0.0), 1.0)

    def target_at(self, x: float) -> Vec3:
        k, u = self._segment(x)
        if self.hops[k]:  # a célpont a felemelkedés után indul
            u = _hop_shift(u)
        dt = self.knots[k + 1] - self.knots[k]
        return _hermite(self.targets[k], self.t_tan[k], self.targets[k + 1], self.t_tan[k + 1],
                        u, dt)

    def location_at(self, x: float, el: float | None = None) -> Vec3:
        """A kamera helye a pálya `x` paraméterénél; az `el` (dőlés, radián) megadásával az a
        pályáé helyett (`chain_track`: a dőlés a kulcsok közti idő szerint, `_tilt`)."""
        k, u = self._segment(x)
        dt = self.knots[k + 1] - self.knots[k]
        tgt = self.target_at(x)
        log_r, az, own = _hermite(self.offsets[k], self.o_tan[k], self.offsets[k + 1],
                                  self.o_tan[k + 1], u, dt)
        el = own if el is None else el
        r = math.exp(log_r)
        if self.hops[k]:
            t0, t1 = self.targets[k], self.targets[k + 1]
            (lr0, _, el0), (lr1, _, el1) = self.offsets[k], self.offsets[k + 1]
            r, el = _hop_offset(t0, t1, (math.exp(lr0), el0), (math.exp(lr1), el1), el, u)
        elif self.arcs[k]:
            t0, t1 = self.targets[k], self.targets[k + 1]
            span = min(math.dist(t0, t1) / max(r, 1.0), ARC_SPAN_MAX)
            bump = _arc_bump(u)
            r *= 1.0 + ARC_PULL * bump * span
            el += min(math.radians(ARC_LIFT_DEG) * bump * min(span, 1.0),
                      max(math.radians(ARC_EL_MAX_DEG) - el, 0.0))
        return (tgt[0] + r * math.cos(el) * math.cos(az), tgt[1] + r * math.cos(el) * math.sin(az),
                tgt[2] + r * math.sin(el))

    def knot_turn(self, k: int, share: float = KNOT_TURN_SHARE) -> float:
        """A kamera helyének fordulása (fok) a `k`-adik kulcsban: a pálya a két szomszédos
        szakasz `share` részén (a kulcshoz közeli ívdarabok húrja)."""
        if k <= 0 or k >= len(self.knots) - 1:
            return 0.0
        x = self.knots[k]
        before = x - share * (x - self.knots[k - 1])
        after = x + share * (self.knots[k + 1] - x)
        return _turn_between(self.location_at(before), self.location_at(x),
                             self.location_at(after))

    def pose_at(self, x: float) -> Pose:
        return self.location_at(x), self.target_at(x)

    def param(self, s: float) -> float:
        """A pálya paramétere a látszó ívhossz `s` pontjánál (monoton köbös interpoláció)."""
        i = min(max(bisect_right(self.s, s) - 1, 0), len(self.s) - 2)
        span = self.s[i + 1] - self.s[i]
        if span <= 0:
            return self.sig[i]
        t = min(max((s - self.s[i]) / span, 0.0), 1.0)
        return _hermite((self.sig[i],), (self.dsig[i],), (self.sig[i + 1],), (self.dsig[i + 1],),
                        t, span)[0]


def _harmonic(a: float, b: float) -> float:
    return 2 * a * b / (a + b) if a > 0 and b > 0 else 0.0


class _Segment(NamedTuple):
    """A haladásgörbe egy kulcsközi szakasza: a kezdő és záró sebesség (az átlag egységében), a
    rámpák, és a lassuló érkezés (`tail` None: koszinuszos lassítás)."""

    start: float
    end: float
    ramp_in: float
    ramp_out: float
    tail: float | None
    land: float = EASE_LAND
    decay: float = CHAIN_EASE_DECAY

    def out_weight(self) -> float:
        """A záró szakasz súlya a `_cruise_level`-ben."""
        if self.tail is None:
            return self.ramp_out / 2
        return self.tail * (1.0 - _ease_dist(1.0, self.land, self.decay))

    def at(self, u: float) -> float:
        if self.tail is None:
            return _profile(u, self.start, self.end, self.ramp_in, self.ramp_out)
        return _eased_profile(u, self.start, self.end, self.ramp_in, tail=self.tail,
                              land=self.land, decay=self.decay)


class _Arrival(NamedTuple):
    """A lassuló érkezés adatai: a kockasebesség, a lassulás alapkockái (`ease_arrivals`), és a
    szigorítás (`_fit_arrival` ratio, v_land; None: az alapprofil, `_eased_arrival`)."""

    fps: float
    frames: int
    ratio: float | None = None
    v_land: float = ARRIVE_V_LAND
    ramp_s: float = 0.0  # az alap lassuló érkezés legkisebb gyorsítása (`camera.eased_ramp_s`)


def _eased_arrival(start: float, end: float, span: float, fps: float, frames: int,
                   ramp_s: float = 0.0) -> _Segment:
    """Az alap lassuló érkezés (k19): a szakasz végének `frames` kockája (legalább
    EASE_MIN_SHARE, legfeljebb CHAIN_EASE_MAX rész) CHAIN_EASE_DECAY-nyi exponenciális
    lassulás, a megállás legalább EASE_LAND_S; ahol ez a mért képmozgás szerint hirtelen fékez,
    a camera_plan.plan_tracks a `_fit_arrival`-lal szigorít. A gyorsítás legalább
    `ramp_s` (`camera.eased_ramp_s`; legfeljebb RAMP_IN_MAX rész, a lassulás ennyivel
    rövidebb), mint a `_fit_arrival`-ban az ARRIVE_RAMP_S (Székesfehérvár k2: a 3,5 s-os, két
    rejtett megálló közti úton a RAMP_MIN-es, 0,5 s-os gyorsítás 0,50 1/s³-es rántást adott,
    check_apparent_jerk)."""
    tail = min(max(frames / span, EASE_MIN_SHARE), CHAIN_EASE_MAX)
    ri = min(CRUISE_RAMP, max(RAMP_MIN, 1.0 - tail - CRUISE_MIN))
    if ri < (ramp_min := min(RAMP_IN_MAX, ramp_s * fps / span)):
        ri, tail = ramp_min, min(tail, 1.0 - ramp_min - CRUISE_MIN)
    land = round(min(max(EASE_LAND, EASE_LAND_S * fps / (tail * span)), EASE_LAND_MAX), 3)
    return _Segment(start, end, ri, CRUISE_RAMP, tail, land, CHAIN_EASE_DECAY)


def _fit_arrival(start: float, end: float, avg: float, span: float, fps: float,
                 ratio: float = ARRIVE_RATIO, v_land: float = ARRIVE_V_LAND) -> _Segment:
    """A lassuló érkezés szakasza (k20): a lassulás mértéke és hossza a szakasz tényleges
    sebességéből. A kamera a látszó ívhossz szerint az egyenletes c·`avg` sebességről (1/s) a
    záró (`end`) fölé ARRIVE_V_LAND-ig lassul, másodpercenként legfeljebb ARRIVE_RATIO-szorosára
    (a decay = ln(v / ARRIVE_V_LAND), a hossza decay / ln ARRIVE_RATIO + EASE_LAND_S), és csak
    onnan áll meg (EASE_LAND_S) – így a cím előtti utolsó másodpercekben a kép mozgása minden
    úthossznál egyenletesen fogy (check_arrival_ease: a rögzített EASE_OUT_S-sel és ln 6-tal a
    rövid és a gyors utak érkezése prepare-ről prepare-re más fejezetnél esett 2,5-szeres fölé).
    `avg`: a szakasz átlaga (ívhossz/kocka), `span`: a hossza (kocka); a `ratio` és a `v_land`
    az ARRIVE_RATIO és az ARRIVE_V_LAND helyett (a camera_plan.plan_tracks a mért képmozgás
    szerint szigorítja). A
    lassulás legfeljebb a
    szakasz CHAIN_EASE_MAX része (a gyorsításnak RAMP_MIN, az egyenletes haladásnak CRUISE_MIN
    marad)."""
    tail, land, decay = EASE_MIN_SHARE, EASE_LAND, CHAIN_EASE_DECAY
    # a gyorsítás legalább ARRIVE_RAMP_S (a rövid úton 0,8 s-os gyorsítás 0,52 1/s³-es rántást
    # adott a megfordulás utáni induláskor, check_apparent_jerk), ehhez a lassulás rövidebb
    ramp_min = min(CRUISE_RAMP, max(RAMP_MIN, ARRIVE_RAMP_S * fps / span))
    tail_max = min(CHAIN_EASE_MAX, 1.0 - ramp_min - CRUISE_MIN)
    per_s = (1.0 - EASE_ONSET / 2) * math.log(ratio)  # a log-csökkenés üteme (1/s)
    for _ in range(ARRIVE_FIT_PASSES):
        ri = min(CRUISE_RAMP, max(ramp_min, 1.0 - tail - CRUISE_MIN))
        w = tail * (1.0 - _ease_dist(1.0, land, decay))
        cruise = max(_cruise_level(start, end, ri, w), 0.0) * avg * fps
        excess = max(cruise - end * avg * fps, 1e-9)
        decay = round(max(math.log(excess / v_land), ARRIVE_DECAY_MIN), 2)
        seconds = decay / per_s + EASE_LAND_S
        tail = min(max(seconds * fps / span, EASE_MIN_SHARE), tail_max)
        if seconds * fps > tail * span:  # rövid út: a lassulás üteme marad, a megállás
            # magasabbról indul
            decay = round(max(per_s * (tail * span / fps - EASE_LAND_S), ARRIVE_DECAY_MIN), 2)
        land = round(min(max(EASE_LAND, EASE_LAND_S * fps / (tail * span)), EASE_LAND_MAX), 3)
    ri = min(CRUISE_RAMP, max(ramp_min, 1.0 - tail - CRUISE_MIN))
    return _Segment(start, end, ri, CRUISE_RAMP, tail, land, decay)


PROGRESS_FIX_PASSES = 2


class _Progress:
    """Monoton haladásgörbe a (kocka, ívhossz) kulcsokon át (k19, arXiv-k19 P1-1): kulcsról
    kulcsra a `_profile`/`_eased_profile`, a kulcsban mindkét oldalon ugyanazzal a sebességgel és
    nulla gyorsulással. A sebesség a kulcsban: a lánc végén (álló kamera) 0, ha ott út kezdődik
    vagy végződik (különben a megállás mozgásáé); a megállás mozgása (`moves[j]` hamis) és az út
    határán a megállás átlagsebessége (a megállás alatti mozgás folytatódik, és abból indul az
    út); két megállás vagy két út közt a két átlag harmonikus közepe; a `stops` indexű
    kulcsokban 0. Minden kulcssebesség legfeljebb a két szomszédos átlag kisebbikének
    háromszorosa (Fritsch–Carlson), és ha egy szakasz egyenletes sebessége így is negatív lenne
    (a profil visszafordulna), a szakasz két kulcssebessége arányosan kisebb (Codex k19-3 #1:
    a 10-szeres kezdősebességgel a haladás túllőtt a kulcson, majd visszafordult)."""

    def __init__(self, knots: list[tuple[float, float]], moves: list[bool],
                 arrivals: "list[_Arrival | None]", stops: Iterable[int] = ()):
        """`arrivals[j]`: a j-edik szakasz lassuló érkezése (`_Arrival`), vagy None."""
        self.frames = [f for f, _ in knots]
        self.s = [s for _, s in knots]
        avg = [(s1 - s0) / (f1 - f0) for (f0, s0), (f1, s1) in zip(knots, knots[1:],
                                                                  strict=False)]
        spans = [f1 - f0 for f0, f1 in zip(self.frames, self.frames[1:], strict=False)]
        speeds = self._knot_speeds(avg, moves, set(stops))
        # a szakasz profilja ne forduljon vissza (c ≥ 0); a második kör a szomszédos
        # szakaszok lenullázott csomósebességeit is látja, több nem kell (egy nullázás mindkét
        # szomszédot egyszerre állítja)
        for _ in range(PROGRESS_FIX_PASSES):
            for j, d in enumerate(avg):
                if d <= 0:
                    speeds[j] = speeds[j + 1] = 0.0
                    continue
                seg = self._segment(moves[j], arrivals[j], speeds[j] / d, speeds[j + 1] / d,
                                    d, spans[j])
                need = seg.start * seg.ramp_in / 2 + seg.end * seg.out_weight()
                if need > 1.0 - PROGRESS_MARGIN:
                    k = (1.0 - PROGRESS_MARGIN) / need
                    speeds[j], speeds[j + 1] = speeds[j] * k, speeds[j + 1] * k
        self.segments = [self._segment(moves[j], arrivals[j],
                                       speeds[j] / d if d > 0 else 0.0,
                                       speeds[j + 1] / d if d > 0 else 0.0, d, spans[j])
                         for j, d in enumerate(avg)]

    @staticmethod
    def _segment(moves: bool, arrival: "_Arrival | None", a: float, b: float, d: float,
                 span: float) -> _Segment:
        if moves and arrival is not None and d > 0:
            if arrival.ratio is None:
                return _eased_arrival(a, b, span, arrival.fps, arrival.frames, arrival.ramp_s)
            return _fit_arrival(a, b, d, span, arrival.fps, arrival.ratio, arrival.v_land)
        if moves:
            return _Segment(a, b, CRUISE_RAMP, CRUISE_RAMP, None)
        # a megállás mozgása gyorsan indul, és csak a megálló végén lassít hosszan
        return _Segment(a, b, HOLD_EDGE, HOLD_RAMP if b < HOLD_STOP_SPEED else HOLD_EDGE, None)

    @staticmethod
    def _knot_speeds(avg: list[float], moves: list[bool], stops: set[int]) -> list[float]:
        # a lánc végén a megállás mozgása (sodródás) a saját sebességével indul, illetve ér
        # véget (mint a k19 előtt: az álló kamerától a sodródásig csak a simítás vezet át) – a
        # nulláról induló sodródás a cím alatt másfélszer gyorsabb lett (check_still_under_titles)
        speeds = [0.0 if moves[0] else avg[0]]
        for j in range(1, len(avg)):
            left, right = moves[j - 1], moves[j]
            if j in stops:
                v = 0.0
            elif left and not right:
                v = avg[j]
            elif right and not left:
                v = avg[j - 1]
            else:
                v = _harmonic(avg[j - 1], avg[j])
            speeds.append(min(v, 3.0 * min(avg[j - 1], avg[j])))
        speeds.append(0.0 if moves[-1] else avg[-1])
        return speeds

    def __call__(self, f: float) -> float:
        if f <= self.frames[0]:
            return self.s[0]
        if f >= self.frames[-1]:
            return self.s[-1]
        j = bisect_right(self.frames, f) - 1
        u = (f - self.frames[j]) / (self.frames[j + 1] - self.frames[j])
        return self.s[j] + (self.s[j + 1] - self.s[j]) * self.segments[j].at(u)


def _progress(chain: "_Chain", frames: list[int], ease: dict[int, int],
              holds: "set[int] | None", collapse: Iterable[int] = (),
              ratios: dict[int, tuple[float, float]] | None = None,
              ramp_s: float = 0.0) -> _Progress:
    """A lánc (`chain`, kulcskockái `frames`) haladásgörbéje. A `holds` a megállás mozgásának
    kezdőkulcsai (lánc-index; None: minden azonos célpontú szakasz megállás). A `collapse`
    indexű kulcs (rejtett megálló érkezése, `_collapsing`) és a következő (a kitartás vége)
    helyett egyetlen, a kettő közepén átmenő kulcs: a kamera helye ott nem lassul le, megállás
    nélkül halad tovább (k19, #156, arXiv-k19 P1-2). Ahol a kamera helye a kulcsban
    visszafordul, ott a sebesség 0 (`_Progress` `stops`)."""
    poses, key_s, collapse, n = chain.poses, chain.key_s, set(collapse), len(frames)
    # (kocka, ívhossz, a kulcs indexe, a kamera helye; a rejtett megálló közepénél az index None)
    entries, k = [], 0
    while k < n:
        if k in collapse:
            entries.append(((frames[k] + frames[k + 1]) / 2, (key_s[k] + key_s[k + 1]) / 2, None,
                            _midpoint(poses[k][0], poses[k + 1][0])))
            k += 2
        else:
            entries.append((frames[k], key_s[k], k, poses[k][0]))
            k += 1

    def hold(k: int) -> bool:  # a k-adik kulcstól a következőig a megállás mozgása tart
        return poses[k][1] == poses[k + 1][1] if holds is None else k in holds
    moves, arrive = [], []
    for (_f0, _s0, k0, _l0), (f1, _s1, k1, _l1) in zip(entries, entries[1:], strict=False):
        # a megállás (sodródás, közelítés) egyenletes, az út (más célpont, vagy azonos célpontú
        # nagy közelítés, keringés két megállás közt: Codex k19-3 #2) gyorsít és lassít
        moves.append(k0 is None or k1 is None or not hold(k0))
        # lassuló érkezés: a kockasebesség az `ease` kockáiból (EASE_OUT_S másodpercnyiak)
        arrive.append(_Arrival(ease[f1] / EASE_OUT_S, ease[f1],
                               *(ratios or {}).get(f1, (None, ARRIVE_V_LAND)), ramp_s)
                      if k1 is not None and f1 in ease else None)
    # ahol a kamera helye a kulcsban visszafordul (közelítés után távolodik, a sodródás az úttal
    # szemben), ott megáll: menet közben a megfordulás „meglódulás” lenne (k19, #155); a pálya
    # kulcs körüli ívdarabjai szerint is (a rövid sodródás után az út eleje – az ív emelkedése –
    # a húrnál élesebben fordulhat; TikTok, 1890: 49°-os húr, 107°-os út)
    stops = {j for j in range(1, len(entries) - 1) if entries[j][2] is not None
             and max(_turn_between(entries[j - 1][3], entries[j][3], entries[j + 1][3]),
                     chain.knot_turn(entries[j][2])) > KNOT_REVERSE_DEG}
    return _Progress([(f, s) for f, s, _k, _l in entries], moves, arrive, stops)


def _midpoint(a: Vec3, b: Vec3) -> Vec3:
    return tuple((p + q) / 2 for p, q in zip(a, b, strict=True))


def _collapsing(poses: list[Pose], linger: Iterable[int]) -> set[int]:
    """A `linger` indexű (lánc-index) rejtett megállók közül azok, ahol a kamera helye megállás
    nélkül halad át (`_progress`): nem a lánc két végén, és a pálya ott nem fordul vissza
    (KNOT_REVERSE_DEG – visszaforduló útnál, ha a következő templom arra van, amerről a kamera
    jött, az érkezéskor megáll, és a kitartás alatt már a következő felé sodródik)."""
    linger, n, out = set(linger), len(poses), set()
    prev, k = poses[0][0], 0
    while k < n:
        if k in linger and 0 < k < n - 2:
            mid = _midpoint(poses[k][0], poses[k + 1][0])
            if _turn_between(prev, mid, poses[k + 2][0]) <= KNOT_REVERSE_DEG:
                out.add(k)
                prev, k = mid, k + 2
                continue
        prev, k = poses[k][0], k + 1
    return out


def _turn_between(a: Vec3, b: Vec3, c: Vec3) -> float:
    """Az a → b és a b → c húr iránya közti szög (fok); nulla hosszú húrnál 0."""
    u = [y - x for x, y in zip(a, b, strict=True)]
    v = [y - x for x, y in zip(b, c, strict=True)]
    nu, nv = math.sqrt(sum(x * x for x in u)), math.sqrt(sum(x * x for x in v))
    if nu < 1e-6 or nv < 1e-6:
        return 0.0
    dot = sum(x * y for x, y in zip(u, v, strict=True)) / (nu * nv)
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _runs(poses: list[tuple[int, Pose]], spans: list[tuple[int, int]]) -> list[list[int]]:
    """A láncok kulcsindexei: egymás utáni, nem álló (a két póz eltér) és nem a `spans`
    tartományokat (utcaszint, prológus) érintő utak."""
    def held(f: int) -> bool:
        return any(a <= f <= b for a, b in spans)
    runs, cur = [], None
    for k in range(len(poses) - 1):
        (f0, a), (f1, b) = poses[k], poses[k + 1]
        if a != b and not held(f0) and not held(f1):
            cur = cur if cur is not None else [k]
            cur.append(k + 1)
        elif cur is not None:
            runs.append(cur)
            cur = None
    if cur is not None:
        runs.append(cur)
    return runs


def _flat_segments(chain_poses: list[Pose], collapse: set[int]) -> set[int]:
    """A lánc ív nélküli szakaszai: két út közt (nincs megállás), és a rejtett megállóhoz be- és
    onnan kifutó úton (a kamera ott megállás nélkül halad át: az ív végei törést adnának)."""
    moving = [a[1] != b[1] for a, b in zip(chain_poses, chain_poses[1:], strict=False)]
    return {j for j in range(len(moving)) if (j > 0 and moving[j] and moving[j - 1])
            or (j + 1 < len(moving) and moving[j] and moving[j + 1])
            or j + 1 in collapse or j - 1 in collapse}


class _BuiltChain(NamedTuple):
    chain: "_Chain"
    target: _Progress  # a célpont haladása
    place: _Progress  # a kamera helyéé (a rejtett megállónál nem áll meg)
    frames: list[int]  # a lánc kulcskockái


def _chain_pose(built: _BuiltChain, j: int, f: float) -> Pose:
    """A lánc póza az `f` kockán (`j`: a lánc kulcsközi szakasza). k19 (#161): a dőlés a kulcsok
    közti teljes idő alatt változik (CHAIN_TILT_RAMP), nem a pályán – a látszó ívhossz szerinti
    haladással az út elején és végén billentett."""
    chain, (f0, f1) = built.chain, built.frames[j:j + 2]
    el0, el1 = chain.offsets[j][2], chain.offsets[j + 1][2]
    el = el0 + (el1 - el0) * _profile((f - f0) / (f1 - f0), ramp_in=CHAIN_TILT_RAMP,
                                      ramp_out=CHAIN_TILT_RAMP)
    return (chain.location_at(chain.param(built.place(f)), el=el),
            chain.target_at(chain.param(built.target(f))))


def chain_track(poses: Iterable[tuple[int, Pose]], frames: Iterable[int],
                ease: dict[int, int] | None = None, linger_frames: Iterable[int] = (),
                exempt: Iterable[tuple[int, int]] = (),
                hold_frames: Iterable[int] | None = None,
                arrive_ratio: dict[int, tuple[float, float]] | None = None,
                dive_ratio: float | None = None, eased_ramp_s: float = 0.0
                ) -> list[CameraKey]:
    """Képkockánkénti kamerakulcsok (a `camera_tour` helyett; k19, #155, #156, arXiv-k19 P1):
    a kulcspózok láncain (két álló megállás – azonos egymás utáni póz – vagy utcaszintű szakasz
    között) egyetlen sima pálya (`_Chain`), a kamera helye és célpontja egy-egy monoton
    haladásgörbével (`_Progress`) a látszó ívhossz szerint; a megállás sodródása az út része, nem
    külön egyenes. Az `ease` (`ease_arrivals`) a lassuló érkezések; a `hold_frames` a megállás
    mozgásának kezdőkockái (`with_holds` `holds`; None: minden azonos célpontú szakasz az). A
    `linger_frames` kockájú kulcsok (rejtett megálló érkezése a `hold_until` kitartással) a
    következő kulccsal együtt: a célpont a kitartás alatt rajta marad (a kinövésen), a kamera
    helye közben megállás nélkül halad tovább (a tulajdonos, #156: „erre-néz-a-kamera-közben-
    lassan-mozog-már-a-következő-felé-nézd-az-is-épp-kinő-és-fordulunk-tovább”). Az `exempt`
    tartományokat érintő utak (utcaszintű fotó, prológus) a régi, kulcsról kulcsra menő pályán
    (`camera_tour`). Az `arrive_ratio` (érkezési kocka → (arány, a megállás sebessége)) a lassuló
    érkezés másodpercenkénti lassulását és a megállás szintjét szigorítja (`_fit_arrival`)."""
    poses = sorted(poses, key=lambda p: p[0])
    key_frames = [f for f, _ in poses]
    ease, linger_frames = ease or {}, set(linger_frames)
    hold_frames = None if hold_frames is None else set(hold_frames)
    owner: dict[int, tuple[_BuiltChain, int]] = {}  # kulcsindex → (lánc, a szakasza)
    for idx in _runs(poses, list(exempt)):
        chain_poses = [poses[k][1] for k in idx]
        # a rejtett megálló: a kitartás vége ugyanazt a célpontot nézi (lánc-indexek)
        collapse = _collapsing(chain_poses, {
            j for j, k in enumerate(idx) if key_frames[k] in linger_frames and j + 1 < len(idx)
            and chain_poses[j + 1][1] == chain_poses[j][1]})
        chain = _Chain(chain_poses, _flat_segments(chain_poses, collapse), dive_ratio)
        fr = [key_frames[k] for k in idx]
        holds = None if hold_frames is None else \
            {j for j, k in enumerate(idx) if key_frames[k] in hold_frames}
        target = _progress(chain, fr, ease, holds, ratios=arrive_ratio, ramp_s=eased_ramp_s)
        place = _progress(chain, fr, ease, holds, collapse, arrive_ratio,
                          eased_ramp_s) if collapse else target
        built = _BuiltChain(chain, target, place, fr)
        for j, k in enumerate(idx[:-1]):
            owner[k] = (built, j)
    out = []
    for f in frames:
        i = bisect_right(key_frames, f) - 1
        if i in owner:
            loc, tgt = _chain_pose(*owner[i], f)
        else:
            loc, tgt = _tour_pose(poses, key_frames, ease, f, dive_ratio)
        out.append(CameraKey(f, tuple(loc), tuple(tgt)))
    return out


def smooth_track(keys: list[CameraKey], *, fps: int, sigma_s: float = SMOOTH_SIGMA_S,
                 keep: list[tuple[int, int]] = (), circular: bool = False) -> list[CameraKey]:
    """A kockánkénti pálya Gauss-simítása (σ = `sigma_s`): a megállás → utazás és a
    szakaszhatárok sebességtörései eltűnnek, a hosszú megállások és az út íve maradnak
    (6. kör, a tulajdonos: „simíts ki mindent”). A `keep` tartományok (utcaszintű
    felvételek) kockái nem változnak. A szélein a sorozat első/utolsó kockájával pótol;
    `circular` esetén körbefut (a videóban a prológus vége után a film eleje jön, a film
    vége után az epilógus, azaz a prológus eleje – review k6: ugrás a film indulásakor)."""
    sigma = sigma_s * fps
    if sigma <= 0 or len(keys) < 3:
        return keys
    r = int(3 * sigma)
    weights = [math.exp(-0.5 * (d / sigma) ** 2) for d in range(-r, r + 1)]
    total = sum(weights)
    n, out = len(keys), []
    for i, k in enumerate(keys):
        if any(a <= k.frame <= b for a, b in keep):
            out.append(k)
            continue
        loc, tgt = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        for w, d in zip(weights, range(-r, r + 1), strict=True):
            j = (i + d) % n if circular else min(max(i + d, 0), n - 1)
            for axis in range(3):
                loc[axis] += w * keys[j].location[axis]
                tgt[axis] += w * keys[j].target[axis]
        out.append(CameraKey(k.frame, tuple(v / total for v in loc),
                             tuple(v / total for v in tgt)))
    return out


def roof_heights(rows: list[dict], *, cell: float = 25.0) -> Callable[[float, float], float]:
    """A legmagasabb tetőpont (base_z + height) a pont cellájában és a szomszédaiban: a
    kamera ütközésvizsgálatához az épületek fölött is (kritika-3). Az alaprajz befoglaló
    téglalapjának minden cellája számít (nagy épület közepe is); óvatos: a később épülő
    házakat is számolja. A `height` a hívó által ráhagyással megadott teljes magasság."""
    tops: dict[tuple[int, int], float] = {}
    for r in rows:
        top = r["base_z"] + r["height"]
        xs, ys = [p[0] for p in r["footprint"]], [p[1] for p in r["footprint"]]
        for i in range(int(min(xs) // cell), int(max(xs) // cell) + 1):
            for j in range(int(min(ys) // cell), int(max(ys) // cell) + 1):
                tops[(i, j)] = max(tops.get((i, j), float("-inf")), top)

    def roof(x: float, y: float) -> float:
        i, j = int(x // cell), int(y // cell)
        return max((tops.get((i + di, j + dj), float("-inf"))
                    for di in (-1, 0, 1) for dj in (-1, 0, 1)), default=float("-inf"))
    return roof
