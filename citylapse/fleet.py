"""Az első flotta (Sydney k2, #349; konkurencia-sydney P1: a film a hajók érkezésével indul).

A `fleet` effekt hajói szakaszonként (`legs`) hajóznak egy közös vonalon: a szakasz a saját évének
első kockáján indul (a fejezet megállásának elején: Timeline.frame_at), `sail_s` filmidő alatt ér a
végére, és ott vár a következő szakaszig. Az évek a megállás alatt állnak, ezért a mozgás filmidőben
számol (mint a telepeseké, citylapse.settlers). A hajók egymás mögött, `SPACING_M` távolságra
haladnak, felváltva kissé oldalra tolva; a vonal eleje előtti hajó a első szakasz irányában, a
nyílt tengeren vár. A szakaszok után a hajók a Cove-ban horgonyoznak az effekt végéig (`year` +
`years`), a tábor sátrai (`camp`) a horgonyzás után egyenként nőnek ki, a kunyhók (`hut_years`,
Sydney k3 #353) a sátrakon túl, a megadott években; mindkettő csak szárazföldre kerül
(`camp_land_test`, az `on_land` kötelező).

Vágásos filmen (Sydney k3 P1-1, P2-1) a szakasz `jump: true` is lehet: a fejezete előtti vágás
feketéjében teszi meg az útját (a néző nem látja a Botany Bay–Cove utat, a két kép között a
flotta „átugrik”), és az `anchorage` pontjaira az utolsó szakasz után ANCHOR_S alatt szétválnak
a hajók (a Cove-ban horgonyoznak, nem átlós menetsorban állnak).

A Blender (scenekit.effects.build_fleet) és a render előtti ellenőrzés (plan_check) ugyanezt a
`ship_pose` / `tents` / `huts` számítást használja.
"""

import math
from dataclasses import dataclass

from .geo import point_in_ring
from .hashing import unit_hash

SHIPS = 11  # az első flotta 11 hajója (docs/kutatas-sydney-tortenet.md 1.)
SPACING_M = 140.0  # két hajó között a vonalon
SIDE_M = 45.0  # felváltva ennyivel oldalra
# a hajó mérete (m): hossz, szélesség, a hajótest magassága, az árboc magassága – a valódi
# (kb. 30–35 m) kb. kétszerese, hogy a nagytotálon is látsszon (mint a telepesek szekerei)
SHIP_M = (70.0, 18.0, 7.0, 55.0)
EASE_S = 1.2  # a szakasz elején és végén ennyi alatt gyorsul fel / lassul le
TENTS_PER_POINT = 7
TENT_M = (9.0, 11.0, 6.0)  # sátor: szélesség, hossz, magasság (nagyítva, mint a hajó)
TENT_SPREAD_M = 70.0  # a sátrak a tábor pontja körül ekkora sugárban
TENT_RISE_S = 0.6  # egy sátor ennyi alatt nő ki
CAMP_LEAD_S = 1.5  # az utolsó szakasz vége után ennyivel kezdődnek a sátrak
CAMP_SPREAD_S = 4.0  # az első és az utolsó sátor megjelenése között
ANCHOR_S = 4.0  # az utolsó szakasz után ennyi alatt állnak a horgonyzóhelyükre (Sydney k3 P2-1)
ANCHOR_SPREAD_M = 35.0  # ha kevesebb pont van, mint hajó: a pont körül ekkora sugárban


@dataclass(frozen=True)
class Leg:
    start: float  # a vezérhajó útja (m a vonal elejétől) a szakasz elején
    end: float  # … és a végén
    frame: float  # a szakasz első kockája
    frames: float  # a hajózás hossza kockában
    fps: float = 24.0  # az `ease` másodpercben számol (Codex k2: a kockaszám ment be)


def polyline_lengths(line: list[tuple[float, float]]) -> list[float]:
    out = [0.0]
    for a, b in zip(line, line[1:], strict=False):
        out.append(out[-1] + math.dist(a, b))
    return out


def point_at(line: list[tuple[float, float]], cum: list[float], s: float
             ) -> tuple[float, float, float]:
    """(x, y, irány radiánban) a vonal `s` méterénél; a vonal előtt az első szakasz
    meghosszabbításán, utána az utolsó pontban."""
    if s <= 0 or len(line) < 2:
        (ax, ay), (bx, by) = line[0], line[min(1, len(line) - 1)]
        n = math.dist((ax, ay), (bx, by)) or 1.0
        ux, uy = (bx - ax) / n, (by - ay) / n
        return ax + ux * s, ay + uy * s, math.atan2(uy, ux)
    for i in range(1, len(line)):
        if s <= cum[i] or i == len(line) - 1:
            a, b = line[i - 1], line[i]
            seg = cum[i] - cum[i - 1] or 1.0
            t = min((s - cum[i - 1]) / seg, 1.0)
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t,
                    math.atan2(b[1] - a[1], b[0] - a[0]))
    raise AssertionError("unreachable")


def ease(u: float, total: float) -> float:
    """0..1 → 0..1, az elején és a végén EASE_S/total arányban lágyítva (smoothstep-szakaszok)."""
    u = min(max(u, 0.0), 1.0)
    k = min(EASE_S / total, 0.5) if total > 0 else 0.5
    if k <= 0:
        return u
    # állandó gyorsulás k-ig, egyenletes közép, lassulás 1−k-tól (az út teljes hossza 1)
    v = 1.0 / (1.0 - k)  # a középső sebesség
    if u < k:
        return 0.5 * v * u * u / k
    if u > 1 - k:
        return 1.0 - 0.5 * v * (1 - u) ** 2 / k
    return 0.5 * v * k + v * (u - k)


def legs_of(effect, timeline) -> list[Leg]:
    """A szakaszok a vonal mentén: a `legs` mezőben szakaszonként `upto` (a vonal pontjának
    sorszáma, ameddig a vezérhajó elér), `year` (ennek a szakasznak az éve), `sail_s` és az
    opcionális `lead_s`: ennyivel a fejezet első kockája előtt indul a szakasz (a kamera útja
    alatt hajóznak, a cím alatt már horgonyoznak; állóképek 2026-11-08: a Sydney Cove címe
    alatt a hajók még Botany Bayben jártak). `jump: true` (Sydney k3 P1-1): a szakasz a `year`
    fejezete előtti vágás feketéjében zajlik le (a fekete első kockájától a végéig)."""
    line = [tuple(p) for p in effect.paths[0]]
    cum = polyline_lengths(line)
    out, start = [], 0.0  # a vezérhajó a vonal elején, a többi mögötte a nyílt tengeren
    for leg in effect.legs:
        end = cum[min(int(leg["upto"]), len(line) - 1)]
        if leg.get("jump"):
            cut = next((c for c in timeline.cuts if c.year == leg["year"]), None)
            if cut is None:
                raise ValueError(f"a flotta jump-szakaszának éve ({leg['year']}) nem vágásos "
                                 "fejezet")
            frames = max(cut.fade_frames(timeline.fps)[1], 1)
            out.append(Leg(start, end, float(cut.frame), float(frames), timeline.fps))
        else:
            out.append(Leg(start, end,
                           timeline.frame_at(leg["year"])
                           - float(leg.get("lead_s", 0)) * timeline.fps,
                           float(leg["sail_s"]) * timeline.fps, timeline.fps))
        start = end
    return out


def leader_s(legs: list[Leg], frame: float) -> float:
    s = legs[0].start
    for leg in legs:
        if frame < leg.frame:
            break
        u = (frame - leg.frame) / leg.frames if leg.frames > 0 else 1.0
        s = leg.start + (leg.end - leg.start) * ease(u, leg.frames / leg.fps)
    return s


def _line_pose(effect, k: int, frame: float, legs: list[Leg]) -> tuple[float, float, float]:
    line = [tuple(p) for p in effect.paths[0]]
    cum = polyline_lengths(line)
    s = leader_s(legs, frame) - k * SPACING_M
    x, y, h = point_at(line, cum, s)
    side = SIDE_M * (1 if k % 2 else -1) * (0 if k == 0 else 1)
    return x - math.sin(h) * side, y + math.cos(h) * side, h


def anchor_point(effect, k: int) -> tuple[float, float] | None:
    """A `k`-adik hajó horgonyzóhelye (`anchorage`), vagy None. Kevesebb pontnál a hajók a
    pontok közt körbejárva osztoznak, a pont körül ANCHOR_SPREAD_M-en belül szétszórva."""
    points = getattr(effect, "anchorage", None)
    if not points:
        return None
    px, py = points[k % len(points)]
    if k < len(points):
        return float(px), float(py)
    r = ANCHOR_SPREAD_M * math.sqrt(unit_hash("anchor-r", f"ship{k}"))
    a = 2 * math.pi * unit_hash("anchor-a", f"ship{k}")
    return px + r * math.cos(a), py + r * math.sin(a)


def ship_pose(effect, timeline, k: int, frame: float, legs: list[Leg] | None = None
              ) -> tuple[float, float, float]:
    """A `k`-adik hajó (x, y, irány) a `frame` kockán: a vonalon, az utolsó szakasz után a
    horgonyzóhelyére siklik (ANCHOR_S alatt, lágyan), és ott áll. Siklás közben az irány is
    ugyanazzal az ease-zel, a legrövidebb szögön fordul a vonal irányából a horgonyzóhely felé
    (k3 review P2-5: eddig a siklás első kockáján ugrott, akár 180°-ot)."""
    legs = legs or legs_of(effect, timeline)
    x, y, h = _line_pose(effect, k, frame, legs)
    anchor = anchor_point(effect, k)
    end = legs[-1].frame + legs[-1].frames
    if anchor is None or frame <= end:
        return x, y, h
    x0, y0, h0 = _line_pose(effect, k, end, legs)
    u = ease((frame - end) / (ANCHOR_S * timeline.fps), ANCHOR_S)
    ax, ay = anchor
    h = h0
    if math.dist((x0, y0), (ax, ay)) > 1.0:  # a sikláskor a menetirányba fordul, lágyan
        turn = (math.atan2(ay - y0, ax - x0) - h0 + math.pi) % (2 * math.pi) - math.pi
        h = h0 + turn * u
    return x0 + (ax - x0) * u, y0 + (ay - y0) * u, h


def sail_end_frame(effect, timeline) -> float:
    legs = legs_of(effect, timeline)
    return legs[-1].frame + legs[-1].frames


def motion_end_frame(effect, timeline) -> float:
    """Az utolsó kocka, amelyen a hajók még mozognak (a horgonyzóhelyre siklás végéig)."""
    extra = ANCHOR_S * timeline.fps if getattr(effect, "anchorage", None) else 0.0
    return sail_end_frame(effect, timeline) + extra


def tents(effect, timeline, on_land) -> list[dict]:
    """A tábor sátrai: hely (x, y), irány és a kinövés kockái (a, b), az utolsó szakasz után
    egyenként; az effekt végén (`year` + `years`) elsüllyednek. Az `on_land(x, y)` hamis helyét
    (Sydney k3, P1-5: a Circular Quay feltöltése előtt a Cove vize) a következő hash-helyre
    cseréli, mint a kunyhóké (huts); a szárazföldi sátor helye változatlan."""
    if not effect.camp:
        return []
    first = sail_end_frame(effect, timeline) + CAMP_LEAD_S * timeline.fps
    if getattr(effect, "camp_year", None) is not None:  # a tábor fejezetével (#349)
        first = max(first, timeline.frame_at(effect.camp_year) + CAMP_LEAD_S * timeline.fps)
    n = len(effect.camp) * TENTS_PER_POINT
    out = []
    for i in range(n):
        cx, cy = effect.camp[i % len(effect.camp)]
        for k in range(HUT_TRIES):
            key = f"tent{i}" if k == 0 else f"tent{i}/{k}"
            r = TENT_SPREAD_M * math.sqrt(unit_hash("tent-r", key))
            a = 2 * math.pi * unit_hash("tent-a", key)
            x, y = cx + r * math.cos(a), cy + r * math.sin(a)
            if on_land(x, y):
                break
        else:
            continue  # a pont körül nincs szárazföld: kimarad
        start = first + CAMP_SPREAD_S * timeline.fps * i / max(n - 1, 1)
        out.append({"x": x, "y": y, "heading": math.pi * unit_hash("tent-h", key),
                    "rise": (math.floor(start), math.floor(start + TENT_RISE_S * timeline.fps))})
    return out


HUTS_PER_POINT = 5
# kunyhó: hossz, szélesség, falmagasság, a gerinc a fal fölött (m) – a valódi (kb. 7×3,7 m,
# docs/kutatas-sydney-tortenet.md 1.3: vályog-sövény falú, nádfedeles kunyhók) kb. kétszerese,
# mint a sátor és a hajó
HUT_M = (14.0, 7.5, 4.0, 3.5)
HUT_RING_M = (45.0, 115.0)  # a kunyhók a tábor pontja körül a sátrakon túl, ilyen gyűrűben
HUT_RISE_S = 0.8  # egy kunyhó ennyi alatt nő ki
HUT_TRIES = 6  # ennyi helyet próbál, ha a hely víz (`on_land`)
HUT_LAND_M = 1.0  # a kunyhó helyén a terep legalább ennyivel a vízszint fölött


def fill_rings(effects, until: float) -> list[list[tuple[float, float]]]:
    """A feltöltések (`structure` / `landfill`) körvonalai, amelyek `until` előtt nem készülnek
    el: a tábor idején ott még víz van (Sydney k3, kritika-sydney-k3 P1-5: a mai Circular Quay)."""
    return [[tuple(p) for p in f.paths[0]] for f in effects
            if f.kind == "structure" and getattr(f, "shape", None) == "landfill" and f.paths
            and f.year + f.years > until]


def land_test(sample, water: float, rings=()):
    """A sátrak és a kunyhók helyének feltétele (`on_land`): a terep (`sample(x, y)`, a
    Blenderével azonos, faragatlan rács) legalább HUT_LAND_M-rel a vízszint fölött, és a hely
    nincs a tábor idején még vízen álló feltöltésen (`rings`, fill_rings) – a faragatlan rács
    ott a mai szárazföld magasságát adja."""
    rings = [r for r in rings if len(r) >= 3]
    return lambda x, y: (sample(x, y) > water + HUT_LAND_M
                         and not any(point_in_ring((x, y), r) for r in rings))


def camp_land_test(effect, effects, sample, water: float):
    """A tábor (sátrak, kunyhók) helyének feltétele a `fleet` effektre: land_test a tábor végéig
    (`year` + `years`) el nem készülő feltöltések körvonalával. A Blender (effects.build_fleet)
    és a plan_check (Thing-lista, _camp_points) is ezt hívja (k3 review P2-8: háromszor ugyanúgy
    volt összerakva)."""
    return land_test(sample, water, fill_rings(effects, effect.year + effect.years))


def huts(effect, timeline, on_land) -> list[dict]:
    """Sydney k3 (#353, kritika-sydney-k3 „ismert”: a First Campben csak sátrak voltak): a tábor
    első kunyhói (`hut_years` [-tól, -ig]: 1788 novembere előtt „négy sor nyomorúságos kunyhó”,
    docs/kutatas-sydney-tortenet.md 1.3) a sátrakon túl, egyenként; hely (x, y), irány és a
    kinövés kockái (a, b), az effekt végén (`year` + `years`) a sátrakkal együtt elsüllyednek. Az
    `on_land(x, y)` hamis helyét (víz) a következő hash-helyre cseréli (a Blender és a plan_check
    ugyanazt a terep-feltételt adja: a terep a vízszint fölött)."""
    span = getattr(effect, "hut_years", None)
    if not effect.camp or not span:
        return []
    first, last = timeline.frame_at(span[0]), timeline.frame_at(span[1])
    n = len(effect.camp) * HUTS_PER_POINT
    order = sorted(range(n), key=lambda i: unit_hash("hut-order", f"hut{i}"))
    out = []
    for rank, i in enumerate(order):
        cx, cy = effect.camp[i % len(effect.camp)]
        for k in range(HUT_TRIES):
            key = f"hut{i}" if k == 0 else f"hut{i}/{k}"
            r = HUT_RING_M[0] + (HUT_RING_M[1] - HUT_RING_M[0]) * math.sqrt(
                unit_hash("hut-r", key))
            a = 2 * math.pi * unit_hash("hut-a", key)
            x, y = cx + r * math.cos(a), cy + r * math.sin(a)
            if on_land(x, y):
                break
        else:
            continue  # a pont körül nincs szárazföld: kimarad
        start = first + (last - first - HUT_RISE_S * timeline.fps) * rank / max(n - 1, 1)
        out.append({"x": x, "y": y, "heading": math.pi * unit_hash("hut-h", key),
                    "rise": (math.floor(start), math.floor(start + HUT_RISE_S * timeline.fps))})
    return out
