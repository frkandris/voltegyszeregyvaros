"""A vonuló menetoszlop (Szfv k17 Ú2, #573): 4–6 nagyobb szakasz, élükön zászlóval, a frontnyíl
mellett (docs/kutatas-szekesfehervar-k17-hadmozgas.md, 1. változat; rendező: „törökök olyanok,
mint a dobozok”).

Az `army.params.column` ({"sections", "flag"}) kapcsolja be; a `troops` `infantry` és `cavalry`
eleme a szakaszok fajtája. Az oszlop egyenletes sebességgel, MARCH_GAP_M közökkel halad, aztán a
szakaszok egymás után, elölről hátrafelé fékeznek a helyükre (PILE_GAP_M köz): a végén is mozog
valami, amíg az utolsó be nem ér. Az első szakasz a nyíl fejének töve mögött áll meg – a nyíl
célpontja a kapu vagy a vízpart, így az oszlop nem szalad át a városon.

A Blender (scenekit/troops.py), a vázlatnéző és a plan_check közös, tiszta függvényei."""

import math
from dataclasses import dataclass

from .flags import hex_rgb
from .siege import (
    COLUMN_KINDS,
    TROOP_RGBS,
    _box,
    _merge,
    clear_z,
    pose_footprint,
    troops_of,
)
from .style import srgb_to_linear
from .timeline import Effect

SECTIONS_RANGE, SECTIONS_DEFAULT = (4, 6), 5
FLAG_DEFAULT = "#b3001b"
MARCH_GAP_M = 45.0  # két szakasz közt menet közben
PILE_GAP_M = 8.0  # … és a végén, feltorlódva
LANE_GAP_M = 8.0  # a nyíl szárának széle és az oszlop közt
HEAD_GAP_M = 6.0  # a fej töve és az első szakasz eleje közt
BRAKE_S = 0.8  # egy szakasz ennyi alatt áll meg
# egy szakasz: sorok × alakok; az alak a madártávlati képhez nagyított térképjel
INF_FILES, INF_RANKS, INF_STEP_M = 4, 5, 9.0
CAV_FILES, CAV_RANKS, CAV_STEP_M = 3, 3, (12.0, 18.0)
FIGURE_SCALE = 1.9  # a siege tömbjeinek alakjaihoz képest
FIGURE_M = {"infantry": (5.0, 14.4), "cavalry": (4.4, 17.9)}  # egy alak szélessége, magassága
FLAG_POLE_M = 30.0
FLAG_SHEET_M = (20.0, 13.0)
FLAG_LEAD_M = 8.0  # a zászlóvivő az első sor előtt ennyivel


@dataclass(frozen=True)
class Column:
    sections: int
    flag: str


def column_of(e: Effect) -> Column | None:
    """A sereg menetoszlopa (`army.params.column`), vagy None."""
    spec = (e.params or {}).get("column")
    if spec is None:
        return None
    return Column(spec.get("sections", SECTIONS_DEFAULT), spec.get("flag", FLAG_DEFAULT))


def part_rgbs(e: Effect) -> dict[str, tuple[float, float, float]]:
    """A részek lineáris színe: a siege színei, a zászló, a kabát és a lovas a zászlószínnel."""
    flag = srgb_to_linear(hex_rgb(column_of(e).flag))
    return {**TROOP_RGBS, "pole": TROOP_RGBS["horse"], "flag": flag, "coat": flag, "rider": flag}


def section_kind(e: Effect, k: int) -> str:
    """A k-adik szakasz fajtája: a `troops` gyalogos és lovas eleme felváltva."""
    kinds = [t for t in troops_of(e) if t in COLUMN_KINDS]
    return kinds[k % len(kinds)]


def section_size(kind: str) -> tuple[float, float, float]:
    """A szakasz befoglaló mérete (m): szélesség, hossz (a zászlóvivővel), magasság (a rúddal)."""
    if kind == "infantry":
        w, ln = (INF_FILES - 1) * INF_STEP_M + FIGURE_M[kind][0], INF_RANKS * INF_STEP_M
    else:
        w = (CAV_FILES - 1) * CAV_STEP_M[0] + FIGURE_M[kind][0]
        ln = CAV_RANKS * CAV_STEP_M[1]
    return w, ln + FLAG_LEAD_M, FLAG_POLE_M


def _length(e: Effect) -> float:
    return max(section_size(section_kind(e, k))[1] for k in range(2))


def _plan(e: Effect, timeline, k: int) -> tuple[float, float, float, float]:
    """(indulóhely a tengelyen, megállóhely, sebesség m/s, fékezési idő s) a k-adik szakaszra. A
    közös sebességgel az utolsó szakasz épp a `rest` kockára (war.column_frames) áll meg."""
    from .war import column_axis, column_frames

    shaft = column_axis(e)[4]
    start, _draw, rest, _end = column_frames(e, timeline)
    total = (rest - start) / timeline.fps
    length = _length(e)
    behind = length / 2 + HEAD_GAP_M
    march, pile = length + MARCH_GAP_M, length + PILE_GAP_M
    brake = min(BRAKE_S, total / 2)
    n = column_of(e).sections
    speed = (shaft + (n - 1) * (march - pile)) / (total - brake / 2)
    return -behind - k * march, shaft - behind - k * pile, speed, brake


def section_pose(e: Effect, timeline, k: int, frame: float):
    """A k-adik szakasz helye a kockán (war.TankPose): egyenletes menet, lágy megállás a helyén."""
    from .war import TankPose, column_axis, column_frames, shaft_width

    sx, sy, ux, uy, _shaft = column_axis(e)
    a0, a1, speed, brake = _plan(e, timeline, k)
    t = max((frame - column_frames(e, timeline)[0]) / timeline.fps, 0.0)
    left = (a1 - a0) / speed + brake / 2 - t  # a megállásig hátralévő idő (s)
    if left <= 0:
        along = a1
    elif left < brake:
        along = a1 - speed * left * left / (2 * brake)
    else:
        along = a0 + speed * t
    width = max(section_size(kind)[0] for kind in COLUMN_KINDS)
    side = shaft_width(e) / 2 + LANE_GAP_M + width / 2
    return TankPose(sx + ux * along - uy * side, sy + uy * along + ux * side,
                    math.atan2(-ux, uy), along, side)


def section_appear_frame(e: Effect, timeline, k: int) -> float | None:
    """A kocka, amelyen a szakasz a nyíl kiindulópontjához ér (addig rejtve); None, ha a nyíl
    olyan rövid, hogy nem fér rá."""
    from .war import column_frames

    a0, a1, speed, brake = _plan(e, timeline, k)
    if a1 - speed * brake / 2 < 0:
        return None
    return column_frames(e, timeline)[0] - a0 / speed * timeline.fps


def section_footprint(e: Effect, k: int, pose) -> list[tuple[float, float]]:
    w, ln, _h = section_size(section_kind(e, k))
    return pose_footprint(pose, w, ln)


def section_z(grid, e: Effect, k: int, pose) -> float:
    """A szakasz aljának magassága: a házak fölött, mint a tanké (siege.clear_z)."""
    return clear_z(grid, pose, section_footprint(e, k, pose), e)


def section_parts(e: Effect, kind: str) -> list[tuple[str, list[tuple], list[tuple]]]:
    """A szakasz hálója részenként (rész, csúcsok, lapok): +Y a haladás iránya, az alja z = 0. Az
    első sor előtt a zászló: magas rúd, hátradőlő lap, hogy madártávlatból is lapjára lássunk."""
    _w, ln, _h = section_size(kind)
    s = FIGURE_SCALE
    parts: dict[str, list] = {}

    def add(name, *box, top=1.0):
        parts.setdefault(name, []).append(_box(*box, top))

    files, ranks, (dx, dy) = ((INF_FILES, INF_RANKS, (INF_STEP_M, INF_STEP_M))
                              if kind == "infantry" else (CAV_FILES, CAV_RANKS, CAV_STEP_M))
    for i in range(files):
        for j in range(ranks):
            x, y = (i - (files - 1) / 2) * dx, -ln / 2 + (j + 0.5) * dy
            if kind == "infantry":
                add("coat", x, y, 0.0, 2.6 * s, 2.0 * s, 5.0 * s, top=0.75)
                add("cap", x, y, 5.0 * s, 1.7 * s, 1.7 * s, 2.5 * s, top=0.55)
                continue
            for leg in (-2.3, 2.3):
                add("horse", x, y + leg * s, 0.0, 1.6 * s, 1.2 * s, 2.5 * s)
            add("horse", x, y, 2.4 * s, 2.3 * s, 6.6 * s, 2.6 * s)
            add("horse", x, y + 3.6 * s, 4.0 * s, 1.3 * s, 1.8 * s, 2.6 * s, top=0.8)
            add("rider", x, y - 0.6 * s, 5.0 * s, 2.0 * s, 1.8 * s, 3.2 * s, top=0.8)
            add("cap", x, y - 0.6 * s, 8.2 * s, 1.6 * s, 1.6 * s, 1.2 * s, top=0.7)
    y = ln / 2 - 2.0
    fw, fh = FLAG_SHEET_M
    add("pole", fw / 2, y, 0.0, 1.4, 1.4, FLAG_POLE_M)
    lean = fh * math.sqrt(0.5)  # 45°-ban hátradőlve: bármely irányból, 45°-nál meredekebben látszik
    top, low = FLAG_POLE_M, FLAG_POLE_M - lean
    # a nyíltól elfelé lobog (a nyíl az oszlop jobb oldalán van)
    sheet = [(-fw / 2, y, top), (fw / 2, y, top), (fw / 2, y - lean, low),
             (-fw / 2, y - lean, low)]
    parts["flag"] = [(sheet + [(a, b, c - 0.5) for a, b, c in sheet],
                      [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6),
                       (3, 0, 4, 7)])]
    return _merge(parts)
