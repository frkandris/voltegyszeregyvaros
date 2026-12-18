"""A kamera és a kép ellenőrzései (#447): rántás, irányváltás, dőlés, magasság, a
képtérbeli áramlás és a becsült képmozgás, megállás és indulás a címeknél, várakozás, a kép
széle és párája, ellenfény, belógó torony, üres kép, a téma a képen és a vágások.
"""

import math
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from ..blender_contract import layout
from ..camera import CameraKey, view_change
from ..camera_plan import (
    FLOW_STEP,
    MAX_MOTION_EST,
    arrival_windows,
    fast_flow,
    fast_motion,
    flow_drop,
    flow_grid,
    flow_limit_at,
    in_spans,
    is_street_shot,
    motion_limit_at,
    roof_envelope,
    shot_for,
    span_scale,
    street_spans,
)
from ..camera_plan import pace as camera_pace
from ..config import pc_limit
from ..geo import point_along
from ..rail import train_frames, train_length, train_line
from ..rhythm import runs
from ..screen_motion import per_second, project
from ..style import is_church
from ..timeline import CLOSING_TAIL_S, CUT, Caption, Timeline
from .core import (
    INNER_60,
    SUBJECT_SHARE,
    SUBJECT_STEP,
    TITLE_FLOW,
    Plan,
    _aspect,
    _clock,
    _focus_targets,
    _intro,
    _motion,
    _output,
    _screen_box,
    _speeds,
    apparent_speed,
    by_segment,
    grown_share,
    grown_top,
    landmark_growth,
    screen_flow,
    segment_speeds,
    video_frame_order,
)
from .frames import plan_frames
from .measure import record

# --- a kamera mozgása (a tools/camera_smoothness.py mércéi) ---
JERK_ABS, JERK_REL = 0.02, 0.35  # látszó sebesség-ugrás kockánként (1/s), illetve arányban
STALL_MIN = 0.05  # ennél gyorsabb utazás közbeni megtorpanás számít
REVERSE_DEG = 45.0  # a kamera haladási iránya egy kocka alatt ennél többet nem fordulhat
TURN_JUMP = 2.5  # a forgási sebesség ennyivel (°/s) nőhet egy kocka alatt …
TURN_MIN = 4.0  # … ha egyébként ennél gyorsabban fordul
MAX_REL_SPEED = 0.85  # a látszó sebesség csúcsa (1/s: a célponttávolság ennyiszerese / s;
# kritika-k7 P1-1: a rántásnak ható átlendülések ennél gyorsabbak voltak)
MAX_TURN_DEG_S = 15.0  # a nézési irány fordulásának csúcsa
MIN_CLEARANCE_M = 30.0  # a kamera ennyivel a terep és a tetők fölött (utcaszint kivétel)
SETTLED_REL = 0.12  # a fejezetcím megjelenésekor a kamera már (majdnem) áll …
SETTLED_S = 1.0  # … a cím első ennyi másodpercében
SETTLED_OFF = 0.12  # és a célpontja a beállításétól legfeljebb a távolság ennyiszerese


def _angle_deg(a, b) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def motion_issues(track: dict[int, CameraKey], fps: int) -> list[tuple[int, str, float, float]]:
    """(kocka, fajta, előtte, utána): `jerk` (a látszó sebesség egy kocka alatt nagyot
    ugrik), `stall` (utazás közben majdnem megáll), `turn` (a fordulás hirtelen gyorsul),
    `reverse` (a haladási irány hirtelen megfordul vagy megtörik)."""
    speed, turn = _speeds(track, fps)
    keys = sorted(speed)
    out = []
    for p, f, n in zip(keys, keys[1:], keys[2:], strict=False):
        v0, v1, v2 = speed[p], speed[f], speed[n]
        # hirtelen irányváltás állandó tempónál is (Codex k7 #4): a kamera elmozdulás-
        # vektora egy kocka alatt REVERSE_DEG-nél többet fordul, miközben halad
        a = [b - c for b, c in zip(track[f].location, track[p].location, strict=True)]
        b = [x - c for x, c in zip(track[n].location, track[f].location, strict=True)]
        if min(v0, v1) > STALL_MIN and _angle_deg(a, b) > REVERSE_DEG:
            out.append((f, "reverse", v0, v1))
        if abs(v1 - v0) > max(JERK_ABS, JERK_REL * max(v0, v1)):
            out.append((f, "jerk", v0, v1))
        if v1 < 0.15 * min(v0, v2) and min(v0, v2) > STALL_MIN:
            out.append((f, "stall", v0, v1))
        w0, w1 = turn[p], turn[f]
        if w1 - w0 > max(TURN_JUMP, 0.5 * w0) and w1 > TURN_MIN:
            out.append((f, "turn", w0, w1))
    return out


def check_camera_motion(plan: Plan) -> list[str]:
    """Nincs rántás, megtorpanás, hirtelen fordulás; a sebesség és a fordulás csúcsa a
    határ alatt (a vágások közti szakaszonként, by_segment); a prológus vége → film eleje
    varrat a szomszédaihoz illik."""
    return by_segment(plan, _camera_motion) + _prologue_seam(plan)


def _camera_motion(plan: Plan) -> list[str]:
    fps, track = plan.timeline.fps, plan.track
    out = [f"{_clock(plan, f)}: kamera-{kind} {a:.3f} → {b:.3f}"
           for f, kind, a, b in motion_issues(track, fps)]
    speed, turn = _speeds(track, fps)
    k = camera_pace(plan.meta.get("camera"))  # TikTok-k5 (#306): a változat tempója
    for name, values, limit, unit in (("sebesség", speed, MAX_REL_SPEED * k, "1/s"),
                                      ("fordulás", turn, MAX_TURN_DEG_S * k, "°/s")):
        f = max(values, key=values.get)
        if values[f] > limit:
            out.append(f"{_clock(plan, f)}: a kamera {name}e {values[f]:.2f} {unit} "
                       f"(legfeljebb {limit})")
    return out


def _prologue_seam(plan: Plan) -> list[str]:
    fps, track, out = plan.timeline.fps, plan.track, []
    if plan.timeline.prologue_frames:  # a kész videóban a prológus vége után a film eleje jön
        frames = sorted(track)
        first, end = plan.timeline.frame_start, plan.timeline.last_frame

        def rel(a, b):
            return apparent_speed(track[a], track[b], fps)
        seam = rel(end, first)
        before = max(f for f in frames if f < end)  # a saját záró kockák (#547) a prológus után
        around = (rel(before, end) + rel(first, first + 1)) / 2
        if abs(seam - around) > max(JERK_ABS, JERK_REL * max(seam, around)):
            out.append(f"a prológus vége → film eleje varrat {seam:.3f} 1/s, a szomszédoké "
                       f"{around:.3f}")
    return out


# k19 (#155, a tulajdonos: „időnként vannak erős irányváltások a kameramozgásban, tipikusan
# nagytotálba felmentünk, sodródunk, majd meglódulunk valamerre”): a kamera helyének és
# célpontjának sebességvektora legfeljebb ennyit fordulhat másodpercenként …
MAX_DIR_TURN_DEG_S = 60.0  # (a k19-es pálya 14 helyen 45–132 °/s; az enyhébb ívvel 45)
DIR_MIN_SPEED = 0.05  # … ha a látszó sebesség (és a mozgó pont saját sebessége) e fölött (1/s)
MAX_APPARENT_ACC = 0.45  # a kamera gyorsulása a célponttávolsághoz mérve (1/s²; k19: 0,63 → 0,29)
DIR_GAP = 12  # ennyi kockán belüli hibás kockák egy helynek számítanak


def _merge_frames(bad: dict[int, float], gap: int = DIR_GAP) -> list[tuple[int, int, float]]:
    """A hibás kockák (kocka → érték) összefüggő szakaszai: (első, utolsó, legnagyobb érték)."""
    spans: list[tuple[int, int, float]] = []
    for f in sorted(bad):
        if spans and f - spans[-1][1] <= gap:
            spans[-1] = (spans[-1][0], f, max(spans[-1][2], bad[f]))
        else:
            spans.append((f, f, bad[f]))
    return spans


def direction_changes(plan: Plan) -> tuple[dict[int, float], dict[int, float]]:
    """Kockánként a sebességvektor fordulása (°/s; a hely és a célpont közül a nagyobb, ahol a
    mozgás nem elhanyagolható) és a hely gyorsulása a célponttávolsághoz mérve (1/s²). Az
    utcaszintű felvételek kimaradnak (saját le- és felszállás)."""
    tr, fps = plan.track, plan.timeline.fps
    streets = street_spans(plan.timeline, plan.shots)
    frames = sorted(tr)
    turn, acc = {}, {}
    for p, f, n in zip(frames, frames[1:], frames[2:], strict=False):
        if any(a <= f <= b for a, b in streets):
            continue
        kp, kf, kn = tr[p], tr[f], tr[n]
        r = max(math.dist(kf.location, kf.target), 1.0)
        speed = apparent_speed(kf, kn, fps)
        worst = 0.0
        for a, b, c in ((kp.location, kf.location, kn.location),
                        (kp.target, kf.target, kn.target)):
            v0 = [y - x for x, y in zip(a, b, strict=True)]
            v1 = [y - x for x, y in zip(b, c, strict=True)]
            if min(speed, math.sqrt(sum(x * x for x in v1)) * fps / r) > DIR_MIN_SPEED:
                worst = max(worst, _angle_deg(v0, v1) * fps)
        turn[f] = worst
        dv = [(c - b) - (b - a) for a, b, c in zip(kp.location, kf.location, kn.location,
                                                   strict=True)]
        acc[f] = math.sqrt(sum(x * x for x in dv)) * fps * fps / r
    return turn, acc


def check_direction_change(plan: Plan) -> list[str]:
    """Nincs hirtelen irányváltás (k19, #155): mozgás közben a kamera helyének és célpontjának
    sebességvektora legfeljebb MAX_DIR_TURN_DEG_S-t fordul másodpercenként, és a kamera
    gyorsulása (a célponttávolsághoz mérve) MAX_APPARENT_ACC alatt marad. A k19-es pályán az
    utak íve az indulás után 1–1,5 s-mal 100–130 °/s-mal fordította a mozgást („felmentünk,
    sodródunk, meglódulunk”); a megállás → út határán a sebesség közel nullára fogy, ott a
    fordulás nem látszik (DIR_MIN_SPEED)."""
    turn, acc = direction_changes(plan)
    out = [f"{_clock(plan, a)}–{_clock(plan, b)}: hirtelen irányváltás (a mozgás iránya "
           f"{peak:.0f} °/s-mal fordul, legfeljebb {MAX_DIR_TURN_DEG_S:.0f})"
           for a, b, peak in _merge_frames({f: v for f, v in turn.items()
                                            if v > MAX_DIR_TURN_DEG_S})]
    out += [f"{_clock(plan, a)}–{_clock(plan, b)}: a kamera hirtelen gyorsul ({peak:.2f} 1/s², "
            f"legfeljebb {MAX_APPARENT_ACC})"
            for a, b, peak in _merge_frames({f: v for f, v in acc.items()
                                             if v > MAX_APPARENT_ACC})]
    return out


# k19 (#155, arXiv-k19 T1): a sebességvölgyben (a látszó sebesség helyi minimuma, a ±1 s-os
# szomszédok REV_VALLEY része alatt) a kamera helyének haladási iránya 1 s-mal előtte és utána
# legfeljebb ennyit térhet el – ha mindkét oldalon mozog (REV_MIN_SPEED, a DIR_MIN_SPEED tizede:
# a check_direction_change ezeket nem látta) …
REVERSAL_MAX_DEG = 60.0
REV_MIN_SPEED = 0.005
REV_VALLEY = 0.6
# … kivéve, ha a kamera ott ténylegesen megáll: a simítatlan pálya (camera_plan.raw_track)
# sebessége a völgy ±0,5 s-án belül egy kockán és mindkét szomszédján REV_STOP_SPEED alatt van
# (a zaj: álló kamerának nincs iránya). A k19-es pályán a megállás sodródása egyenesen futott a
# kulcsig, és onnan nulláról indult az út a másik irányba: a simítatlan sebesség ott ugrott
# (0,013 → 0), ez nem megállás. A teljes filmen 19 hely (80–177°) → 0.
REV_STOP_SPEED = 0.002


def _raw_speeds(plan: Plan) -> dict[int, float]:
    """A simítatlan pálya (a `load_plan` gyorsítótárában) látszó sebessége kockánként
    (`apparent_speed` a kocka és az előző közt), gyorsítótárazva; nyers pálya nélkül a kész."""
    if "raw_speed" not in plan.cache:
        raw = plan.cache.get("raw_track", plan.track)
        frames = sorted(raw)
        plan.cache["raw_speed"] = {b: apparent_speed(raw[a], raw[b], plan.timeline.fps)
                                   for a, b in zip(frames, frames[1:], strict=False)}
    return plan.cache["raw_speed"]


def motion_reversals(plan: Plan) -> list[tuple[int, float, float, float, float, bool]]:
    """A sebességvölgyek irányfordulásai (arXiv-k19 T1): (kocka, sebesség 1 s-mal előtte, a
    völgyben, 1 s-mal utána (1/s), a hely sebességvektorának fordulása (fok), megáll-e ott a
    kamera). A sebességvektor ±2 kockás központi különbség (a kockázás zaja ellen); az
    utcaszintű felvételek (± 1 s) kimaradnak."""
    tr, fps = plan.track, plan.timeline.fps
    streets = street_spans(plan.timeline, plan.shots)
    speed, _ = _speeds(tr, fps)
    raw = _raw_speeds(plan)
    frames = sorted(speed)
    lo, hi = frames[0] + fps + 2, frames[-1] - fps - 2

    def vel(f: int) -> list[float]:
        return [b - a for a, b in zip(tr[f - 2].location, tr[f + 2].location, strict=True)]
    out = []
    for f in range(lo, hi + 1):
        if any(a - fps <= f <= b + fps for a, b in streets):
            continue
        v0, v, v1 = speed[f - fps], speed[f], speed[f + fps]
        if not (v <= min(speed[f - 1], speed[f + 1]) and v < REV_VALLEY * min(v0, v1)
                and min(v0, v1) > REV_MIN_SPEED):
            continue
        near = [g for g in range(f - fps // 2, f + fps // 2 + 1) if g - 1 in raw and g + 1 in raw]
        stopped = any(max(raw[g - 1], raw[g], raw[g + 1]) <= REV_STOP_SPEED for g in near)
        out.append((f, v0, v, v1, _angle_deg(vel(f - fps), vel(f + fps)), stopped))
    return out


def check_motion_reversal(plan: Plan) -> list[str]:
    """Nincs megfordulás menet közben (k19, #155, a tulajdonos: „nagytotálba felmentünk,
    sodródunk, majd meglódulunk valamerre”; arXiv-k19 T1): a sebességvölgyben a kamera haladási
    iránya legfeljebb REVERSAL_MAX_DEG-t fordul, hacsak ott meg nem áll (`motion_reversals`)."""
    return [f"{_clock(plan, f)}: a kamera menet közben megfordul ({ang:.0f}°; {v0:.3f} → "
            f"{v:.3f} → {v1:.3f} 1/s, legfeljebb {REVERSAL_MAX_DEG:.0f}°)"
            for f, v0, v, v1, ang, stopped in motion_reversals(plan)
            if ang > REVERSAL_MAX_DEG and not stopped]


# arXiv-k19 T2: a látszó sebesség második deriváltja (1/s³, kockánkénti központi különbség) a
# film kockáin legfeljebb ennyi – a k19-es pályán a sodródás → út határán 0,94 (190,2 s), 0,80,
# 0,70, 0,65 (a megfordulások helyén); a folytonos pályán 0,35
MAX_APPARENT_JERK = 0.5


def apparent_jerks(plan: Plan) -> dict[int, float]:
    """Kockánként a kép változási sebességének (`camera.view_change`: a látszó elmozdulás vagy a
    nézési irány fordulása – Codex k19-3 #5: a helyben forduló kamerát az `apparent_change` nem
    látta) második deriváltja (1/s³, abszolút érték) a film kockáin (az utcaszintű felvételek
    ± 1 s nélkül)."""
    tl, fps, tr = plan.timeline, plan.timeline.fps, plan.track
    streets = street_spans(tl, plan.shots)
    frames = sorted(tr)
    speed = {b: view_change((tr[a].location, tr[a].target), (tr[b].location, tr[b].target)) * fps
             for a, b in zip(frames, frames[1:], strict=False)}
    return {f: abs(speed[f + 1] - 2 * speed[f] + speed[f - 1]) * fps * fps for f in speed
            if f - 1 in speed and f + 1 in speed and tl.frame_start <= f <= tl.frame_end
            and not any(a - fps <= f <= b + fps for a, b in streets)}


def check_apparent_jerk(plan: Plan, cfg: dict | None = None,
                        jerks: dict[int, float] | None = None) -> list[str]:
    """Nincs rántás a kép mozgásában (arXiv-k19 T2): a látszó sebesség második deriváltja
    MAX_APPARENT_JERK alatt (a megállás és az út határán a sebesség törése ezt adta). A
    `plan_check.limits_accepted` `apparent_jerk` eleme (Szfv k16, rendező 2026-11-21) a kocka
    évének szakaszán lazább határt ad; a `jerks` a vágások közti szakaszok mérése (registry)."""
    from .accepted import Accepted

    acc, year = Accepted(cfg, "apparent_jerk"), plan.timeline.year_at
    jerks = apparent_jerks(plan) if jerks is None else jerks
    bad = {f: v for f, v in jerks.items()
           if v > acc.limit(year(f), MAX_APPARENT_JERK, v)}
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: a kép mozgása ránt ({peak:.2f} 1/s³, "
            f"legfeljebb {acc.limit(year(a), MAX_APPARENT_JERK)})"
            for a, b, peak in _merge_frames(bad)] + acc.stale()


# k19 (#161, a tulajdonos: „amikor most kamera dőlést váltasz, az is picit hirtelen van, lehet
# lassabb, nyugisabb”): a nézési irány dőlésszöge legfeljebb ennyit változhat másodpercenként …
MAX_PITCH_DEG_S = 9.0  # (a k19-es pályán 11,7; a teljes úton smoothstep-pel változó dőléssel 6,9)
MAX_PITCH_ACC = 8.0  # … és a változása legfeljebb ennyit gyorsulhat (°/s²; 12,3 → 4,5)


def pitch_changes(plan: Plan) -> tuple[dict[int, float], dict[int, float]]:
    """Kockánként a nézési irány dőlésszögének szögsebessége (°/s) és szöggyorsulása (°/s²),
    központi differenciával, a film kockáin (a prológus a nyitókártyák alatt fut)."""
    tr, fps, tl = plan.track, plan.timeline.fps, plan.timeline
    streets = street_spans(tl, plan.shots)
    pitch = {}
    for f, k in tr.items():
        d = [t - c for t, c in zip(k.target, k.location, strict=True)]
        n = math.sqrt(sum(x * x for x in d)) or 1.0
        pitch[f] = math.degrees(math.asin(max(-1.0, min(1.0, -d[2] / n))))
    rate = {f: (pitch[f + 1] - pitch[f - 1]) / 2 * fps for f in pitch
            if f - 1 in pitch and f + 1 in pitch and tl.frame_start <= f <= tl.frame_end
            and not any(a - fps <= f <= b + fps for a, b in streets)}
    acc = {f: (rate[f + 1] - rate[f - 1]) / 2 * fps for f in rate
           if f - 1 in rate and f + 1 in rate}
    return rate, acc


def check_pitch_change(plan: Plan) -> list[str]:
    """Nincs hirtelen dőlésváltás (k19, #161): a nézési irány dőlése legfeljebb
    MAX_PITCH_DEG_S-sel változik, és a változás legfeljebb MAX_PITCH_ACC-cal gyorsul (a k19-es
    pályán az ív 20°-os billentése az út elején és végén 11,7 °/s-ot és 12 °/s²-et adott)."""
    rate, acc = pitch_changes(plan)
    out = [f"{_clock(plan, a)}–{_clock(plan, b)}: hirtelen dőlésváltás ({peak:.1f} °/s, "
           f"legfeljebb {MAX_PITCH_DEG_S:.0f})"
           for a, b, peak in _merge_frames({f: abs(v) for f, v in rate.items()
                                            if abs(v) > MAX_PITCH_DEG_S})]
    out += [f"{_clock(plan, a)}–{_clock(plan, b)}: a dőlés változása hirtelen gyorsul "
            f"({peak:.1f} °/s², legfeljebb {MAX_PITCH_ACC:.0f})"
            for a, b, peak in _merge_frames({f: abs(v) for f, v in acc.items()
                                             if abs(v) > MAX_PITCH_ACC})]
    return out


def check_clearance(plan: Plan) -> list[str]:
    """A kamera a terep és a házak fölött jár (az utcaszintű fotók ideje kivétel)."""
    roof = roof_envelope(plan.buildings)
    spans = street_spans(plan.timeline, plan.shots)
    out = []
    for f, k in sorted(plan.track.items()):
        if any(a <= f <= b for a, b in spans):
            continue
        x, y, z = k.location
        floor = max(plan.grid.sample(x, y), roof(x, y))
        if z - floor < MIN_CLEARANCE_M - 0.5:
            out.append(f"{_clock(plan, f)}: a kamera csak {z - floor:.0f} m-rel a terep/tetők "
                       f"fölött")
            break
    return out


def check_settled_at_titles(plan: Plan) -> list[str]:
    """A fejezetcím megjelenésekor a kamera már a beállításánál áll (a tulajdonos: „valami
    történik, de a kamera nincs ott, még fordulgat”)."""
    tl, fps, out = plan.timeline, plan.timeline.fps, []
    speed = segment_speeds(plan)
    for cap in tl.captions:
        shot = shot_for(plan.shots, cap.year)
        if not cap.show or shot is None or is_street_shot(shot):
            continue
        start, _ = tl.title_window(cap)  # a `lead_s`-es cím korábban jelenik meg (Codex k7 #3)
        frames = range(round(start) + 1, round(start + SETTLED_S * fps))
        moving = max((speed.get(f, 0.0) for f in frames), default=0.0)
        if moving > SETTLED_REL:
            out.append(f"{_clock(plan, start)} {cap.title}: a kamera még mozog a cím "
                       f"megjelenésekor ({moving:.2f} 1/s)")
        k = plan.track.get(round(start))
        if k is not None:
            off = math.dist(k.target[:2], (shot["x"], shot["y"]))
            if off > SETTLED_OFF * shot.get("distance", 1000.0):
                out.append(f"{_clock(plan, start)} {cap.title}: a kamera célpontja {off:.0f} m-re "
                           f"van a beállításétól")
    return out


OCCLUSION_STEP_M = 8.0
OCCLUSION_NEAR_M = 60.0  # a célpont ennyi méteres környezete nem számít (a téma maga)


def check_subject_visible(plan: Plan) -> list[str]:
    """A fejezet témáját (a kamera célpontját) nem takarja domb vagy háztető a cím
    megjelenésekor: a kamerától a célpontig húzott sugár a terep és a tetőburok fölött fut."""
    # a valódi tetőmagasság (a stílus szerinti magasítással), a tornyok nélkül: a kamera
    # biztonsági burka (roof_envelope) a templom egész alaprajzára a torony magasságát adja,
    # ami takarásnál hamis riasztás lenne
    from ..camera import roof_heights
    from ..camera_plan import ROOF_MARGIN
    tl, out = plan.timeline, []
    for cap in tl.captions:
        shot = shot_for(plan.shots, cap.year)
        if not cap.show or shot is None or is_street_shot(shot):
            continue
        f = round(tl.title_window(cap)[0] + SETTLED_S * tl.fps)
        now = tl.year_at(f)  # csak a már álló házak takarhatnak (Codex k7b #5)
        roof = roof_heights([{**b, "height": b["height"] * ROOF_MARGIN}
                             for b in plan.buildings if b["year"] <= now])
        k = plan.track.get(f)
        if k is None:
            continue
        dist = math.dist(k.location, k.target)
        n = int(dist / OCCLUSION_STEP_M)
        for j in range(1, n):
            t = j / n
            if dist * (1 - t) < OCCLUSION_NEAR_M:
                break
            x, y, z = (a + (b - a) * t for a, b in zip(k.location, k.target, strict=True))
            if z < max(plan.grid.sample(x, y), roof(x, y)):
                out.append(f"{_clock(plan, f)} {cap.title}: a témát takarja valami "
                           f"{dist * (1 - t):.0f} m-rel előtte")
                break
    return out


MIN_TRAIN_WIDTH = 0.12  # a beérkező szerelvény legalább a képszélesség ennyi része (kritika-k9 #8)
MIN_LANDMARK_HEIGHT = 0.05  # a fejezet műemléke a kinövése végén a képmagasság ennyi része


def check_subject_size(plan: Plan) -> list[str]:
    """A téma nem túl kicsi a képen (kritika-k9 P2-4: a HÉV kicsi volt, a kép kétharmada üres
    rét): a szerelvény a beérkezéskor, a fejezet műemléke a kinövése végén."""
    from ..rail import train_distance

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    g = plan.grid.sample
    for net in plan.data.get("networks", []):
        if not net.get("lines"):
            continue
        line = train_line(net, plan.shots)
        frames = train_frames(tl, net["year"])
        f = frames[-1]
        d = train_distance(line, frames, f, train_length(net))
        ends = [point_along(list(line), d + k)[0] for k in (0.0, train_length(net))]
        q = [project(plan.track[f], (x, y, g(x, y)), lens_mm=lens, aspect=aspect)
             for x, y in ends]
        if None not in q:
            size = math.hypot(q[0][0] - q[1][0], (q[0][1] - q[1][1]) / aspect)
            if size < MIN_TRAIN_WIDTH:
                out.append(f"{_clock(plan, f)}: a beérkező szerelvény a képszélesség {size:.0%}-a "
                           f"(legalább {MIN_TRAIN_WIDTH:.0%})")
    for b in plan.buildings:
        ch = (b.get("landmark") or {}).get("chapter")
        shot = next((s for s in plan.shots if s["year"] == ch), None)
        # csak ahol a felvétel az épületre néz (`focus_id`); a belvárosi templomképet a
        # tulajdonos szándékosan kérte távolabbról (9. kör)
        if ch is None or shot is None or shot.get("focus_id") != b["id"] \
                or not any(c.year == ch and c.show for c in tl.captions):
            continue
        f = round(tl.frame_at(landmark_growth(plan)[b["id"]][1]))  # a kinövés vége
        if (k := plan.track.get(f)) is None:
            continue
        xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
        x, y = sum(xs) / len(xs), sum(ys) / len(ys)
        top = b["base_z"] + max(b["height"], b["landmark"].get("tower_m", 0.0))
        q0 = project(k, (x, y, b["base_z"]), lens_mm=lens, aspect=aspect)
        q1 = project(k, (x, y, top), lens_mm=lens, aspect=aspect)
        if q0 and q1 and abs(q0[1] - q1[1]) < MIN_LANDMARK_HEIGHT:
            out.append(f"{_clock(plan, f)}: {b.get('name') or 'műemlék'} a képmagasság "
                       f"{abs(q0[1] - q1[1]):.0%}-a (legalább {MIN_LANDMARK_HEIGHT:.0%})")
    return out


# TikTok-k2 (#267, kritika-tiktok-k1 P1-2: „TEMPLOMOK ÉPÜLNEK”, de 2100 m-ről a templomok néhány
# pixeles fehér foltok, egy sem emelkedik ki): a cím szava → az épület, amiről a cím szól
# review F9: a témát a fejezet adja meg (a felvétel `subject`-je, különben a `focus_kind`-ja), nem a
# cím szava; a „church” a templomokat (kápolna, székesegyház) is jelenti


def subject_pred(kind: str) -> Callable[[dict], bool]:
    """A fejezet témája (épülettípus) → melyik épület tartozik bele."""
    if kind == "church":
        return lambda r: is_church(r.get("kind", "yes"), r.get("name"))
    return lambda r: r.get("kind") == kind


def chapter_subject(shot: dict) -> str | None:
    return shot.get("subject") or shot.get("focus_kind")
SUBJECT_MIN_PX = 12.0  # … a téma egy épülete legalább ekkora (a félfelbontású kép soraiban), ha
SUBJECT_PLAIN_PX = 2 * SUBJECT_MIN_PX  # kiemelt (izzik); kiemelés nélkül legalább ekkora


# TikTok-k3 (#285, kritika-tiktok-k2 P1-1: a „TEMPLOMOK ÉPÜLNEK” címablakában a templom csak
# kinőni kezdett – a lapos alapja 2100 m-ről is kitöltötte a 12 px-t, a mérés 100% volt, a képen
# egy torony sem állt): a téma épülete csak kinőve (a teljes magassága legalább ennyi része) számít
SUBJECT_GROWN_SHARE = 0.999


def subject_share(plan: Plan, cap, pred) -> float:
    """A cím ablakának kockái közül azok aránya, amelyeken a téma (pred) egy már álló és kinőtt
    (SUBJECT_GROWN_SHARE) épülete a belső 60%-ban legalább SUBJECT_MIN_PX (kiemelve, a fejezet
    focus_id/focus_kind célpontja) vagy SUBJECT_PLAIN_PX (kiemelés nélkül) méretű a félfelbontású
    képen."""
    from ..timeline import standing

    tl = plan.timeline
    cols, rows = (n / 2 for n in layout(plan.meta.get("format")).resolution)
    shot = (shot_for(plan.shots, cap.year) or {})
    lit = {id(bl) for bl in _focus_targets(plan, shot)}
    cands = [bl for bl in plan.buildings if pred(bl)]
    a, b = tl.title_window(cap)
    frames = list(range(round(a), round(b), SUBJECT_STEP))
    ok = 0
    for f in frames:
        k, now = plan.track.get(f), tl.year_at(f)
        if k is None:
            continue
        for bl in cands:
            if not standing(bl, now) or grown_share(bl, now) < SUBJECT_GROWN_SHARE:
                continue
            top = grown_top(bl, now)  # review C1: a kinövés szerinti magasság
            box = _screen_box(plan, k, [(x, y, z) for x, y in bl["footprint"]
                                        for z in (bl["base_z"], top)])
            if box is None:
                continue
            size = max((box.x1 - box.x0) * cols, (box.y1 - box.y0) * rows)
            need = SUBJECT_MIN_PX if id(bl) in lit else SUBJECT_PLAIN_PX
            if size >= need and box.centred():
                ok += 1
                break
    return ok / len(frames) if frames else 1.0


def check_title_subject(plan: Plan) -> list[str]:
    """TikTok-k2 (#267): a fejezetcím a témáját mutatja – ha a fejezet témát ad (chapter_subject),
    a cím ablakának legalább SUBJECT_SHARE részén a téma egy épülete jól látszik (subject_share)."""
    out = []
    shots = {s["year"]: s for s in plan.shots}
    for cap in plan.timeline.captions_in_range():
        if not cap.show or not (kind := chapter_subject(shots.get(cap.year, {}))):
            continue
        if (share := subject_share(plan, cap, subject_pred(kind))) < SUBJECT_SHARE:
            out.append(f"{cap.title}: a fejezet témája ({kind}) a cím ablakának csak "
                       f"{share:.0%}-án látszik (legalább {SUBJECT_SHARE:.0%}; kiemelve "
                       f"{SUBJECT_MIN_PX:g} px, anélkül {SUBJECT_PLAIN_PX:g} px)")
    return out


MIN_SUN_ANGLE_DEG = 60.0  # a fejezet kamerája legalább ennyire forduljon el a nap irányától


def backlight_angle(location, target) -> tuple[float, float] | None:
    """(a kamera vízszintes iránya, a naptól mért szöge) fokban, vagy None, ha függőlegesen
    lefelé néz – a check_backlight és a fejezetkép-optimalizáló (shot_search.Engine.quick) közös
    mérése (Codex #448 P2-6)."""
    from ..blender_contract import sun_bearing_deg

    dx, dy = target[0] - location[0], target[1] - location[1]
    if math.hypot(dx, dy) < 1.0:  # függőlegesen lefelé néz
        return None
    heading = math.degrees(math.atan2(dx, dy)) % 360
    return heading, abs((heading - sun_bearing_deg() + 180) % 360 - 180)


def check_backlight(plan: Plan) -> list[str]:
    """Nem ellenfényből néz a kamera a fejezeteknél (kritika-k9: a homlokzatok árnyékban,
    a tetők fakók): a kamera vízszintes iránya és a nap égtája közti szög a cím idején."""
    from ..blender_contract import sun_bearing_deg

    tl, out = plan.timeline, []
    sun = sun_bearing_deg()
    for cap in tl.captions:
        if not cap.show:
            continue
        a, b = tl.caption_window(cap)
        k = plan.track.get(round((a + b) / 2))
        if k is None:
            continue
        if (got := backlight_angle(k.location, k.target)) is None:
            continue
        heading, diff = got
        record("backlight", year=cap.year, angle=diff, limit=MIN_SUN_ANGLE_DEG)  # #448
        if diff < MIN_SUN_ANGLE_DEG:
            out.append(f"{cap.year} {cap.title}: a kamera ellenfényben néz ({heading:.0f}°, a nap "
                       f"{sun:.0f}° felől; legalább {MIN_SUN_ANGLE_DEG:.0f}° kell)")
    return out


WORLD_EDGE_STEP = 6  # ennyi kockánként néz a kép sarkaiba
WORLD_EDGE_POINTS = ((0.0, 0.0), (1.0, 0.0), (0.5, 0.0), (0.0, 1.0), (1.0, 1.0))
WORLD_EDGE_INSET = 0.03  # a széle mögé néző saroktól ennyivel beljebb (képarányban) …
MIN_EDGE_HAZE = 0.5  # … a terep már legalább ennyire a párában van: a halványuló sáv a képen is
# széles, nem kemény él (a renderben ez romolhat el: túl keskeny EDGE_FADE_M, közeli nagytotál)


# a sugárkövetés legkisebb hossza: a kisvárosi 20 km-es látótávnál bőven, és a 20 km-es
# vágósíkon túli terepet is találatnak veszi (régebbi viselkedés, Fowler k3 #11: maradhat)
RAY_REACH_M = 60000.0


def _ray_reach(plan: Plan) -> float:
    """A sugárkövetés hossza: legalább RAY_REACH_M, és legalább a kamera látótávolsága (Sydney
    k3: a 30 km magasról néző nagytotál felső sarka 60 km-re éri a rácson belüli terepet; a
    60 km-es határ ezt a terep szélének vette – „a világ széle”, „ködfolt a sarokban”)."""
    from ..blender_contract import clip_end

    return max(RAY_REACH_M, clip_end(plan.meta.get("camera")))


# #452: a terepmaximum fölötti lépés kihagyásának tartaléka (m): a bilineáris minta kerekítése
# néhány ulp (~1e-13 m), ez hét nagyságrenddel több
GROUND_TOP_EPS_M = 1e-6


def _ground_hit(g, o, d, step: float, reach: float = RAY_REACH_M, top: float | None = None):
    """A sugár első találata a terepen `reach` méteren belül: (x, y, z), vagy None, ha a terep
    széle mögé (vagy a látótávon túlra) néz. A `top` a rács legmagasabb pontja (max(g.z), a
    képkocka-tábla adja; None: nincs kihagyás)."""
    x0, y0 = g.x0, g.y0
    x1, y1 = x0 + (g.nx - 1) * g.step, y0 + (g.ny - 1) * g.step
    n = math.sqrt(sum(c * c for c in d))
    d = [c / n for c in d]
    t, inside_once = 0.0, False
    # #452: a lépések helyi változókkal; a képletek (o + t·d, a t ismételt összeadással) és a
    # sorrend a régi, a találat bitre azonos. A terep legmagasabb pontja (grid_top) fölött járó
    # lépésnél a mintavétel elmarad: a bilineáris minta a négy sarok konvex kombinációja, így
    # legfeljebb a rács maximuma (+ néhány ulp, ezért a GROUND_TOP_EPS_M tartalék)
    ox, oy, oz = o
    dx, dy, dz = d
    above = math.inf if top is None else top + GROUND_TOP_EPS_M
    sample = g.sample
    while t < reach:
        x, y, z = ox + t * dx, oy + t * dy, oz + t * dz
        inside = x0 <= x <= x1 and y0 <= y <= y1
        if inside and z <= above and z <= sample(x, y):
            return x, y, z
        if not inside and inside_once:
            return None
        inside_once |= inside
        t += step
    return None


def _haze_at(plan: Plan, key: CameraKey, sx: float, sy: float,
             reach: float | None = None) -> float | None:
    """A képpontból (0..1) a terepre lőtt sugár találatának párája (blender_contract.haze_factor),
    vagy None, ha az ég felé vagy a terep széle mögé néz."""
    from ..blender_contract import haze_factor, haze_scale
    g = plan.grid
    x1, y1 = g.x0 + (g.nx - 1) * g.step, g.y0 + (g.ny - 1) * g.step
    reach = _ray_reach(plan) if reach is None else reach
    o, d, hit = plan_frames(plan).ground_hit(  # #447: a találat kockánként egyszer
        key, sx, sy, lens_mm=plan.meta["camera"]["lens_mm"], aspect=_aspect(plan),
        step=max(g.step, 25.0), reach=reach, hit=_ground_hit)
    if d[2] >= 0 or hit is None:
        return None
    edge = min(hit[0] - g.x0, x1 - hit[0], hit[1] - g.y0, y1 - hit[1])
    return haze_factor(math.dist(o, hit), edge, haze_scale(plan.meta.get("camera")))


def world_edge_frames(plan: Plan) -> list[tuple[int, float]]:
    """A kockák (WORLD_EDGE_STEP-enként), ahol a kép egy sarka vagy a felső él közepe a terep
    széle mögé néz, és a sarokból WORLD_EDGE_INSET-tel a kép közepe felé eső terep párája
    (blender_contract.haze_factor) a MIN_EDGE_HAZE alatt van: (kocka, a legkisebb pára)."""
    g = plan.grid
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    step, reach = max(g.step, 25.0), _ray_reach(plan)
    out, fr = [], plan_frames(plan)  # #447
    for f in sorted(plan.track)[::WORLD_EDGE_STEP]:
        key, worst = plan.track[f], 1.0
        for sx, sy in WORLD_EDGE_POINTS:
            _o, d, h = fr.ground_hit(key, sx, sy, lens_mm=lens, aspect=aspect, step=step,
                                     reach=reach, hit=_ground_hit)
            if d[2] >= 0 or h is not None:
                continue  # az ég felé néz, vagy a terepet éri: a széle nem látszik
            inner = _haze_at(plan, key, sx + (0.5 - sx) * 2 * WORLD_EDGE_INSET,
                             sy + (0.5 - sy) * 2 * WORLD_EDGE_INSET, reach)
            if inner is not None:  # beljebb is a szél mögé: a sarok-pontok közül egy másik méri
                worst = min(worst, inner)
        if worst < MIN_EDGE_HAZE:
            out.append((f, worst))
    return out


CENTRE_HAZE_MAX = 0.1  # a kép közepének párája legfeljebb ennyi (0: tiszta, 1: ég színe)
CENTRE_HAZE_POINTS = [(sx, sy) for sx in (0.3, 0.5, 0.7) for sy in (0.35, 0.5, 0.65)]
CENTRE_HAZE_STEP = 12  # kockánként


def check_centre_haze(plan: Plan) -> list[str]:
    """A kép közepe nem párás (11. kör, a tulajdonos: a nagytotálba távolodásnál „elszürkülés”):
    a középső kilenc pontból a terepre lőtt sugarak párájának átlaga (blender_contract.haze_factor)
    legfeljebb CENTRE_HAZE_MAX – a pára a távoli látóhatárt takarja, nem a várost."""
    bad, reach = [], _ray_reach(plan)
    for f in sorted(plan.track)[::CENTRE_HAZE_STEP]:
        hazes = [h for sx, sy in CENTRE_HAZE_POINTS
                 if (h := _haze_at(plan, plan.track[f], sx, sy, reach)) is not None]
        if hazes and (mean := sum(hazes) / len(hazes)) > CENTRE_HAZE_MAX:
            bad.append((f, mean))
    runs: list[tuple[int, int, float]] = []
    for f, haze in bad:
        if runs and f - runs[-1][1] <= CENTRE_HAZE_STEP:
            runs[-1] = (runs[-1][0], f, max(runs[-1][2], haze))
        else:
            runs.append((f, f, haze))
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: a kép közepe párás (legfeljebb {haze:.0%}, "
            f"megengedett {CENTRE_HAZE_MAX:.0%})" for a, b, haze in runs]


HAZE_VEIL_MAX = 0.08  # a teljes kép (5×5 pont) terepet érő pontjainak párája legfeljebb ennyi
HAZE_VEIL_MIN_HITS = 10  # ennél kevesebb terepet érő pontnál (sok ég) a kockát nem pontozza
HAZE_VEIL_POINTS = [(sx, sy) for sx in (0.1, 0.3, 0.5, 0.7, 0.9)
                    for sy in (0.1, 0.3, 0.5, 0.7, 0.9)]


def check_haze_veil(plan: Plan) -> list[str]:
    """Nincs fehér pára-fátyol a teljes képen (kritika-k10 P1-2: a visszatekerés közepén a kamera
    11,7 km-re emelkedett, a pára fehér villanásként borította a képet): a kép 5×5 pontjának
    terepet érő pontjainak párája átlagosan legfeljebb HAZE_VEIL_MAX."""
    bad, reach = [], _ray_reach(plan)
    for f in sorted(plan.track)[::CENTRE_HAZE_STEP]:
        # az ég felé néző pont kimarad (review k11: a horizontos kép különben eleve fátyolos
        # lenne); a terep széle mögé néző a „világ széle” dolga
        hazes = [h for sx, sy in HAZE_VEIL_POINTS
                 if (h := _haze_at(plan, plan.track[f], sx, sy, reach)) is not None]
        if len(hazes) >= HAZE_VEIL_MIN_HITS and \
                (mean := sum(hazes) / len(hazes)) > HAZE_VEIL_MAX:
            bad.append((f, mean))
    runs: list[tuple[int, int, float]] = []
    for f, haze in bad:
        if runs and f - runs[-1][1] <= CENTRE_HAZE_STEP:
            runs[-1] = (runs[-1][0], f, max(runs[-1][2], haze))
        else:
            runs.append((f, f, haze))
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: fehér pára-fátyol a képen (legfeljebb "
            f"{haze:.0%}, megengedett {HAZE_VEIL_MAX:.0%})" for a, b, haze in runs]


OPENING_MOVE_YEARS = 1e-3  # ennél kisebb évváltozás nem látszó változás


def scene_changes(plan: Plan, a: int, b: int) -> bool:
    """Látszik-e változás a két timeline-kocka között (review C4: nem elég, hogy a kockaszám más):
    a kamera elmozdul (a pálya kulcsai különböznek), vagy az év lép (épül, bomlik a város)."""
    if a == b:
        return False
    ka, kb = plan.track.get(a), plan.track.get(b)
    moved = ka is not None and kb is not None and (
        math.dist(ka.location, kb.location) > 1e-6 or math.dist(ka.target, kb.target) > 1e-6)
    return moved or abs(plan.timeline.year_at(b) - plan.timeline.year_at(a)) > OPENING_MOVE_YEARS


def opening_hold_seconds(plan: Plan) -> float:
    """A kész videó elején álló szakasz hossza (s): az első látszó változásig (scene_changes)
    tartó kockák – az ismétlődő kocka, és a más sorszámú, de álló kamerájú, álló évű kocka is."""
    order = video_frame_order(plan)
    n = next((i + 1 for i in range(len(order) - 1) if scene_changes(plan, order[i], order[i + 1])),
             len(order))
    return n / plan.timeline.fps if n > 1 else 0.0


def check_opening_moves(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k2 (#266, kritika-tiktok-k1 P1-1: az első 0,42 s teljes állókép, TikTokon az első
    1–2 s-ban dől el a lapozás): a videó elején legfeljebb `plan_check.opening_hold_max_s` ideig
    áll a kép. Szfv k16 (#564, K9) óta minden városon: alapból config.OPENING_HOLD_MAX_S (a
    YouTube-nyitás a tulajdonos #121-es kérése szerint 3 s-ig áll, a TikTok 0-t ad)."""
    limit = pc_limit(cfg, "opening_hold_max_s")
    if limit is None:
        return []
    secs = opening_hold_seconds(plan)
    return [] if secs <= limit + 1e-9 else [
        f"a videó első {secs:.2f} s-a állókép (legfeljebb {limit:g}; output.intro.hold_s)"]


HOLD_MAX_ZOOM_STEP = 0.002  # a tartás-közelítés kockánkénti legnagyobb változása (nincs pattanás)


def check_holds_move(plan: Plan) -> list[str]:
    """Nincs fagyott tartás (#190, konkurencia-k20 P2-2: a nyitó 3 s-os tartáson „a kép egy fagyott
    kocka”, a változás 0,01): a kész videó kockasorrendjében (video_frame_order) minden legalább
    post.HOLD_MIN_S hosszú, azonos kockából álló szakasz alatt a compose lassú közelítése
    (post.video_hold_windows, ugyanaz a kifejezés, ami a szűrőbe kerül) kockáról kockára nő, és
    sehol nem ugrik HOLD_MAX_ZOOM_STEP-nél többet."""
    from ..post import epilogue_plan, hold_runs, hold_zoom, video_hold_windows

    tl, out = plan.timeline, _output(plan)
    fps, pro = tl.fps, tl.prologue_render_frames()
    epi = epilogue_plan(pro, fps=fps, **out["epilogue"]) if pro and out.get("epilogue") else []
    film_s = (tl.frame_end - tl.frame_start + 1) / fps
    windows = video_hold_windows(_intro(plan).order, film_s, epi, fps, film_head=tl.frame_start)
    order, problems = video_frame_order(plan), []
    for a, b in hold_runs(order, fps):
        z = [hold_zoom(windows, k / fps) for k in range(a, b)]
        if any(y <= x for x, y in zip(z, z[1:], strict=False)):
            problems.append(f"fagyott tartás a videó {a / fps:.1f} s-ánál ({(b - a) / fps:.1f} s): "
                            f"ugyanaz a kocka ismétlődik, a kép nem mozdul")
    for a, b, _ in windows:
        ks = range(max(round(a * fps) - 1, 0), round((b + 3) * fps))
        z = [hold_zoom(windows, k / fps) for k in ks]
        step = max((abs(y - x) for x, y in zip(z, z[1:], strict=False)), default=0.0)
        if step > HOLD_MAX_ZOOM_STEP:
            problems.append(f"a tartás közelítése {a:.1f} s körül egy kockán {step:.2%}-ot ugrik "
                            f"(legfeljebb {HOLD_MAX_ZOOM_STEP:.1%})")
    return problems


# REST_MIN_S (a visszatekerés végi szünet alsó határa, #113) a config.py-ban: a konfig is azzal
# ellenőriz (TikTok-k1 re-review #3); innen továbbra is importálható


def rest_seconds(rewind: list[int], fps: int) -> float:
    """A nyitás végén (a film előtt) álló kocka ismétlődésének hossza (s)."""
    if not rewind:
        return 0.0
    still = next((k for k, f in enumerate(reversed(rewind)) if f != rewind[-1]), len(rewind))
    return still / fps


def rest_min_s(cfg: dict | None) -> float:
    """A visszatekerés végi szünet alsó határa: REST_MIN_S, vagy a változat saját
    `plan_check.rest_min_s`-e (TikTok-k1, 2026-11-03: a körbefutó 9:16-os változatban a 2,5 s-os
    állókép az első 10 s-ban a nézők elvesztése; a tulajdonos #113/#121-es kérése a YouTube-
    nyitásra szólt). Csak lazíthat, és nem lehet nulla (a szünet maga marad) – ezt a
    config.load_config ellenőrzi (_check_plan_check_limits, review #2), itt csak kiolvassuk."""
    return pc_limit(cfg, "rest_min_s")


def check_rest_before_start(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A visszatekerés vége és a film indulása között szünet van (k18, #113, #121, a tulajdonos:
    „0:18-nál, ahol visszaértünk 100-ba, nem történt meg a pár másodpercnyi szünet … azonnal
    leszúródik az ulcisia castra jel és indul … miért nem fogta meg egyik ellenőrzés sem?” – a
    k17-es #98 csak a tábor építését késleltette, a kész videó kockasorrendjét senki nem nézte):
    a nyitás utolsó, a film előtti kockája legalább REST_MIN_S-ig ismétlődik (rest_seconds), és
    rajta nincs helyszínfelirat (fejezetcím a prológusban sosincs)."""
    tl = plan.timeline
    _hook, rewind, _title = _intro(plan)
    if not rewind:
        return []
    errs = []
    least = rest_min_s(cfg)
    if (rest := rest_seconds(rewind, tl.fps)) < least:
        errs.append(f"a visszatekerés végén {rest:.1f} s szünet a film előtt "
                    f"(legalább {least:g}; output.intro.rest_s)")
    if labels := tl.visible_labels_at(rewind[-1]):
        errs.append(f"a visszatekerés végi szünetben felirat látszik: {labels[0].text}")
    return errs


EDGE_FOG_STEP = 12  # kockánként


def corner_margins(plan: Plan, step: int = EDGE_FOG_STEP) -> list[tuple[int, float]]:
    """Kockánként (kocka, a WORLD_EDGE_POINTS sugarainak legkisebb távolsága a terep szélétől);
    az égre néző pont nem számít, a terep szélén túlra néző −1 (tools/corner_edge.py is ezt
    írja)."""
    g = plan.grid
    x1, y1 = g.x0 + (g.nx - 1) * g.step, g.y0 + (g.ny - 1) * g.step
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    reach, out, fr = _ray_reach(plan), [], plan_frames(plan)  # #447
    for f in sorted(plan.track)[::step]:
        worst = float("inf")
        for sx, sy in WORLD_EDGE_POINTS:
            _o, d, hit = fr.ground_hit(plan.track[f], sx, sy, lens_mm=lens, aspect=aspect,
                                       step=max(g.step, 25.0), reach=reach, hit=_ground_hit)
            if d[2] >= 0:
                continue
            worst = min(worst, -1.0 if hit is None else
                        min(hit[0] - g.x0, x1 - hit[0], hit[1] - g.y0, y1 - hit[1]))
        out.append((f, worst))
    return out


def check_edge_fog(plan: Plan) -> list[str]:
    """Nincs ködfolt a kép sarkaiban (kritika-k11 P2-2, issue #11: a széli pára eltakarta a terep
    szélét, de a néző a szürke foltot látta): a sarkok az égre néznek, vagy a terepet legalább
    blender_contract.EDGE_FADE_M-re a szélétől érik."""
    from .. import blender_contract as bc

    bad = [(f, m) for f, m in corner_margins(plan) if m < bc.EDGE_FADE_M]
    runs: list[tuple[int, int, float]] = []
    for f, m in bad:
        if runs and f - runs[-1][1] <= EDGE_FOG_STEP:
            runs[-1] = (runs[-1][0], f, min(runs[-1][2], m))
        else:
            runs.append((f, f, m))
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: ködfolt a kép sarkában (a sarok "
            + ("a terep szélén túlra néz" if m < 0 else f"{m:.0f} m-re a terep szélétől")
            + f", legalább {bc.EDGE_FADE_M:.0f} m kell – nagyobb terrain.margin_m)"
            for a, b, m in runs]


def check_world_edge(plan: Plan) -> list[str]:
    """A terep széle (a világ vége) sehol nem látszik: a kép sarkain túl a terep az ég színébe
    olvad (konkurencia-k10: a hook első kockáján és a zárásban kb. 20 s-ig szürke háromszög)."""
    runs, out = [], []
    for f, haze in world_edge_frames(plan):
        if runs and f - runs[-1][1] <= WORLD_EDGE_STEP:
            runs[-1] = (runs[-1][0], f, min(runs[-1][2], haze))
        else:
            runs.append((f, f, haze))
    for a, b, haze in runs:
        out.append(f"{_clock(plan, a)}–{_clock(plan, b)}: a terep széle látszik (pára {haze:.2f}, "
                   f"legalább {MIN_EDGE_HAZE})")
    return out


def motion_estimates(plan: Plan, frames) -> dict[int, float]:
    """Kockánként a becsült kockakülönbség (YAVG-mérce, `screen_motion.frame_motion`): ezt veti
    össze a kritikus-render a valódi képmozgással (tools/cloud_critic_frames.py)."""
    return {f: v[1] for f, v in _motion(plan, frames).items()}


def floor_estimates(plan: Plan, frames) -> dict[int, float]:
    """Szfv k13 (#530, kritika-szekesfehervar-k12 P2-1): az alsó képmozgás-becslés kockánként – a
    ház nélküli szárazföld WEIGHT_BARE súllyal (`screen_motion.Surface.bare_weight`). A mozgást
    ígérő ellenőrzések („a kép nem áll”, „nincs hosszú egyenletes úszás”) ezt mérik: a k12 nyitásán
    a `motion_estimates` 0,47–0,50-et ígért, a kész videó 0,06–0,11-et mutatott."""
    return {f: v[1] for f, v in _motion(plan, frames, bare=True).items()}


def _spans(frames_values: dict[int, float], limit: "float | Callable[[int], float]",
           gap: int = 6) -> list[tuple]:
    """Az egymás utáni határsértő kockák szakaszai: (első, utolsó, csúcs). A `limit` lehet
    kockánként más (függvény; k20: camera.motion_limits)."""
    limit_at = limit if callable(limit) else (lambda _f: limit)
    out: list[list] = []
    for f in sorted(frames_values):
        v = frames_values[f]
        if v <= limit_at(f):
            continue
        if out and f - out[-1][1] <= gap:
            out[-1][1], out[-1][2] = f, max(out[-1][2], v)
        else:
            out.append([f, f, v])
    return [tuple(x) for x in out]


def check_screen_flow(plan: Plan) -> list[str]:
    """A kép (rácspontjainak) elmozdulása kockánként a határ alatt (kritika-k8 P1-1: a
    tetők fölötti alacsony átlendülések; a k6-os méréssel 19,6 s-ig gyors volt a kép)."""
    tl = plan.timeline
    flow = screen_flow(plan, range(tl.frame_start, tl.last_frame, FLOW_STEP))
    camera = plan.meta.get("camera") or {}
    quick, k = camera.get("fast_spans", []), fast_flow(camera)
    # Sydney k3: a prológus leszállása lebukás (camera.prologue_fast, a prepare-ből)
    dive = [camera["prologue_fast"]] if camera.get("prologue_fast") else []

    def limit(f: int) -> float:  # TikTok-k5 (#306) tempó, k29 a szakasz `flow`-ja
        fast = in_spans(quick, f) or in_spans(dive, f)
        return flow_limit_at(camera, tl.year_at(f)) * (k if fast else 1.0)
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: a kép túl gyorsan mozog (csúcs {peak:.3f} "
            f"képszélesség/kocka, legfeljebb {limit(a):g})"
            for a, b, peak in _spans(flow, limit)]




def check_motion_estimate(plan: Plan) -> list[str]:
    """A kész videó kockakülönbségének becslése (`screen_motion`: a tetők suhanása többet
    számít, mint a terepé) másodpercenként a határ alatt. A 8. körös próbakörön a medián
    (`check_screen_flow`) a sűrűn beépült rész fölötti négy átrepülést nem fogta meg, a kész
    fájlon 11–14 volt a csúcs. A prológus kimarad: a videóban a nyitókártyák alatt fut
    (a kész fájlon ott 3 alatti a különbség)."""
    tl = plan.timeline
    est = motion_estimates(plan, range(tl.frame_start, tl.frame_end, FLOW_STEP))
    secs = per_second(est, tl.fps, tl.frame_start)
    camera = plan.meta.get("camera", {})

    fast, quick = fast_motion(camera), camera.get("fast_spans", [])

    def limit(sec: int) -> float:  # k20: szakaszonként (camera.motion_limits)
        f = tl.frame_start + sec * tl.fps
        inside = [g for g in (f, f + tl.fps - 1) if in_spans(quick, g)]
        if fast is not None and inside:
            # Sydney k2 (#350): a gyors utakon (camera.fast_motion), a mért arány szerint; a
            # szakaszhatárt átlépő másodpercben a szigorúbb (Codex/Fowler k2: az `f` kívül esett)
            return float(fast["limit"]) / max(span_scale(camera, g) for g in inside)
        return motion_limit_at(camera, tl.year_at(f), MAX_MOTION_EST)
    out = []
    for a, b, peak in _spans(secs, limit, gap=2):
        out.append(f"{_clock(plan, tl.frame_start + a * tl.fps)}–"
                   f"{_clock(plan, tl.frame_start + (b + 1) * tl.fps)}: a videón túl gyors "
                   f"képmozgás várható (becslés {peak:.1f}, legfeljebb {limit(a):g})")
    return out


def motion_floor_spans(plan: Plan, floor: dict) -> list[tuple[int, int, float]]:
    """Szfv k12 (#524, #525): a `floor` szakaszának (`plan_check.motion_floor` eleme) azon
    egymás utáni másodpercei, ahol az alsó képmozgás-becslés (`floor_estimates`, YAVG) `min_est`
    alatt van: (első, utolsó másodperc, a leggyorsabb becslés). A becslés a kamerapályából jön; a
    kinövés, a tűz és a feliratok a videón ehhez még hozzáadnak (k11: az álló szakaszokon a becslés
    0,05–0,07, a videó 0,05–0,08). Szfv k13 (#530): a részletszegény képen a régi becslés a videó
    ötszörösét ígérte (0,47–0,50 ↔ 0,06–0,11), ezért az alsó becslés mér."""
    tl = plan.timeline
    lo, hi = floor["from_s"], floor["to_s"]
    first = tl.frame_start + int(math.floor(lo)) * tl.fps
    last = min(tl.frame_end, tl.frame_start + int(math.ceil(hi)) * tl.fps)
    est = floor_estimates(plan, range(first, last, FLOW_STEP))
    secs = {s: v for s, v in per_second(est, tl.fps, tl.frame_start).items() if lo <= s < hi}
    keys = sorted(secs)
    out = []
    for a, b in runs([secs[s] < floor["min_est"] for s in keys]):
        out.append((keys[a], keys[b - 1], max(secs[s] for s in keys[a:b])))
    return out


def check_motion_floor(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Szfv k12 (#524, kritika-szekesfehervar-k11 5. pont, ritmus 1.: 1:14–2:10 között négy álló
    kép egymás után, a valódi YAVG a másodpercek 85%-án 0,03–0,18; #525, ritmus 2.: a nyitás
    0:00–0:06 között 0,04–0,05): a `plan_check.motion_floor` szakaszaiban legfeljebb
    `max_still_s` egymás utáni másodpercben marad a képmozgás-becslés `min_est` alatt (alapból
    nincs szakasz). Javítás: a felvétel `drift` (körpálya, fok) és `push` (közelítés) értéke – a
    cím alatt is mehet, a `check_still_under_titles` határa (TITLE_FLOW) ennél jóval nagyobb."""
    from ..config import motion_floor

    out = []
    for floor in motion_floor(cfg):
        for a, b, peak in motion_floor_spans(plan, floor):
            if b - a + 1 > floor["max_still_s"] + 1e-9:
                tl = plan.timeline
                out.append(f"{_clock(plan, tl.frame_start + a * tl.fps)}–"
                           f"{_clock(plan, tl.frame_start + (b + 1) * tl.fps)}: a kép {b - a + 1} "
                           f"s-ig szinte áll (képmozgás-becslés legfeljebb {peak:.2f}, legalább "
                           f"{floor['min_est']:g} kell; legfeljebb {floor['max_still_s']:g} s; "
                           f"{floor['source']}) – a felvétel drift / push értéke")
    return out


FIRE_FLOOR = 0.3  # Szfv k16 (kritika P2-2): a tűz alatt az alsó becslés másodperces átlaga legalább
FIRE_LEAVE_RATIO = 3.0  # … a kialvás utáni első 2 s-ban másodpercenként legfeljebb ennyiszeres
FIRE_LEAVE_S = 2  # (a kialvás előtti utolsó s → +1 s → +2 s)


def fire_windows(plan: Plan) -> list[tuple[object, int, int]]:
    """(tűzesemény, első kocka, kialvás kockája): a `fire` hatások ablaka az első égő ház vagy
    szerkezeti láng (event_checks.fire_structure_flames, war.scene_flames) gyulladásától
    (timeline.burn_frame) a kialvásig (timeline.fire_out_frame). Égő ház nélküli tűz kimarad."""
    from ..ruins import fire_houses
    from ..timeline import burn_frame, fire_out_frame
    from ..war import scene_flames
    from .event_checks import fire_structure_flames

    tl = plan.timeline
    fires = [e for e in tl.effects if e.kind == "fire"]
    if not fires:
        return []
    flaming = scene_flames(tl, plan.grid, plan.meta["water_level"], plan.buildings)
    houses = [(b["burn_from"], b["gone_from"]) for b in plan.buildings
              if b.get("burn_from") is not None]
    out = []
    for e in fires:
        burns = [b for b, _gone in fire_houses(tl, e, houses)]
        burns += [b["burn_from"] for b in fire_structure_flames(tl, e, flaming)]
        if not burns:
            continue
        start = math.ceil(burn_frame(tl, e, min(burns), e.smoke_year or e.out_year))
        end = math.ceil(fire_out_frame(tl, e))
        if start < end:
            out.append((e, start, end))
    return out


def check_camera_during_fire(plan: Plan) -> list[str]:
    """Szfv k16 (kritika-szekesfehervar-k16 P2-2: 1601-ben 1:05–1:13 0,22 → 0,09, majd 1:14-kor
    2,26 – álló képből egy másodperc alatt repülés): a tűz alatt az ÉV áll (#543, fire_stops_time),
    a kamera nem. A tűz (fire_windows) minden másodpercében az alsó képmozgás-becslés
    (`floor_estimates`, a részleges szélső másodperccel) átlaga legalább FIRE_FLOOR, és a
    kialvás előtti utolsó másodperctől a következő FIRE_LEAVE_S másodpercben az átlag
    másodpercenként legfeljebb FIRE_LEAVE_RATIO-szorosára nő. Az ok rendszerint a megállás
    végének visszaforduló kulcsa (camera.KNOT_REVERSE_DEG: a sodródás/közelítés iránya és az
    induló út között 60°-nál több – ott a kamera megáll). Javítás: a tűzfelvétel `drift`
    (körözés a következő fejezet felé) és `push` (közelítés < 1, kihúzás > 1) értéke."""
    tl, out = plan.timeline, []
    for e, start, end in fire_windows(plan):
        stop = end + FIRE_LEAVE_S * tl.fps
        if stop >= tl.frame_end:
            continue
        first = min(start, end - tl.fps)
        est = floor_estimates(plan, range(first, stop))
        during = per_second({f: v for f, v in est.items() if start <= f < end}, tl.fps, start)
        low = [(s, v) for s, v in sorted(during.items()) if v < FIRE_FLOOR - 1e-9]
        if low:
            out.append(f"{e.year:g}. évi tűz {_clock(plan, start)}–{_clock(plan, end)}: a kamera "
                       f"áll (alsó képmozgás-becslés legalább {FIRE_FLOOR:g} kell; "
                       + ", ".join(f"+{s} s: {v:.2f}" for s, v in low)
                       + ") – a tűzfelvétel drift / push értéke (lassú körözés, közelítés); az év "
                       "a tűz alatt álljon, a kamera ne")
        leave = per_second({f: v for f, v in est.items() if f >= end - tl.fps}, tl.fps,
                           end - tl.fps)
        for s in range(FIRE_LEAVE_S):
            before, after = leave.get(s, 0.0), leave.get(s + 1, 0.0)
            if after > FIRE_LEAVE_RATIO * before + 1e-9:
                out.append(f"{e.year:g}. évi tűz után {_clock(plan, end + (s - 1) * tl.fps)}: a "
                           f"kamera hirtelen indul ({before:.2f} → {after:.2f} 1 s alatt, "
                           f"legfeljebb {FIRE_LEAVE_RATIO:g}×) – a tűz alatt is mozogjon "
                           "(drift / push), és a megállás vége ne forduljon vissza az induló úthoz")
    return out


UNIFORM_STD = 0.05  # Szfv k12 (#527): ennél kisebb szórású képmozgás „egyenletes úszás”


def uniform_runs(values: list[float], limit_s: float) -> tuple[int, int, float] | None:
    """A leghosszabb, `limit_s`-nél hosszabb ablak (első, utolsó index, szórás) a másodpercenkénti
    `values` sorában, ahol a szórás UNIFORM_STD alatt marad, vagy None. Codex k12 (P2,
    camera_checks.py:1047): a mohó bővítés az első bukásnál megállt, így a [0, 0,11] + [0,055]*14
    16 s-os egyenletes ablakát (szórás 0,019) nem látta – most minden ablak számít, a köztes
    bukás után is (előtagösszegekkel)."""
    n = len(values)
    acc, sq = [0.0], [0.0]
    for v in values:
        acc.append(acc[-1] + v)
        sq.append(sq[-1] + v * v)
    best = None
    for i in range(n):
        for j in range(n - 1, i - 1, -1):  # a leghosszabbtól: az első találat a kezdőpont legjobbja
            k = j - i + 1
            if k <= limit_s + 1e-9 or (best is not None and k <= best[1] - best[0] + 1):
                break
            mean = (acc[j + 1] - acc[i]) / k
            std = math.sqrt(max((sq[j + 1] - sq[i]) / k - mean * mean, 0.0))
            if std < UNIFORM_STD:
                best = (i, j, std)
                break
    return best


def uniform_motion_spans(plan: Plan, limit_s: float) -> list[tuple[Caption, int, int, float]]:
    """Szfv k12 (#527): a látható fejezetek (a címtől a következő látható címig, az utolsó a film
    végéig) azon `limit_s`-nél hosszabb, egymás utáni másodpercei, ahol az alsó képmozgás-becslés
    (`floor_estimates`, YAVG; Szfv k13) szórása UNIFORM_STD alatt marad: (fejezet, első, utolsó
    másodperc, szórás). Fejezetenként a leghosszabb ilyen ablak (`uniform_runs`: minden ablak)."""
    tl = plan.timeline
    shown = [c for c in tl.captions if c.show]
    starts = [tl.title_window(c)[0] for c in shown]
    bounds = list(zip(starts, [*starts[1:], tl.frame_end], strict=True))
    est = floor_estimates(plan, range(tl.frame_start, tl.frame_end, FLOW_STEP))
    secs = per_second(est, tl.fps, tl.frame_start)
    out = []
    for cap, (a, b) in zip(shown, bounds, strict=True):
        keys = [s for s in sorted(secs)
                if a <= tl.frame_start + s * tl.fps and tl.frame_start + (s + 1) * tl.fps <= b]
        best = None
        # egymás utáni másodpercek blokkjai (a mérhetetlen másodperc megszakítja)
        blocks, cur = [], []
        for k in keys:
            if cur and k != cur[-1] + 1:
                blocks.append(cur)
                cur = []
            cur.append(k)
        if cur:
            blocks.append(cur)
        for block in blocks:
            got = uniform_runs([secs[k] for k in block], limit_s)
            if got and (best is None or got[1] - got[0] > best[2] - best[1]):
                best = (cap, block[got[0]], block[got[1]], got[2])
        if best:
            out.append(best)
    return out


# Szfv k14 (#535, kritika-szekesfehervar-k13 P2-2: a KERTVÁROSOK két fele 0,67–0,75 → 0,41–0,46,
# arány 1,65, azonos irány és kivágás – „a mérce teljesül, a kép nem”; a PANELVÁROS 1,5 → 0,75
# váltása látszik): a tempóváltós (`drift_split`) megállás két fele közt az alsó mozgásbecslés
# aránya legalább SPLIT_TEMPO_MIN, vagy a kamera mozgásiránya legalább SPLIT_TURN_MIN_DEG-ot fordul
# (a néző irány- vagy kivágásváltást lát váltásnak, a lassulást a lendület elfogyásának)
SPLIT_TEMPO_MIN = 2.0
SPLIT_TURN_MIN_DEG = 45.0
# Szfv k15 (#541, Codex k14 camera_checks.py:1119, 1132): a felezőkulcs és a vége a felvétel saját
# megállásai közül (a fejezet érkezésétől a következőig); felezőkulcs nélkül, vagy ha egy félre
# SPLIT_MIN_SAMPLES-nél kevesebb becslés jut, a mérés hiba (nem csendes kihagyás). Az irány a
# képen mérődik: a terep SPLIT_POINTS×SPLIT_POINTS rácspontjának képmozgás-vektora a két félben,
# pontonkénti szöge a vektorok hosszával súlyozva (a világbeli helyfordulás a képen lehet
# egyenes úszás); legalább SPLIT_MIN_POINTS mindhárom kockán látszó pont kell
SPLIT_MIN_SAMPLES = 3
SPLIT_POINTS = 5
SPLIT_MIN_POINTS = 6


class SplitTurn(NamedTuple):
    year: float
    start: int | None
    mid: int | None
    end: int | None
    ratio: float | None
    turn: float | None
    error: str | None = None


def screen_turn(plan: Plan, frames: tuple[int, int, int]) -> tuple[float | None, int]:
    """(a képmozgás irányának fordulása fokban a két szakasz közt, a mért pontok száma): a
    középső kocka terepének SPLIT_POINTS²-es rácspontjai (sugár a terepre és a vízre) az első →
    középső és a középső → utolsó kockán; a pontonkénti szög a két vektor hosszának
    mértani közepével súlyozva."""
    from ..screen_motion import hit, ray

    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    keys = [plan.track.get(f) for f in frames]
    if any(k is None for k in keys):
        return None, 0
    grid, water = plan.grid, plan.meta["water_level"]
    top = max(grid.z) + 5.0
    def floor(x: float, y: float) -> float:
        return max(grid.sample(x, y), water)
    total = weight = 0.0
    n = 0
    for i in range(SPLIT_POINTS):
        for j in range(SPLIT_POINTS):
            sx, sy = (i + 0.5) / SPLIT_POINTS, (j + 0.5) / SPLIT_POINTS
            p = hit(*ray(keys[1], sx, sy, lens_mm=lens, aspect=aspect), floor, top)
            if p is None:
                continue
            q = [project(k, p, lens_mm=lens, aspect=aspect) for k in keys]
            if any(s is None or not (0 <= s[0] <= 1 and 0 <= s[1] <= 1) for s in q):
                continue
            v1 = (q[1][0] - q[0][0], (q[1][1] - q[0][1]) / aspect)
            v2 = (q[2][0] - q[1][0], (q[2][1] - q[1][1]) / aspect)
            l1, l2 = math.hypot(*v1), math.hypot(*v2)
            if l1 * l2 <= 0:
                continue
            cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
            w = math.sqrt(l1 * l2)
            total += w * math.degrees(math.acos(max(-1.0, min(1.0, cos))))
            weight += w
            n += 1
    if n < SPLIT_MIN_POINTS or weight <= 0:
        return None, n
    return total / weight, n


def split_turns(plan: Plan) -> list[SplitTurn]:
    """A `drift_split`-es felvételek megállásai: SplitTurn (fejezetév, a mozgás kezdete, a
    felezőkulcs, a vége, a két fél alsó mozgásbecslésének aránya – a nagyobb a kisebbel –, a
    képmozgás irányának fordulása fokban, vagy a mérhetetlenség oka)."""
    from ..camera_plan import chapter_arrivals, hold_keys

    tl, holds = plan.timeline, set()
    keys = hold_keys(plan.meta["camera"], tl, plan.shots, plan.grid, holds)
    arrive = sorted(chapter_arrivals(tl, plan.shots).items())
    arrivals = {y: f for f, y in arrive}
    out = []
    for shot in plan.shots:
        if "drift_split" not in shot:
            continue
        year = float(shot["year"])
        if (arr := arrivals.get(shot["year"])) is None:
            out.append(SplitTurn(year, None, None, None, None, None,
                                 "a fejezetnek nincs érkezése"))
            continue
        nxt = min((f for f, _ in arrive if f > arr), default=math.inf)
        idx = sorted(i for i in holds if arr <= keys[i][0] < nxt)
        if len(idx) < 2 or idx[1] + 1 >= len(keys) or keys[idx[1] + 1][0] > nxt:
            out.append(SplitTurn(year, None, None, None, None, None,
                                 f"nincs felezőkulcs a felvétel megállásában ({len(idx)} kulcs)"))
            continue
        b0, mid, end = keys[idx[0]][0], keys[idx[1]][0], keys[idx[1] + 1][0]
        if not b0 < mid < end:
            out.append(SplitTurn(year, b0, mid, end, None, None,
                                 "a felezőkulcs nem a két vég közt"))
            continue
        est = floor_estimates(plan, range(b0, end, FLOW_STEP))
        first = [v for f, v in est.items() if f < mid]
        second = [v for f, v in est.items() if f >= mid]
        if min(len(first), len(second)) < SPLIT_MIN_SAMPLES:
            out.append(SplitTurn(year, b0, mid, end, None, None,
                                 f"kevés mérés ({len(first)} + {len(second)}, félként legalább "
                                 f"{SPLIT_MIN_SAMPLES})"))
            continue
        m1, m2 = sum(first) / len(first), sum(second) / len(second)
        ratio = max(m1, m2) / max(min(m1, m2), 1e-9)
        turn, n = screen_turn(plan, (b0, mid, end))
        # Szfv k16 (#557, Codex k15 P3, camera_checks.py:1207): a feltétel VAGY – az elég nagy
        # tempóarány az irány mérése nélkül is teljesít
        if turn is None and ratio >= SPLIT_TEMPO_MIN:
            out.append(SplitTurn(year, b0, mid, end, ratio, None))
            continue
        if turn is None:
            out.append(SplitTurn(year, b0, mid, end, ratio, None,
                                 f"kevés képpont az irányhoz ({n}, legalább {SPLIT_MIN_POINTS})"))
            continue
        out.append(SplitTurn(year, b0, mid, end, ratio, turn))
    return out


def check_split_turn(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Szfv k14 (#535): a tempóváltós megállás két fele a képen is más – tempóarány legalább
    SPLIT_TEMPO_MIN, vagy legalább SPLIT_TURN_MIN_DEG-os irányfordulás a képen. Szfv k15 (#541):
    a mérhetetlen megállás hiba. Mérés: `split_turns`. A `plan_check.limits_accepted`
    `split_turn` eleme (Szfv k16, rendező 2026-11-21) a fejezet évére alacsonyabb tempóarányt
    fogad el (a megállás akkor is lassulás, ha az irány nem fordul)."""
    from .accepted import Accepted

    acc, out = Accepted(cfg, "split_turn"), []
    for year, _b0, mid, _end, ratio, turn, error in split_turns(plan):
        record("split_turn", year=year, ratio=None if ratio is None else round(ratio, 2),
               turn=None if turn is None else round(turn, 1), error=error,
               limit_ratio=SPLIT_TEMPO_MIN, limit_turn=SPLIT_TURN_MIN_DEG)
        if error:
            out.append(f"a {year:.0f}-es fejezet tempóváltása nem mérhető: {error} "
                       "(shot.drift_split, a megállás kulcsai)")
            continue
        # k16 P2: az ismeretlen irány (turn=None) nem felmentés – akkor a tempóarány dönt
        turned = turn is not None and turn >= SPLIT_TURN_MIN_DEG
        if not turned and ratio < acc.limit(year, SPLIT_TEMPO_MIN, ratio):
            direction = ("az irány nem mérhető" if turn is None else
                         f"az irány {turn:.0f}°-ot fordul, legalább {SPLIT_TURN_MIN_DEG:g}°")
            out.append(f"{_clock(plan, mid)}: a {year:.0f}-es fejezet tempóváltása csak lassulás "
                       f"(a két fél aránya {ratio:.2f}, legalább {SPLIT_TEMPO_MIN:g}; "
                       f"{direction}) – a második fél "
                       "közelítsen (shot.split_push), vagy nagyobb legyen a drift_split")
    return out + acc.stale()


def check_uniform_motion(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Szfv k12 (#527, kritika-szekesfehervar-k11 5. pont, ritmus 3.: KERTVÁROSOK, A FRONT utáni
    rész és PANELVÁROS 14–20 s-ig egyenletes úszás, „a kontaktlapon hat egyforma kocka”): egyik
    fejezetben sincs `plan_check.uniform_motion_max_s`-nél (alapból nem mér) hosszabb szakasz,
    ahol a képmozgás-becslés szórása UNIFORM_STD alatt van. Javítás: a felvétel `drift_split`
    (tempóváltás a megállás felénél), vagy rövidebb fejezet."""
    if (limit := pc_limit(cfg, "uniform_motion_max_s")) is None:
        return []
    tl = plan.timeline
    return [f"{_clock(plan, tl.frame_start + a * tl.fps)}–"
            f"{_clock(plan, tl.frame_start + (b + 1) * tl.fps)} {cap.title}: {b - a + 1} s "
            f"egyenletes úszás (a képmozgás-becslés szórása {std:.3f}, legalább {UNIFORM_STD:g} "
            f"kellene; legfeljebb {limit:g} s) – a felvétel drift_split értéke"
            for cap, a, b, std in uniform_motion_spans(plan, limit)]


EASE_MAX_DROP = 2.5  # … a képmozgás-becslés másodpercenként legfeljebb ennyiszeresére esik …


def arrival_drops(secs: dict[int, float], seconds) -> list[tuple[int, float, float]]:
    """A `seconds` másodpercei közül azok, ahol a becslés (`secs`, másodpercenként) az előző
    másodperchez képest EASE_MAX_DROP-nál jobban esik (camera_plan.flow_drop), és nem a
    megállás szintje (EASE_FLOOR) alatt: (másodperc, előző, mostani)."""
    return [(s, secs[s - 1], secs[s]) for s in seconds
            if (d := flow_drop(secs, s)) is not None and d > EASE_MAX_DROP]


def check_arrival_ease(plan: Plan) -> list[str]:
    """A kamera fokozatosan lassul a fejezetcímhez (k19, #152, konkurencia-k18 P2-2: hét
    fejezetcímnél egy másodperc alatt fékezett le, a kép változása 8–18-ról 1 alá esett; a
    Paris-referencia kamerája 10–20 s alatt lassul): a cím megjelenése előtti EASE_WINDOW_S-ben
    a videó képmozgásának becslése (`check_motion_estimate`, másodpercenként) legfeljebb
    EASE_MAX_DROP-szorosára esik. A cím alatt a kamera áll (`check_still_under_titles`); az
    utcaszintű fotó a saját ütemezését tartja, kimarad."""
    tl, out = plan.timeline, []
    est = motion_estimates(plan, range(tl.frame_start, tl.frame_end, FLOW_STEP))
    secs = per_second(est, tl.fps, tl.frame_start)
    for cap, _start, seconds in arrival_windows(tl, plan.shots):  # a kamerapályával közös
        for s, prev, cur in arrival_drops(secs, seconds):
            out.append(f"{_clock(plan, tl.frame_start + s * tl.fps)} {cap.title}: a kamera "
                       f"hirtelen fékez a cím előtt (képmozgás {prev:.1f} → {cur:.1f} egy "
                       f"másodperc alatt, legfeljebb {EASE_MAX_DROP}-szeres esés)")
    return out


# TikTok-k3 (#295, kritika-tiktok-k2 P3-8: a front és a lakótelep címe után a kamera kb. 1 s-ig
# állt, mielőtt elindult): a kamera „elindult”, ha a kép mozgása eléri ezt (képszélesség/kocka).
# Review (Google 5): nem ellentmond a TITLE_FLOW-nak, három szint van – a cím utáni álló kamera
# (a k2-es terven 0,00003), a megállás saját lassú mozgása (sodródás, közelítés: a TikTok
# templom- és frontképén a cím alatt 0,0004–0,0009) és a cím alatt megengedett legnagyobb mozgás
# (TITLE_FLOW, 0,002). Az indulás határa a kettő közé esik: amit a megállás sodródása is elér,
# az már nem „áll”. 0,001-nél a front és a lakótelep után 1,0–1,7 s jönne ki, de ugyanezzel a
# mércével a cím alatti közelítés is „mozgás” volna – az álló képet nem méri
DEPART_FLOW = 0.0002


def camera_departure_s(plan: Plan, frame: float, until: float | None = None) -> float | None:
    """A `frame`-től (a cím vége) a kamera indulásáig eltelt idő (s): az első kocka, amelyen a kép
    mozgása legalább DEPART_FLOW; None, ha `until`-ig (alapból a film végéig) nem indul el."""
    tl = plan.timeline
    end = round(until if until is not None else tl.frame_end) - 1
    flow = screen_flow(plan, range(round(frame), max(end, round(frame))))
    moving = [f for f, v in flow.items() if v >= DEPART_FLOW]
    return (min(moving) - frame) / tl.fps if moving else None


def stall_before_peak(plan: Plan, a: float, b: float) -> float:
    """TikTok-k4 (#296, kritika-tiktok-k3 P3-1; review Fowler 8): a mozgás – megállás – rántás
    minta az [a, b) szakaszon (a cím vége → a következő cím): a kamera első mozgó kockája és az
    út csúcsa (a legnagyobb mozgás kockája) között mennyi ideig áll a kép (a DEPART_FLOW alatti
    kockák, s). A templomkép sodródása a cím végén még mozgott, aztán 22,5–24,8 s között a kamera
    megállt, és onnan rántott az árvíz felé; az első mozgó kocka (camera_departure_s) ezt nem
    látta. Ha a kamera nem mozdul, 0 (azt a camera_departure_s jelzi)."""
    tl = plan.timeline
    flow = screen_flow(plan, range(round(a), max(round(b) - 1, round(a))))
    moving = [f for f, v in flow.items() if v >= DEPART_FLOW]
    if not moving:
        return 0.0
    peak = max(flow, key=flow.get)
    frames = sorted(flow)
    step = frames[1] - frames[0] if len(frames) > 1 else 1
    return sum(step for f in frames if min(moving) < f < peak and flow[f] < DEPART_FLOW) / tl.fps


def departure_spans(plan: Plan) -> list[tuple[object, float, float]]:
    """(fejezet, a cím vége, a következő cím kezdete / a film vége) azokra a látható címekre,
    amelyek után a kamera tovább kell induljon (#295): a következő fejezettel közös beállítás
    (mindkét felvétel megvan, és a pózuk – camera_plan.NON_POSE_FIELDS nélkül – egyezik) kimarad,
    ott a kamera szándékosan marad (review Codex 3, Google 2, Fowler 3: két hiányzó felvétel nem
    „egyezik”). A plan_check és a tools/camera_departures.py közös szűrője (Fowler 12)."""
    from ..camera_plan import NON_POSE_FIELDS

    def pose(year: float) -> dict | None:
        shot = shot_for(plan.shots, year)
        return None if shot is None else {k: v for k, v in shot.items()
                                          if k not in NON_POSE_FIELDS}
    tl, out = plan.timeline, []
    shown = [c for c in tl.captions_in_range() if c.show]
    for cap, nxt in zip(shown, [*shown[1:], None], strict=True):
        if nxt is not None and (here := pose(cap.year)) is not None and here == pose(nxt.year):
            continue
        if nxt is not None and tl.transition_before(nxt.year) == CUT:  # a kép a feketéig tart
            continue
        until = tl.title_window(nxt)[0] if nxt is not None else tl.frame_end
        out.append((cap, tl.title_window(cap)[1], until))
    return out


def check_camera_departs(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k3 (#295): a látható cím után a kamera legfeljebb `plan_check.departure_max_s`-mal
    (alapból nem mér) indul tovább a következő beállítás felé (departure_spans); ha a következő
    címig el sem indul, az is hiba (review Codex 3, Google 2, Fowler 3). TikTok-k4 (#296): az
    indulás és az út csúcsa között sem áll meg ennél tovább (stall_before_peak)."""
    if (limit := pc_limit(cfg, "departure_max_s")) is None:
        return []
    out = []
    for cap, end, until in departure_spans(plan):
        wait = camera_departure_s(plan, end, until)
        if wait is None:
            out.append(f"{_clock(plan, end)} {cap.title}: a cím után a kamera a következő címig "
                       f"el sem indul (legfeljebb {limit:g} s; shot.hold_tail_s)")
        elif wait > limit + 1e-9:
            out.append(f"{_clock(plan, end)} {cap.title}: a cím után a kamera {wait:.2f} s-ig "
                       f"áll (legfeljebb {limit:g}; shot.hold_tail_s)")
        elif (stall := stall_before_peak(plan, end, until)) > limit + 1e-9:
            out.append(f"{_clock(plan, end)} {cap.title}: a cím után a kamera elindul, de az út "
                       f"csúcsa előtt {stall:.2f} s-ig megáll, aztán ránt (legfeljebb {limit:g}; "
                       f"shot.hold_until, hold_tail_s)")
    return out


VISIBLE_FLOW = 0.0006  # TikTok-k6 (#313): a kritikus kamerafigyelése (1 px eltolás a 270 px széles
# képen 0,25 s alatt ≈ 0,00062 képszélesség/kocka) – ennél lassabban a kép a nézőnek áll


def _prologue_still_tail(plan: Plan, threshold: float) -> int:
    """A prológus álló vége kockában (a leszállás simítása, PROLOGUE_SETTLE_S): a videóban
    közvetlenül a film első kockája előtt, a kép mozgása `threshold` alatt."""
    tl = plan.timeline
    if not tl.prologue_frames:
        return 0
    pro = screen_flow(plan, range(tl.last_frame - 1, tl.frame_end, -FLOW_STEP))
    return next((tl.last_frame - f for f in sorted(pro, reverse=True) if pro[f] >= threshold),
                tl.prologue_frames)


def still_spans(plan: Plan, threshold: float = DEPART_FLOW, prologue_tail: bool = False
                ) -> list[tuple[int, int, float]]:
    """A film álló kamerás szakaszai (első kocka, a szakasz utáni kocka, hossz s-ban): a kép mozgása
    (screen_flow, FLOW_STEP-enként) `threshold` alatt. A film elején álló szakaszhoz a videóban
    közvetlenül előtte álló kép is hozzájön: a visszatekerés végi szünet (rest_seconds), és
    `prologue_tail`-lel a prológus álló vége is (_prologue_still_tail).
    TikTok-k4 (#301): DEPART_FLOW-val (a kamera indulásának határa). TikTok-k6 (#313,
    kritika-tiktok-k5 P2-2: a kamera 15,0–20,75 s és 25,5–30,75 s között állt): VISIBLE_FLOW-val
    és a prológus végével – a nézőnek álló kép (review Fowler P2-1: egy függvény)."""
    tl = plan.timeline
    flow = screen_flow(plan, range(tl.frame_start, tl.frame_end - 1, FLOW_STEP))
    frames = sorted(flow)
    out = []
    for a, b in runs([flow[f] < threshold for f in frames]):
        start, stop = frames[a], frames[b - 1] + FLOW_STEP
        out.append((start, stop, (stop - start) / tl.fps))
    if out and out[0][0] == frames[0] and (rewind := _intro(plan).rewind):
        start, stop, secs = out[0]
        tail = _prologue_still_tail(plan, threshold) if prologue_tail else 0
        out[0] = (start, stop, secs + rest_seconds(rewind, tl.fps) + tail / tl.fps)
    return out


def visible_still_spans(plan: Plan, threshold: float = VISIBLE_FLOW
                        ) -> list[tuple[int, int, float]]:
    """A nézőnek álló kamerás szakaszok (still_spans a látható küszöbbel és a prológus álló
    végével; TikTok-k6, #313)."""
    return still_spans(plan, threshold, prologue_tail=True)


MAX_WAIT_MIN_SHARE = 0.5  # 2. review (FR2-3, GR2-4): a kért várakozás legalább ennyi része


def wait_lengths(plan: Plan) -> dict[float, float]:
    """Fejezetév → a `camera.max_wait_s` várakozásának tényleges hossza (s): a várakozás kezdete
    (with_holds `waits`) és a kamerapálya következő kulcsa közt (2. review, Fowler FR2-3: nem a
    következő fejezet érkezéséig – az 1974-es várakozás 2254 → 2446, a 2026-os cím 2368-kor jön)."""
    from ..camera_plan import chapter_arrivals, hold_keys, max_wait_s

    cam = plan.meta["camera"]
    if max_wait_s(cam) is None:
        return {}
    tl, waits = plan.timeline, set()
    keys = sorted(f for f, _ in hold_keys(cam, tl, plan.shots, plan.grid, waits=waits))
    starts = sorted(chapter_arrivals(tl, plan.shots).items())
    out = {}
    for w in sorted(waits):
        year = next((y for a, y in reversed(starts) if a < w), None)
        nxt = next((f for f in keys if f > w), None)
        if year is not None and nxt is not None:
            out[float(year)] = (nxt - w) / tl.fps
    return out


def check_max_wait_applied(plan: Plan) -> list[str]:
    """A `camera.max_wait_s` minden fejezetéve után a kamera tényleg korábban érkezik és vár
    (TikTok-k7 review, Google P3-2: ha az út a sebességkorláton jár, vagy a két beállítás
    összeolvad, a várakozás csendben elmaradt), legalább a kért idő MAX_WAIT_MIN_SHARE részéig
    (2. review, FR2-3, GR2-4: a sebességkorlát le is vághatja)."""
    cam = plan.meta["camera"]
    lengths, out = wait_lengths(plan), []
    for key, v in (cam.get("max_wait_s") or {}).items():
        if str(key).startswith("_"):
            continue
        got = lengths.get(float(key))
        if got is None:
            out.append(f"camera.max_wait_s {key}: a kamera nem vár (a(z) {key}-es fejezet utáni "
                       f"út a sebességkorláton jár, vagy a két beállítás összeolvad; kért {v:g} s)")
        elif got < MAX_WAIT_MIN_SHARE * v - 1e-9:
            out.append(f"camera.max_wait_s {key}: a kamera csak {got:.2f} s-ot vár (kért {v:g} s, "
                       f"legalább a {MAX_WAIT_MIN_SHARE:.0%}-a; a sebességkorlát levágta)")
    return out


def check_visible_still(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k6 (#313, #318): a `plan_check.visible_still_max_s` (alapból nem mér) bekapcsolja – a
    film egészén a nézőnek álló kamerás szakasz (visible_still_spans: a kép mozgása VISIBLE_FLOW
    alatt, a film elején a videóbeli állóképpel együtt) legfeljebb ennyi s. A címek alatti lassú
    közelítés vagy sodródás (`push`, `drift`) a TITLE_FLOW-n belül mozgásnak számít."""
    if (limit := pc_limit(cfg, "visible_still_max_s")) is None:
        return []
    threshold = VISIBLE_FLOW
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: a kamera a nézőnek {secs:.1f} s-ig áll (a "
            f"kép mozgása {threshold:g} képszélesség/kocka alatt; legfeljebb {limit:g} s; a "
            f"felvétel push / drift, hold_tail_s)"
            for a, b, secs in visible_still_spans(plan, threshold)
            if secs > limit + 1e-9]


@dataclass(frozen=True)
class SubjectFrame:
    """A tábor vagy a falu fejezetének egy mérése a címablak egy kockáján (settlement_framing):
    a téma vízszintes helye a képen (`x0`–`x1`; a falunál a kész házak súlypontja, x0 = x1), a falu
    kész házainak mediánja px-ben a teljes felbontáson és a házak közepeinek szélessége; ha a
    téma ezen a kockán nem mérhető, a `missing` mondja meg, miért (review Codex P2, Fowler P3-6:
    eddig a nem mérhető minta csendben kimaradt)."""
    kind: str  # castrum | village
    frame: int
    x0: float | None = None
    x1: float | None = None
    house_px: float | None = None
    width: float | None = None
    missing: str | None = None


def _title_samples(tl: Timeline, cap: Caption) -> list[int]:
    """A címablak eleje, közepe és vége, a film kockatartományára metszve (a közepe is)."""
    a, b = tl.title_window(cap)
    lo = min(max(round(a), tl.frame_start), tl.frame_end)
    hi = min(max(round(b) - 1, tl.frame_start), tl.frame_end)
    return sorted({lo, (lo + hi) // 2, hi})


def _castrum_frame(plan: Plan, e, f: int) -> SubjectFrame:
    g = plan.grid.sample
    if not e.paths:
        return SubjectFrame("castrum", f, missing="a tábornak nincs alaprajza")
    if (k := plan.track.get(f)) is None:
        return SubjectFrame("castrum", f, missing="nincs kamerapóz")
    pts = [(x, y, g(x, y)) for x, y in e.paths[0]]
    box = _screen_box(plan, k, pts)
    if box is None or len(box.pts) < len(pts):
        return SubjectFrame("castrum", f, missing="a tábor (egy része) a kamera mögött")
    return SubjectFrame("castrum", f, x0=box.x0, x1=box.x1)


def _village_frame(plan: Plan, houses, f: int) -> SubjectFrame:
    from ..geo import centroid

    g = plan.grid.sample
    if (k := plan.track.get(f)) is None:
        return SubjectFrame("village", f, missing="nincs kamerapóz")
    built = [h for h in houses if h.rise[1] <= f]
    if not built:
        return SubjectFrame("village", f, missing="a falunak még nincs kész háza")
    width_px, aspect = layout(plan.meta.get("format")).resolution[0], _aspect(plan)
    sizes, xs = [], []
    for h in built:
        corners = [(x, y, g(x, y)) for x, y in h.block.line]
        hb = _screen_box(plan, k, corners)
        c = centroid(h.block.line)
        cb = _screen_box(plan, k, [(c[0], c[1], g(*c))])
        # Codex re-review P2: a csonka (részben a kamera mögötti) ház nem mérhető – a vetíthető
        # csúcsainak doboza óriási „házat” adott
        if hb is None or len(hb.pts) < len(corners) or cb is None:
            return SubjectFrame("village", f, missing="a falu házai (egy része) a kamera mögött")
        sizes.append(max(hb.x1 - hb.x0, (hb.y1 - hb.y0) / aspect) * width_px)
        xs.append(cb.x0)
    mx = sum(xs) / len(xs)
    return SubjectFrame("village", f, x0=mx, x1=mx, house_px=statistics.median(sizes),
                        width=max(xs) - min(xs))


def settlement_framing(plan: Plan) -> list[SubjectFrame]:
    """A tábor és a falu fejezetének (castrum / village effekt a látható fejezetcím évén) mérései a
    címablak elején, közepén és végén (_title_samples): minden elvárt mintakockára egy
    SubjectFrame – a nem mérhető is (`missing`). A tábor helye a fala; a falué a kész házak
    közepeinek súlypontja (a falu a közeli képnél szélesebb a képnél)."""
    from ..roman import village_houses

    tl = plan.timeline
    caps = {c.year: c for c in tl.captions_in_range() if c.show}
    out: list[SubjectFrame] = []
    for e in tl.effects:
        if e.year not in caps or e.kind not in ("castrum", "village"):
            continue
        frames = _title_samples(tl, caps[e.year])
        if e.kind == "castrum":
            out += [_castrum_frame(plan, e, f) for f in frames]
        else:
            houses = village_houses(e, tl, plan.grid.sample, plan.meta["water_level"])
            out += [_village_frame(plan, houses, f) for f in frames]
    return out


def check_settlement_framing(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k6 (#313, kritika-tiktok-k5 P2-2: a római tábor a kép bal szélén, a sarka kilógott;
    az 1146-os falu házai 1080p-n 12–16 px; Szfv k16, #564, W10 óta alapból 25): a
    `plan_check.settlement_house_min_px` mellett – a tábor (a fala) és a falu (a kész házak
    súlypontja) a címablak elején, közepén és végén a kép belső 60%-án (INNER_60,
    vízszintesen), a falu kész házainak mediánja legalább ennyi px a teljes felbontású képen
    (settlement_framing); a nem mérhető minta (nincs kamerapóz, a téma a kamera mögött, a
    falunak még nincs kész háza) is hiba."""
    if (min_px := pc_limit(cfg, "settlement_house_min_px")) is None:
        return []
    lo, hi = INNER_60
    out = []
    for m in settlement_framing(plan):
        name = "a tábor" if m.kind == "castrum" else "a falu"
        if m.missing:
            out.append(f"{_clock(plan, m.frame)}: {name} nem mérhető ({m.missing})")
            continue
        if m.x0 < lo - 1e-9 or m.x1 > hi + 1e-9:
            out.append(f"{_clock(plan, m.frame)}: {name} a képen x {m.x0:.2f}–{m.x1:.2f} (a belső "
                       f"60%: {lo}–{hi}; shot lat/lon, heading)")
        if m.house_px is not None and m.house_px < min_px - 1e-9:
            out.append(f"{_clock(plan, m.frame)}: {name} házai {m.house_px:.0f} px-esek (medián, "
                       f"legalább {min_px:g}; shot.distance)")
    return out


def check_still_camera(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k4 (#301, kritika-tiktok-k3 P2-2: a kamera a nyitás után 6,8–16,5 s között
    egyáltalán nem mozdult, a film első 25 s-ából 18 s egy nézőpontból): a leghosszabb álló
    kamerás szakasz (still_spans) legfeljebb `plan_check.still_max_s` (alapból nem mér)."""
    if (limit := pc_limit(cfg, "still_max_s")) is None:
        return []
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: a kamera {secs:.1f} s-ig áll (legfeljebb "
            f"{limit:g} s; a felvételek push / drift értéke, a fejezetek távolsága)"
            for a, b, secs in still_spans(plan) if secs > limit + 1e-9]


def still_shot_spans(plan: Plan) -> list[tuple[int, int, float]]:
    """Székesfehérvár k5 (#479): az álló kamerás szakaszok (still_spans, DEPART_FLOW) a vágásoknál
    kettévágva (első kocka, a szakasz utáni kocka, hossz s-ban) – a vágás új képet ad, de a
    still_spans a vágásos filmben (ahol a kamera nem utazik) a vágásokon át egybefolyik."""
    tl = plan.timeline
    cuts = sorted(c.frame for c in tl.cuts)
    out = []
    for a, b, secs in still_spans(plan):
        edges = [a, *(c for c in cuts if a < c < b), b]
        # Codex k5 P3: a still_spans a film elején álló szakaszhoz a visszatekerés végi szünetet
        # is hozzáadja – ez a többlet az első (a vágás előtti) darabon marad
        extra = secs - (b - a) / tl.fps
        out += [(x, y, (y - x) / tl.fps + (extra if k == 0 else 0.0))
                for k, (x, y) in enumerate(zip(edges, edges[1:], strict=False))]
    return out


def check_still_shot(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Székesfehérvár k5 (#479, kritika-szekesfehervar-k4 P2-3: KERTVÁROSOK 21 s és 1945–60 15 s
    alig változó távoli kép): két vágás között a kamera legfeljebb `plan_check.still_shot_max_s`
    (alapból nem mér) ideig áll (still_shot_spans: a kép mozgása DEPART_FLOW alatt). A megálló
    mozgása a felvétel `drift` (körpálya, fok) és `push` (közelítés) értéke."""
    if (limit := pc_limit(cfg, "still_shot_max_s")) is None:
        return []
    return [f"{_clock(plan, a)}–{_clock(plan, b)}: a kép {secs:.1f} s-ig áll a két vágás között "
            f"(a mozgása {DEPART_FLOW:g} képszélesség/kocka alatt; legfeljebb {limit:g} s; a "
            f"felvétel drift / push értéke)"
            for a, b, secs in still_shot_spans(plan) if secs > limit + 1e-9]


def check_still_under_titles(plan: Plan) -> list[str]:
    """A kamera a látható cím végéig áll (kritika-k8: 1970-nél és 3:03-kor a cím alatt
    elindult; a `check_settled_at_titles` csak a cím elejét nézte)."""
    tl, out = plan.timeline, []
    for cap in tl.captions:
        shot = shot_for(plan.shots, cap.year)
        if not cap.show or shot is None or is_street_shot(shot):
            continue
        a, b = tl.title_window(cap)
        first = flow_grid(round(a), tl.frame_start)  # a közös mintavételi rácson
        flow = screen_flow(plan, range(first, round(b) - 1, FLOW_STEP))
        bad = {f: v for f, v in flow.items() if v > TITLE_FLOW}
        if bad:
            f = min(bad)
            out.append(f"{_clock(plan, f)} {cap.title}: a kamera a cím alatt mozog "
                       f"({max(bad.values()):.4f} képszélesség/kocka, legfeljebb {TITLE_FLOW})")
    return out


TALL_M = 20.0  # ennél magasabb épület csúcsa (templomtorony) „belóghat” a kép aljára
TOWER_BOTTOM = 0.80  # a csúcs a kép alsó 20%-ában látszik …
TOWER_NEAR = 0.75  # … a torony a célponttávolság ennyiszeresénél közelebb van …
TOWER_SHARE = 0.3  # … és ez a megállás ennyi részében fennáll: hiba


def tall_towers(buildings: list[dict]) -> list[tuple[dict, tuple, tuple]]:
    """(templom, a sisak csúcsa, a torony töve) a TALL_M-nél magasabb templomtornyokra: a
    Blenderrel közös recept (style.church_towers), a kéttornyos homlokzat mindkét tornyával
    (#428; Székesfehérvár k2 review P3: eddig csak az első, massing(b)[1])."""
    from ..style import church_towers

    out = []
    for b in buildings:
        if not is_church(b.get("kind", "yes"), b.get("name")):
            continue
        for t in church_towers(b):
            if t.spire_z - b["base_z"] < TALL_M:
                continue
            cx = sum(p[0] for p in t.base) / len(t.base)
            cy = sum(p[1] for p in t.base) / len(t.base)
            out.append((b, (cx, cy, t.spire_z), (cx, cy, b["base_z"])))
    return out


def check_tower_intrusion(plan: Plan) -> list[str]:
    """Közeli toronysisak nem lóg be alulról a képbe a megállások alatt (kritika-k8 P1-1:
    1:07–1:14 között egy sisak a kép alsó szélén): egy ≥ 20 m magas templomtorony csúcsa a
    kép alsó 20%-ában látszik, a töve a kép alatt van, és a kamerához közel áll."""
    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    talls = tall_towers(plan.buildings)
    for cap in tl.captions:
        if not cap.show:
            continue
        a, b_end = (round(v) for v in tl.caption_window(cap))
        frames = list(range(a, b_end, 3))
        told = set()  # a kéttornyos templom egyszer szerepel fejezetenként
        for b, top, foot in talls:
            if (b["year"] > tl.year_at(a) or b.get("gone_from", 1e9) <= tl.year_at(a)
                    or b["id"] in told):
                continue
            hits = 0
            for f in frames:
                k = plan.track.get(f)
                if k is None or math.dist(k.location, top) > TOWER_NEAR * math.dist(
                        k.location, k.target):
                    continue
                pt, pf = (project(k, p, lens_mm=lens, aspect=aspect) for p in (top, foot))
                if (pt is not None and 0 <= pt[0] <= 1 and TOWER_BOTTOM <= pt[1] <= 1
                        and (pf is None or pf[1] > 1)):
                    hits += 1
            if frames and hits / len(frames) >= TOWER_SHARE:
                told.add(b["id"])
                out.append(f"{_clock(plan, a)} {cap.title}: a(z) {b.get('name') or b['id']} "
                           f"tornya belóg a kép aljára (a fejezet {hits / len(frames):.0%}-ában)")
    return out


EMPTY_MAX_S = 2.0  # ennél hosszabb ideig nem lehet a képen se épület, se tábor/falu
EMPTY_STEP = 6


class Thing(NamedTuple):
    """Egy a képen látható „dolog” az üres-kép ellenőrzéshez."""

    x: float
    y: float
    z: float
    since: float  # ettől az évtől áll
    gone: float  # ettől az évtől nincs
    film_only: bool  # csak a film alatt (a prológusban a Blender elrejti)
    size: float  # jellemző mérete (m), a látható méret becsléséhez
    # a prológusban (visszatekerés) ettől az évtől áll, ha más, mint a filmben (k15 Codex #3: a
    # falu a filmben a fejezete előtt kezd nőni, roman.village_start; visszafelé az évétől)
    rewind_since: float | None = None


MIN_THING_SIZE = 0.004  # a dolog látszó mérete legalább ennyi képszélesség


def _visible_things(plan: Plan) -> list[Thing]:
    """A látható dolgok: a témák (`_subject_things`) és a lakott helyek földfoltja."""
    return _things(plan, ground=True)


def _subject_things(plan: Plan) -> list[Thing]:
    """A témák (házak, tábor, falu, a HÉV pályája) a földfoltok nélkül: a földfolt egymagában
    üres rét (konkurencia-k10 P2-8)."""
    return _things(plan, ground=False)


def _settler_things(plan: Plan) -> list[Thing]:
    """Székesfehérvár k2 (#420): a telepesek szekerei és sátrai (citylapse.settlers) a kinövésük
    kezdetétől a süllyedésük végéig – a tábor, mint a flotta sátrai. A méret a sor teljes
    hossza (a szekérsor együtt látszik, mint a falu), legalább a tárgy mérete. Csak a filmben: a
    tárgyak kulcsai filmkockák, a visszatekerésben nincsenek – kivéve a `closing` effekt `back`-es
    tárgyait (Szfv k13, #530: a zárás tábora)."""
    from ..geo import centroid

    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind != "settlers" or not e.items:
            continue
        mids = [centroid([tuple(p) for p in it["line"]]) for it in e.items]
        size = max(max((math.dist(a, b) for a in mids for b in mids), default=0.0),
                   *(max(it["width"], it["height"], math.dist(*it["line"])) for it in e.items))
        for it, (x, y) in zip(e.items, mids, strict=True):
            # Szfv k13 (#530): a `back`-kel a visszatekerés végén is áll (a zárás tábora)
            out.append(Thing(x, y, plan.grid.sample(x, y) + it["height"] / 2,
                             tl.year_at(it["rise"][0]), tl.year_at(it["sink"][1]),
                             not it.get("back"), size))
    return out


def _things(plan: Plan, ground: bool) -> list[Thing]:
    """A házak (az évüktől a pusztulásukig), és az előtörténet építményei (tábor, falu) a
    saját idejükben, év szerint rendezve; `ground`: a lakott hely földfoltja is."""
    things = []
    for b in plan.buildings:
        xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
        size = max(max(xs) - min(xs), max(ys) - min(ys), b["height"])
        things.append(Thing(sum(xs) / len(xs), sum(ys) / len(ys), b["base_z"] + b["height"] / 2,
                            b["year"], b.get("gone_from", 1e9), False, size))
    from ..geo import centroid
    from ..roman import (
        CASTRUM_GROUND_M,
        CASTRUM_GROUND_UNTIL,
        RUIN_FADE_YEARS,
        RUIN_UNTIL,
        SETTLEMENT_END,
        VILLAGE_END,
        VILLAGE_GROUND_EXTRA_M,
        VILLAGE_RUIN_FADE_YEARS,
        blob,
        castrum_ground_since,
        village_start,
    )

    for e in plan.timeline.effects:
        if e.kind in ("castrum", "village"):
            pts = e.paths[0] if e.paths else [(e.x, e.y)]
            # a roman.castrum_film_standing / village_level / ruin_alpha szerint (9. kör: a romok
            # 1690 után darabonként halványulnak el); a prológusban is az év szerint
            # a falu romjai az összeomlás után hamar eltűnnek (#92, roman.village_ruin_window)
            gone = (RUIN_UNTIL + RUIN_FADE_YEARS / 2 if e.kind == "castrum"
                    else VILLAGE_END + VILLAGE_RUIN_FADE_YEARS / 2)
            size = 60.0 if e.kind == "castrum" else max(e.radius, 40.0)
            # a falu a fejezete előtt kezd nőni (roman.village_start, #73)
            first = (plan.timeline.year_at(village_start(plan.timeline, e.year))
                     if e.kind == "village" else e.year)
            things += [Thing(x, y, plan.grid.sample(x, y) + 3, first, gone, False, size,
                             e.year if e.kind == "village" else None)
                       for x, y in pts]
            # a lakott hely földtalaja is látható (8. kör, a tulajdonos kérése; a Blenderben
            # effects.build_settlement_ground, ugyanazzal a foltal)
            center = centroid(e.paths[0]) if e.kind == "castrum" else (e.x, e.y)
            radius = CASTRUM_GROUND_M if e.kind == "castrum" else e.radius + VILLAGE_GROUND_EXTRA_M
            name = f"{'Castrum' if e.kind == 'castrum' else 'Village'}Ground"
            water = plan.meta["water_level"]
            rim = blob(center, radius, name,  # = effects.build_settlement_ground (GROUND_DRY_M)
                       ok=lambda x, y, w=water: plan.grid.sample(x, y) > w + 1.0)
            since = castrum_ground_since(e.year) if e.kind == "castrum" else e.year
            if ground:  # konkurencia-k10 P2-8: a földfolt egymagában üres rét, nem téma
                until = CASTRUM_GROUND_UNTIL if e.kind == "castrum" else SETTLEMENT_END
                things += [Thing(x, y, plan.grid.sample(x, y), since, until, False,
                                 radius) for x, y in [center, *rim[::4]]]
    things += _settler_things(plan)
    for e in plan.timeline.effects:  # Sydney k2 (#349): az első flotta útja, horgonyzása, tábora
        if e.kind == "fleet" and e.paths and e.legs:
            from ..fleet import (
                SHIP_M,
                camp_land_test,
                huts,
                point_at,
                polyline_lengths,
                tents,
            )
            line = [tuple(p) for p in e.paths[0]]
            cum, end = polyline_lengths(line), e.year + e.years
            water = plan.meta["water_level"]
            prev = 0.0
            for n, leg in enumerate(e.legs):  # a szakasz évében a vonala (a hajók rajta járnak)
                until = e.legs[n + 1]["year"] if n + 1 < len(e.legs) else end
                upto = cum[min(int(leg["upto"]), len(line) - 1)]
                steps = max(2, int((upto - prev) / 300))
                things += [Thing(*point_at(line, cum, prev + (upto - prev) * j / steps)[:2],
                                 water + SHIP_M[3] / 2, leg["year"], until, False,
                                 3 * SHIP_M[0]) for j in range(steps + 1)]
                prev = upto
            on_land = camp_land_test(e, plan.timeline.effects, plan.grid.sample, water)
            things += [Thing(t["x"], t["y"], plan.grid.sample(t["x"], t["y"]) + 3,
                             e.legs[-1]["year"], end, False, 40.0)
                       for t in tents(e, plan.timeline, on_land)[::3]]
            # Sydney k3 (#353): az első kunyhók a kinövésük évétől
            things += [Thing(t["x"], t["y"], plan.grid.sample(t["x"], t["y"]) + 3,
                             plan.timeline.year_at(t["rise"][0]), end, False, 40.0)
                       for t in huts(e, plan.timeline, on_land)[::3]]
    for e in plan.timeline.effects:  # Sydney k2 (#351): a híd íve, az operaház héjai
        if e.kind == "structure" and e.shape:
            from ..structures import pieces, standing_until
            for piece in pieces(e, plan.grid.sample, plan.meta["water_level"]):
                xs, ys = [v[0] for v in piece.verts], [v[1] for v in piece.verts]
                size = max(max(xs) - min(xs), max(ys) - min(ys), piece.top() - min(
                    v[2] for v in piece.verts))
                since = piece.grow[0] if piece.mode == "rise" else piece.grow[1]
                # #426: a palánk elkorhad, a bazilika tornya összeomlik (Piece.later)
                things.append(Thing(sum(xs) / len(xs), sum(ys) / len(ys), piece.top(), since,
                                    min(standing_until(piece), 1e9), False, size))
    for net in plan.data.get("networks", []):  # a végállomás és a pálya (a HÉV-fejezet témája)
        if net.get("lines"):
            line = train_line(net, plan.shots)
            things += [Thing(x, y, plan.grid.sample(x, y) + 3, net["year"], 1e9, False, 40.0)
                       for x, y in line[-1:] + line[-12::3]]
    return sorted(things, key=lambda t: t.since)


# a kép belső része (képarányban): a szélén ülő, elsodródó rom nem számít látszónak
# (konkurencia-k10 P2-8: 0:23,5–0:26,5 üres rét, a tábor romja a kép alján)
EMPTY_INNER_X, EMPTY_INNER_Y = (0.08, 0.92), (0.12, 0.88)


def check_empty_frames(plan: Plan) -> list[str]:
    """Nincs EMPTY_MAX_S-nél hosszabb szakasz, amikor a képen se ház, se tábor, se falu
    látszik – a nyitás és a zárás (prológus, epilógus) alatt sem (kritika-k8 P1-2: a film
    elején kb. 13 s üres zöld mező, az epilógus üres réten áll)."""
    tl, fr = plan.timeline, plan_frames(plan)  # #447
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    things = _subject_things(plan)
    empty_since, out = None, []
    for f in range(tl.frame_start, tl.last_frame + 1, EMPTY_STEP):
        k = plan.track.get(f)
        now = fr.year(f)
        seen = False
        prologue = f > tl.frame_end
        for x, y, z, since, gone, film_only, size, rewind_since in things:
            if since > now:
                break
            if gone <= now or (film_only and prologue):
                continue
            if prologue and rewind_since is not None and rewind_since > now:
                continue
            # elég nagy-e (a 5 km-re lévő, pixelnyi ház nem számít; Codex-pót #7)
            if size / max(math.dist(k.location, (x, y, z)), 1.0) * lens / 36.0 < MIN_THING_SIZE:
                continue
            p = fr.project_key(k, (x, y, z), lens_mm=lens, aspect=aspect)
            if p is not None and EMPTY_INNER_X[0] <= p[0] <= EMPTY_INNER_X[1] \
                    and EMPTY_INNER_Y[0] <= p[1] <= EMPTY_INNER_Y[1]:
                seen = True
                break
        if seen:
            if empty_since is not None and (f - empty_since) / tl.fps > EMPTY_MAX_S:
                out.append(f"{_clock(plan, empty_since)}–{_clock(plan, f)}: üres kép (se ház, se "
                           f"tábor/falu) {(f - empty_since) / tl.fps:.1f} s-ig")
            empty_since = None
        elif empty_since is None:
            empty_since = f
    if empty_since is not None and (tl.last_frame - empty_since) / tl.fps > EMPTY_MAX_S:
        out.append(f"{_clock(plan, empty_since)}–: üres kép a prológus/epilógus végén")
    return out


WIDE_MIN_SHARE = 0.98  # a nyitó (= záró) nagytotálban a város épületeinek legalább ennyi része
WIDE_MARGIN = 0.03  # … a kép szélétől ennyire


def check_wide_shot(plan: Plan) -> list[str]:
    """A nyitó (= záró) nagytotál az egész várost mutatja (8. kör, a tulajdonos: „nagyobb
    totálból induljunk, hogy tényleg egész Szentendre látszódjon”): a végén álló épületek
    legalább 98%-a a képen, a széltől beljebb."""
    tl = plan.timeline
    if not tl.prologue_frames:
        return []
    k = plan.track.get(tl.frame_end + 1)
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    pts = [(sum(p[0] for p in b["footprint"]) / len(b["footprint"]),
            sum(p[1] for p in b["footprint"]) / len(b["footprint"]), b["base_z"])
           for b in plan.buildings]
    m = WIDE_MARGIN
    inside = sum(1 for p in pts if (q := project(k, p, lens_mm=lens, aspect=aspect))
                 and m <= q[0] <= 1 - m and m <= q[1] <= 1 - m)
    share = inside / max(len(pts), 1)
    if share < WIDE_MIN_SHARE:
        return [f"a nagytotálban az épületek csak {share:.0%}-a látszik (legalább "
                f"{WIDE_MIN_SHARE:.0%})"]
    return []


# --- vágások (2026-11-09, decisions/2026-11-09-vagasos-szerkezet.md) ---
# vágás nélkül ennél nagyobb kockánkénti látszó elmozdulás (1/s) a póz ugrása: annak vágásnál
# kell lennie (a „kamera mozgása” határa MAX_REL_SPEED; a 3-szorosa már nem mozgás)
CUT_JUMP_REL = 3.0


def check_cuts(plan: Plan) -> list[str]:
    """Minden vágásnál teljes áttűnés van (elsötétülés és kivilágosodás, a fekete a kettő közt), az
    áttűnések nem érnek egymásba és a film elejébe, az előző kép címe az elsötétülés előtt eltűnik,
    és a póz csak vágásnál ugrik."""
    tl, out = plan.timeline, []
    fps, prev_end = tl.fps, tl.frame_start
    caps = tl.captions_in_range()
    for c in tl.cuts:
        lo, hi = c.zone(fps)
        out_f, _black, in_f = c.fade_frames(fps)
        if out_f < 1 or in_f < 1:
            out.append(f"{_clock(plan, c.frame)}: a vágásnál nincs teljes áttűnés "
                       f"(elsötétülés {c.fade_out_s:g} s, kivilágosodás {c.fade_in_s:g} s)")
        if lo < prev_end:
            out.append(f"{_clock(plan, c.frame)}: az áttűnés az előzőbe vagy a film elejébe ér")
        shown = [cap for cap in caps if cap.year < c.year and cap.show]
        if shown and (end := tl.title_window(shown[-1])[1]) > lo:
            out.append(f"{_clock(plan, c.frame)}: a(z) {shown[-1].title} cím az elsötétülés "
                       f"alatt is látszik ({(end - lo) / fps:.2f} s-ig): több idő kell a cím után")
        prev_end = hi
    limit = CUT_JUMP_REL * MAX_REL_SPEED * camera_pace(plan.meta.get("camera"))
    frames = sorted(plan.track)
    for a, b in zip(frames, frames[1:], strict=False):
        if not tl.crosses_cut(a, b) and tl.frame_start <= b <= tl.frame_end and \
                (v := apparent_speed(plan.track[a], plan.track[b], fps)) > limit:
            out.append(f"{_clock(plan, b)}: a póz vágás nélkül ugrik ({v:.2f} 1/s)")
    return out


def check_cut_shot_length(plan: Plan) -> list[str]:
    """A vágások közti kép (szakasz) legalább `camera.cuts.min_shot_s` (alapból 4 s) hosszú."""
    from ..config import min_shot_s

    tl, least = plan.timeline, min_shot_s(plan.meta.get("camera"))
    out = []
    for a, b in tl.segments():
        length = (min(b, tl.frame_end) - a + 1) / tl.fps
        if length < least:
            out.append(f"{_clock(plan, a)}: a kép {length:.1f} s (legalább {least:g})")
    return out


# --- Szfv k16 (#547): a saját renderelt záró visszatekerés ---
CLOSING_RATE_TOL = 0.1  # a záró visszatekerés év/s-a kockánként ennyi arányban térhet el
CLOSING_POSE_TOL_M = 1e-3  # a végi nyitópóz eltérése a film első kockájáétól (m)


def _closing_layers(tl: Timeline, f: int) -> list[str]:
    """A kockán látszó feliratrétegek nevei (fejezetcím, címke, fotókártya, banner)."""
    out = []
    if (cap := tl.caption_at_frame(f)) and cap[1] > 0:
        out.append(f"fejezetcím ({cap[0].title})")
    if labels := tl.visible_labels_at(f):
        out.append(f"címke ({labels[0].text})")
    if (shown := tl.caption_progress_at_frame(f)) and shown[0].photo:
        out.append("fotókártya")
    if tl.banner_at_frame(f):
        out.append("banner")
    return out


def _closing_burning(tl: Timeline, frames: list[float]) -> list[str]:
    """A kockák közül a tűz- vagy hadsereg-esemény ablakába (a kialvással) és az éjszakába esők."""
    from ..timeline import FIRE_OUT_S, night_factor

    windows = [(e.year, *tl.effect_frames(e)) for e in tl.effects if e.kind in ("fire", "army")]
    out = []
    for f in frames:
        hot = [year for year, a, b in windows if a <= f < b + FIRE_OUT_S * tl.fps]
        if hot:
            out.append(f"{f:g}: tűz ({hot[0]})")
        elif night_factor(tl, f) > 0:
            out.append(f"{f:g}: éjszaka")
    return out


def _closing_motion(plan: Plan, frames: list[int], *, skip_unmeasured: bool
                    ) -> tuple[dict[int, float], list[int]]:
    """(másodpercenként a képmozgás-becslés átlaga a szakasz elejétől, a mérhetetlen kockapárok
    első kockái) – azonos pózon 0 (screen_motion.frame_motion, a kocka évének felszínén)."""
    from ..screen_motion import frame_motion
    from .core import plan_surfaces

    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    values, lost = {}, []
    for i, (a, b) in enumerate(zip(frames, frames[1:], strict=False)):
        ka, kb = plan.track[a], plan.track[b]
        if ka.location == kb.location and ka.target == kb.target:
            values[i] = 0.0
            continue
        got = frame_motion(ka, kb, plan_surfaces(plan).surface(plan.timeline.year_at(a)),
                           lens_mm=lens, aspect=aspect)
        if got is None or not math.isfinite(got[1]):
            if not skip_unmeasured:
                lost.append(a)
            continue
        values[i] = got[1]
    return per_second(values, plan.timeline.fps, 0), lost


def check_closing_rewind(plan: Plan) -> list[str]:
    """Szfv k16 (#547, a k16-os próbarender P1-1: a záró visszatekerés a kész film kockáit
    játszotta vissza – a 2009-es kép vágásként ugrott, a feliratok, a tüzek és az éjszakák
    visszafelé újra felvillantak, a középkor rohant): ha a változat záró visszatekerést kér
    (`output.rewind_s` > 0), az saját renderelt szakasz (Timeline.closing_rewind_render_frames,
    `output.rewind_rendered`), `rewind_s` hosszú; a film utolsó (nagytotál) pózából ugrás nélkül
    indul, a képmozgása mérhető és másodpercenként legfeljebb a nyitó visszatekerés (prológus)
    csúcsa; az év a jelenből egyenletes év/s-mal (±CLOSING_RATE_TOL) fogy a kezdőévig; a végén
    legalább CLOSING_TAIL_S-ig a nyitókép áll (a kezdőév, a film első kockájának póza, a kinőtt
    záró tábor); közben nincs fejezetcím, címke, fotókártya, banner, tűz és éjszaka."""
    from ..settlers import item_level

    tl = plan.timeline
    rewind_s = float(_output(plan).get("rewind_s", 0.0) or 0.0)
    if rewind_s <= 0:
        return []
    order = list(tl.closing_rewind_render_frames())
    if not order:
        return [f"a záró visszatekerés ({rewind_s:g} s) a kész film kockáit játszaná vissza "
                "(vágás, feliratok, tüzek és éjszakák visszafelé): legyen saját renderelt "
                "szakasz – output.rewind_rendered: true (a prológus útjára képeződik le, timeline."
                "prologue_seconds kell)"]
    out = []
    if len(order) != round(rewind_s * tl.fps):
        out.append(f"a saját záró visszatekerés {len(order)} kocka, az output.rewind_s "
                   f"{round(rewind_s * tl.fps)} kockát kér (timeline.closing_rewind_seconds)")
    if missing := [f for f in [tl.frame_end, *order] if f not in plan.track]:
        return [*out, f"a záró visszatekerés kockáinak nincs kamerakulcsa: {missing[:5]} "
                      "(camera_plan.with_closing_keys)"]
    limit = CUT_JUMP_REL * MAX_REL_SPEED * camera_pace(plan.meta.get("camera"))
    seq = [tl.frame_end, *order]
    jumps = [(a, round(v, 3)) for a, b in zip(seq, seq[1:], strict=False)
             if not math.isfinite(v := apparent_speed(plan.track[a], plan.track[b], tl.fps))
             or v > limit]
    if jumps:
        out.append(f"a záró visszatekerés kamerája ugrik (látszó sebesség > {limit:.3f} 1/s): "
                   f"{jumps[:3]} – a film utolsó pózából folytonosan induljon")
    years = [tl.year_at(f) for f in order]
    first, last = tl.keys[-1][1], tl.keys[0][1]
    if abs(years[0] - first) > 1e-6 or abs(years[-1] - last) > 1e-6:
        out.append(f"a záró visszatekerés {years[0]:.2f}-től {years[-1]:.2f}-ig tart, nem a jelen "
                   f"évétől ({first:g}) a kezdőévig ({last:g})")
    if any(b > a + 1e-9 for a, b in zip(years, years[1:], strict=False)):
        out.append("a záró visszatekerés éve nem fogy monoton (közben előre is fut)")
    arrive = next((i for i, y in enumerate(years) if abs(y - last) < 1e-6), len(years))
    if arrive > 0:
        rate = (years[0] - years[arrive - 1 if arrive == len(years) else arrive]) * tl.fps \
            / max(arrive, 1)
        uneven = [(order[i], round((years[i] - years[i + 1]) * tl.fps, 2))
                  for i in range(min(arrive, len(years) - 1))
                  if abs((years[i] - years[i + 1]) * tl.fps - rate) > rate * CLOSING_RATE_TOL]
        if uneven:
            out.append(f"a záró visszatekerés év/s-a nem egyenletes (cél {rate:.2f} év/s, "
                       f"±{CLOSING_RATE_TOL:.0%}): {uneven[:3]}")
        record("closing_rewind", seconds=round(len(order) / tl.fps, 3),
               years_per_s=round(rate, 3), frames=len(order))
    else:
        out.append("a záró visszatekerés már a kezdőévvel indul (nincs visszafelé fogyó év)")
    tail = order[-max(2, round(CLOSING_TAIL_S * tl.fps)):]
    opening = plan.track[tl.frame_start]
    off = [f for f in tail if abs(tl.year_at(f) - last) > 1e-6
           or math.dist(plan.track[f].location, opening.location) > CLOSING_POSE_TOL_M
           or math.dist(plan.track[f].target, opening.target) > CLOSING_POSE_TOL_M]
    if off:
        out.append(f"a záró visszatekerés utolsó {len(tail) / tl.fps:.2f} s-ában nem a nyitókép "
                   f"áll (a kezdőév és a nyitópóz): {off[:3]}")
    camp = [it for e in tl.effects if e.kind == "settlers" and (e.params or {}).get("closing")
            for it in e.items or []]
    if camp and (down := [f for f in tail
                          if any(item_level(it, tl.frame_position(f)) < 0.99 for it in camp)]):
        out.append(f"a záró visszatekerés végén a záró tábor még nem áll: {down[:3]} "
                   "(settlers.closing_rise)")
    shown = [(f, layers) for f in order if (layers := _closing_layers(tl, f))]
    if shown:
        out.append(f"a záró visszatekerésben felirat látszik: {shown[:3]} "
                   "(Timeline.closing_overlay_off)")
    burning = _closing_burning(tl, [*order, *(tl.frame_position(f) for f in order)])
    if burning:
        out.append(f"a záró visszatekerésben tűz vagy éjszaka van: {burning[:3]}")
    opening_s, _ = _closing_motion(plan, tl.prologue_render_frames(), skip_unmeasured=True)
    closing_s, lost = _closing_motion(plan, order, skip_unmeasured=False)
    if lost:
        out.append(f"a záró visszatekerés képmozgása {len(lost)} kockapáron mérhetetlen (első: "
                   f"{lost[0]}): a magas nagytotálhoz camera.far_motion_m kell")
    peak = max(opening_s.values(), default=0.0)
    if fast := {s: round(v, 3) for s, v in closing_s.items() if v > peak + 1e-6}:
        out.append(f"a záró visszatekerés kamerája gyorsabb a nyitó visszatekerés csúcsánál "
                   f"({peak:.3f}): {dict(list(fast.items())[:3])} (s: becslés)")
    record("closing_rewind_motion", peak=round(max(closing_s.values(), default=0.0), 3),
           opening_peak=round(peak, 3))
    return out
