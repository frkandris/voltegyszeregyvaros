"""A k17 látványainak ellenőrzései (#570, #573, #565): a robbanás, a vonuló menetoszlop és a
kiemelt szerkezet – az esemény a képen, jól láthatóan történik. Mindhárom a Blenderrel közös
függvényekből mér (citylapse.blast, march, structures)."""

import math

from ..blender_contract import layout
from ..camera_plan import shot_for
from ..screen_motion import project
from .core import (
    INNER_60,
    LABEL_SEEN_ALPHA,
    Plan,
    _aspect,
    _clock,
    _screen_box,
    segment_speeds,
)
from .label_checks import _label_alpha

BLAST_INNER = (0.1, 0.9)  # a torony teteje és a villanás a kép belső 80%-án
BLAST_TOWER_MIN_PX = 40.0  # a torony magassága a képen (1080p)
BLAST_CAMERA_MAX = 0.12  # a kamera látszó sebessége (1/s; mint a címek alatt, SETTLED_REL)
BLAST_CAMERA_OFF = 0.12  # a célpontja a beállításétól legfeljebb a távolság ennyiszerese
FIGURE_MIN_PX = 6.0  # a menetoszlop egy alakja (1080p; 960×540-ben 3 px)
MARCH_STEP = 4  # ennyi kockánként mér
GROWTH_HALF = 0.5  # a szerkezet kinövésének utolsó fele a képen


def _px_height(plan: Plan) -> float:
    """A kép magassága 1080p-n (az álló képen 1920)."""
    w, h = layout(plan.meta.get("format")).resolution
    return h * 1080 / min(w, h)


def check_blast(plan: Plan) -> list[str]:
    """Ú1 (#570): a robbanás alatt a torony teteje és töve közti villanás a kép belső 80%-án van,
    a torony elég nagy, és a kamera már a fejezet beállásán áll."""
    from ..blast import BLAST_S, blast_year, scene_blasts
    from ..structures import blast_tower

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    blasts = scene_blasts(tl)
    speed = segment_speeds(plan) if blasts else {}
    for b in blasts:
        year = blast_year(b.effect)
        x, y, z0, z1 = blast_tower(b.effect, plan.grid.sample)
        frames = [f for f in range(math.floor(b.frame), math.ceil(b.frame + BLAST_S * tl.fps) + 1)
                  if f in plan.track]
        if not frames:
            out.append(f"{year:.0f}: a robbanás kockáin nincs kamerapálya")
            continue
        lo, hi = BLAST_INNER
        pts = [(f, project(plan.track[f], (x, y, z), lens_mm=lens, aspect=aspect))
               for f in frames for z in (z1, (z0 + z1) / 2)]
        bad = next((f for f, q in pts if not q or not all(lo <= c <= hi for c in q)), None)
        if bad is not None:
            out.append(f"{_clock(plan, bad)}: a robbanó torony teteje vagy közepe a kép belső "
                       f"{hi - lo:.0%}-án kívül van (a {year:.0f}-es fejezet shot-ja)")
        key = plan.track[frames[0]]
        top, foot = (project(key, (x, y, z), lens_mm=lens, aspect=aspect) for z in (z1, z0))
        size = math.dist((top[0] * aspect, top[1]), (foot[0] * aspect, foot[1])) \
            * _px_height(plan) if top and foot else 0.0
        if size < BLAST_TOWER_MIN_PX:
            out.append(f"{_clock(plan, frames[0])}: a robbanó torony a képen {size:.0f} px "
                       f"(1080p; legalább {BLAST_TOWER_MIN_PX:g}; kisebb shot.distance)")
        fastest = max((speed.get(f, 0.0), f) for f in frames[1:] or frames)
        if fastest[0] > BLAST_CAMERA_MAX:
            out.append(f"{_clock(plan, fastest[1])}: a kamera a robbanás alatt még mozog "
                       f"({fastest[0]:.2f} 1/s, legfeljebb {BLAST_CAMERA_MAX:g})")
        if (shot := shot_for(plan.shots, year)) is not None:
            off = math.dist(key.target[:2], (shot["x"], shot["y"]))
            if off > BLAST_CAMERA_OFF * shot.get("distance", 1000.0):
                out.append(f"{_clock(plan, frames[0])}: a robbanáskor a kamera célpontja "
                           f"{off:.0f} m-re van a fejezet beállásától")
    return out


def check_march(plan: Plan) -> list[str]:
    """Ú2 (#573): a menetoszlop a képen: az alak legalább FIGURE_MIN_PX, menet közben látszik a
    rés a szakaszok közt, a nyíl hegye mögött marad, a végéig halad, és nem áll meg házon."""
    from ..march import (
        FIGURE_M,
        column_of,
        section_appear_frame,
        section_pose,
        section_size,
    )
    from ..march import section_kind as kind_of
    from ..siege import standing_houses
    from ..war import armies, arrow_tip_along, arrow_z, column_frames

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    for _i, e in armies(tl):
        if (column := column_of(e)) is None:
            continue
        start, _draw, rest, _end = column_frames(e, tl)
        ks = range(column.sections)
        appear = {k: section_appear_frame(e, tl, k) for k in ks}
        if any(f is None for f in appear.values()):
            out.append(f"{e.year:.0f}: a nyíl túl rövid {column.sections} szakaszhoz (kevesebb "
                       "`sections`, vagy távolabbi `from`)")
            continue
        size = {k: section_size(kind_of(e, k)) for k in ks}
        # a szakasz alja a nyíl magasságánál nem mélyebb (march.section_z), a mérés ebből közelít
        z = arrow_z(e, plan.grid)
        smallest, ahead, tight, seen = None, None, None, 0
        for f in range(math.ceil(start), math.floor(rest) + 1, MARCH_STEP):
            if (key := plan.track.get(f)) is None:
                continue
            poses = {k: section_pose(e, tl, k, f) for k in ks if f >= appear[k]}
            boxes = {}
            for k, p in poses.items():
                if ahead is None and p.along + size[k][1] / 2 > arrow_tip_along(e, tl, f) + 1e-6:
                    ahead = f
                q = project(key, (p.x, p.y, z), lens_mm=lens, aspect=aspect)
                if not q or not all(0.0 <= c <= 1.0 for c in q[:2]):
                    continue
                seen += 1
                _w, h = FIGURE_M[kind_of(e, k)]
                head = project(key, (p.x, p.y, z + h), lens_mm=lens, aspect=aspect)
                px = _px_height(plan) * math.dist((q[0] * aspect, q[1]),
                                                  (head[0] * aspect, head[1])) if head else 0.0
                if smallest is None or px < smallest[0]:
                    smallest = (px, f)
                ux, uy = -math.sin(p.rot_z), math.cos(p.rot_z)
                boxes[k] = [project(key, (p.x + ux * s, p.y + uy * s, z), lens_mm=lens,
                                    aspect=aspect) for s in (size[k][1] / 2, -size[k][1] / 2)]
            # a rés: az elöl haladó szakasz vége és a következő eleje a képen legalább 1 alaknyi
            for k in ks[:-1]:
                if f > rest - 2 * tl.fps or k not in boxes or k + 1 not in boxes:
                    continue
                a, b = boxes[k][1], boxes[k + 1][0]
                gap = _px_height(plan) * math.dist((a[0] * aspect, a[1]), (b[0] * aspect, b[1])) \
                    if a and b else 0.0
                if tight is None or gap < tight[0]:
                    tight = (gap, f)
        if not seen:
            out.append(f"{e.year:.0f}: a menetoszlop egy kockán sincs a képen (a fejezet shot-ja)")
        if smallest is not None and smallest[0] < FIGURE_MIN_PX:
            out.append(f"{_clock(plan, smallest[1])}: a menetoszlop egy alakja {smallest[0]:.1f} "
                       f"px (1080p; legalább {FIGURE_MIN_PX:g}; kisebb shot.distance)")
        if tight is not None and tight[0] < FIGURE_MIN_PX:
            out.append(f"{_clock(plan, tight[1])}: a szakaszok közti rés {tight[0]:.1f} px "
                       f"(1080p; legalább {FIGURE_MIN_PX:g}): egy tömbnek látszik")
        if ahead is not None:
            out.append(f"{_clock(plan, ahead)}: a menetoszlop megelőzi a nyíl hegyét")
        moved = max(section_pose(e, tl, k, rest).along
                    - section_pose(e, tl, k, rest - tl.fps).along for k in ks)
        if moved <= 1.0:
            out.append(f"{_clock(plan, rest)}: a menetoszlop a vége előtt már áll")
        clear = standing_houses(plan.buildings, e.year)
        stuck = [k + 1 for k in ks if not clear((p := section_pose(e, tl, k, rest)).x, p.y,
                                                size[k][0] / 2)]
        if stuck:
            out.append(f"{_clock(plan, rest)}: a menetoszlop {', '.join(map(str, stuck))}. "
                       "szakasza házon áll meg (a nyíl célpontja a kapu vagy a vízpart legyen)")
    return out


def check_focused_structure(plan: Plan) -> list[str]:
    """Ú3 (#565): a kiemelt szerkezet (`shot.structure`) közepe a fejezetcím ablakában a kép belső
    60%-án van, rá mutató címke látszik a fejezetben, és ha a szerkezet a fejezet érkezésekor vagy
    ablakában készül el, a kinövése utolsó fele is a képen történik."""
    from ..structures import grown, key_frame, pieces

    tl, out = plan.timeline, []
    caps = {c.year: c for c in tl.captions_in_range()}
    for shot in plan.shots:
        if (i := shot.get("focus_effect")) is None or (cap := caps.get(shot["year"])) is None:
            continue
        e = tl.effects[i]
        a, b = (round(v) for v in tl.caption_window(cap))
        parts = pieces(e, plan.grid.sample, plan.meta["water_level"])

        def off_centre(f, year, parts=parts):
            key = plan.track.get(f)
            pts = [v for p in parts if grown(p, year) > 0.0 for v in p.verts]
            box = _screen_box(plan, key, pts) if key and pts else None
            return box is None or not box.centred(INNER_60)

        bad = [f for f in range(a, b, MARCH_STEP) if off_centre(f, cap.year)]
        if bad:
            out.append(f"{_clock(plan, bad[0])} {cap.title}: a kiemelt szerkezet ({e.shape}) "
                       "közepe a kép belső 60%-án kívül van")
        mine = [j for j, lb in enumerate(tl.labels) if lb.focus_effect == i]
        if not any((_label_alpha(plan, j, f) or 0.0) > LABEL_SEEN_ALPHA
                   for j in mine for f in range(a, b, MARCH_STEP)):
            out.append(f"{cap.title}: a kiemelt szerkezet ({e.shape}) fejezetében nem látszik a "
                       f"címkéje (labels: {{\"structure\": \"{e.shape}\", \"chapters\": "
                       f"[{cap.year:g}]}})")
        done = key_frame(tl, e.year + e.years)
        half = key_frame(tl, e.year + e.years * GROWTH_HALF)
        if a - tl.fps <= done <= b:
            away = [f for f in range(round(half), round(done) + 1, MARCH_STEP)
                    if off_centre(f, e.year + e.years)]
            if away:
                out.append(f"{_clock(plan, away[0])}: a kiemelt szerkezet ({e.shape}) kinövésének "
                           "utolsó fele nem a kép belső 60%-án történik (a kamera érkezzen "
                           "előbb, vagy a szerkezet készüljön el később)")
    return out
