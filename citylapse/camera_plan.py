"""A kamerapálya megtervezése Blender nélkül: a fejezetek beállításaiból (shots) a
képkockánkénti kamerahely és célpont (CameraKey). A blender/scenekit/camera.py ezt kulcsolja
a kamerára, a tests/test_render_plan.py pedig render előtt ugyanezen a pályán ellenőrzi,
hogy nincs-e rántás, megtorpanás, ütközés (7. kör, a tulajdonos: „teszteket, amik
ellenőrzik, hogy a render előtt teljesül-e pár dolog … pl. kamera nem ugrik”)."""

import math
from collections.abc import Iterable  # futásidőben is: a Blender kiértékeli
from typing import TYPE_CHECKING

from .blender_contract import layout
from .camera import (
    ARRIVE_RATIO,
    ARRIVE_SETTLE_S,
    ARRIVE_V_LAND,
    CAMERA_HOLD_FRACTION,
    EASE_OUT_S,
    VIEWPOINT_RISE_M,
    WAIT_DRIFT_DEG_PER_FRAME,
    WAIT_DRIFT_MAX_DEG_PER_FRAME,
    WAIT_FLOW,
    CameraKey,
    Pose,
    Shot,
    chain_track,
    ease_arrivals,
    end_rise,
    is_fast,
    orbit,
    path_track,
    roof_heights,
    shot_pose,
    smooth_track,
    travel_frames,
    travel_pose,
    viewpoint_sequence,
    with_clearance,
    with_holds,
)
from .config import PACE_MAX  # noqa: F401 – a tempó határa (config._check_camera_pace)
from .photos import match_chains
from .screen_motion import FlowMeter, SurfaceCache, per_second
from .style import is_church
from .terrain import HeightGrid
from .timeline import CUT, Timeline, grow_start_year, upright

if TYPE_CHECKING:
    from collections.abc import Callable

    from .timeline import Caption

# a felvétel mezői, amelyek nem a kamera pózát írják le (kiemelés, rázoomolás, nézőpont)
NON_POSE_FIELDS = ("year", "overview", "from_x", "from_y", "focus_id", "focus_effect", "push",
                   "focus_kind", "focus_radius", "grow_here", "focus_x", "focus_y", "hold_until",
                   "drift", "desaturate_rest", "subject", "hold_tail_s", "focus_until",
                   "path", "move_after_title", "drift_split", "split_push")
WIDE_FIELDS = ("x", "y", "heading", "pitch", "distance", "lift")
MIN_TRAVEL_S = 3.2  # legalább ennyi idő jut az utazásra két beállítás között (kritika-2, k7)
# átlagos fordulás (vágás/ütem-kutatás: 6, csúcs 10); a `_cruise`-zal a csúcs ~7,3°/s, a bejárt
# pálya csúcsát a camera.PEAK_TURN_DEG_S korlátozza
MAX_TURN_DEG_S = 5.5
MIN_HOLD_FRACTION = 1.0  # a látható cím végéig áll a kamera (kritika-k8: a cím alatt indult el);
# az `auto_keys` mellett kötelező a `caption_seconds` (enélkül a cím a következő fejezetig tartana)
HOLD_TAIL_S = 0.5  # … és utána még ennyit (9. kör: a lassabb útnál a megállás pont a cím
# végéig tartott, és a simítás miatt a kamera már a cím utolsó kockáin megmozdult)
ARRIVE_LEAD_S = 1.75  # a kamera ennyivel a fejezetcím/esemény előtt megáll (kutatás: 1,5–2)
HOLD_DRIFT_DEG = 1.0  # megállás alatt lassú körpálya (CityEons C3), és enyhe közelítés:
HOLD_PUSH = 0.97
CLEARANCE_M = 40.0  # utazás közben a kamera legalább ennyivel a terep és a tetők fölött
ROOF_MARGIN = 1.3  # a tetőmagasság ráhagyása (a stílus szerinti magasítás)
CHURCH_MARGIN = 3.5  # templom: a torony (style.tower ~2,2×) és a hagymasisak is
END_RISE = 1.25  # a zárókép végére ennyiszer messzebb a célponttól
PROLOGUE_SETTLE_S = 1.0  # a prológus leszállása ennyivel a vége előtt megérkezik (simítás)
END_SETTLE_S = 1.5  # a nyitóállásba visszatérő kamera ennyivel a film vége előtt megáll
# a prológus (epilógus) elején a nagytotál még ennyit áll: a simítás (SMOOTH_SIGMA_S, ±3σ) a
# leszállás indulását különben a film utolsó kockáira húzta (Sydney k3: a zárókép a film végén
# már mozdult, 0,61 1/s³-es rántás a 2026-os cím után)
PROLOGUE_HOLD_S = 1.0


def _vec(d: dict) -> tuple[float, float, float]:
    return (d["x"], d["y"], d["z"])


def is_street_shot(shot: dict | None) -> bool:
    """Utcaszintű (illesztett fotós) felvétel: a kamera a fotó nézőpontjában áll (Fowler k19
    #12: a `"from_x" in shot` predikátum egy helyen)."""
    return shot is not None and "from_x" in shot


def arrival(timeline: Timeline, year: float, aerial: bool = True) -> int:
    """A kamera érkezési kockája: légi felvételnél ARRIVE_LEAD_S-sel a fejezet (és az
    esemény) kezdete előtt, hogy addigra megálljon (a tulajdonos: „valami történik, de a
    kamera nincs ott, még fordulgat”); az utcaszintű fotó a saját ütemezését tartja."""
    if (cut := timeline.cut_at(year)) is not None:  # vágás: a kép a fekete elején kezdődik
        return cut
    start = round(timeline.frame_at(year))
    return max(start - round(ARRIVE_LEAD_S * timeline.fps), timeline.frame_start) \
        if aerial else start


def chapter_arrivals(timeline: Timeline, shots: list[dict]) -> dict[int, float]:
    """Érkezési kocka → fejezetév, a felvétel fajtája szerinti érkezéssel (`arrival`: légi
    felvételnél előre, utcaszintűnél a fejezet kockáján). A megállás (`hold_keys`, a
    `max_wait` évtérképe) és az utak (`travel_spans`) közös forrása (TikTok-k7 review, Fowler
    P2-5: a kettő kétféleképp számolta, az utak az utcaszintű fejezetet nem találták)."""
    return {arrival(timeline, c.year, aerial=not is_street_shot(shot_for(shots, c.year))): c.year
            for c in timeline.captions}


def year_arrivals(timeline: Timeline, shots: list[dict]) -> dict[float, int]:
    """Fejezetév → érkezési kocka (chapter_arrivals fordítva): a fejezetévhez kötött
    kameraértékek (`camera.slow`, `push`, `drift`) is ebből (2. review, Fowler FR2-5)."""
    return {float(y): f for f, y in chapter_arrivals(timeline, shots).items()}


def year_arrival(at: dict[float, int], timeline: Timeline, year: float,
                 shot: dict | None) -> int:
    """Az év (fejezet vagy felvétel) érkezési kockája a year_arrivals térképből (`at`); ha nincs
    benne (fejezet nélküli felvétel, vagy két fejezet érkezése egy kockára esne), a felvétel
    fajtája szerinti érkezés (3. review, FR3-7: a megállás, a `hold_until`, a rejtett megállók és
    az utak pótléka egy forrásból; 4. review, FR4-6: a felvételé és a fejezeté egy függvény)."""
    return at.get(float(year), arrival(timeline, year, aerial=not is_street_shot(shot)))


def camera_poses(cfg: dict, timeline: Timeline, shots: list[dict],
                 grid: HeightGrid) -> list[tuple[int, Pose]]:
    """Kamerabeállítások képkockára: minden fejezet beállítása az évének képkockáján;
    az elején és a végén az első, illetve utolsó beállítás áll. Beállítások nélkül a
    régi, egyenes pálya a kezdő és záró állás között (`camera.start`/`end`/`target`)."""
    if not shots:
        tgt = _vec(cfg["target"])
        return [(timeline.frame_start, (_vec(cfg["start"]), tgt)),
                (timeline.frame_end, (_vec(cfg["end"]), tgt))]
    poses = {}
    for s in shots:
        fields = {k: v for k, v in s.items()
                  if k not in NON_POSE_FIELDS}
        viewpoint = (s["from_x"], s["from_y"]) if is_street_shot(s) else None
        shot = Shot(**fields, from_xy=viewpoint)
        arrive = arrival(timeline, s["year"], aerial=viewpoint is None)
        pose = shot_pose(shot, grid.sample(s["x"], s["y"]),
                         grid.sample(*viewpoint) if viewpoint else None)
        if viewpoint is None:
            poses[arrive] = pose
            continue
        # utcaszintű fotó: függőleges le- és felszállás, a fotó takarása alatt emelkedik
        cap = next(c for c in timeline.captions if c.year == s["year"])
        start, end = timeline.caption_window(cap)
        for frame, p in viewpoint_sequence(arrive=arrive, window=end - start, street=pose,
                                           rise_m=VIEWPOINT_RISE_M, fps=timeline.fps,
                                           **_chain_flags(timeline, s["year"])):
            poses[frame] = p
    last = max(poses)
    if (wide := cfg.get("wide")) is not None:
        # 6. kör (a tulajdonos): a film vége az egész várost mutatja; a prológus innen száll
        # le a kezdeti kis településre (a film első beállítására), az epilógus (a prológus
        # kockái oda-vissza) ezért nagytotálból indul, és oda ér vissza
        first = min(poses)
        wide_pose = shot_pose(Shot(**{k: v for k, v in wide.items() if k in WIDE_FIELDS}),
                              grid.sample(wide["x"], wide["y"]))
        # a nagytotál a prológus első kockáján (= az epilógus kezdő és záró állóképe) áll; a
        # film vége odautazik (review k6: a `settle`-re tett kulcs a TikTokon a film végére
        # leszállás közbeni pózt, a YouTube-on megállás nélküli záró fejezetet adott)
        poses[timeline.frame_end + 1] = wide_pose
        # … és ott meg is áll: a kész videóban az epilógus ezen a kockán kitart (7. kör,
        # tools/plan_check.py: menet közben ért be, és a megállás rántásnak látszott)
        poses[max(timeline.frame_end - round(END_SETTLE_S * timeline.fps), last + 1)] = wide_pose
        if timeline.prologue_frames:
            # a leszállás a prológus vége előtt megérkezik: a simítás (smooth_track) így a
            # prológus utolsó kockáján is a film első pózát adja, nincs ugrás a film elején
            settle = prologue_settle(timeline)
            poses[timeline.last_frame - settle] = poses[first]
            poses[timeline.last_frame] = poses[first]
            # k17 (#97, #108, a tulajdonos: „ahogy közelít a városra, mindig le van vágva a város
            # egy kis része”): a nagytotál kitart, amíg a visszatekert város még nagy
            # k18 (#112, a tulajdonos: „most 1971-ig nem indul meg a kamera … mehet a kamera
            # már hamarabb, csak lassan”): addig nem áll, hanem `prologue_drift` résznyit
            # lassan közelít a leszállás felé
            pad = timeline.frame_end + 1 + round(PROLOGUE_HOLD_S * timeline.fps)
            if fit := cfg.get("prologue_fit_keys"):
                # #420/#423 (`camera.prologue_fit`): a lebukás a visszatekert év álló házaira
                # illesztett pózokon át ér a nyitóképre (prologue_fit_keys), nem egyenesen
                if pad < timeline.last_frame - settle:
                    poses[pad] = wide_pose
                for key in fit:
                    frame = prologue_frame_at(timeline, key["year"])
                    if pad < frame < timeline.last_frame - settle:
                        poses[frame] = fit_pose(key, grid)
            elif (until := cfg.get("prologue_wide_until")) is not None:
                hold = prologue_frame_at(timeline, until)
                if timeline.frame_end + 1 < hold < timeline.last_frame - settle:
                    poses[hold] = travel_pose(wide_pose, poses[first],
                                              cfg.get("prologue_drift", 0.0))
                    if pad < hold:
                        poses[pad] = wide_pose
        return sorted(poses.items())
    if last < timeline.frame_end:
        # háromlépéses zárás (CityEons K1): a ma is álló épületek közelije után a kamera a
        # nyitó, széles beállításba tér vissza – a prológus (időhámozás) is innen indul, így a
        # nyitás és a zárás egy kameraállás (vágás/ütem-kutatás); ha nincs nyitó, emelkedik
        first = min(poses)
        settle = max(timeline.frame_end - round(END_SETTLE_S * timeline.fps), last + 1)
        if first < last:  # a zárókép előtt még megáll (a film nem érkezés közben ér véget)
            poses[settle] = poses[first]
        else:
            poses[timeline.frame_end] = end_rise(poses[last], END_RISE)
    return sorted(poses.items())


def prologue_settle(timeline: Timeline) -> int:
    """A prológus leszállása ennyi kockával a vége előtt ér a nyitóképre: PROLOGUE_SETTLE_S, de
    legalább a visszatekerés végi megállás (Szfv k13, #532/4: `timeline.prologue_hold_s` – az év
    és a kamera együtt áll), legfeljebb a prológus negyede."""
    return min(max(round(PROLOGUE_SETTLE_S * timeline.fps), timeline.prologue_hold_frames),
               timeline.prologue_frames // 4)


FIT_STEP_S = 0.5  # a prologue_fit_keys pózai ilyen sűrűn (a prológus idejében)
FIT_HOUSE_STEP = 3  # minden harmadik ház (a plan_check rewind_cut_share-je minden ötödiket nézi)
FIT_MIN_HOUSES = 90  # ennél kevesebb álló háznál nincs kötöttség (a plan_check 100-tól mér)
FIT_MARGIN = 0.03  # a házak a kép szélétől ennyire (képarányban) belül
FIT_CUT = 0.01  # legfeljebb ennyi ház eshet a kereten kívül (a plan_check határa 2%)
FIT_SMOOTH_S = 1.0  # a távolság (ln) simítása (Gauss σ, s); a simított görbe az igény fölött
FIT_TARGET_SMOOTH_S = 1.5  # a célpont simítása (Gauss σ, s): a nagytotáltól a nyitóképig
# Szfv k16 (#560/#564, owner-teszt: a nyitó visszatekerésben a város vetített burka a kép legalább
# 25%-a): a `camera.prologue_fill` (alapból PROLOGUE_FILL; false: a régi, csak vágásmentes
# illesztés) a távolság felső korlátja – a legnagyobb, amelyről az álló házak (a kép széléig vágott)
# konvex burka a kép ennyi részét kitölti; a felső burkoló simítása helyett gyors ereszkedés
# (FIT_FILL_SMOOTH_S), és a kevés házas évekre a nyitókép alá is (legfeljebb FIT_FILL_MIN_RATIO-ig)
PROLOGUE_FILL = 0.3
FIT_FILL_SMOOTH_S = 1.0
FIT_FILL_MIN_RATIO = 1.0


def fit_pose(key: dict, grid: HeightGrid) -> Pose:
    """A prologue_fit_keys egy elemének póza (a terep fölött a nyitókép `lift`-jével)."""
    return shot_pose(Shot(**{k: key[k] for k in WIDE_FIELDS}), grid.sample(key["x"], key["y"]))


def _blend(a: dict, b: dict, distance: float) -> tuple[float, float]:
    """(irány, dőlés) a nagytotál (`a`) és a nyitókép (`b`) közt a távolság logaritmusa szerint."""
    lo, hi = math.log(b["distance"]), math.log(a["distance"])
    t = 1.0 if hi <= lo else min(max((math.log(distance) - lo) / (hi - lo), 0.0), 1.0)
    turn = (a["heading"] - b["heading"] + 180.0) % 360.0 - 180.0
    return (b["heading"] + t * turn) % 360.0, b["pitch"] + t * (a["pitch"] - b["pitch"])


def prologue_fit_keys(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
                      houses: list[tuple[float, float, float, dict]], *, aspect: float
                      ) -> list[dict]:
    """#420/#423 (`camera.prologue_fit`, Székesfehérvár k2): a visszatekerés pózai
    FIT_STEP_S-enként a nagytotál és a nyitókép közt. A célpont a visszatekert évben álló házak
    (`houses`: x, y, z, a scene.json-sor; a timeline.upright szerint: a lebontott és leégett ház
    a pusztulása és az újjáépülése közt nem számít, review P3) középpontja, a távolság a
    legkisebb, amelyről legfeljebb FIT_CUT részük esik a kép FIT_MARGIN-es belsején kívül. A
    távolság a prológusban nem nő, és legfeljebb FIT_DESCENT-tel csökken; a célpont FIT_SHIFT-tel
    lép. A rögzített nyitóképre ereszkedő kamera alatt a 34 km-ről pixelnyi házak eltűntek (üres
    kép), a közelebbi nagytotálból a nyitókép a középkori város nyugati házait levágta."""
    from .screen_motion import project

    wide = cfg["wide"]
    first = next(s for s in sorted(shots, key=lambda s: s["year"]) if not is_street_shot(s))
    lens, lift = cfg["lens_mm"], first.get("lift", 15.0)
    frames = timeline.prologue_render_frames()
    if not frames:
        return []
    settle = prologue_settle(timeline)
    pad = timeline.frame_end + 1 + round(PROLOGUE_HOLD_S * timeline.fps)
    step = max(1, round(FIT_STEP_S * timeline.fps))
    pts = sorted(houses[::FIT_HOUSE_STEP], key=lambda h: grow_start_year(h[3]))

    def pose_for(x: float, y: float, d: float) -> dict:
        heading, pitch = _blend(wide, first, d)
        return {"x": x, "y": y, "distance": d, "heading": heading, "pitch": pitch, "lift": lift}

    def cut(key: dict, now: list) -> float:
        loc, tgt = fit_pose(key, grid)
        cam = CameraKey(0, loc, tgt)
        out = 0
        for x, y, z, _ in now:
            q = project(cam, (x, y, z), lens_mm=lens, aspect=aspect)
            if q is None or not (FIT_MARGIN <= q[0] <= 1 - FIT_MARGIN
                                 and FIT_MARGIN <= q[1] <= 1 - FIT_MARGIN):
                out += 1
        return out / len(now)

    def need(x: float, y: float, now: list) -> float:
        """A legkisebb távolság, amelyről a házak legfeljebb FIT_CUT része esik kívül."""
        lo, hi = math.log(first["distance"]), math.log(wide["distance"])
        if cut(pose_for(x, y, math.exp(lo)), now) <= FIT_CUT:
            return math.exp(lo)
        for _ in range(12):  # felezés a távolság logaritmusán
            mid = (lo + hi) / 2
            if cut(pose_for(x, y, math.exp(mid)), now) <= FIT_CUT:
                hi = mid
            else:
                lo = mid
        return math.exp(hi)

    fill = cfg.get("prologue_fill", PROLOGUE_FILL)

    def filled(key: dict, now: list) -> float:
        """Az álló házak vetített konvex burka (a képre vágva) a kép hányad részén."""
        from .plan_check.growth_checks import clip_to_viewport, convex_hull, polygon_area

        loc, tgt = fit_pose(key, grid)
        cam = CameraKey(0, loc, tgt)
        qs = [q for x, y, z, _ in now if (q := project(cam, (x, y, z), lens_mm=lens,
                                                       aspect=aspect)) is not None]
        hull = clip_to_viewport(convex_hull(qs)) if len(qs) >= 3 else []
        return abs(polygon_area(hull)) if len(hull) >= 3 else 0.0

    def fill_cap(x: float, y: float, now: list) -> float:
        """A legnagyobb távolság, amelyről a burok legalább `fill`-nyi (felezés, ln)."""
        lo = math.log(first["distance"] * FIT_FILL_MIN_RATIO)
        hi = math.log(wide["distance"])
        if filled(pose_for(x, y, math.exp(hi)), now) >= fill:
            return math.exp(hi)
        if filled(pose_for(x, y, math.exp(lo)), now) < fill:
            return math.exp(lo)
        for _ in range(12):
            mid = (lo + hi) / 2
            if filled(pose_for(x, y, math.exp(mid)), now) >= fill:
                lo = mid
            else:
                hi = mid
        return math.exp(lo)

    samples = []  # (év, az álló házak, a középpontjuk)
    caps = []  # fill: a távolság felső korlátja (ln), None: nincs
    for f in range(pad + step, timeline.last_frame - settle, step):
        year = timeline.year_at(f)
        now = [h for h in pts if upright(h[3], year)]
        if fill and len(now) >= 3:
            caps.append(now)
        else:
            caps.append(None)
        if len(now) * FIT_HOUSE_STEP < FIT_MIN_HOUSES:  # innen a nyitókép felé, kötöttség nélkül
            samples.append((year, [], (first["x"], first["y"])))
            continue
        samples.append((year, now, (sum(h[0] for h in now) / len(now),
                                    sum(h[1] for h in now) / len(now))))
    if not any(now for _, now, _ in samples):
        return []
    # a célpont simítva: elöl a nagytotálé, a végén (a hátralévő kockákon) a nyitóképé
    tail = 2 * round(FIT_TARGET_SMOOTH_S * timeline.fps / step)
    track = [(wide["x"], wide["y"]), *(c for _, _, c in samples),
             *[(first["x"], first["y"])] * tail]
    xs = _gauss([p[0] for p in track], FIT_TARGET_SMOOTH_S * timeline.fps / step)
    ys = _gauss([p[1] for p in track], FIT_TARGET_SMOOTH_S * timeline.fps / step)
    targets = list(zip(xs[1:1 + len(samples)], ys[1:1 + len(samples)], strict=True))
    # a távolság: az igény (a simított célponttal), a prológusban nem nő, simítva az igény fölött
    logs = [math.log(need(x, y, now)) if now else math.log(first["distance"])
            for (x, y), (_, now, _) in zip(targets, samples, strict=True)]
    for i in range(len(logs) - 2, -1, -1):
        logs[i] = max(logs[i], logs[i + 1])
    want = list(logs)
    curve = [math.log(wide["distance"])] + logs + [math.log(first["distance"])] * tail
    # felső burkoló (csúszó maximum ±2,5σ), majd Gauss: a simított görbe az igény fölött marad
    sigma = FIT_SMOOTH_S * timeline.fps / step
    r = max(1, round(2.5 * sigma))
    curve = _gauss([max(curve[max(i - r, 0):i + r + 1]) for i in range(len(curve))], sigma)
    curve[1:1 + len(want)] = [max(c, w) for c, w in zip(curve[1:1 + len(want)], want,
                                                         strict=True)]
    if fill:
        # a kitöltés korlátja a célponttal (a kevés házas évekre a házak közepe), majd a gyors
        # simítás: a görbe a korlát és a vágásmentes igény közül a kisebbet követi
        limit = []
        for i, now in enumerate(caps):
            if now is None:
                limit.append(None)
                continue
            x, y = targets[i]
            limit.append(math.log(fill_cap(x, y, now)))
        # a kitöltés korlátja (a kisebb távolság); a prológusban a távolság nem nő, a görbe
        # simítva (a sávra vetítés – alul az igény, felül a korlát – a kockánkénti törésekkel
        # gyorsulást és irányváltást adott, ezért nincs)
        tight = [min(c, lim) if lim is not None else c
                 for c, lim in zip(curve[1:1 + len(want)], limit, strict=True)]
        for i in range(1, len(tight)):
            tight[i] = min(tight[i], tight[i - 1])
        curve = _gauss([curve[0], *tight, *curve[1 + len(want):]],
                       FIT_FILL_SMOOTH_S * timeline.fps / step)
    return [{"year": round(year, 3),
             **{k: round(v, 2) for k, v in pose_for(x, y, math.exp(c)).items()}}
            for (year, _, _), (x, y), c in zip(samples, targets, curve[1:], strict=False)]


def _gauss(values: list[float], sigma: float) -> list[float]:
    """Gauss-simítás a végek ismétlésével (a két végpont így közel marad)."""
    r = max(1, round(3 * sigma))
    w = [math.exp(-0.5 * (i / sigma) ** 2) for i in range(-r, r + 1)]
    n = len(values)
    return [sum(wi * values[min(max(i + j - r, 0), n - 1)] for j, wi in enumerate(w)) / sum(w)
            for i in range(n)]


def prologue_frame_at(timeline: Timeline, year: float) -> int:
    """A prológus első kockája, ahol a visszafelé futó év `year` alá ér (vagy az utolsó)."""
    for f in timeline.prologue_render_frames():
        if timeline.year_at(f) <= year:
            return f
    return timeline.last_frame


def street_spans(timeline: Timeline, shots: list[dict]) -> list[tuple[int, int]]:
    """Az utcaszintű (illesztett fotós) felvételek képkocka-tartományai a leereszkedéstől
    a fotó eltűnéséig: itt a kamera szándékosan a terep közelében jár."""
    spans = []
    chains = match_chains(timeline)
    for s in sorted((sh for sh in shots if is_street_shot(sh)), key=lambda sh: sh["year"]):
        cap = next(c for c in timeline.captions if c.year == s["year"])
        start, end = timeline.caption_window(cap)
        seq = viewpoint_sequence(arrive=round(timeline.frame_at(s["year"])), window=end - start,
                                 street=((0.0, 0.0, 0.0), (0.0, 1.0, 0.0)), rise_m=1.0,
                                 fps=timeline.fps, **_chain_flags(timeline, s["year"]))
        span = (seq[0][0], seq[-1][0])
        # csak a láncolt pár (photos.match_chains) két felvétele közti átmenet utcaszintű
        if spans and spans[-1][2] in chains:
            spans[-1] = (spans[-1][0], span[1], s["year"])
        else:
            spans.append((*span, s["year"]))
    return [(a, b) for a, b, _ in spans]


def _chain_flags(timeline: Timeline, year: int) -> dict:
    """Láncolt utcaszintű fotóknál (photos.match_chains): az első után nincs emelkedés,
    a második előtt nincs leereszkedés."""
    chains = match_chains(timeline)
    years = [c.year for c in timeline.captions]
    prev = years[years.index(year) - 1] if year in years and years.index(year) > 0 else None
    return {"rise": year not in chains, "descend": prev not in chains}



def roof_envelope(buildings: list[dict]):
    """A tetők magassága (x, y) → z, a stílus szerinti magasítás és a tornyok ráhagyásával:
    a kamera ennek fölött jár (plan_track), és ezt ellenőrzi a plan_check is."""
    return roof_heights([{**b, "height": b["height"] * (
        CHURCH_MARGIN if is_church(b.get("kind", "yes"), b.get("name")) else ROOF_MARGIN)}
        for b in buildings])


def width_share(cfg: dict) -> float:
    """A kép vízszintes látószöge (tangense) a fekvő képéhez mérve: a Blender a hosszabb
    képoldalhoz illeszti az érzékelőt, így az álló (9:16) kép keskenyebb (0,5625)."""
    w, h = layout(cfg.get("format")).resolution
    return min(w / h, 1.0)



def min_travel_s(cfg: dict | None) -> float:
    """Az út legrövidebb ideje (MIN_TRAVEL_S) a tempóval (`camera.pace`) osztva: a gyorsabb
    tempón a rövid út is rövidebb (TikTok-k7, #324); a hosszú filmen (tempó 1) változatlan."""
    return MIN_TRAVEL_S / pace(cfg)


def max_wait_s(cfg: dict | None):
    """A kamera legfeljebb ennyit vár a fejezet utáni út végén, a következő beállításon
    (`camera.max_wait_s`: {fejezetév: s}; alapból nincs): az út ennyivel rövidebb, a kamera
    gyorsabban repül át – a sebességkorlátnál (travel_frames, a `camera.slow`-val) sosem
    gyorsabban (camera.with_holds `max_wait`). TikTok-k7 (#324, rendező 2026-11-05: „kitart, aztán
    gyorsan átrepül”); változatonkénti érték, a hosszú filmen nincs. A visszaadott függvény a
    fejezetévhez a várakozást adja; a nem fejezet (None: a prológus, a záró kihúzás) és a meg nem
    nevezett fejezet 0 (TikTok-k7 review, Google P3-1: a szám alakú érték minden pózváltásra
    hatott, ezért csak évenként adható)."""
    v = (cfg or {}).get("max_wait_s")
    if v is None:
        return None
    by_year = {float(y): float(s) for y, s in v.items() if not str(y).startswith("_")}
    return lambda year: by_year.get(year, 0.0) if year is not None else 0.0


def dive_ratio(cfg: dict | None) -> float | None:
    """A lebukás küszöbe (`camera.dive_ratio`; Sydney k2, #350): a két célponttávolság legalább
    ekkora aránya gyors út (`camera.is_fast`). Alapból nincs: a régebbi filmek (Szentendre)
    nagytotálról közelire menő útja a régi, mértani közepes sebességgel halad."""
    v = (cfg or {}).get("dive_ratio")
    return None if v is None else float(v)


def pace(cfg: dict | None) -> float:
    """A kamera tempója (`camera.pace`, alapból 1): az utak sebesség-, fordulás- és képmozgás-
    határának szorzója – a tervezés (`travel_frames`) és a render előtti ellenőrzés
    (plan_check: a kamera sebessége és fordulása, a kép mozgása képtérben) ugyanazzal. TikTok-k5
    (#306, a tulajdonos: „mozogjon bátran gyorsan a kamera”): a rövid változat 1,5 (a hosszú film
    templomszakaszának ×1,5-ös tempójához hasonlóan, k23 #232); a gyorsulás és a rántás határa
    nem változik, így a mozgás gyorsabb, de ugyanolyan sima."""
    return float((cfg or {}).get("pace", 1.0))


FINAL_MOTION_MAX = 10.0  # a kész fájl képmozgás-határa (tools/check_render.py MAX_MOTION)
# k23 (#232): a `camera.motion_limits` szakasz saját kész fájl-határa (`final`) legfeljebb a
# változat plafonja (`camera.final_motion_ceil`, alapból FINAL_MOTION_CEIL). A plafon változatonként
# a tulajdonos döntése, legfeljebb FINAL_MOTION_CEIL_MAX: a TikTokon 20 (TikTok-k7 #321, #324, a
# tulajdonos: „engedheted, hogy gyorsabb legyen a kameramozgás” – a közeli templomképről az
# árvízképre tartó út a 16-os határon a film 104 s-os keretébe nem fért), a hosszú filmen 18 (k26
# #326, a tulajdonos: „növelhetsz azon, h milyen sebességgel mozoghatunk a templomok felé, meg a
# templomok között”). TikTok-k7 review (Fowler P2-7, Google P3-7): a k7-ben a 20 globális volt, a
# hosszú film is felmehetett volna rá. k29 (rendező 2026-11-06, a TikTok megállás nélküli
# templompályájának próbaklipjén: „nekem oké a sebesség”): a plafon fölé csak a pályás szakasz
# mehet (`path: true`, egy `shot.path` csomópontjai között; a becslés ott 35–49), legfeljebb
# PATH_FINAL_MOTION_MAX (k29 review, Fowler P2-3: a 60-as globális plafon semmit nem fogott)
FINAL_MOTION_CEIL = 16.0
FINAL_MOTION_CEIL_MAX = 20.0
PATH_FINAL_MOTION_MAX = 60.0


def final_motion_ceil(camera: dict | None) -> float:
    """A változat kész fájl-képmozgás plafonja (`camera.final_motion_ceil`, alapból
    FINAL_MOTION_CEIL): a `camera.motion_limits` `final`-ja legfeljebb ennyi."""
    return float((camera or {}).get("final_motion_ceil", FINAL_MOTION_CEIL))
MAX_MOTION_EST = 8.5  # a videó kockakülönbségének becsült másodperces átlaga (YAVG); a kész
# fájlon a check_render határa 10 – a becslés szórása ±2, ezért a ráhagyás (8. kör); a render
# előtti ellenőrzés (plan_check) és a prepare lassítása (scene.slow_fast_travels) közös határa


def motion_limit_at(camera: dict, year: float, default: float = MAX_MOTION_EST) -> float:
    """A képmozgás-becslés határa az évben: a `camera.motion_limits` ({from_year, to_year,
    limit}) szakasza szerint, különben `default` (k20, #164, a tulajdonos döntése: a
    templomszakaszon „közelről, lazább határral”). A prepare lassítása (scene.slow_fast_travels)
    és a render előtti ellenőrzés (plan_check.check_motion_estimate) is ebből."""
    spec = motion_spec_at(camera, year)
    return default if spec is None else float(spec["limit"])


def final_motion_spans(camera: dict) -> list[tuple[float, float, float]]:
    """(első év, utolsó év, határ): a `camera.motion_limits` saját kész fájl-határú (`final`)
    szakaszai (k23, #232, a tulajdonos: a templomszakasz 1,5-szeres tempóban, lazább határral).
    A final_motion_at és a video_time.video_motion_windows is ebből."""
    return [(float(s["from_year"]), float(s["to_year"]), float(s["final"]))
            for s in camera.get("motion_limits", []) if "final" in s]


def final_motion_at(camera: dict, year: float) -> float:
    """A kész fájl képmozgás-határa az évben: a szakasz `final`-ja, különben FINAL_MOTION_MAX."""
    return next((f for a, b, f in final_motion_spans(camera) if a <= year <= b),
                FINAL_MOTION_MAX)


MAX_FLOW = 0.010  # a rácspontok elmozdulásának mediánja (képszélesség/kocka; ≈ 0,24/s)


def flow_limit_at(camera: dict, year: float) -> float:
    """A képtérbeli mozgás határa az évben (plan_check.check_screen_flow): MAX_FLOW · tempó ·
    `flow_factor_at`. A fék (scene.slow_fast_travels) is ezt tartja (Sydney k2: a mért
    arány szerint lazább fék az üres táj fölött a képet túl gyorsan húzta volna)."""
    return MAX_FLOW * pace(camera) * flow_factor_at(camera, year)


def flow_factor_at(camera: dict, year: float) -> float:
    """A képtérbeli mozgás határának szorzója az évben (a `camera.motion_limits` szakaszának
    `flow`-ja, alapból 1; k29, rendező 2026-11-06 a templompálya próbaklipjén: „nekem oké a
    sebesség”). A plan_check.check_screen_flow határa MAX_FLOW · tempó · ez."""
    spec = motion_spec_at(camera, year)
    return 1.0 if spec is None else float(spec.get("flow", 1.0))


def motion_spec_at(camera: dict, year: float) -> dict | None:
    """Az év `camera.motion_limits` szakasza ({from_year, to_year, limit, target?}), vagy None."""
    return next((spec for spec in camera.get("motion_limits", [])
                 if spec["from_year"] <= year <= spec["to_year"]), None)


def motion_seconds(tl, first: float, last: float) -> list[int]:
    """A plan_check másodperceinek kezdőkockái (a film elejétől), amelyekbe a `first`–`last`
    kockák belelógnak (Codex k20-2 #2)."""
    f0, fps = tl.frame_start, max(1, tl.fps)
    return [f0 + s * fps for s in range(math.floor((first - f0) / fps),
                                        math.floor((last - f0) / fps) + 1)]


def motion_limit_over(camera: dict, tl, first: float, last: float,
                      default: float = MAX_MOTION_EST) -> float:
    """A legszigorúbb határ a `first`–`last` kockák közt, a film elejétől számolt
    másodpercenként, mint a plan_check.check_motion_estimate (Codex k20 #6: az indulás évének
    határa a szakasz határán túl is érvényes volt, a prepare átengedte, amit az ellenőrzés
    elutasított)."""
    return min(motion_limit_at(camera, tl.year_at(f), default)
               for f in motion_seconds(tl, first, last))


def slowdowns(cfg: dict, timeline: Timeline, shots: list[dict],
              at: dict[float, int] | None = None) -> dict[int, float]:
    """Érkezési kocka → az onnan induló út lassítása (`camera.slow`: fejezetév → szorzó a
    `travel_frames` idejére; a jelenet előkészítése tölti ki a képmozgás becsléséből,
    `scene.slow_fast_travels`). Az érkezés a year_arrivals-ból (FR2-5); a nem fejezetévű kulcs
    a légi érkezéssel (a plan_check „nincs árva hivatkozás” jelzi). Az `at` a hívótól jöhet
    (#327)."""
    at = year_arrivals(timeline, shots) if at is None else at
    return {at.get(float(y), arrival(timeline, float(y))): float(f)
            for y, f in cfg.get("slow", {}).items() if not str(y).startswith("_")}


def _min_travel(cfg: dict, timeline: Timeline, poses: list[tuple[int, Pose]],
                shots: list[dict], at: dict[float, int] | None = None):
    """A `with_holds` `min_travel`-je: a sebességkorlát (travel_frames), a `camera.slow`
    lassításával (`at`: year_arrivals, ha a hívó már kiszámolta; #327)."""
    slow = slowdowns(cfg, timeline, shots, at)
    ordered = sorted(poses)
    # pózpár szerint (review k9: póz szerint a többször előforduló nagytotál lassítása más
    # indulásra is hatott)
    by_pair = {(p0, p1): slow[f0] for (f0, p0), (_f1, p1) in zip(ordered, ordered[1:],
                                                                   strict=False) if f0 in slow}

    def need(a: Pose, b: Pose, pair: tuple[Pose, Pose] | None = None) -> int:
        # k29: a pályás felvétel útja a pálya végéről (`a`) indul, a lassítás a felvétel
        # pózpárjáé (`pair`) – különben a `camera.slow` erre az útra nem hatott
        return round(by_pair.get(pair or (a, b), 1.0) * travel_frames(
            a, b, fps=timeline.fps, base_s=min_travel_s(cfg), max_deg_s=MAX_TURN_DEG_S,
            width_share=width_share(cfg), pace=pace(cfg), dive_ratio=dive_ratio(cfg)))
    return need


def _ahead(lead: float, arrive: int, window: tuple[float, float]) -> float:
    """Az érkezéstől a fejezet kezdetéig (legfeljebb `lead`; k14, #49: a film elején álló
    fejezethez nincs érkezés, ott 0)."""
    return min(lead, max(window[0] - arrive, 0.0))


def shot_for(shots: list[dict], year: float) -> dict | None:
    """A `year` fejezet felvétele (scene.json `shots`), vagy None (review Fowler 7: egy helyen)."""
    return next((s for s in shots if s["year"] == year), None)


def hold_tail_s(shot: dict | None) -> float:
    """A cím vége után ennyit áll még a kamera: a felvétel `hold_tail_s`-e (TikTok-k3, #295;
    negatív: a cím kiúszása alatt indul), alapból HOLD_TAIL_S (az alapérték csak itt)."""
    return HOLD_TAIL_S if not shot or shot.get("hold_tail_s") is None else shot["hold_tail_s"]


def _title_hold(lead: float, arrive: int, window: tuple[float, float], fps: int,
                shot: dict | None) -> float:
    """A megállás a látható cím végéig (MIN_HOLD_FRACTION) és még a felvétel hold_tail_s-éig,
    az érkezéstől számolva (a hold_keys és a travel_pads közös képlete; k14 Fowler #9)."""
    return (_ahead(lead, arrive, window) + MIN_HOLD_FRACTION * (window[1] - window[0])
            + hold_tail_s(shot) * fps)


def cut_holds(timeline: Timeline, shots: list[dict], at: dict[float, int] | None = None
              ) -> dict[int, int]:
    """A szakaszvégek (2026-11-09): a vágás ELŐTTI fejezet érkezési kockája (a kulcs: ez a
    fejezet a szakasz utolsó beállítása) → a vágás kockája (a következő szakasz eleje). A kamera
    a vágás előtti utolsó kockáig a fejezet felvételén marad (a megállás sodródásával), és a
    vágás kockáján a következő felvétel pózában áll (`arrival`). Vágás nélkül üres."""
    if not timeline.cuts:
        return {}
    at = year_arrivals(timeline, shots) if at is None else at
    caps = timeline.captions_in_range()
    out = {}
    for prev, cap in zip(caps, caps[1:], strict=False):
        if (cut := timeline.cut_at(cap.year)) is not None:
            out[year_arrival(at, timeline, prev.year, shot_for(shots, prev.year))] = cut
    return out


def _until_segment_end(ends: dict[int, int], hold):
    """A `with_holds` megállása (`hold_frames` vagy `min_hold`) a szakaszvégekkel (cut_holds):
    a szakasz utolsó beállítása a következő szakasz előtti kockáig tart, a többi a `hold`
    szerint (Fowler/Google P2-8: a két függvény egy helyen kapja a kivételt)."""
    if not ends:
        return hold

    def held(frame: int) -> int:
        return ends[frame] - 1 - frame if frame in ends else hold(frame)
    return held


def _cut_travel(need, poses: list[tuple[int, Pose]], cut_after: dict[int, int]):
    """A `with_holds` `min_travel`-je a szakaszvégekkel: a szakasz utolsó és a következő első
    pózpárja közt nincs út (1 kocka, a póz ugrik); a többi pár a meglévő sebességkorlátja."""
    if not cut_after:
        return need
    at = dict(poses)
    pairs = {(at[f0], at[c]) for f0, c in cut_after.items() if f0 in at and c in at}

    def travel(a: Pose, b: Pose, pair: tuple[Pose, Pose] | None = None) -> int:
        return 1 if (a, b) in pairs else need(a, b, pair)
    return travel


class HoldPolicy:
    """A megállások szabályai (Fowler k5 P2-3: a hold_keys négy closure-je egy helyen, a közös
    `windows`, `shot_at`, `years` adatokkal): `min_hold` (a látható cím végéig), `hold` (az
    előre érkezés + a fejezet idejének része), `still` (k5 #479: a `move_after_title` megálló a
    cím végéig áll), és a záró fejezet `close_hold_s`-e (k5 #482) a `closing` / `closing_min`
    párban – Codex k5 P2: a kitartás a `min_hold`-ban is ott van, így a with_holds az útért sem
    rövidítheti le."""

    def __init__(self, cfg: dict, timeline: Timeline, shots: list[dict],
                 years: dict[float, int]):
        self.timeline, self.fps = timeline, timeline.fps
        self.lead = round(ARRIVE_LEAD_S * timeline.fps)
        self.windows: dict[int, tuple[float, float]] = {}  # érkezési kocka → a fejezet ideje
        self.shot_at: dict[int, dict | None] = {}  # érkezési kocka → a felvétel (#295)
        for c in timeline.captions:
            arrive = year_arrival(years, timeline, c.year, shot_for(shots, c.year))  # #338
            self.windows[arrive] = timeline.caption_window(c)
            self.shot_at[arrive] = shot_for(shots, c.year)
        self.default = CAMERA_HOLD_FRACTION * (timeline.caption_seconds or 0) * timeline.fps
        self.shown = {year_arrival(years, timeline, c.year, shot_for(shots, c.year))
                      for c in timeline.captions if c.show}
        self.until = _hold_until(timeline, shots, years)
        self.close = close_hold(cfg, timeline, shots, years)

    def min_hold(self, frame: int) -> int:
        """A látható cím végéig (MIN_HOLD_FRACTION) + HOLD_TAIL_S, és a `hold_until` évéig."""
        stay = round(self.until[frame][1] - frame) if frame in self.until else 0
        if (w := self.windows.get(frame)) is None or frame not in self.shown:
            return stay
        return max(round(_title_hold(self.lead, frame, w, self.fps, self.shot_at[frame])), stay)

    def hold(self, frame: int) -> int:
        """Az előre érkezés ideje + a fejezet idejének egy része (legalább min_hold)."""
        if (w := self.windows.get(frame)) is None:
            return max(round(self.default), self.min_hold(frame))
        # a negatív `hold_tail_s` (#295) a fejezet idejéből is levesz: a cím kiúszása alatt indul
        return max(round(_ahead(self.lead, frame, w) + CAMERA_HOLD_FRACTION * (w[1] - w[0])
                         + min(hold_tail_s(self.shot_at[frame]), 0.0) * self.fps),
                   self.min_hold(frame))

    def _close(self, frame: int, got: int) -> int:
        close = self.close
        return max(got, close[1] - frame) if close and frame == close[0] else got

    def closing(self, frame: int) -> int:
        """A hold a záró fejezet `close_hold_s`-ével (k5 #482)."""
        return self._close(frame, self.hold(frame))

    def closing_min(self, frame: int) -> int:
        """A min_hold a záró fejezet `close_hold_s`-ével (Codex k5 P2: kötelező, nem csak
        kívánság)."""
        return self._close(frame, self.min_hold(frame))

    def still(self, frame: int) -> int:
        """k5 #479: a `move_after_title` megálló a cím végéig áll (kockában), különben 0."""
        shot = self.shot_at.get(frame)
        if not (shot and shot.get("move_after_title")) or (w := self.windows.get(frame)) is None:
            return 0
        return round(_title_hold(self.lead, frame, w, self.fps, shot))

    def check_still(self, poses: list[tuple[int, Pose]]) -> None:
        """Codex k6 P2: a `move_after_title` csak akkor hat, ha a feloldott pózsorban (a záró
        nagytotálokkal és az emelkedéssel, camera_poses) a felvétel után jön még egy, másik póz –
        különben a with_holds nem tart meg mozgást; ValueError a teendővel. A configban ez nem
        dönthető el (az utolsó feliratos felvétel után is jöhet záró póz)."""
        at = dict(poses)
        for frame, shot in self.shot_at.items():
            if not (shot and shot.get("move_after_title")) or frame not in at:
                continue
            if not any(f > frame and pose != at[frame] for f, pose in poses):
                raise ValueError(
                    f"a(z) {shot.get('year')}-es felvétel move_after_title-je hatástalan: utána "
                    "nincs másik beállítás (záró nagytotál sem) – vedd ki, vagy adj utána "
                    "felvételt")

    def check_close(self, poses: list[tuple[int, Pose]]) -> None:
        """Codex k5 P2: a `close_hold_s` kitartásának el kell férnie a következő beállítás (a
        nagytotál) előtt – különben a with_holds csendben rövidítené; ValueError a teendővel."""
        if not self.close:
            return
        arrive, end = self.close
        nxt = min((f for f, _ in poses if f > arrive), default=None)
        if nxt is not None and end >= nxt:
            raise ValueError(
                f"a camera.wide.close_hold_s kitartása a {end}. kockáig tartana, de a következő "
                f"beállítás a {nxt}. kockán jön: csökkentsd a close_hold_s-t, vagy növeld az "
                "utolsó fejezet dwell_seconds-ját")


def hold_keys(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
              holds: set[int] | None = None, waits: set[int] | None = None,
              at: dict[float, int] | None = None) -> list[tuple[int, Pose]]:
    """A beállítások a megállásokkal (`with_holds`), simítás előtt: minden beállításnál
    kitart, amíg a cím olvasható – a fejezet tényleges (dwell-lel nyújtott) idejének
    CAMERA_HOLD_FRACTION részéig; a fotók addigra eltűnnek. Az `at` (year_arrivals) a hívótól
    jön, ha már kiszámolta (k27, #327). A megállás szabályai: HoldPolicy."""
    # FR2-5, FR3-7: egy forrás (chapter_arrivals)
    years = year_arrivals(timeline, shots) if at is None else at
    policy = HoldPolicy(cfg, timeline, shots, years)
    # k29: a pályás felvétel érkezése nem közelít és nem sodródik (a pálya maga mozog; a
    # HOLD_PUSH kihúzott pózára érkezett az út, és onnan visszafordult a pálya elejére)
    pushes = {year_arrival(years, timeline, s["year"], s): 1.0 if "path" in s else s["push"]
              for s in shots if "push" in s or "path" in s}
    # k14 (#54): a templomfejezet tág nézete a megállás alatt látványosabban sodródik
    drifts = {year_arrival(years, timeline, s["year"], s): 0.0 if "path" in s else s["drift"]
              for s in shots if "drift" in s or "path" in s}
    # Szfv k12 (#527): tempóváltás a megállás felénél (with_holds `split`)
    splits = {year_arrival(years, timeline, s["year"], s): s["drift_split"]
              for s in shots if "drift_split" in s}
    # Szfv k14 (#535): a második fél közelít (with_holds `split_push`)
    zooms = {year_arrival(years, timeline, s["year"], s): s["split_push"]
             for s in shots if "split_push" in s}
    poses = camera_poses(cfg, timeline, shots, grid)
    policy.check_close(poses)
    policy.check_still(poses)
    wait = max_wait_s(cfg)
    chapters = {f: y for y, f in years.items()}  # = chapter_arrivals, a térképből (#339)
    # a szakasz (a vágások közti kép) utolsó beállítása a vágásig kitart (a saját sodródásával),
    # a vágáshoz nincs út: a szakaszhatár egyetlen helye a megállásokban
    ends = cut_holds(timeline, shots, years)
    return with_holds(poses, hold_frames=_until_segment_end(ends, policy.closing),
                      push=lambda f: pushes.get(f, HOLD_PUSH), still=policy.still,
                      drift_deg=lambda f: drifts.get(f, HOLD_DRIFT_DEG),
                      split=(lambda f: splits.get(f, 0.5)) if splits else None,
                      split_push=(lambda f: zooms.get(f, 1.0)) if zooms else None,
                      min_hold=_until_segment_end(ends, policy.closing_min),
                      min_travel=_cut_travel(_min_travel(cfg, timeline, poses, shots, years),
                                             poses, ends),
                      holds=holds, waits=waits,
                      max_wait=None if wait is None else
                      (lambda f: round(wait(chapters.get(f)) * timeline.fps)),
                      # a lencse csak a várakozáshoz kell (a várakozás nélküli konfigban nincs)
                      wait_drift=None if wait is None else
                      (lambda pose: wait_drift_deg(pose, grid, lens_mm=cfg["lens_mm"],
                                                   aspect=_layout_aspect(cfg))))


def close_hold(cfg: dict, timeline: Timeline, shots: list[dict],
               at: dict[float, int] | None = None) -> tuple[int, int] | None:
    """k5 #482 (kritika-szekesfehervar-k4 P3-3: a 2026-os év már a 34 km-es nagytotálon látszott):
    `camera.wide.close_hold_s`-nél az utolsó fejezet felvétele az évének kockája után még ennyi
    másodpercig kitart, és csak utána indul a nagytotál (a záró év a fejezet képén áll meg).
    (az utolsó fejezet érkezési kockája, a kitartás vége) vagy None (nincs ilyen kulcs)."""
    secs = (cfg.get("wide") or {}).get("close_hold_s")
    if secs is None or not timeline.captions:
        return None
    cap = max(timeline.captions, key=lambda c: c.year)
    at = year_arrivals(timeline, shots) if at is None else at
    arrive = year_arrival(at, timeline, cap.year, shot_for(shots, cap.year))
    return arrive, round(timeline.frame_at(cap.year) + secs * timeline.fps)


def _layout_aspect(cfg: dict) -> float:
    w, h = layout(cfg.get("format")).resolution
    return w / h


def wait_drift_deg(pose: Pose, grid: HeightGrid, *, lens_mm: float, aspect: float) -> float:
    """A `max_wait` várakozásának fordulása (fok/kocka) a beállítás körül: amennyitől a kép
    rácspontjainak mediánmozgása (screen_motion.frame_motion, a terepen) WAIT_FLOW – a
    lencséből, a távolságból és a dőlésből (TikTok-k7 review, Fowler P2-4: a 0,025°/kocka
    fps-függő, mért alap nélküli szám volt). Mérhetetlen képen WAIT_DRIFT_DEG_PER_FRAME; legfeljebb
    WAIT_DRIFT_MAX_DEG_PER_FRAME."""
    from .screen_motion import Surface, frame_motion

    surface = Surface(grid.sample, float(max(grid.z)), -1e9, {})
    got = frame_motion(CameraKey(0, *pose), CameraKey(1, *orbit(pose, 1.0)), surface,
                       lens_mm=lens_mm, aspect=aspect)
    if not got or got[0] <= 0:
        return WAIT_DRIFT_DEG_PER_FRAME
    return min(WAIT_FLOW / got[0], WAIT_DRIFT_MAX_DEG_PER_FRAME)


def _hold_until(timeline: Timeline, shots: list[dict], at: dict[float, int] | None = None
                ) -> dict[int, tuple[float, float]]:
    """Érkezési kocka → (`hold_until` év, kockája): eddig marad a kamera a felvételen (11. kör,
    a tulajdonos: a templomok cím és megállás nélkül, „suhanunk felettük” nőnek ki). Az `at`
    (year_arrivals) a hívótól jön, ha már kiszámolta (4. review, FR4-6)."""
    at = year_arrivals(timeline, shots) if at is None else at
    return {year_arrival(at, timeline, s["year"], s):
            (s["hold_until"], timeline.frame_at(s["hold_until"]))
            for s in shots if "hold_until" in s}


def lingering_arrivals(timeline: Timeline, shots: list[dict],
                       at: dict[float, int] | None = None) -> set[int]:
    """A rejtett (cím nélküli, `show: false`) légi felvételek érkezési kockái, ahol a kamera a
    `hold_until` évéig a felvételen marad (a templomok kinövése, tools/k19_church_tour.py):
    itt a célpont kitart, a kamera helye nem áll meg (camera.chain_track `linger`; k19, #156).
    Az `at` (year_arrivals) a hívótól jön, ha már kiszámolta (k27, #327)."""
    hidden = {c.year for c in timeline.captions if not c.show}
    at = year_arrivals(timeline, shots) if at is None else at
    return {year_arrival(at, timeline, s["year"], s) for s in shots
            if "hold_until" in s and s["year"] in hidden and not is_street_shot(s)}


def path_spans(timeline: Timeline, shots: list[dict], at: dict[float, int] | None = None
               ) -> list[tuple[int, int, dict]]:
    """k29 (#344): a megállás nélküli pályák (`shot.path`, camera.path_track): (érkezési kocka,
    az utolsó csomópont kockája, a felvétel). A pálya az érkezéstől a `hold_until` (az utolsó
    csomópont) évéig tart, onnan indul a következő út."""
    at = year_arrivals(timeline, shots) if at is None else at
    return [(year_arrival(at, timeline, s["year"], s),
             round(timeline.frame_at(s["path"]["knots"][-1]["year"])), s)
            for s in shots if "path" in s and not is_street_shot(s)]


def _path_poses(shot: dict, frames, timeline: Timeline, grid: HeightGrid) -> dict[int, Pose]:
    return path_track(shot["path"], frames, timeline.frame_at, grid.sample)


def path_end_poses(timeline: Timeline, shots: list[dict], grid: HeightGrid,
                   at: dict[float, int] | None = None) -> dict[int, Pose]:
    """Érkezési kocka → a pályás felvétel utolsó póza: innen indul a következő út (k29, #344;
    a `travel_pads` és a `travel_spans` közös forrása, Fowler k29 P2-1)."""
    return {a: _path_poses(s, [e], timeline, grid)[e]
            for a, e, s in path_spans(timeline, shots, at)}


def _same_pose(a: Pose, b: Pose, tol: float = 1e-3) -> bool:
    return all(math.dist(p, q) <= tol for p, q in zip(a, b, strict=True))


def _with_path_keys(keys: list[tuple[int, Pose]], holds: set[int],
                    spans: list[tuple[int, int, dict]], timeline: Timeline, grid: HeightGrid,
                    arrivals: Iterable[int] = ()) -> tuple[list[tuple[int, Pose]], set[int]]:
    """A pályás felvételek kulcsai: a megállás (a felvétel pózának ismétlése a kitartás végéig)
    helyett a pálya utolsó póza az utolsó csomópont kockáján – innen indul a következő út; a
    `holds` (a megállások mozgásának kezdőkulcs-indexei) az új listára."""
    if not spans:
        return keys, holds
    hold_frames = {keys[i][0] for i in holds}
    for arrive, end, shot in spans:
        idx = next((i for i, (f, _p) in enumerate(keys) if f == arrive), None)
        if idx is None:
            continue
        start = keys[idx][1]
        # a megállás kulcsai: a pálya alatt, és a kitartás vége (a felvétel célpontját nézi; a
        # `with_holds` közelítése és sodródása a célpontot nem mozdítja)
        # a következő felvétel érkezésétől már annak kulcsai jönnek, akkor is, ha ugyanazt a
        # célpontot nézi (Codex k29-1)
        nxt = min((f for f in arrivals if f > arrive), default=math.inf)
        j, last = idx + 1, arrive
        while j < len(keys) and keys[j][0] < nxt and (keys[j][0] <= end
                                                       or keys[j][1][1] == start[1]):
            last, j = keys[j][0], j + 1
        ends = _path_poses(shot, [arrive, end - 1, end], timeline, grid)
        end_pose = ends[end]
        new = [(end, end_pose)] + ([(last, end_pose)] if last > end else [])
        if _same_pose(ends[end - 1], end_pose) and end - 1 > arrive:
            # a pálya a végén áll: megállás (két azonos póz), a következő út nyugalomból indul,
            # a lánc nem fut át rajta (k29: a felülírt pályakockák végén a kép mozgása rántott)
            new.insert(0, (end - 1, end_pose))
        # az érkezés a pálya első pózára (a nézési ablak már a templomot nézheti; k29: a
        # felvétel saját célpontjáról az első pályakockán ugrott a kép)
        keys = keys[:idx] + [(arrive, ends[arrive])] + new + keys[j:]
    holds = {i for i, (f, _p) in enumerate(keys) if f in hold_frames}
    return keys, holds


def _with_paths(track: list[CameraKey], spans: list[tuple[int, int, dict]],
                timeline: Timeline, grid: HeightGrid) -> list[CameraKey]:
    """A pályás felvételek kockái (érkezés … utolsó csomópont) a pálya pózaival."""
    for arrive, end, shot in spans:
        frames = [k.frame for k in track if arrive <= k.frame <= end]
        poses = _path_poses(shot, frames, timeline, grid)
        track = [CameraKey(k.frame, *poses[k.frame]) if k.frame in poses else k for k in track]
    return track


def travel_spans(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid
                 ) -> list[tuple[int, int, int, int]]:
    """A fejezetek utáni utak: (fejezetév, indulás, érkezés, a lassítás nélküli
    `travel_frames`). A lassítás (`camera.slow`) ehhez mért szorzó."""
    return [leg[:4] for leg in _travel_legs(cfg, timeline, shots, grid)]


def fast_travel_spans(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid
                      ) -> list[tuple[int, int]]:
    """(indulás, érkezés): a gyors utak (`camera.is_fast`: felemelkedő út, lebukás a
    nagytotálból vagy kiemelkedés oda; Sydney k2, #350). Ezeken a `camera.fast_motion`
    képmozgás-határa érvényes (`fast_motion`), ha a konfig megadja."""
    return [(d, a) for _y, d, a in fast_travel_legs(cfg, timeline, shots, grid)]


def fast_travel_legs(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid
                     ) -> list[tuple[float, int, int]]:
    """(fejezetév, indulás, érkezés) a gyors utakra (`fast_travel_spans`); az év a
    `camera.slow` és a `fast_motion.measured` kulcsa."""
    if fast_motion(cfg) is None:
        return []
    return [(y, d, a) for y, d, a, _b, p0, p1 in _travel_legs(cfg, timeline, shots, grid)
            if is_fast(p0[1], p1[1], math.dist(*p0), math.dist(*p1), dive_ratio(cfg))]


def fast_motion(camera: dict | None) -> dict | None:
    """A gyors utak képmozgás-határa (`camera.fast_motion`: {limit, target, final}; Sydney k2,
    #350, rendező 2026-11-08: „lazább fék a lebukásokon és felemelkedéseken, próbaklippel”):
    a nagyváros nagytotáljából lebukó út zoomja a sűrű tetők fölött a kisvárosra hangolt
    határral (MAX_MOTION_EST) utanként 4–9-szeresére lassult (27 perces film)."""
    return (camera or {}).get("fast_motion")


def measured_scale(camera: dict | None, year: float) -> float:
    """A gyors út mért valódi/becsült képmozgás-aránya (`camera.fast_motion.measured`:
    fejezetév → arány, a kritikus-render mérése, tools/cloud_critic_frames.py; Sydney k2): a
    becslő a táj és a város kontrasztját nem látja – az 1788-as üres bozót fölött a valódi
    mozgás a becsült 0,3-szorosa, a sűrű város fölött 0,7–1,3-szorosa. A fék és a plan_check a
    határt ezzel osztja; a kész fájl ellenőrzése (check_render) a valódit méri. Alapból 1."""
    measured = (fast_motion(camera) or {}).get("measured", {})
    return float(measured.get(year_key(year), measured.get(str(year), 1.0)))


def has_measured(camera: dict | None, year: float) -> bool:
    measured = (fast_motion(camera) or {}).get("measured", {})
    return year_key(year) in measured or str(year) in measured


def year_key(year: float) -> str:
    """A fejezetév kanonikus kulcsa (1788 → „1788”, 1788.12 → „1788.12”; Fowler k2 #8: a
    `str(1788.0)` „1788.0” lett volna)."""
    return f"{float(year):g}"


def fast_flow(camera: dict | None) -> float:
    """A gyors utak képtérbeli határának szorzója (`camera.fast_motion.flow`, alapból 1; Sydney
    k2): a 10–40 km-es felemelkedő utak a kisvárosi, tetők fölötti átlendülésre hangolt
    MAX_FLOW-val 40–50 s-ig tartottak. A plan_check (check_screen_flow) és a fék ugyanezt
    használja a `camera.fast_spans` kockáin."""
    return float((fast_motion(camera) or {}).get("flow", 1.0))


def span_scale(camera: dict | None, frame: float) -> float:
    """A `frame`-et tartalmazó gyors út mért aránya (`measured_scale`) a jelenet
    `camera.fast_spans` / `camera.fast_scales` listáiból; ha nincs, 1."""
    camera = camera or {}
    for (a, b), k in zip(camera.get("fast_spans", []), camera.get("fast_scales", []),
                         strict=False):
        if a <= frame <= b:
            return float(k)
    return 1.0


def in_spans(spans, frame: float) -> bool:
    return any(a <= frame <= b for a, b in spans)


def prologue_dive_span(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid
                       ) -> tuple[int, int] | None:
    """A prológus leszállása (indulás, érkezés kockája), ha a nagytotálból a film első
    beállítására lebukás (`is_fast`, `dive_ratio`; Sydney k3): az indulás a nagytotál utolsó
    kulcsa (PROLOGUE_HOLD_S után), az érkezés a film első pózáé. A prepare `camera.prologue_fast`
    néven tárolja; a plan_check képtérbeli határa és a kész fájl ellenőrzése (video_time) ezen a
    gyors utak szorzóját adja. Fowler k3 #1–#2: előtte a plan_check a teljes prológusra, a
    nagytotál tartására is, a legkorábbi fejezet `distance` mezőjéből döntött."""
    if fast_motion(cfg) is None or not timeline.prologue_frames or not cfg.get("wide"):
        return None
    pro = [(f, p) for f, p in camera_poses(cfg, timeline, shots, grid) if f > timeline.frame_end]
    if len(pro) < 2:
        return None
    wide, first = pro[0][1], pro[-1][1]
    if not is_fast(wide[1], first[1], math.dist(*wide), math.dist(*first), dive_ratio(cfg)):
        return None
    return (max(f for f, p in pro if p == wide), min(f for f, p in pro if p == first))


def _travel_legs(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid):
    """(fejezetév, indulás, érkezés, alap, induló póz, érkező póz) – a travel_spans és a
    fast_travel_spans közös forrása."""
    poses = camera_poses(cfg, timeline, shots, grid)
    waits: set[int] = set()
    keys = hold_keys(cfg, timeline, shots, grid, waits=waits)
    years = chapter_arrivals(timeline, shots)
    ends = path_end_poses(timeline, shots, grid)  # a pályás felvétel útja a pálya végéről
    out = []
    for (f0, own), (f1, p1) in zip(poses, poses[1:], strict=False):
        p0 = ends.get(f0, own)
        if f0 not in years or p0 == p1 or f1 > timeline.frame_end \
                or timeline.crosses_cut(f0, f1):
            continue  # a szakaszhatáron (vágás) nincs út
        # #324 (`camera.max_wait_s`): a kamera korábban érkezik, és a beállításon vár – az út
        # vége a várakozás kezdete
        depart = max((k for k, _p in keys if k < f1 and k not in waits), default=f0)
        f1 = min((k for k in waits if depart < k < f1), default=f1)
        base = travel_frames(p0, p1, fps=timeline.fps, base_s=min_travel_s(cfg),
                             max_deg_s=MAX_TURN_DEG_S, width_share=width_share(cfg),
                             pace=pace(cfg), dive_ratio=dive_ratio(cfg))
        out.append((years[f0], depart, f1, base, p0, p1))
    return out


def raw_track(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
              arrive_ratio: dict[int, tuple[float, float]] | None = None) -> list[CameraKey]:
    """A kamerapálya simítás és biztonsági magasság előtt (a `plan_track` alapja; a
    plan_check.motion_reversals ebből látja, hol áll meg a kamera ténylegesen): megállás a
    beállításoknál (`hold_keys`), lassuló érkezés, és a megállástól megállásig tartó folytonos
    pálya (camera.chain_track); az `arrive_ratio` (érkezési kocka → (arány, megállási
    sebesség)) a lassuló érkezések szigorítása (`plan_tracks`)."""
    return _raw_track(cfg, timeline, shots, grid, arrive_ratio)[0]


def _raw_track(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
               arrive_ratio: dict[int, tuple[float, float]] | None = None,
               late_arrivals: set[int] = frozenset()
               ) -> tuple[list[CameraKey], dict[int, tuple[int, int]]]:
    """A `raw_track` és a lassuló érkezések: az eredeti érkezési kocka → (a lassuló érkezés
    kockája, az út indulásának kockája). Az `arrive_ratio` és a `late_arrivals` (később, a
    fejezetcím előtt ARRIVE_LEAD_S-sel érkezik) kulcsa az eredeti érkezési kocka."""
    frames = range(timeline.frame_start, timeline.last_frame + 1)  # a prológus: zárókép
    fps = timeline.fps
    # k19 (#152, konkurencia-k18 P2-2): lassuló érkezés a megállásokhoz, a fejezetcím előtti
    # állás (ARRIVE_LEAD_S) idejéből
    holds: set[int] = set()  # a megállás mozgásának kezdőkulcsai (Codex k19-3 #2)
    at = year_arrivals(timeline, shots)  # k27 (#327): egyszer, tovább adva
    keys = hold_keys(cfg, timeline, shots, grid, holds, at=at)
    spans = path_spans(timeline, shots, at)
    keys, holds = _with_path_keys(keys, holds, spans, timeline, grid, at.values())
    streets = street_spans(timeline, shots)
    # a szakasz (a vágás utáni kép) eleje nem érkezés (a fekete elején már a pózában áll):
    # nincs lassuló érkezés
    shot_starts = [(a, a) for a, _b in timeline.segments()[1:]]
    poses, ease = ease_arrivals(keys, settle=round(ARRIVE_SETTLE_S * fps),
                                tail=round(EASE_OUT_S * fps), exempt=streets + shot_starts,
                                late={f: round(ARRIVE_LEAD_S * fps) for f in late_arrivals})
    eased = {f: poses[i][0] for i, (f, _p) in enumerate(keys) if poses[i][0] in ease}
    # k19 (#156, arXiv-k19 P1-2): a rejtett megállók érkezése (az `ease_arrivals` a kulcsok
    # sorrendjét megtartja, csak a kockájukat tolja)
    lingering = lingering_arrivals(timeline, shots, at)
    linger = {poses[i][0] for i, (f, _p) in enumerate(keys) if f in lingering}
    # a prológus (a film vége után: a nagytotál kitartása és a leszállás, a videóban
    # visszafelé, a visszatekerés alatt) a régi, kulcsról kulcsra menő pályán marad: a
    # leszállásnál a város a képen marad (check_rewind_keeps_the_city), és ott nincs sodródás
    prologue = [(timeline.frame_end + 1, timeline.last_frame)] if timeline.prologue_frames else []
    track = segmented(lambda p, fr: chain_track(
        p, fr, ease=ease, linger_frames=linger, exempt=streets + prologue,
        hold_frames={poses[i][0] for i in holds},
        arrive_ratio={eased[f]: r for f, r in (arrive_ratio or {}).items() if f in eased},
        dive_ratio=dive_ratio(cfg), eased_ramp_s=float(cfg.get("eased_ramp_s", 0.0))),
        poses, frames, timeline)
    track = _with_paths(track, spans, timeline, grid)
    # az érkezés → az út indulása (az előző kulcs): a lassuló érkezések útjai
    starts = {f1: f0 for (f0, _a), (f1, _b) in zip(poses, poses[1:], strict=False) if f1 in ease}
    return track, {f: (e, starts[e]) for f, e in eased.items()}


def segmented(build: "Callable[[list[tuple[int, Pose]], list[int]], list[CameraKey]]",
              poses: list[tuple[int, Pose]], frames: Iterable[int], timeline: Timeline
              ) -> list[CameraKey]:
    """A pálya a vágások közti szakaszonként (Timeline.segments), a szakasz kulcsaiból: a lánc
    (camera.chain_track) a vágáson át nem fut, a póz a vágás kockáján ugrik. Vágás nélkül egy
    hívás, a régi módon."""
    frames = list(frames)
    if not timeline.cuts:
        return build(poses, frames)
    out = []
    for a, b in timeline.segments():
        own = [(f, p) for f, p in poses if a <= f <= b]
        if not own:  # a szakaszban nincs kulcs: az előtte álló póz marad
            own = [max(((f, p) for f, p in poses if f < a), default=poses[0])]
        out += build(own, [f for f in frames if a <= f <= b])
    return out


def smooth_segments(raw: list[CameraKey], timeline: Timeline, *, keep, circular: bool
                    ) -> list[CameraKey]:
    """A Gauss-simítás (camera.smooth_track) szakaszonként: a vágáson át nem simít. A körbezáruló
    filmen (prológus) az utolsó szakasz (a prológussal) és az első egy sorozat: a prológus vége a
    film elejéhez ér. Vágás nélkül a régi hívás."""
    if not timeline.cuts:
        return smooth_track(raw, fps=timeline.fps, keep=keep, circular=circular)
    parts = [[k for k in raw if a <= k.frame <= b] for a, b in timeline.segments()]
    if circular and len(parts) > 1:
        parts = [parts[-1] + parts[0], *parts[1:-1]]
    out = [k for part in parts
           for k in smooth_track(part, fps=timeline.fps, keep=keep)]
    return sorted(out, key=lambda k: k.frame)


def plan_track(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
               buildings: list[dict] = (), *, water: float | None = None,
               aspect: float = 16 / 9, surfaces: SurfaceCache | None = None) -> list[CameraKey]:
    """A teljes kamerapálya (a prológussal) képkockánként (`plan_tracks` kész pályája)."""
    return plan_tracks(cfg, timeline, shots, grid, buildings, water=water, aspect=aspect,
                       surfaces=surfaces)[1]


def frame_aspect(fmt: str | None) -> float:
    """A kép oldalaránya (szélesség/magasság) az elrendezésből (a képmozgás becsléséhez)."""
    w, h = layout(fmt).resolution
    return w / h


# k20: a lassuló érkezés a cím előtti ARRIVAL_WINDOW_S-ben a videó képmozgásának becslése
# (screen_motion.frame_motion, mint a plan_check.check_arrival_ease) szerint másodpercenként
# legfeljebb ARRIVAL_FLOW_TARGET-szeresére eshet (a check határa 2,5), az ARRIVAL_FLOW_FLOOR
# alatti (álló) másodpercig. Ahol a mért esés nagyobb: 1. a kamera később, a fejezetcím előtt
# ARRIVE_LEAD_S-sel érkezik (az útnak ARRIVE_LEAD_S − ARRIVE_SETTLE_S-sel több ideje marad);
# 2. ha így is, a lassulás erősebb (q = cél / mért: az arány ARRIVE_RATIO·g, legalább
# ARRIVAL_RATIO_MIN, a megállás sebessége ARRIVE_V_LAND·g, g q-szorosára; camera
# `_fit_arrival`); ha egy lépés rontott, az addigi legjobb marad. Legfeljebb ARRIVAL_PASSES
# körben (a konfig apró változásaitól a rögzített lassulás prepare-ről prepare-re más
# fejezetnél csúszott 2,5 fölé).
# A mérés (az ablak, az álló szint, a mintavétel) a plan_check.check_arrival_ease-zel közös
# (Fowler k20 #4: másolt állandók és képlet, a rácsigazítás már el is tért).
ARRIVAL_WINDOW_S = 3.0  # a fejezetcím előtti ablak (plan_check.EASE_WINDOW_S)
ARRIVAL_FLOW_TARGET = 2.2
ARRIVAL_FLOW_FLOOR = 1.0  # e becslés alatt a kép már áll (plan_check.EASE_FLOOR)
FLOW_STEP = 2  # minden FLOW_STEP-edik kockapárt mérjük (gyorsítás; plan_check.FLOW_STEP)
ARRIVAL_PASSES = 4
ARRIVAL_RATIO_MIN = 1.3
# … de az út képmozgása (plan_check.check_motion_estimate, 8,5) nem lépheti át az
# ARRIVAL_PEAK_LIMIT-et: ott a szigorítás arányosan enyhül (legfeljebb az alapig; a túl rövid
# úthoz idő kell, travel_pads)
ARRIVAL_PEAK_LIMIT = 8.1
ARRIVAL_GAIN_MAX = 1.0  # a képmozgás miatt a lassulás legfeljebb az alapig enyhül (a túl gyors
# utat a jelenet előkészítése lassítja: scene.slow_fast_travels)


def arrival_windows(timeline: Timeline, shots: list[dict]
                    ) -> "list[tuple[Caption, float, range]]":
    """A látható, nem utcaszintű fejezetcímek: (cím, a cím megjelenésének kockája, a cím előtti
    ARRIVAL_WINDOW_S másodpercei a `timeline.frame_start`-tól számolva) – a lassuló érkezés
    mérésének közös ablaka (plan_tracks, plan_check.check_arrival_ease)."""
    out = []
    for cap in timeline.captions:
        shot = shot_for(shots, cap.year)
        # a vágás utáni cím előtt nincs érkezés (a kép a feketéből indul)
        if not cap.show or shot is None or is_street_shot(shot) \
                or timeline.transition_before(cap.year) == CUT:
            continue
        start, _ = timeline.title_window(cap)
        last = math.floor((start - timeline.frame_start) / timeline.fps)
        first = math.floor((start - ARRIVAL_WINDOW_S * timeline.fps - timeline.frame_start)
                           / timeline.fps)
        out.append((cap, start, range(max(first, 1), last + 1)))
    return out


def flow_drop(secs: dict[int, float], s: int) -> float | None:
    """Az `s`-edik másodperc esése az előzőhöz képest: előző / max(mostani,
    ARRIVAL_FLOW_FLOOR); hiányzó mérésnél None."""
    if s not in secs or s - 1 not in secs:
        return None
    return secs[s - 1] / max(secs[s], ARRIVAL_FLOW_FLOOR)


def flow_grid(frame: int, start: int) -> int:
    """Az első kocka `frame`-től a közös mintavételi rácson (start + k·FLOW_STEP)."""
    return frame + (start - frame) % FLOW_STEP


def arrival_flow_drops(timeline: Timeline, shots: list[dict], track: dict[int, CameraKey],
                       flow: "Callable[[CameraKey, CameraKey, int], float | None]"
                       ) -> dict[float, float]:
    """A látható (nem utcaszintű) fejezetcímek kezdőkockája → a cím előtti ARRIVAL_WINDOW_S
    legnagyobb másodpercenkénti esése (`flow_drop`), a `flow` (két egymás utáni kocka és a
    kocka → képmozgás-becslés) másodperces átlagaiból."""
    out = {}
    fps, f0 = timeline.fps, timeline.frame_start
    for _cap, start, seconds in arrival_windows(timeline, shots):
        lo, hi = f0 + (seconds.start - 1) * fps, f0 + seconds.stop * fps
        est = {f: v for f in range(flow_grid(lo, f0), hi, FLOW_STEP)
               if f in track and f + 1 in track
               and (v := flow(track[f], track[f + 1], f)) is not None}
        secs = per_second(est, fps, f0)
        out[start] = max((d for s in seconds if (d := flow_drop(secs, s)) is not None),
                         default=0.0)
    return out


def arrival_before(start: float, arrivals: "Iterable[float]", fps: int) -> float | None:
    """A cím (`start`) előtti utolsó érkezés, ha a cím előtti mérési ablakba (ARRIVAL_WINDOW_S)
    esik (legfeljebb egy másodperccel a cím után); különben None – egy régebbi út nem okolható
    a cím előtti fékezésért (Fowler k20 #6: kétszer, kissé másként volt megírva, korlát nélkül)."""
    window = ARRIVAL_WINDOW_S * fps
    near = [e for e in arrivals if start - window <= e <= start + fps]
    return max(near, default=None)


def next_arrival_setup(late: bool, g: float | None, drop: float, fast: float
                       ) -> tuple[bool, float | None]:
    """A lassuló érkezés következő beállítása, ha a mért esés (`drop`, a céléhez mérve) vagy az
    út képmozgása (`fast`, a határához mérve) túl nagy: 1. később érkezik (a fejezetcím előtt
    ARRIVE_LEAD_S-sel); 2. erősebb lassulás (`_fit_arrival`, g a q-szorosára); 3. ha az út lett
    túl gyors: enyhébb lassulás, legfeljebb az alapig (None)."""
    if not late:
        return True, g
    if drop >= fast:
        return True, (g if g is not None else 1.0) / drop
    if g is not None:
        return True, None if g * fast >= ARRIVAL_GAIN_MAX else g * fast
    return late, g


def _better(score: tuple[float, float], than: tuple[float, float]) -> bool:
    """(a legrosszabb, a határ fölötti összeg) szerint jobb-e (lebegőpontos zajt elnyelve)."""
    return tuple(round(v, 9) for v in score) < tuple(round(v, 9) for v in than)


def plan_tracks(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
                buildings: list[dict] = (), *, water: float | None = None,
                aspect: float = 16 / 9, surfaces: SurfaceCache | None = None,
                ) -> tuple[list[CameraKey], list[CameraKey]]:
    """(a simítatlan `raw_track`, a kész pálya) a saját záró visszatekerés kulcsaival együtt
    (`with_closing_keys`; Szfv k16, #547) – a pálya maga a `_plan_tracks`."""
    raw, track = _plan_tracks(cfg, timeline, shots, grid, buildings, water=water, aspect=aspect,
                              surfaces=surfaces)
    return with_closing_keys(raw, timeline), with_closing_keys(track, timeline)


def with_closing_keys(track: list[CameraKey], timeline: Timeline) -> list[CameraKey]:
    """A pálya a saját záró visszatekerés kulcsaival (Szfv k16, #547): a záró kocka póza a
    prológus tört időpontjában (Timeline.frame_position) a két szomszédos prológuskulcs között
    lineárisan – mint a Blender, amely a záró kockát ugyanott értékeli ki (runtime.set_frame,
    blender_contract.camera_at). A zárás így a film utolsó (nagytotál) pózából indul, és a
    nyitópózon áll meg; a prológus maga változatlan."""
    # a saját záró szakasz nélküli (és a tesztek egyszerűsített) idővonalán a pálya változatlan
    frames = getattr(timeline, "closing_rewind_render_frames", list)()
    if not frames:
        return track
    by_frame = {k.frame: k for k in _pinned_prologue_hold(track, timeline)}
    out = [by_frame[k.frame] for k in track]
    for f in frames:
        pos = timeline.frame_position(f)
        lo = int(pos)
        a = by_frame[lo]
        b = by_frame.get(lo + 1, a)
        u = pos - lo
        out.append(CameraKey(f, tuple(p + (q - p) * u for p, q in zip(a.location, b.location,
                                                                       strict=True)),
                             tuple(p + (q - p) * u for p, q in zip(a.target, b.target,
                                                                   strict=True))))
    return out


def _pinned_prologue_hold(track: list[CameraKey], timeline: Timeline) -> list[CameraKey]:
    """A prológus végi megállása a nyitópózon (Szfv k16, #547): a simított pálya a prológus
    végén még csúszik (Szfv: az utolsó kockán is 0,94 m-re a film első kockájától), a záró
    visszatekerés pedig a végén a prológus utolsó kockáján áll (Timeline.closing_positions), és
    ott pontosan a nyitóképnek kell állnia. A kezdőév elérésétől a pálya a prológus végéig
    simán (smoothstep) a nyitópózra tér; így a záró kocka (és a Blender, amely a prológus
    idejében értékeli ki) pontosan a nyitópózon áll meg, és a prológus → film varrat is pontos.
    Csak saját záró szakasszal (különben a pálya változatlan)."""
    pro = timeline.prologue_render_frames()
    if not pro or not timeline.closing_frames:
        return track
    by_frame = {k.frame: k for k in track}
    opening = by_frame[timeline.frame_start]
    start_year = timeline.keys[0][1]
    end = pro[-1]
    reach = next((f for f in pro if abs(timeline.year_at(f) - start_year) < 1e-9), end)
    out = []
    for k in track:
        if reach < k.frame <= end:
            u = (k.frame - reach) / max(end - reach, 1)
            w = u * u * (3 - 2 * u)
            k = CameraKey(k.frame,
                          tuple(p + (q - p) * w for p, q in zip(k.location, opening.location,
                                                                strict=True)),
                          tuple(p + (q - p) * w for p, q in zip(k.target, opening.target,
                                                                strict=True)))
        out.append(k)
    return out


def _plan_tracks(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid,
                 buildings: list[dict] = (), *, water: float | None = None,
                 aspect: float = 16 / 9, surfaces: SurfaceCache | None = None,
                 ) -> tuple[list[CameraKey], list[CameraKey]]:
    """(a simítatlan `raw_track`, a kész pálya): a nyers pályából Gauss-simítás, végül a terep és
    a tetők fölötti biztonsági magasság. A plan_check a nyerset is használja (Fowler k19-3 #10:
    egyszer számolva). A `water` (vízszint) megadásával a lassuló érkezéseket a mért
    képmozgás szerint illeszti (`arrival_flow_drops`; a Blender, a jelenet előkészítése és a
    plan_check ugyanígy hívja): minden kiszámolt pályát megmér, és a legjobbat adja vissza
    (Codex k20 #7: az utolsó lépés mérés nélkül maradt). Ha a lassulás így sem fér a célba, a
    render előtti ellenőrzés (plan_check.check_arrival_ease, ugyanez a mérés) jelzi. A
    `surfaces` (#446) ugyanerre a terepre, vízszintre és házlistára épített, megosztott
    felszíncache (screen_motion.SurfaceCache); ha nem ehhez a geometriához tartozik, saját épül."""
    streets = street_spans(timeline, shots)
    roof = roof_envelope(buildings)

    def build(ratios=None, late_arrivals=frozenset()):
        raw, ease = _raw_track(cfg, timeline, shots, grid, ratios, late_arrivals)
        # a kész videóban körbezárul a sorrend: prológus → film → epilógus (a prológus
        # kockái): a simítás körkörös, a film vége a prológus elejéhez, a prológus vége a film
        # elejéhez ér
        smooth = smooth_segments(raw, timeline, keep=streets,
                                 circular=bool(timeline.prologue_frames))
        return raw, with_clearance(smooth, ground=lambda x, y: max(grid.sample(x, y), roof(x, y)),
                                   min_m=CLEARANCE_M, exempt=streets), ease
    raw, track, ease = build()
    if water is None:
        return raw, track
    if surfaces is None or not surfaces.matches(grid, water, buildings, ROOF_MARGIN):
        surfaces = SurfaceCache(grid, water, buildings, ROOF_MARGIN)
    meter = FlowMeter(surfaces, lens_mm=cfg["lens_mm"], aspect=aspect)

    def flow(a: CameraKey, b: CameraKey, f: int) -> float | None:
        return meter.flow(a, b, timeline.year_at(f))

    def peak(track: dict[int, CameraKey], a: int, b: int) -> float:
        est = {f: v for f in range(a, b, FLOW_STEP) if f + 1 in track
               and (v := flow(track[f], track[f + 1], f)) is not None}
        return max(per_second(est, timeline.fps, timeline.frame_start).values(), default=0.0)

    def scores(frames: dict[int, CameraKey], ease, setup
               ) -> tuple[dict[int, tuple[float, float]], tuple[float, float]]:
        """(eredeti érkezési kocka → (esés / cél, az út képmozgása / határ), a pálya pontszáma:
        (a legrosszabb, a határ fölötti részek összege)). A cím az eredeti (nem az illesztéssel
        eltolt) érkezéshez tartozik, és a gazdátlan cím esése is a pontszámba számít (Codex
        k20-2 #3: a később érkező kamera a címhez kötés ablakából kiesett, az esése elveszett);
        egyenlő legrosszabbnál a kisebb összeg nyer (Codex k20-2 #4)."""
        drops, titles = {}, []
        for start, worst in arrival_flow_drops(timeline, shots, frames, flow).items():
            titles.append(worst / ARRIVAL_FLOW_TARGET)
            if (owner := arrival_before(start, ease.keys(), timeline.fps)) is not None:
                drops[owner] = max(drops.get(owner, 0.0), worst)
        got = {key: (drops.get(key, 0.0) / ARRIVAL_FLOW_TARGET,
                     # az alapprofil túl gyors útját a jelenet előkészítése lassítja
                     peak(frames, depart, eased) / ARRIVAL_PEAK_LIMIT
                     if setup.get(key, (False, None))[1] is not None else 0.0)
                for key, (eased, depart) in ease.items()}
        parts = [*titles, *(fast for _drop, fast in got.values())]
        return got, (max(parts, default=0.0), sum(max(0.0, v - 1.0) for v in parts))
    # eredeti érkezési kocka → (később érkezik-e, a lassulás erőssége vagy None: az alap)
    setup: dict[int, tuple[bool, float | None]] = {}
    best_key: dict[int, tuple[float, tuple[bool, float | None]]] = {}  # → (pontszám, beállítás)
    frozen: set[int] = set()
    best_track: tuple[tuple[float, float], list[CameraKey], list[CameraKey]] | None = None
    for attempt in range(ARRIVAL_PASSES + 1):
        got, total = scores({k.frame: k for k in track}, ease, setup)
        if best_track is None or _better(total, best_track[0]):
            best_track = (total, raw, track)
        if attempt == ARRIVAL_PASSES:
            break
        changed = False
        for key, (drop, fast) in got.items():
            score, now = max(drop, fast), setup.get(key, (False, None))
            if key in best_key and score > best_key[key][0] + 1e-6:  # rosszabb: a legjobb marad
                if now != best_key[key][1]:
                    setup[key], changed = best_key[key][1], True
                frozen.add(key)
                continue
            best_key[key] = (score, now)
            if score <= 1.0 or key in frozen:
                continue
            if (new := next_arrival_setup(*now, drop, fast)) != now:
                setup[key], changed = new, True
        if not changed:
            break
        raw, track, ease = build(
            {k: (min(max(ARRIVAL_RATIO_MIN, ARRIVE_RATIO * g), ARRIVAL_FLOW_TARGET),
                 ARRIVE_V_LAND * g) for k, (_late, g) in setup.items() if g is not None},
            {k for k, (late, _g) in setup.items() if late})
    return best_track[1], best_track[2]


def travel_pads(cfg: dict, timeline: Timeline, shots: list[dict], grid: HeightGrid
                ) -> dict[float, int]:
    """Fejezetév → hány kocka hiányzik a következő felvételig tartó úthoz, ha a kamera a cím
    végéig áll (MIN_HOLD_FRACTION) és az út a sebességkorlátot (travel_frames) tartja
    (8. kör, kritika-k8 P1-1). A jelenet előkészítése ennyivel nyújtja az év utáni szakaszt
    (timeline.auto_keys `pad`)."""
    poses = sorted(camera_poses(cfg, timeline, shots, grid))
    at = year_arrivals(timeline, shots)  # 4. review (FR4-6): egyszer, tovább adva
    need_travel = _min_travel(cfg, timeline, poses, shots, at)
    until = _hold_until(timeline, shots, at)
    lead = round(ARRIVE_LEAD_S * timeline.fps)
    arrivals = {year_arrival(at, timeline, c.year, shot_for(shots, c.year)): c
                for c in timeline.captions
                if any(s["year"] == c.year and not is_street_shot(s) for s in shots)}
    pads: dict[float, int] = {}
    # k29 (#344): a pályás felvétel útja a pálya végéről indul
    ends = path_end_poses(timeline, shots, grid, at)
    for (f0, own), (f1, p1) in zip(poses, poses[1:], strict=False):
        cap = arrivals.get(f0)
        p0 = ends.get(f0, own)
        # a szakaszhatáron (vágás) nem kell út: a póz a feketében ugrik
        if cap is None or f1 > timeline.frame_end or p0 == p1 or timeline.crosses_cut(f0, f1):
            continue
        hold = (_title_hold(lead, f0, timeline.caption_window(cap), timeline.fps,
                            shot_for(shots, cap.year)) if cap.show else 0)
        travel = need_travel(p0, p1, pair=(own, p1))
        if f0 in until:  # a `hold_until` éve kulcsév (config): a pad az utána jövő szakaszé
            year, stay = until[f0]
            end = max(f0 + hold, stay)  # a látható cím a kitartás után is érhet véget (review)
            year, missing = float(year), round(travel - (f1 - end))
        else:
            year, missing = float(cap.year), round(hold + travel - (f1 - f0))
        if missing > 0:  # egy évre több út is eshet (review k11): a nagyobb pótlék kell
            pads[year] = max(pads.get(year, 0), missing)
    return pads


DOF_REF_DISTANCE_M = 1500.0  # ezen a fókusztávon érvényes a konfig dof_fstop-ja
# arXiv-k10 J1 (1611.01390: a finomabb mintázatot a szem gyorsabbnak látja): utazás közben fél
# f-szám, kb. kétszeres elmosási kör – a sűrű tetők fölötti átrepülés kevésbé „rohan”
TRAVEL_DOF_FACTOR = 0.5
TRAVEL_DOF_RAMP_S = 0.5  # ennyi alatt vált a megállás és az utazás f-száma


def travel_weight(frame: float, spans: list[tuple[int, int, int, int]], fps: int,
                  streets: list[tuple[float, float]] = ()) -> float:
    """0 (megállás) … 1 (utazás): a `travel_spans` útjain, a végeken TRAVEL_DOF_RAMP_S-os
    rámpával (a címek alatt a kamera áll, ott 0). Az utcaszintű szakaszokon (`streets`, a
    `street_spans` ± 1 s) 0: közelről a fél f-szám az egész képet szétmosná (review k10)."""
    if any(a - fps <= frame <= b + fps for a, b in streets):
        return 0.0
    ramp = TRAVEL_DOF_RAMP_S * fps
    best = 0.0
    for _year, depart, arrive, _base in spans:
        if depart <= frame <= arrive:
            best = max(best, min((frame - depart) / ramp, (arrive - frame) / ramp, 1.0))
    return best


def dof_fstop(base: float, dist: float, travel: float) -> float:
    """A kamera f-száma: a háttér elmosódása ~ 1/(f-szám · fókusztáv), ezért közelről nagyobb
    f-szám kell (különben az egész kép szétmosódik); utazás közben (`travel` 0..1) legfeljebb
    TRAVEL_DOF_FACTOR-szorosára csökken."""
    near = min(max(base * DOF_REF_DISTANCE_M / max(dist, 1.0), base), max(16.0, base))
    return near * (1.0 - (1.0 - TRAVEL_DOF_FACTOR) * travel)
