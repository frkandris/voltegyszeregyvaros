"""A történeti események ellenőrzései (#447): tűz és hajnal, árvíz, mocsár, front (nyíl,
harckocsik, tűz, romok), flotta és partraszállás, HÉV, az ősi út és a telepesek, a falu és a
tábor, a templomok és a kiemelések, a fák és a szőlő, a lakosság és az epilógus.
"""

import json
import math
from typing import NamedTuple

from ..blender_contract import layout
from ..camera_plan import shot_for
from ..config import pc_entries, pc_limit, pc_value
from ..geo import point_along
from ..rail import train_frames, train_head, train_length, train_line
from ..ruins import RUIN_FLOOD, RUIN_WAR
from ..scene import decline_spans
from ..screen_motion import project
from ..style import is_church
from ..timeline import CUT, Timeline
from .core import (
    FRAME_MARGIN,
    LABEL_SEEN_ALPHA,
    SUBJECT_SHARE,
    SUBJECT_STEP,
    TIKTOK_UI,
    TITLE_FLOW,
    Plan,
    _aspect,
    _clock,
    _effect_point,
    _extent_pixel,
    _focus_targets,
    _footprint_centre,
    _in_frame,
    _inside,
    _key_at,
    _label_placement,
    _output,
    _screen_box,
    _vclock,
    effect_done_frame,
    effect_visible_frame,
    grown_share,
    grown_top,
    hud_boxes,
    screen_flow,
    video_frame_order,
)
from .frames import plan_frames
from .measure import record

TRAIN_ENTER = 0.3  # a menet ennyi része alatt még a kép szélén kívülről futhat be
# k21 (kritika-k21 P2-5: a szerelvény a bal alsó sarokban, az „1888” mellett futott be): a cím
# kezdetétől a beérkezésig a szerelvény (orra, közepe, vége) a kép belső 60%-ában fut
# k22 (Fowler k21 #7): a „kép belseje” mindenhol margó (a széltől a kép arányában), _inside
TRAIN_INNER = 0.2
TRAIN_BOX = (0.2, 0.25)  # a beérkező szerelvény orra a kép közepén (margó x, y)


def check_events_in_frame(plan: Plan) -> list[str]:
    """Minden esemény (tűz, árvíz, front, gát, út, emlékmű) helye a képen van a csúcsán."""
    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    for e in tl.effects:
        if not tl.keys[0][1] <= e.year <= tl.keys[-1][1]:
            continue  # a filmen kívüli év (a frame_at a végekre szorítaná; Codex k7 #5)
        if e.kind == "structure" and e.shape == "landfill":
            continue  # a feltöltés nem esemény, a partvonal korhűsége (kritika-sydney-k2 P1-5)
        if e.kind == "marsh":
            continue  # #425: a mocsár a táj évtizedes változása, nem egy helyhez kötött esemény
        start, end = tl.effect_frames(e)
        mid = (start + end) / 2
        if e.kind == "structure":  # Sydney k2 (#351): a kész szerkezet a fejezete címénél (az
            # építés évei alatt a kamera máshol jár: az operaház 1959–1973)
            mid = tl.frame_at(e.year + e.years) + tl.fps
            if tl.cuts:  # Sydney k3: vágásos filmen az a kép, amelyben az építés közepe esik
                # (a kész szerkezet évében a kamera már a következő témánál lehet)
                half = tl.frame_at(e.year + e.years / 2)
                seg = next(((a, b) for a, b in tl.segments() if a <= half <= b), None)
                if seg is not None:
                    fade = next((c.fade_frames(tl.fps)[0] for c in tl.cuts
                                 if c.frame == seg[1] + 1), 0)
                    mid = min(mid, seg[1] - fade)
        elif e.kind == "fleet" and e.legs:  # a horgonyzó hajók az utolsó szakasz fejezeténél
            from ..fleet import sail_end_frame  # (a cím alatt; utána a tábor a téma)
            mid = max(sail_end_frame(e, tl), tl.frame_at(e.legs[-1]["year"]) + tl.fps)
        f = round(min(max(mid, tl.frame_start), tl.frame_end))
        p = project(plan.track[f], _effect_point(e, plan.grid), lens_mm=lens, aspect=aspect)
        m = FRAME_MARGIN
        if p is None or not (m <= p[0] <= 1 - m and m <= p[1] <= 1 - m):
            where = "a kamera mögött" if p is None else f"x={p[0]:.2f}, y={p[1]:.2f}"
            out.append(f"{_clock(plan, f)}: a(z) {e.kind} ({e.year:.0f}) nincs a képen ({where})")
    return out


# Székesfehérvár k2 review P2 (#425): a mocsár render előtti mércéje (citylapse.marsh)
MARSH_STEP_MAX = 0.15  # a teljes mocsár (wet_share) legfeljebb ennyi része változhat egy kockán …
MARSH_SCREEN_MIN = 0.03  # … és a lecsapolás alatt a látható terep legalább ennyi része mocsár …
MARSH_SEEN_S = 2.0  # … legalább ennyi filmmásodpercig (a k2-ben 1779–1791: kb. 10 s, 24–29%)
MARSH_FRAME_STEP = 6  # a képarány mérése ennyi kockánként
MARSH_SAMPLES = 20_000  # a mocsár magasságmintái (a rács ritkítva)
MARSH_SCREEN_CELLS = 120  # a képarányhoz a célpont körüli dobozban legfeljebb ennyiszer ennyi pont
# k6 (#485, kritika-szekesfehervar-k5 P1-2: a visszapörgetésben a mocsár 0,7 s alatt tért vissza,
# a képen egy kockán megjelenő tó): a visszatekerésben a lecsapolás évei (visszafelé) legalább
# ennyi filmmásodpercig tartanak (marsh.marsh_years, MARSH_RETURN_S)
MARSH_RETURN_MIN_S = 3.0


def _marsh_samples(plan: Plan, e) -> tuple[list[float], list[tuple[float, float]]]:
    """A mocsár sugarán belüli rácspontok magassága túlzás nélkül és a helyük (wet_shares
    bemenete; k5 #478: a sziget gyűrűjének felső éle helyfüggő). k7 (#491): a magasság a mocsár
    domborzata (marsh.marsh_relief, a shader MARSH_Z_ATTR-ja), a meder pontjai nyersen."""
    g, water = plan.grid, plan.meta["water_level"]
    k = plan.meta.get("vertical_exaggeration", 1.0)
    rel = _relief(plan, e)
    i0, i1 = (max(0, min(g.nx, int((e.x + s * e.radius - g.x0) / g.step))) for s in (-1, 1))
    j0, j1 = (max(0, min(g.ny, int((e.y + s * e.radius - g.y0) / g.step))) for s in (-1, 1))
    stride = max(1, math.ceil(math.sqrt((i1 - i0) * (j1 - j0) / MARSH_SAMPLES)))
    heights, points = [], []
    for j in range(j0, j1, stride):
        for i in range(i0, i1, stride):
            x, y = g.x0 + i * g.step, g.y0 + j * g.step
            if math.hypot(x - e.x, y - e.y) <= e.radius:
                h = rel.at(i, j)
                heights.append(water + (g.z[j * g.nx + i] - water) / k if h is None else h)
                points.append((x, y))
    return heights, points


def _relief(plan: Plan, e):
    """A mocsár domborzata (k7 #491, marsh.marsh_relief) a terv rácsán: ugyanaz, amit a Blender a
    terepháló MARSH_Z_ATTR attribútumába ír."""
    from ..marsh import marsh_relief

    return marsh_relief(plan.grid, plan.meta["water_level"], e,
                        plan.meta.get("vertical_exaggeration", 1.0))


def _marsh_points(plan: Plan, e, frame: int):
    """A `frame` kockán a látható terep rácspontjai (a célpont körüli dobozban, legfeljebb
    MARSH_SCREEN_CELLS² pont): (x, y, z, mocsárerő) – a mocsár a vízszint fölött, ahol a mocsár
    domborzata (k7 #491, marsh_relief) a marsh_state felső éle alatt van, a sugáron belül, az
    erővel súlyozva, a házak körüli száraz perem (#484) nélkül; kulcs nélkül None."""
    from ..marsh import island_extra, island_top, marsh_state, marsh_year

    g, water = plan.grid, plan.meta["water_level"]
    k = plan.meta.get("vertical_exaggeration", 1.0)
    key = plan.track.get(frame)
    if key is None:
        return None
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    fr = plan_frames(plan)  # #447: a kocka vetítési bázisa egyszer
    year = marsh_year(plan.timeline, e, frame)  # k6 (#485): a visszatekerésben lassítva
    top, amount = marsh_state(e, year, water)
    extra = island_extra(e, year)  # k5 (#478): a sziget gyűrűje
    tx, ty = key.target[0], key.target[1]
    # k6 (#484): a házak körüli száraz perem (a shaderrel azonosan) nem mocsár
    dry = _marsh_dry(plan)
    clock = _dry_clock(plan, frame) if dry else 0.0
    rel = _relief(plan, e)
    reach = max(3.0 * math.dist(key.location, key.target), 1500.0)
    i0, i1 = (max(0, min(g.nx, int((tx + s * reach - g.x0) / g.step))) for s in (-1, 1))
    j0, j1 = (max(0, min(g.ny, int((ty + s * reach - g.y0) / g.step))) for s in (-1, 1))
    stride = max(1, math.ceil(max(i1 - i0, j1 - j0) / MARSH_SCREEN_CELLS))
    out = []
    for j in range(j0, j1, stride):
        for i in range(i0, i1, stride):
            x, y, z = g.x0 + i * g.step, g.y0 + j * g.step, g.z[j * g.nx + i]
            if not _in_frame(fr.project_key(key, (x, y, z), lens_mm=lens, aspect=aspect)):
                continue
            wet = 0.0
            if (water < water + (z - water) / k and (h := rel.at(i, j)) is not None
                    and h < island_top(e, top, extra, x, y)
                    and math.hypot(x - e.x, y - e.y) <= e.radius):
                wet = amount * (1.0 - (dry(x, y, clock) if dry else 0.0))
            out.append((x, y, z, wet))
    return out


def marsh_screen_share(plan: Plan, e, frame: int) -> float:
    """A `frame` kockán a látható terep (_marsh_points) mekkora része mocsár (erővel súlyozva)."""
    pts = _marsh_points(plan, e, frame)
    return sum(p[3] for p in pts) / len(pts) if pts else 0.0


def _return_seconds(tl, e, years: list[float], frames: list[int]) -> float | None:
    """A visszatekerésben (frame_end után) a mocsár „éve” (`years`, marsh.marsh_years) hány
    filmmásodperc alatt fut vissza a lecsapolás végétől (`year + years`) az elejéig (`year`):
    ennyi idő alatt tér vissza a mocsár (marsh.return_span); None, ha a visszatekerés nem éri el."""
    from ..marsh import return_span

    assert frames[:1] == [tl.frame_start], "a `years` a frame_start-tól"
    span = return_span(tl, e, years)
    return None if span is None else (span[1] - span[0]) / tl.fps


def check_marsh(plan: Plan) -> list[str]:
    """A mocsár (#425, citylapse.marsh) a filmben és a visszatekerésben egy kockán legfeljebb
    MARSH_STEP_MAX-ot fogy vagy nő (nem tűnik el egy kockán), a visszatekerésben legalább
    MARSH_RETURN_MIN_S alatt tér vissza (k6 #485), és a lecsapolás évei alatt
    legalább MARSH_SEEN_S filmmásodpercig a látható terep legalább MARSH_SCREEN_MIN része
    mocsár (a lecsapolás a képen van, nem a kamera mögött)."""
    from ..marsh import marsh_effects, marsh_years, wet_shares

    tl, out, water = plan.timeline, [], plan.meta["water_level"]
    for e in marsh_effects(tl):
        heights, points = _marsh_samples(plan, e)
        frames = list(range(tl.frame_start, tl.last_frame + 1))
        years = marsh_years(tl, e)
        shares = wet_shares(e, heights, years, water, points)
        full = max(shares, default=0.0)  # a teljes mocsár (a lecsapolás előtt)
        step, f = max(((abs(b - a) / full, f) for a, b, f in zip(shares, shares[1:], frames[1:],
                                                                 strict=False)),
                      default=(0.0, 0)) if full > 0 else (0.0, 0)
        if step > MARSH_STEP_MAX:
            out.append(f"{_clock(plan, f)}: a mocsár {step:.0%}-a egy kockán tűnik el vagy tér "
                       f"vissza (legfeljebb {MARSH_STEP_MAX:.0%}; a marsh `years` vagy a "
                       "kulcsévek)")
        took = _return_seconds(tl, e, years, frames)
        # Codex k6 P2: ha a visszatekerés a lecsapolás elé ér, a mocsárnak is vissza kell érnie
        # (különben a hurok végén más a mocsár, mint a nyitóképen, és a vágásnál ugrik)
        if (tl.last_frame > tl.frame_end and tl.year_at(tl.last_frame) <= e.year
                and years[-1] > e.year):
            out.append(f"a visszatekerés végén ({tl.year_at(tl.last_frame):.0f}) a mocsár még "
                       f"nem tért vissza (a mocsár éve {years[-1]:.0f}, a lecsapolás kezdete "
                       f"{e.year:.0f}): a marsh.MARSH_RETURN_S túl hosszú a visszatekeréshez "
                       "(prologue_seconds), a hurok ugrana")
        if took is not None and took < MARSH_RETURN_MIN_S:
            out.append(f"a visszatekerésben a mocsár {took:.1f} s alatt tér vissza (a lecsapolás "
                       f"évei visszafelé; legalább {MARSH_RETURN_MIN_S:g} s, marsh.MARSH_RETURN_S)")
        lo, hi = tl.keys[0][1], tl.keys[-1][1]
        if e.year + e.years <= lo or e.year >= hi:
            continue  # a lecsapolás a filmen kívül
        a = round(tl.frame_at(max(e.year, lo)))
        b = round(tl.frame_at(min(e.year + e.years, hi)))
        seen = sum(MARSH_FRAME_STEP for f in range(a, b + 1, MARSH_FRAME_STEP)
                   if marsh_screen_share(plan, e, f) >= MARSH_SCREEN_MIN) / tl.fps
        if seen < MARSH_SEEN_S:
            out.append(f"{_clock(plan, a)}: a mocsár lecsapolása ({e.year:.0f}–"
                       f"{e.year + e.years:.0f}) alatt a mocsár csak {seen:.1f} s-ig van a képen "
                       f"(a látható terep ≥ {MARSH_SCREEN_MIN:.0%}-a legalább {MARSH_SEEN_S:g} s)")
    return out


# k7 (#491, kritika-szekesfehervar-k6 P2-1: a visszapörgetésben a mocsár pontmintás áttűnéssel jött
# vissza, 4:13–4:16 között világos pöttyökkel): a mocsár egyetlen állapotában sem lehet a mocsár
# (a vízszint fölötti, a sugáron belüli terep, a mocsár domborzatán) MARSH_SPECKLE_MAX-nál nagyobb
# része pötty – MARSH_SPECKLE_M2-nél kisebb összefüggő vizes folt, vagy ugyanilyen kicsi száraz
# sziget a vízben –, ahol a mocsár ereje legalább MARSH_SPECKLE_AMOUNT és a mocsár a sugáron belüli
# terep legalább MARSH_SPECKLE_MIN_WET része. A mérés a rács MARSH_SPECKLE_STRIDE-onkénti pontjain.
MARSH_SPECKLE_MAX = 0.03
MARSH_SPECKLE_M2 = 45_000.0  # kb. 210 × 210 m: 10 km-ről a 25%-os képen 10 px
MARSH_SPECKLE_AMOUNT = 0.1
MARSH_SPECKLE_MIN_WET = 0.01
MARSH_SPECKLE_STRIDE = 2


def _speckle_lattice(plan: Plan, e) -> tuple[list, int]:
    """A pöttymérés pontjai (MARSH_SPECKLE_STRIDE-onként a mocsár dobozában, sorfolytonosan) és a
    sor hossza: (a mocsár domborzata, a sziget gyűrűjének súlya) vagy None a sugáron túl és a
    mederben. A felső él a pontban `top + extra · súly` (formulas.marsh_island_top)."""
    from ..formulas import NUM, marsh_island_top
    from ..marsh import ISLAND_EDGE_M

    rel = _relief(plan, e)
    key = ("speckle_lattice", id(e))
    cache = getattr(plan, "cache", None)
    if cache is not None and key in cache and cache[key][0] is rel:
        return cache[key][1]
    g, water = plan.grid, plan.meta["water_level"]
    k = plan.meta.get("vertical_exaggeration", 1.0)
    isl, st = getattr(e, "island", None), MARSH_SPECKLE_STRIDE
    cols = range(rel.i0, rel.i0 + rel.w, st)
    pts = []
    for j in range(rel.j0, rel.j0 + rel.h, st):
        for i in cols:
            x, y = g.x0 + i * g.step, g.y0 + j * g.step
            if (math.hypot(x - e.x, y - e.y) > e.radius
                    or water + (g.z[j * g.nx + i] - water) / k <= water):
                pts.append(None)
                continue
            wgt = (marsh_island_top(NUM, 0.0, 1.0, math.hypot(x - isl["x"], y - isl["y"]),
                                    radius=isl["radius"], edge=ISLAND_EDGE_M) if isl else 0.0)
            pts.append((rel.at(i, j), wgt))
    out = (pts, len(cols))
    if cache is not None:
        cache[key] = (rel, out)
    return out


def marsh_speckles(plan: Plan, e, top: float, extra: float) -> tuple[float, int, float]:
    """(pöttyarány, pöttyök száma, a mocsár aránya) a mocsár egy állapotában (a felső él `top`, a
    sziget többlete `extra`; marsh_state, island_extra): a sugáron belüli, vízszint fölötti
    rácspontok (MARSH_SPECKLE_STRIDE-onként, _speckle_lattice) közül a vizesek (a mocsár
    domborzata, _relief, a felső él alatt) összefüggő foltjai (4-szomszédság) és a száraz pontok
    foltjai közül a MARSH_SPECKLE_M2-nél kisebbek pontjai a vizes pontok számához mérve."""
    pts, w = _speckle_lattice(plan, e)
    state = [None if p is None else p[0] < top + extra * p[1] for p in pts]
    step = plan.grid.step * MARSH_SPECKLE_STRIDE
    n = len(state)
    seen = [False] * n
    small_cells = math.ceil(MARSH_SPECKLE_M2 / step ** 2)
    speck = count = 0
    for s0 in range(n):
        if seen[s0] or state[s0] is None:
            continue
        kind, stack, size = state[s0], [s0], 0
        seen[s0] = True
        while stack:
            c = stack.pop()
            size += 1
            ci = c % w
            for nb in (c - 1 if ci > 0 else -1, c + 1 if ci < w - 1 else -1, c - w, c + w):
                if 0 <= nb < n and not seen[nb] and state[nb] is kind:
                    seen[nb] = True
                    stack.append(nb)
        if size < small_cells:
            speck += size
            count += 1
    wet = sum(1 for v in state if v)
    land = sum(1 for v in state if v is not None)
    return (speck / wet if wet else 0.0), count, (wet / land if land else 0.0)


def check_marsh_speckles(plan: Plan) -> list[str]:
    """k7 (#491): a mocsár nem pontminta – a film és a visszatekerés kockáin (MARSH_FRAME_STEP-
    enként, ahol a mocsár ereje legalább MARSH_SPECKLE_AMOUNT) a mocsár állapotának
    (marsh_speckles) pöttyaránya legfeljebb MARSH_SPECKLE_MAX. Városfüggetlen: mocsár nélkül
    nincs mit mérni."""
    from ..marsh import island_extra, marsh_effects, marsh_state, marsh_year

    tl, out, water = plan.timeline, [], plan.meta["water_level"]
    for e in marsh_effects(tl):
        done: dict = {}
        worst = (0.0, 0, 0.0, 0)
        for f in range(tl.frame_start, tl.last_frame + 1, MARSH_FRAME_STEP):
            year = marsh_year(tl, e, f)
            top, amount = marsh_state(e, year, water)
            if amount < MARSH_SPECKLE_AMOUNT:
                continue
            state = (round(top, 2), round(island_extra(e, year), 2))
            if state not in done:
                done[state] = marsh_speckles(plan, e, *state)
            share, count, wet = done[state]
            if wet >= MARSH_SPECKLE_MIN_WET and (share, count) > worst[:2]:
                worst = (share, count, wet, f)
        share, count, wet, f = worst
        record("marsh_speckles", effect=f"marsh@{e.year:.0f}", frame=f,
               year=round(tl.year_at(f), 1) if f else None, share=round(share, 4), count=count,
               wet=round(wet, 4), states=len(done), limit=MARSH_SPECKLE_MAX)
        if share > MARSH_SPECKLE_MAX:
            out.append(f"{_clock(plan, f)}: a mocsár {share:.0%}-a pötty ({count} folt vagy "
                       f"sziget {MARSH_SPECKLE_M2 / 1e4:g} ha alatt; legfeljebb "
                       f"{MARSH_SPECKLE_MAX:.0%}): a mocsár éle a feltöltött, simított "
                       "domborzaton fusson (marsh.marsh_relief, MARSH_RELIEF_BLUR_M), ne a nyers "
                       "terepen")
    return out


def marsh_pattern_steps(plan: Plan, e, gated: bool = True) -> tuple[float, int]:
    """(a foltminta erejének legnagyobb változása 1 s alatt, a kezdő kocka) a mocsár
    visszatérésétől (marsh.return_span) a film végéig, a kép közepének látótávján
    (marsh.pattern_gate; `gated=False`: kapu nélkül, a k7-es állapot)."""
    from ..marsh import pattern_gate, return_span, scene_pool_band

    tl = plan.timeline
    span = return_span(tl, e)
    if span is None:
        return 0.0, 0
    gate = pattern_gate(tl, e, plan.track.values(), scene_pool_band(plan.meta)[:2])
    eff = {f: w * (g if gated else 1.0) for f, (w, g) in gate.items() if f >= span[0]}
    step, worst = 0.0, 0
    for f, v in eff.items():
        if (u := eff.get(f + tl.fps)) is not None and abs(u - v) > step:
            step, worst = abs(u - v), f
    return step, worst


def check_marsh_pattern(plan: Plan) -> list[str]:
    """k8 (#500): a visszapörgetés mocsara nem vált karaktert – a foltminta ereje
    (marsh.pattern_gate) a mocsár visszatérésétől a film végéig 1 s alatt legfeljebb
    MARSH_PATTERN_STEP_MAX-ot változik (a k7-ben 4:12-ről 4:13-ra 0 → 1). Mérés:
    `marsh_pattern`."""
    from ..marsh import MARSH_PATTERN_STEP_MAX, marsh_effects

    out = []
    for e in marsh_effects(plan.timeline):
        step, f = marsh_pattern_steps(plan, e)
        raw, _f = marsh_pattern_steps(plan, e, gated=False)
        record("marsh_pattern", effect=f"marsh@{e.year:.0f}", frame=f, step=round(step, 3),
               ungated=round(raw, 3), limit=MARSH_PATTERN_STEP_MAX)
        if step > MARSH_PATTERN_STEP_MAX:
            out.append(f"{_clock(plan, f)}: a mocsár foltmintája 1 s alatt {step:.0%}-ot vált "
                       f"(legfeljebb {MARSH_PATTERN_STEP_MAX:.0%}; marsh.pattern_gate, "
                       "MARSH_PATTERN_RAMP_S)")
    return out


# k11 (#517, kritika-szekesfehervar-k10 P2-1: a 965-ös nyitókép és a 966-os zárókép két különböző
# táj – a víz/nedves arány 21,6% és 36,3%; a k7 óta minden kör külön hangolta a záró mocsarat): ha a
# visszapörgetés a nyitás évére és kamerájába tér vissza, a mocsár shader-bemenetei (a felső él,
# az erő, a sziget többlete, a tó órája, a fák láthatósága, a foltminta kapuzott ereje) az utolsó
# MARSH_MIRROR_S-ben ugyanazok, mint a nyitókockán – legfeljebb MARSH_MIRROR_TOL eltéréssel
MARSH_MIRROR_S = 1.0
MARSH_MIRROR_TOL = 0.01
MARSH_MIRROR_CAMERA_M = 1.0  # a záró kamera ennyin belül a nyitóé (különben nincs tükör) …
# … Szfv k14 (#536/3): vagy a nyitókamera céltávolságának ennyi részén belül – a leszállás simítása
# (smooth_track) a zárókockán 1500 m-ről 1,1 m-t hagy (0,04°, a képen 1 px alatt), és az abszolút
# 1 m-es küszöb a tükör mérését csendben kikapcsolta volna
MARSH_MIRROR_CAMERA_REL = 0.001


def mirror_camera_tol(a) -> float:
    """A zárókamera legfeljebb ennyi méterre lehet a nyitótól (`a`: a nyitókocka kamerakulcsa)."""
    return max(MARSH_MIRROR_CAMERA_M, MARSH_MIRROR_CAMERA_REL * math.dist(a.location, a.target))


def same_camera(a, b) -> bool:
    """A két kamerakulcs ugyanaz a kép (mirror_camera_tol-on belül a hely és a célpont)."""
    tol = mirror_camera_tol(a)
    return math.dist(a.location, b.location) <= tol and math.dist(a.target, b.target) <= tol


def marsh_mirror(plan: Plan, e) -> list[tuple[str, int, float, float]]:
    """A mocsár shader-bemenetei, amelyek a zárás utolsó MARSH_MIRROR_S-ében eltérnek a nyitótól:
    (név, kocka, nyitó érték, záró érték); üres, ha egyeznek, vagy ha a zárás nem a nyitás képe
    (más év vagy kamera). A Blender ugyanezeket a kulcsokat kapja (build_scene: marsh_keys,
    island_keys, lake_keys, tree_alpha_keys, terrain.key_pool_gate)."""
    from ..marsh import (
        island_keys,
        keyed_value,
        lake_keys,
        marsh_keys,
        pattern_gate,
        scene_pool_band,
        tree_alpha_keys,
    )

    tl, water = plan.timeline, plan.meta["water_level"]
    k = plan.meta.get("vertical_exaggeration", 1.0)
    first, last = tl.frame_start, tl.last_frame
    a, b = plan.track.get(first), plan.track.get(last)
    if (last <= tl.frame_end or a is None or b is None
            or abs(tl.year_at(last) - tl.year_at(first)) > 1.0
            or not same_camera(a, b)):
        return []
    mk = marsh_keys(tl, e, water, k)
    gate = pattern_gate(tl, e, plan.track.values(), scene_pool_band(plan.meta)[:2])
    series = {
        "a mocsár felső éle": [(f, z) for f, z, _a in mk],
        "a mocsár ereje": [(f, v) for f, _z, v in mk],
        "a sziget többlete": island_keys(tl, e, k),
        "a tó órája": lake_keys(tl, e, water),
        "a fák láthatósága": tree_alpha_keys(tl, e, water),
        "a foltminta kapuzott ereje": [(f, w * g) for f, (w, g) in sorted(gate.items())],
    }
    out = []
    for name, keys in series.items():
        if not keys:
            continue
        v0 = keyed_value(keys, first)
        worst = max(((abs(keyed_value(keys, f) - v0), f)
                     for f in range(last - round(MARSH_MIRROR_S * tl.fps), last + 1)),
                    default=(0.0, last))
        if worst[0] > MARSH_MIRROR_TOL:
            out.append((name, worst[1], v0, keyed_value(keys, worst[1])))
    return out


def check_marsh_mirror(plan: Plan) -> list[str]:
    """k11 (#517): a zárás a nyitás tükre – a marsh_mirror eltérései hibák. Mérés:
    `marsh_mirror`."""
    from ..marsh import marsh_effects

    out = []
    for e in marsh_effects(plan.timeline):
        diffs = marsh_mirror(plan, e)
        record("marsh_mirror", effect=f"marsh@{e.year:.0f}", diffs=len(diffs),
               limit=MARSH_MIRROR_TOL)
        for name, f, v0, v1 in diffs:
            out.append(f"{_clock(plan, f)}: a zárásban {name} {v1:.3g}, a nyitókockán {v0:.3g} "
                       f"(legfeljebb {MARSH_MIRROR_TOL:g} eltérés): a zárás a nyitás tükre – a "
                       "visszatérő mocsár ugyanazon a kódúton, ugyanazokkal a paraméterekkel "
                       "álljon elő, mint a nyitásé (ne külön záró korláttal; marsh.pattern_gate, "
                       "marsh_years)")
    return out


# Szfv k14 (#536/3, kritika-szekesfehervar-k13 P3-3; Codex k13 P2, config/szekesfehervar.json:2591:
# a „zárás a nyitás tükre” a shader-bemeneteket veti össze, nem a képet): ha a film a nyitóképpel
# zárul (a visszatekerés végén megállás – `prologue_hold_s` –, vagy a telepesek `closing`
# tábora), a zárókép tartalma legalább CLOSING_IMAGE_S-ig a képen van – a kijelzett év a
# nyitókockáé, a záró tábor minden tárgya áll és a kép belsejében van –, és a zárókocka kamerája a
# nyitóé (same_camera). A kép eltérését (a zárókocka legfeljebb 1 szint) a
# felhős próbán a tools/probe_frames.py `--mirror` méri.
CLOSING_IMAGE_S = 1.0


def closing_image(plan: Plan) -> tuple[float, list[str]]:
    """(a film végéig tartó szakasz hossza s-ban, ahol a zárókép tartalma a képen van; az okok,
    amiért a szakasz előtte megszakad – a legkésőbbi elöl)."""
    from ..geo import centroid
    from ..settlers import item_level

    tl = plan.timeline
    first, last = tl.frame_start, tl.last_frame
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    year0 = int(tl.year_at(first))
    camp = [it for e in tl.effects if e.kind == "settlers" and (e.params or {}).get("closing")
            for it in e.items or []]
    start, why = last + 1, []
    for f in range(last, tl.frame_end, -1):
        if (k := plan.track.get(f)) is None:
            why.append(f"{_clock(plan, f)}: nincs kamerakulcs")
            break
        if int(tl.year_at(f)) != year0:
            why.append(f"{_clock(plan, f)}: a kijelzett év {int(tl.year_at(f))}, a nyitóé {year0}")
            break
        down = [it for it in camp if item_level(it, f) < 1.0]
        if down:
            why.append(f"{_clock(plan, f)}: a záró tábor {len(down)} tárgya még nem áll")
            break
        out = []
        for it in camp:
            x, y = centroid([tuple(p) for p in it["line"]])
            if not _inside(project(k, (x, y, plan.grid.sample(x, y)), lens_mm=lens,
                                   aspect=aspect), ANCIENT_INNER):
                out.append(it)
        if out:
            why.append(f"{_clock(plan, f)}: a záró tábor {len(out)} tárgya nincs a kép "
                       "belsejében")
            break
        start = f
    return (last + 1 - start) / tl.fps, why


def check_closing_image(plan: Plan) -> list[str]:
    """Szfv k14 (#536/3): a nyitóképpel záruló filmen (prologue_hold_s, vagy záró tábor) a zárókép
    tartalma legalább CLOSING_IMAGE_S-ig a képen, és a zárókocka kamerája a nyitóé. Mérés:
    `closing_image`."""
    tl = plan.timeline
    camp = any(e.kind == "settlers" and (e.params or {}).get("closing") for e in tl.effects)
    if not tl.prologue_frames or not (camp or getattr(tl, "prologue_hold_s", 0.0) > 0):
        return []
    out = []
    held, why = closing_image(plan)
    record("closing_image", seconds=round(held, 3), limit=CLOSING_IMAGE_S)
    if held < CLOSING_IMAGE_S - 1e-9:
        out.append(f"a zárókép tartalma (a nyitókocka éve, a záró tábor) csak {held:.2f} s-ig "
                   f"van a képen (legalább {CLOSING_IMAGE_S:g} s): {'; '.join(why) or '–'} – a "
                   "visszatekerés korábban érjen a kezdőévre (timeline.prologue_hold_s), a tábor "
                   "korábban nőjön ki (settlers.closing_rise)")
    a, b = plan.track.get(tl.frame_start), plan.track.get(tl.last_frame)
    if a is not None and b is not None and not same_camera(a, b):
        out.append(f"a zárókocka kamerája {math.dist(a.location, b.location):.1f} m-re (célpont: "
                   f"{math.dist(a.target, b.target):.1f} m) van a nyitóétól (legfeljebb "
                   f"{mirror_camera_tol(a):.1f} m): a zárás nem a nyitókép – a prológus "
                   "leszállása a nyitópózra érkezzen (camera_plan.prologue_settle)")
    return out


# k8 (#503): a mocsár látszó kockáin a tó színéből legfeljebb ennyi marad (a k7-ben 0,1: a
# MARSH_LAKE_TINT 0,9-es maradéka világoskék körvonalat rajzolt). k9 (#508, Codex k8 P2: az 1 s-os
# 1,0-es határ a 0..1-es órán semmit nem utasított el): a tó órájának kockánkénti változása
# másodpercre vetítve legfeljebb 1 / MARSH_LAKE_MIN_S – a teljes átmenet legalább ennyi idő (a
# MARSH_LAKE_LEAD_S = 1,5 s-os smoothstep legmeredekebb pontja 1,0/s; egy kockás váltás fps/s)
# Szfv k14 (#536/4, kritika-szekesfehervar-k13 P3-4: a tó 8 kocka alatt sötétedett, „kapcsolásnak
# hat”; a k13-as 1,1 s-os smoothstep csúcsa 1,36/s volt): 0,5 → 0,9 s – a 8 kockás (1/3 s-os)
# ablakban legfeljebb 0,37 az óra változása (a lineáris rámpán 1,1 s alatt 0,91/s)
MARSH_LAKE_RESIDUAL_MAX = 0.01
MARSH_LAKE_MIN_S = 0.9
MARSH_LAKE_STEP_MAX = 1.0 / MARSH_LAKE_MIN_S


def marsh_lake_residual(plan: Plan, e, keys=None) -> tuple[float, int | None, float]:
    """(a tó saját színének legnagyobb maradéka a mocsár látszó kockáin, a kockája, a tó
    órájának legnagyobb kockánkénti változása másodpercre vetítve, 1/s) a shader kulcsain
    (`keys`, alapból marsh.lake_keys):
    maradék = 1 − MARSH_LAKE_TINT · a tó órája, ahol a mocsár ereje legalább MARSH_LAKE_ON."""
    from ..marsh import (
        MARSH_LAKE_ON,
        MARSH_LAKE_TINT,
        keyed_value,
        lake_keys,
        marsh_state,
        marsh_years,
    )

    tl, water = plan.timeline, plan.meta["water_level"]
    keys = lake_keys(tl, e, water) if keys is None else keys
    worst, at = 0.0, None
    vals = []
    for k, y in enumerate(marsh_years(tl, e)):
        f = tl.frame_start + k
        v = keyed_value(keys, f)
        vals.append(v)
        if (marsh_state(e, y, water)[1] >= MARSH_LAKE_ON
                and (r := 1.0 - MARSH_LAKE_TINT * v) > worst):
            worst, at = r, f
    step = max((abs(b - a) for a, b in zip(vals, vals[1:], strict=False)), default=0.0) * tl.fps
    return worst, at, step


def check_marsh_lakes(plan: Plan) -> list[str]:
    """k8 (#503, kritika-szekesfehervar-k7 P3-1): a mocsár idején a tó nem látszik át rajta –
    ahol a mocsár ereje legalább MARSH_LAKE_ON, a tó saját színéből legfeljebb
    MARSH_LAKE_RESIDUAL_MAX marad (marsh.lake_keys, MARSH_LAKE_TINT), és a tó órája 1 s alatt
    kockánként legfeljebb MARSH_LAKE_STEP_MAX/fps-et vált (nem egy kockán sötétedik). Mérés:
    `marsh_lakes`."""
    from ..marsh import marsh_effects

    out = []
    for e in marsh_effects(plan.timeline):
        worst, f, step = marsh_lake_residual(plan, e)
        record("marsh_lakes", effect=f"marsh@{e.year:.0f}", frame=f, residual=round(worst, 4),
               step=round(step, 3), limit=MARSH_LAKE_RESIDUAL_MAX)
        if worst > MARSH_LAKE_RESIDUAL_MAX:
            out.append(f"{_clock(plan, f)}: a tó saját színéből {worst:.0%} látszik a mocsárban "
                       f"(legfeljebb {MARSH_LAKE_RESIDUAL_MAX:.0%}): a tó a mocsár előtt vegye fel "
                       "a vízfolt színét (marsh.lake_keys, MARSH_LAKE_TINT)")
        if step > MARSH_LAKE_STEP_MAX:
            out.append(f"a tó színe másodpercenként {step:.1f}-del vált (legfeljebb "
                       f"{MARSH_LAKE_STEP_MAX:.1f}, azaz legalább {MARSH_LAKE_MIN_S:g} s-os "
                       "átmenet; marsh.MARSH_LAKE_LEAD_S)")
    return out


# k10 (#511, kritika-szekesfehervar-k9 P2-1: 4:04,6–4:06,0 között – a mocsár visszatérése előtti
# 1,1 s-ban – a jobb szélen világoskék, mozaikos tó): a visszapörgetésben a mocsár első kockája
# előtti MARSH_LAKE_SCREEN_S-ben a képen látszó víz legfeljebb MARSH_LAKE_LIGHT_MAX része maradhat
# MARSH_LAKE_DARK alatti tinttel. k11 (#516): csak a mocsár tavai (marsh.marsh_lake_cover) – a
# természetes, a mocsáron túl is nyúló tó a saját színén marad, nem mérjük. Szfv k13 (#532/2):
# 1,25 → 0,5 s – a k9-es mozaik oka (a tó foltokban vette fel a mocsár színét) a k12 óta nincs
# (#528c: a tó egy színnel sötétedik), és a gyors visszapörgetésben (1910–1840 kb. 0,9 s) az 1,25
# s-os sáv a tavat 1930-ban már sötétnek kérte, a kritika (k12 P3-2) viszont 1910-ig nyílt vizet
# (check_marsh_lake_open). Szfv k14 (#537, Codex k13 P2): a közös sáv újra 1,25 s
# (marsh.MARSH_LAKE_SCREEN_S); a rövidebb a mocsár explicit `params.lake_screen_s`-e
# (marsh.lake_screen_s; a config csak `lake_open_until`-lal fogadja el)
from ..marsh import MARSH_LAKE_SCREEN_S  # noqa: E402

MARSH_LAKE_DARK = 0.5
MARSH_LAKE_LIGHT_MAX = 0.05
MARSH_LAKE_SCREEN_STEP = 3  # kocka
MARSH_LAKE_SCREEN_TEXELS = 4000  # legfeljebb ennyi vizes texelt vetít kockánként


def water_texels(plan: Plan, e=None, limit: int = MARSH_LAKE_SCREEN_TEXELS * 8
                 ) -> list[tuple[float, float, float]]:
    """A vízmaszk (meta.landcover.water) vizes texelei minden 2. sorban és oszlopban, legfeljebb
    `limit` darab: (x, y, a mocsár tavainak lefedettsége 0..1 – marsh.marsh_lake_cover; `e`
    nélkül 0). Üres, ha nincs vízmaszk."""
    from ..marsh import marsh_lake_cover
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if not lc.get("water") or not (path := plan.scene_dir / lc["water"]).exists():
        return []
    cache = getattr(plan, "cache", None)
    key = ("water_texels", id(e), limit)
    if cache is not None and key in cache:
        return cache[key]
    img = decode_png(path.read_bytes())
    w, h, c, data = img.width, img.height, img.channels, img.data
    x0, y0, x1, y1 = lc["extent"]
    red = data[0::c]
    cover = (marsh_lake_cover(e, red, (w, h), lc["extent"], top_down=True) if e is not None
             else None)
    wet = [(x0 + (i + 0.5) / w * (x1 - x0), y1 - (j + 0.5) / h * (y1 - y0),
            cover[j * w + i] / 255.0 if cover else 0.0)
           for j in range(0, h, 2) for i in range(0, w, 2) if red[j * w + i] > 127]
    out = wet[::max(1, len(wet) // limit)]
    if cache is not None:
        cache[key] = out
    return out


def marsh_lake_screen(plan: Plan, e, keys=None) -> tuple[float, int | None, int]:
    """(a képen látszó mocsári tó – marsh_lake_cover – világos, MARSH_LAKE_DARK alatti tintű része
    a legrosszabb kockán, a kocka, a mért kockák száma) a visszapörgetés mocsár előtti
    MARSH_LAKE_SCREEN_S-ében."""
    from ..marsh import (
        MARSH_LAKE_ON,
        keyed_value,
        lake_keys,
        lake_screen_s,
        marsh_state,
        marsh_years,
    )

    tl, water = plan.timeline, plan.meta["water_level"]
    first = next((f for f, y in enumerate(marsh_years(tl, e), tl.frame_start)
                  if f > tl.frame_end and marsh_state(e, y, water)[1] >= MARSH_LAKE_ON), None)
    lakes = [t for t in water_texels(plan, e) if t[2] > 0.5]
    if first is None or not lakes:
        return 0.0, None, 0
    keys = lake_keys(tl, e, water) if keys is None else keys
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    worst, at, n = 0.0, None, 0
    lo = max(tl.frame_end + 1, first - round(lake_screen_s(e, MARSH_LAKE_SCREEN_S) * tl.fps))
    for f in range(lo, first, MARSH_LAKE_SCREEN_STEP):
        if (k := plan.track.get(f)) is None:
            continue
        clock = keyed_value(keys, f)
        seen = light = 0
        for x, y, cover in lakes:
            if _in_frame(project(k, (x, y, water), lens_mm=lens, aspect=aspect)):
                seen += 1
                light += clock * cover < MARSH_LAKE_DARK
        n += 1
        if seen and light / seen > worst:
            worst, at = light / seen, f
    return worst, at, n


def lake_open_gap_s(plan: Plan, e) -> float | None:
    """Szfv k15 (#541, Codex k14 config.py:885): a visszapörgetésben a `params.lake_open_until`
    éve és a mocsár első (MARSH_LAKE_ON erejű) kockája közti idő (s), vagy None."""
    from ..marsh import MARSH_LAKE_ON, lake_open_until, marsh_state, marsh_years

    if (until := lake_open_until(e)) is None:
        return None
    tl, water = plan.timeline, plan.meta["water_level"]
    years = list(enumerate(marsh_years(tl, e), tl.frame_start))
    first = next((f for f, y in years if f > tl.frame_end
                  and marsh_state(e, y, water)[1] >= MARSH_LAKE_ON), None)
    opened = max((f for f, y in years if f > tl.frame_end and (first is None or f < first)
                  and y >= until), default=None)
    if first is None or opened is None:
        return None
    return (first - opened) / tl.fps


def _lake_screen_override(plan: Plan, e) -> list[str]:
    """A `params.lake_screen_s` (a közösnél rövidebb sáv) csak akkor, ha a nyílt tó éve és a mocsár
    visszatérése közt a közös sáv és a legrövidebb átmenet (MARSH_LAKE_MIN_S) nem fér el, és a sáv
    belefér a kettő közti időbe (Szfv k15, #541, Codex k14)."""
    from ..marsh import lake_screen_s

    if "lake_screen_s" not in (getattr(e, "params", None) or {}):
        return []
    own, gap = lake_screen_s(e, MARSH_LAKE_SCREEN_S), lake_open_gap_s(plan, e)
    record("marsh_lake_screen_override", effect=f"marsh@{e.year:.0f}", screen_s=own,
           gap_s=None if gap is None else round(gap, 3))
    if gap is None:
        return [f"a mocsár ({e.year:.0f}) params.lake_screen_s-e ({own:g} s) nem igazolható: a "
                "visszapörgetésben nincs lake_open_until → mocsár átmenet"]
    if gap >= MARSH_LAKE_SCREEN_S + MARSH_LAKE_MIN_S:
        return [f"a mocsár ({e.year:.0f}) params.lake_screen_s-e ({own:g} s) fölösleges: a nyílt "
                f"tó és a mocsár közt {gap:.2f} s van, a közös {MARSH_LAKE_SCREEN_S:g} s-os sáv "
                f"és a {MARSH_LAKE_MIN_S:g} s-os átmenet elfér – töröld"]
    if own > gap:
        return [f"a mocsár ({e.year:.0f}) params.lake_screen_s-e ({own:g} s) hosszabb, mint a "
                f"nyílt tó és a mocsár közti {gap:.2f} s"]
    return []


def check_marsh_lake_screen(plan: Plan) -> list[str]:
    """k10 (#511): a visszapörgetésben a mocsár visszatérése előtt nincs világoskék mocsári tó a
    képen (marsh_lake_screen ≤ MARSH_LAKE_LIGHT_MAX). Mérés: `marsh_lake_screen`."""
    from ..marsh import lake_lead_s, marsh_effects

    out = []
    for e in marsh_effects(plan.timeline):
        out += _lake_screen_override(plan, e)
        share, f, n = marsh_lake_screen(plan, e)
        record("marsh_lake_screen", effect=f"marsh@{e.year:.0f}", frame=f, light=round(share, 4),
               frames=n, limit=MARSH_LAKE_LIGHT_MAX)
        if share > MARSH_LAKE_LIGHT_MAX:
            out.append(f"{_clock(plan, f)}: a visszapörgetésben a mocsár előtt a képen látszó "
                       f"mocsári tó {share:.0%}-a világos (a tó tintje {MARSH_LAKE_DARK:g} alatt, "
                       f"legfeljebb {MARSH_LAKE_LIGHT_MAX:.0%}): a mocsár effekt "
                       f"params.lake_lead_s-e ({lake_lead_s(e):g} s) legyen hosszabb")
    return out


# Szfv k15 (#540, kritika-szekesfehervar-k14 P3: a tó világoskékje 10 kocka alatt fogyott el; a
# k14-es felhős próbán a képen látszó kék vízpixel – B > 150, B − R > 25 – a tó órájának
# MARSH_LAKE_BLUE sávjában fogy 90%-ról 1% alá): a tó minden olyan átmenete, amelynek közepén a
# mocsári tó a képen van, legalább MARSH_LAKE_BLUE_MIN_FRAMES kockát tölt a sávban (a k14-es
# lineáris rámpán 10 kocka, a k15-ös térdesen 12; marsh.lake_ramp). Szfv k16 (#557, Codex k15
# event_checks.py:781: a sáv a k14-es kritikából becsült, a k15-ös p15l próbán a kék a 0,06–0,21
# sávban fogyott el – a plan_check teljesült, a kép nem): a sáv az effekt saját, a kész képen mért
# kalibrációja (`params.lake_blue`, marsh.lake_blue; tools/probe_frames.py --lake-blue), a közös
# MARSH_LAKE_BLUE csak kalibráció nélküli becslés
MARSH_LAKE_BLUE = (0.04, 0.43)
MARSH_LAKE_BLUE_MIN_FRAMES = 11


def lake_blue_runs(vals: list[float], band: tuple[float, float]) -> list[tuple[int, int, bool]]:
    """A tó órájának (`vals`, kockánként) a `band` sávon át- vagy beleérő szakaszai: (az első
    sávbeli kocka indexe – üres szakasznál az átlépés utáni kocka –, a sávbeli kockák száma, a film
    széle vágja-e). Szfv k16 (#557, Codex k15 event_checks.py:801): a sávot egy kocka alatt
    átugró átmenet 0 kockás szakasz, nem kimaradó; a film szélén kezdődő vagy végződő (csonka)
    sávbeli szakasz is szakasz. A sávba be- és ugyanoda visszalépő (nem átmenő) szakasz nem."""
    lo, hi = band

    def side(v: float) -> int:
        return -1 if v <= lo else 1 if v >= hi else 0

    out, last = [], None  # last: az utolsó sávon kívüli kocka (index, oldal)
    for k, v in enumerate(vals):
        if (sd := side(v)) == 0:
            continue
        if last is None:
            if k > 0:  # a film eleje a sávban: csonka
                out.append((0, k, True))
        elif last[1] != sd:
            out.append((last[0] + 1, k - last[0] - 1, False))
        last = (k, sd)
    if vals and side(vals[-1]) == 0:
        a = 0 if last is None else last[0] + 1
        if last is not None or not out:
            out.append((a, len(vals) - a, True))
    return out


def marsh_lake_blue(plan: Plan, e, keys=None) -> list[tuple[int, int]]:
    """A tó órájának (marsh.lake_keys) az effekt kék sávján (marsh.lake_blue) átmenő szakaszai
    (lake_blue_runs: a sávot átugró 0 kockás és a film szélén csonka szakasz is), amelyek közepén
    a mocsári tó (marsh_lake_cover > 0,5) látszik a képen: (első kocka, kockaszám)."""
    from ..marsh import keyed_value, lake_blue, lake_keys

    tl, water = plan.timeline, plan.meta["water_level"]
    keys = lake_keys(tl, e, water) if keys is None else keys
    lakes = [t for t in water_texels(plan, e) if t[2] > 0.5][::8]
    if not lakes:
        return []
    frames = range(tl.frame_start, tl.last_frame + 1)
    vals = [keyed_value(keys, f) for f in frames]
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    out = []
    for a, n, _cut in lake_blue_runs(vals, lake_blue(e, MARSH_LAKE_BLUE)):
        mids = {frames[min(a + max(n - 1, 0) // 2, len(frames) - 1)], frames[max(a - 1, 0)]}
        if any((mid := plan.track.get(f)) is not None and any(
                _in_frame(project(mid, (x, y, water), lens_mm=lens, aspect=aspect))
                for x, y, _c in lakes) for f in sorted(mids)):
            out.append((frames[min(a, len(frames) - 1)], n))
    return out


def check_marsh_lake_blue(plan: Plan) -> list[str]:
    """Szfv k15 (#540): a képen látszó mocsári tó kékje nem villan el – az átmenet legalább
    MARSH_LAKE_BLUE_MIN_FRAMES kockát tölt a MARSH_LAKE_BLUE sávban. Mérés: `marsh_lake_blue`."""
    from ..marsh import lake_blue, marsh_effects

    out = []
    for e in marsh_effects(plan.timeline):
        runs = marsh_lake_blue(plan, e)
        worst = min(runs, key=lambda r: r[1], default=None)
        record("marsh_lake_blue", effect=f"marsh@{e.year:.0f}", runs=len(runs),
               frame=worst[0] if worst else None, frames=worst[1] if worst else None,
               limit=MARSH_LAKE_BLUE_MIN_FRAMES)
        lo, hi = lake_blue(e, MARSH_LAKE_BLUE)
        for f, n in runs:
            if n < MARSH_LAKE_BLUE_MIN_FRAMES:
                out.append(f"{_clock(plan, f)}: a tó kékje {n} kocka alatt fogy el (a tó órája "
                           f"{lo:g}–{hi:g} között; legalább {MARSH_LAKE_BLUE_MIN_FRAMES}) – "
                           "marsh.lake_ramp / params.lake_lead_s, vagy lassabb visszapörgetés")
    return out


# Szfv k13 (#532/2, kritika-szekesfehervar-k12 P3-2: 4:02–4:03 a Velencei-tó már 1966 és 1946 között
# szürkült; ellenőrzés: a világoskék pixelszám 1910-ig a 1966-os ±10%-a): a `params.lake_open_until`
# évéig a tó órája (marsh.lake_keys: 0 a saját szín, 1 a mocsár vize) legfeljebb MARSH_LAKE_OPEN_MAX
MARSH_LAKE_OPEN_MAX = 0.1


def check_marsh_lake_open(plan: Plan) -> list[str]:
    """Szfv k13 (#532/2): a mocsár tava a `params.lake_open_until` évéig (a film és a
    visszapörgetés minden kockáján) a saját színén van – a tó órája legfeljebb
    MARSH_LAKE_OPEN_MAX."""
    from ..marsh import keyed_value, lake_keys, lake_lead_s, lake_open_until, marsh_effects

    tl, out = plan.timeline, []
    for e in marsh_effects(tl):
        if (until := lake_open_until(e)) is None:
            continue
        keys = lake_keys(tl, e, plan.meta["water_level"])
        worst = max(((keyed_value(keys, f), f) for f in range(tl.frame_start, tl.last_frame + 1)
                     if tl.year_at(f) >= until), default=(0.0, None))
        if worst[0] > MARSH_LAKE_OPEN_MAX:
            out.append(f"{_clock(plan, worst[1])} ({tl.year_at(worst[1]):.0f}): a tó már a "
                       f"mocsár színe felé jár ({worst[0]:.2f}, {until:g}-ig legfeljebb "
                       f"{MARSH_LAKE_OPEN_MAX:g}) – a mocsár params.lake_lead_s-e "
                       f"({lake_lead_s(e):g} s) legyen rövidebb")
    return out


# k11 (#516, kritika-szekesfehervar-k10 P1-1: 4:04,7–4:05,6 között a Velencei-tavon egy-egy kockára
# csíkos világoskék minta; a jelölt felhős próbán – probe-k11a, bíbor vízsík – a csíkok a vízsík
# színét mutatták): a vízmaszkos jelenetben a vízsík nyugalomban WATER_PLANE_DROP_M − WET_DEPTH_M
# méterrel a meder alatt van, és csak az árvíz emeli fel. Ha nyugalomban is renderelődik, a távoli
# képeken a mélységpuffer felbontása (a kamera-mélység² / (clip_start · 2^WATER_ZFIGHT_BITS)) a
# két felület távolságánál durvább, és a sík a meder helyén kockánként, csíkosan átvillan. A
# vízsík rejtett, ha nincs árvíz (flood.plane_hidden); a mérés minden WATER_ZFIGHT_STEP. kockán a
# látszó víz azon részét adja, ahol a felbontás WATER_ZFIGHT_MARGIN-nel sem fér a résbe
WATER_ZFIGHT_BITS = 24
WATER_ZFIGHT_CLIP_M = 10.0  # blender/scenekit/camera.FAR_CLIP_START_M (a teszt összeveti)
WATER_ZFIGHT_MARGIN = 2.0
WATER_ZFIGHT_STEP = 12
WATER_ZFIGHT_MAX = 0.01
WATER_ZFIGHT_TEXELS = 1500


def water_zfight(plan: Plan, hidden: bool | None = None) -> tuple[float, int | None, int]:
    """(a látszó víz z-fightingra hajlamos része a legrosszabb kockán, a kocka, a mért kockák
    száma): ahol a nyugalmi vízsík renderelődik (`hidden`, alapból flood.plane_hidden), árvíz
    nélkül, és a vízmaszk texelének kamera-mélységén a mélységfelbontás · WATER_ZFIGHT_MARGIN
    nagyobb, mint a meder és a sík távolsága a nézés irányában."""
    from ..flood import WATER_PLANE_DROP_M, WET_DEPTH_M, flood_frames, plane_alpha, plane_hidden

    tl, water = plan.timeline, plan.meta["water_level"]
    ex = plan.meta.get("vertical_exaggeration", 1.0)
    film = range(tl.frame_start, tl.frame_end + 1)
    keyed = bool(flood_frames(tl, film))  # kulcs nélkül a sík teljes alfával renderelődik
    texels = water_texels(plan, None, WATER_ZFIGHT_TEXELS)
    if not texels:
        return 0.0, None, 0
    if (plane_hidden(tl, WATER_PLANE_DROP_M, film) if hidden is None else hidden):
        return 0.0, None, 0
    gap = WATER_PLANE_DROP_M - WET_DEPTH_M
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    worst, at, n = 0.0, None, 0
    for f in range(tl.frame_start, tl.last_frame + 1, WATER_ZFIGHT_STEP):
        if (k := plan.track.get(f)) is None:
            continue
        # Szfv k12 (#529, Codex k11 event_checks.py:656): a jelenet kulcsolt átlátszósága szerint
        # (flood.plane_alpha, effects.build_effects ugyanezt írja), nem az „árvíz van” szabályból
        if keyed and plane_alpha(tl, f, ex, WATER_PLANE_DROP_M) <= 0.0:
            continue
        fwd = [t - c for t, c in zip(k.target, k.location, strict=True)]
        norm = math.hypot(*fwd) or 1.0
        fwd = [v / norm for v in fwd]
        sep = gap * abs(fwd[2])
        seen = risky = 0
        for x, y, _c in texels:
            if not _in_frame(project(k, (x, y, water), lens_mm=lens, aspect=aspect)):
                continue
            seen += 1
            z = sum((p - c) * d for p, c, d in zip((x, y, water), k.location, fwd, strict=True))
            risky += z * z / (WATER_ZFIGHT_CLIP_M * 2 ** WATER_ZFIGHT_BITS) \
                * WATER_ZFIGHT_MARGIN > sep
        n += 1
        if seen and risky / seen > worst:
            worst, at = risky / seen, f
    return worst, at, n


def check_water_zfight(plan: Plan) -> list[str]:
    """k11 (#516): a víz nem villog kockánként – a nyugalmi vízsík nem renderelődik ott, ahol a
    mélységpuffer nem választja el a medertől (water_zfight ≤ WATER_ZFIGHT_MAX). Mérés:
    `water_zfight`."""
    share, f, n = water_zfight(plan)
    record("water_zfight", frame=f, share=round(share, 4), frames=n, limit=WATER_ZFIGHT_MAX)
    if share > WATER_ZFIGHT_MAX:
        return [f"{_clock(plan, f)}: a képen látszó víz {share:.0%}-án a nyugalmi vízsík a meder "
                "alatt a mélységpuffer felbontásán belül van, és kockánként, csíkosan átvillan "
                f"(legfeljebb {WATER_ZFIGHT_MAX:.0%}): árvíz nélkül a vízsík a kamera elől "
                "legyen rejtett (visible_camera, flood.plane_hidden, effects.build_effects; a "
                "renderből ne vedd ki: árnyék), ne a víz színét hangold"]
    return []


# k10 (#515, kritika-szekesfehervar-k9 P3-1: 5916-on a 0–10. oszlop 5,5 szinttel világosabb a
# 10–30.-nál): a bal képszél a mocsár sugarán túli, fogyó (mud_reach) sávba esett – ott a mélyen
# fekvő terep 0,33, beljebb 0,84 erővel volt mocsár. A mocsaras kockákon a kép szélső
# MARSH_EDGE_STRIP sávjában a mély terep (a mocsár szintje alatt) átlagos hatótávja legfeljebb
# MARSH_EDGE_DROP-pal kisebb, mint a mellette lévő MARSH_EDGE_INNER sávban
MARSH_EDGE_STRIP = 10 / 480
MARSH_EDGE_INNER = (10 / 480, 30 / 480)
MARSH_EDGE_DROP = 0.1
MARSH_EDGE_STEP = 6  # kockánként
MARSH_EDGE_ROWS = 24


def marsh_edge_band(plan: Plan, e) -> tuple[float, int, int]:
    """(a szélső és a belső sáv mély terepének legnagyobb hatótáv-különbsége, a kocka, a mért
    kockák száma) a mocsaras kockákon (marsh_year < a lecsapolás vége): a képpontok sugara a
    mocsár szintjének síkjáig (screen_motion.ray), ahol a terep a szint alatt van."""
    from .. import formulas
    from ..marsh import MARSH_REACH_EDGE_M, marsh_year
    from ..screen_motion import ray

    tl, grid = plan.timeline, plan.grid
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    end = e.year + e.years
    worst, at, n = 0.0, 0, 0
    for f in range(tl.frame_start, tl.last_frame + 1, MARSH_EDGE_STEP):
        if marsh_year(tl, e, f) >= end or (k := plan.track.get(f)) is None:
            continue

        def reach(sx: float, k=k) -> float | None:
            got = []
            for r in range(MARSH_EDGE_ROWS):
                sy = 0.15 + 0.7 * (r + 0.5) / MARSH_EDGE_ROWS
                o, d = ray(k, sx, sy, lens_mm=lens, aspect=aspect)
                if d[2] >= 0:
                    continue
                t = (o[2] - e.level) / -d[2]
                x, y = o[0] + d[0] * t, o[1] + d[1] * t
                if grid.sample(x, y) < e.level:
                    got.append(formulas.mud_reach(formulas.NUM, math.hypot(x - e.x, y - e.y),
                                                  radius=e.radius, edge=MARSH_REACH_EDGE_M))
            return sum(got) / len(got) if len(got) >= 3 else None

        n += 1
        for edge, inner in ((MARSH_EDGE_STRIP / 2, sum(MARSH_EDGE_INNER) / 2),
                            (1 - MARSH_EDGE_STRIP / 2, 1 - sum(MARSH_EDGE_INNER) / 2)):
            a, b = reach(edge), reach(inner)
            if a is not None and b is not None and b - a > worst:
                worst, at = b - a, f
    return worst, at, n


def check_marsh_edge_band(plan: Plan) -> list[str]:
    """k10 (#515): a mocsár a képszélig ér – a szélső sáv mély terepe nem esik a mocsár sugarán
    túli, fogyó sávba (marsh_edge_band ≤ MARSH_EDGE_DROP). Mérés: `marsh_edge_band`."""
    from ..marsh import marsh_effects

    out = []
    for e in marsh_effects(plan.timeline):
        drop, f, n = marsh_edge_band(plan, e)
        record("marsh_edge_band", effect=f"marsh@{e.year:.0f}", frame=f, drop=round(drop, 3),
               frames=n, limit=MARSH_EDGE_DROP)
        if drop > MARSH_EDGE_DROP:
            out.append(f"{_clock(plan, f)}: a kép szélén a mocsár {drop:.0%}-kal gyengébb, mint "
                       f"beljebb (legfeljebb {MARSH_EDGE_DROP:.0%}): a szélső sáv a mocsár "
                       f"sugarán ({e.radius:g} m) túli, fogyó sávba esik – a sugár érje el a "
                       "képen látszó mély terepet")
    return out


DATED_WATER_BEFORE = 1800.0  # k9 (#509): ez előtt nincs mesterséges (egyenes partú) tó a képen
DATED_WATER_STEP = 12  # a látszás mintavétele (kocka)


def dated_water_bare(data, w: int, h: int, c: int) -> int:
    """A kód nélküli (alfa 0) pixelek száma, amelyeknek egy 8-szomszédja vizes (R > 0)."""
    wet = [bytes(data[j * w * c:(j + 1) * w * c:c]) for j in range(h)]
    code = [bytes(data[j * w * c + c - 1:(j + 1) * w * c:c]) for j in range(h)]
    nz = bytes([0] + [1] * 255)
    rows = [int.from_bytes(r.translate(nz), "big") for r in wet]
    full = (1 << (8 * w)) - 1  # pixelenként egy bájt (0/1)
    bare = 0
    for j in range(h):
        near = 0
        for y in (j - 1, j, j + 1):
            if 0 <= y < h and rows[y]:
                near |= rows[y] | (rows[y] << 8 & full) | rows[y] >> 8
        if near:
            empty = int.from_bytes(code[j].translate(bytes([1] + [0] * 255)), "big")
            bare += bin(near & empty).count("1")
    return bare


def check_dated_water(plan: Plan, straight: list | None = None) -> list[str]:
    """k9 (#509, kritika-szekesfehervar-k8 P3-1: 1314-ben és 1224-ben téglalap alakú halastavak):
    DATED_WATER_BEFORE előtti kockán nincs mesterséges tó a képen. (1) A mesterséges tavak rétege
    (meta.landcover.dated_water, scene.dated_water_layer) a legkorábbi kódja szerint sem látszik
    ilyen kockán (a shader képlete: layer_shown a réteg óráján); (2) a vízmaszkban maradt egyenes
    partú tó (meta.landcover.straight_water, vagy a `straight` lista) középpontja egyetlen ilyen
    kockán sincs a képen. Csak `dated_water` konfiggal (a meta mezői); mérés: `dated_water`."""
    from ..formulas import NUM, layer_shown
    from ..landuse import layer_clock, layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if not lc.get("dated_water") and straight is None:
        return []
    tl, out = plan.timeline, []
    code = layer_code_from_meta(lc)
    early = [f for f in range(tl.frame_start, tl.last_frame + 1)
             if tl.year_at(f) < DATED_WATER_BEFORE]
    # k10 (#511): a réteg a saját évéig (a konfig dated_water.year-je) sem látszik, a
    # visszapörgetésben sem
    until = float(lc.get("dated_water_year") or DATED_WATER_BEFORE)
    before = [f for f in range(tl.frame_start, tl.last_frame + 1) if tl.year_at(f) < until]
    first, shown, bare = None, [], 0
    if (name := lc.get("dated_water")) and (path := plan.scene_dir / name).exists():
        img = decode_png(path.read_bytes())
        c, w, h, data = img.channels, img.width, img.height, img.data
        codes = [data[i + 3] for i in range(0, len(data), c) if data[i] > 127]
        if codes:
            first = code.decode(min(codes))
            shown = [f for f in before
                     if layer_shown(NUM, layer_clock(tl, f, code), first, code.fade) > 0.01]
        # k10 (#511, Codex k9 P2): a lineárisan mintázott vízfedés lábnyomán (a fedett pixel
        # 8-szomszédja) a Closest kód sem 0 – a 0-s kód a legkorábbi idő (halvány tókörvonal)
        bare = dated_water_bare(data, w, h, c)
    if shown:
        out.append(f"{_clock(plan, shown[0])}: a mesterséges tavak rétege "
                   f"{tl.year_at(shown[0]):.0f}"
                   f"-ben már látszik ({len(shown)} kocka {until:.0f} előtt) – a "
                   "konfig dated_water.year-je legalább ennyi legyen, futtasd a prepare-t")
    if bare:
        out.append(f"a mesterséges tavak rétegének {bare} pixele a vízfedés mellett kód nélküli: "
                   "a 0-s kód a legkorábbi idő, a tó körvonala az építése előtt is látszik – a kód "
                   "a fedett pixelek 8-szomszédjára is kerüljön (scene.dated_water_layer)")
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    water = plan.meta["water_level"]
    seen = []
    for x, y, share in (lc.get("straight_water", []) if straight is None else straight):
        for f in early[::DATED_WATER_STEP]:
            if (k := plan.track.get(f)) is not None and _in_frame(
                    project(k, (x, y, water), lens_mm=lens, aspect=aspect)):
                seen.append((f, x, y, share))
                break
    for f, x, y, share in seen[:5]:
        out.append(f"{_clock(plan, f)}: egyenes partú tó ({x:.0f}, {y:.0f}; a kerület "
                   f"{share:.0%}-a "
                   f"egyenes) látszik {tl.year_at(f):.0f}-ben – mesterséges: a konfig dated_water "
                   "szabálya sorolja be (címke, alak vagy `ids`), ne a határt lazítsd")
    record("dated_water", first=first, shown=len(shown), straight=len(seen), bare=bare,
           limit=until)
    return out


def check_marsh_trees(plan: Plan, keys=None) -> list[str]:
    """k9 (#507, kritika-szekesfehervar-k8 P2-3: a záró mocsár 471 világos pöttye a felhős
    próbakockán a mocsár vizén álló fák voltak): ahol a mocsár ereje legalább
    marsh.MARSH_TREE_ON, a mocsárzóna fáinak láthatósága (a Blender kulcsai, marsh.tree_alpha_keys,
    vagy `keys`) legfeljebb MARSH_TREE_ALPHA_MAX. Mérés: `marsh_trees`."""
    from ..marsh import (
        MARSH_TREE_ALPHA_MAX,
        MARSH_TREE_ON,
        keyed_value,
        marsh_effects,
        marsh_state,
        marsh_years,
        tree_alpha_keys,
    )

    tl, water, out = plan.timeline, plan.meta["water_level"], []
    for e in marsh_effects(tl):
        ks = tree_alpha_keys(tl, e, water) if keys is None else keys
        worst, at = 0.0, None
        for k, y in enumerate(marsh_years(tl, e)):
            f = tl.frame_start + k
            if marsh_state(e, y, water)[1] >= MARSH_TREE_ON and (a := keyed_value(ks, f)) > worst:
                worst, at = a, f
        record("marsh_trees", effect=f"marsh@{e.year:.0f}", frame=at, alpha=round(worst, 4),
               limit=MARSH_TREE_ALPHA_MAX)
        if worst > MARSH_TREE_ALPHA_MAX:
            out.append(f"{_clock(plan, at)}: a mocsár vizén fák állnak ({worst:.0%} látszik, "
                       f"legfeljebb {MARSH_TREE_ALPHA_MAX:.0%}): a kritikus-renderen világos "
                       "pöttyök (marsh.tree_alpha_keys, terrain.fading_tree_materials)")
    return out


def check_marsh_pools(plan: Plan, *, band: tuple[float, float] | None = None) -> list[str]:
    """k5 (#476, kritika-szekesfehervar-k4 P1-2): a mocsár vízfoltjai a képen nem zsugorodnak
    szemcsévé. MARSH_FRAME_STEP kockánként, ahol a mocsár ereje > 0: a látható mocsár pontjain
    (_marsh_points) egy folt (1 / MARSH_POOL_SCALE m) a pont távolságán (Codex k5 P2: nem a
    célpontén, a shader is pontonként keveri) és a jelenet lencséjével (Codex k5 P2: nem a HUD
    35 mm-es kamerájáéval) legalább MARSH_POOL_MIN_PX széles, vagy ott a minta már összefüggő víz
    (marsh.pool_far ≥ POOL_MERGED). Hiba, ha a szemcsés pontok a látható terep legalább
    MARSH_SCREEN_MIN-ét adják. A `band` (near, far) alapból marsh.scene_pool_band – a shader
    sávja; ezzel a kettő csak akkor térhet el, ha a konstansok vagy a formátum változik."""
    from ..marsh import (
        MARSH_POOL_MIN_PX,
        POOL_MERGED,
        marsh_effects,
        marsh_state,
        marsh_year,
        pool_far,
        pool_px,
        scene_pool_band,
    )

    near_d, far_d, width, half = scene_pool_band(plan.meta)
    near, far = band if band is not None else (near_d, far_d)
    tl, out, water = plan.timeline, [], plan.meta["water_level"]
    for e in marsh_effects(tl):
        bad = None
        for f in range(tl.frame_start, tl.last_frame + 1, MARSH_FRAME_STEP):
            if ((k := plan.track.get(f)) is None
                    or marsh_state(e, marsh_year(tl, e, f), water)[1] <= 0):
                continue
            pts = _marsh_points(plan, e, f) or []
            grain = [(d, pool_px(d, width_px=width, frame_half_x=half)) for x, y, z, w in pts
                     if w > 0 and (d := math.dist(k.location, (x, y, z))) > 0]
            grain = [(d, px) for d, px in grain
                     if px < MARSH_POOL_MIN_PX and pool_far(d, near=near, far=far) < POOL_MERGED]
            if pts and len(grain) / len(pts) >= MARSH_SCREEN_MIN:
                bad = (f, min(grain), len(grain) / len(pts))
                break
        if bad is not None:
            f, (d, px), share = bad
            out.append(f"{_clock(plan, f)}: a mocsár vízfoltjai a látható terep {share:.0%}-án "
                       f"szemcsék ({d / 1000:.1f} km-ről {px:.0f} px, legalább "
                       f"{MARSH_POOL_MIN_PX:g} px), és a minta még nem összefüggő víz "
                       "(marsh.pool_band, formulas.marsh_pool_far)")
    return out


# k6 (#484, kritika-szekesfehervar-k5 P1-1: 1423–1654 között több tucat ház állt sötétkék vízen,
# a k5-ös szigetgyűrű és a mocsár a házak alá is vizet tett): a látható, álló házak legfeljebb
# ennyi része állhat mocsáron. A ház „mocsáron áll”, ha a körülötte MARSH_HOUSE_RIM_M-re vett
# mintapontok átlagos mocsárereje (a felső él alatt, az erővel, a száraz perem nélkül) legalább
# MARSH_HOUSE_WET; a mérés MARSH_HOUSE_FRAME_STEP kockánként, minden MARSH_HOUSE_STEP-edik házon.
MARSH_HOUSE_MAX = 0.02
MARSH_HOUSE_RIM_M = 8.0
MARSH_HOUSE_WET = 0.5
MARSH_HOUSE_FRAME_STEP = 12
MARSH_HOUSE_STEP = 2
MARSH_HOUSE_MIN = 20  # ennél kevesebb látható álló háznál a kocka nem számít


def _marsh_dry(plan: Plan):
    """A mocsár száraz pereme (k6, #484; scene.build_landcover `marsh_dry`): (x, y, óra) → 0..1,
    mennyire száraz a pont a réteg órájában (a terrain.add_marsh képlete számokon), vagy None,
    ha a jelenetnek nincs ilyen rétege. A dekódolt kép a terv gyorsítótárában."""
    from ..formulas import NUM, layer_shown
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    name, ext = lc.get("marsh_dry"), lc.get("ground_extent") or lc.get("extent")
    if not name or not ext or not (path := plan.scene_dir / name).exists():
        return None
    cache = getattr(plan, "cache", None)
    img = cache.get("marsh_dry") if cache is not None else None
    if img is None:
        img = decode_png(path.read_bytes())
        if cache is not None:
            cache["marsh_dry"] = img
    code = layer_code_from_meta(lc)
    fade = lc.get("ground_fade") or code.fade

    def dry(x: float, y: float, clock: float) -> float:
        px = _extent_pixel(img, ext, x, y)
        if px is None or len(px) < 4 or px[3] == 0:
            return 0.0
        return (px[0] / 255.0) * layer_shown(NUM, clock, code.decode(px[3]), fade)
    return dry


def _dry_clock(plan: Plan, frame: int) -> float:
    """A száraz perem órája a kockán: a házak évével jár (marsh.dry_clock_keys – a landuse.
    layer_clock a visszatekerés töröttvonala nélkül)."""
    from ..landuse import layer_clock, layer_code_from_meta

    return layer_clock(plan.timeline, frame,
                       layer_code_from_meta(plan.meta.get("landcover") or {}), tail=False)


MARSH_RIM_MAX_POINTS = 16  # a sok csúcsú alaprajz mintapontjai legfeljebb ennyi, egyenletesen


def rim_points(ring, d: float) -> list[tuple[float, float]]:
    """Az alaprajz peremének mintapontjai `d` méterrel kifelé: a csúcsok a két szomszédos él
    kifelé mutató normálisának átlaga mentén, az oldalfelezők a saját élük normálisa mentén
    (a körüljárás iránya az előjeles területből); legfeljebb MARSH_RIM_MAX_POINTS, egyenletesen."""
    pts = [(float(p[0]), float(p[1])) for p in ring]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    n = len(pts)
    area = sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]
               for i in range(n))
    sign = 1.0 if area >= 0 else -1.0  # az óramutatóval ellentétes körüljárásnál a jobb oldal kint

    def normal(i):
        (ax, ay), (bx, by) = pts[i], pts[(i + 1) % n]
        L = math.hypot(bx - ax, by - ay) or 1.0
        return sign * (by - ay) / L, -sign * (bx - ax) / L

    out = []
    for i in range(n):
        (px, py), (qx, qy) = pts[i], pts[(i + 1) % n]
        n0, n1 = normal(i - 1), normal(i)
        vx, vy = n0[0] + n1[0], n0[1] + n1[1]
        L = math.hypot(vx, vy) or 1.0
        out.append((px + d * vx / L, py + d * vy / L))
        out.append(((px + qx) / 2 + d * n1[0], (py + qy) / 2 + d * n1[1]))
    if len(out) > MARSH_RIM_MAX_POINTS:
        step = len(out) / MARSH_RIM_MAX_POINTS
        out = [out[int(i * step)] for i in range(MARSH_RIM_MAX_POINTS)]
    return out


def _marsh_houses(plan: Plan, e) -> list[tuple]:
    """A mocsár sugarán belüli házak (minden MARSH_HOUSE_STEP-edik) a kinövésük kezdete szerint
    rendezve: (kezdet, ház, középpont (x, y, z), mintapontok [(x, y, magasság túlzás nélkül, a
    mocsár domborzata (k7 #491) vagy None)]).
    A mintapontok az alaprajz csúcsai és oldalfelezői MARSH_HOUSE_RIM_M-rel kifelé tolva
    (rim_points; Codex k6 P2: a befoglaló téglalap sarkai a hosszú, ferde vagy homorú háznál a
    száraz peremen, marsh.MARSH_DRY_M, kívül estek)."""
    from ..timeline import grow_start_year

    key = ("marsh_houses", id(e))
    cache = getattr(plan, "cache", None)
    if cache is not None and key in cache:
        return cache[key]
    g, water = plan.grid, plan.meta["water_level"]
    k = plan.meta.get("vertical_exaggeration", 1.0)
    rel = _relief(plan, e)  # k7 (#491): a mocsár éle a mocsár domborzatán
    out = []
    for b in plan.buildings[::MARSH_HOUSE_STEP]:
        cx, cy = _footprint_centre(b)
        if math.hypot(cx - e.x, cy - e.y) > e.radius:
            continue
        pts = rim_points(b["footprint"], MARSH_HOUSE_RIM_M)
        samples = [(x, y, water + (g.sample(x, y) - water) / k, rel.sample(x, y))
                   for x, y in pts]
        out.append((grow_start_year(b), b, (cx, cy, b["base_z"] + b["height"] / 2), samples))
    out.sort(key=lambda t: t[0])
    if cache is not None:
        cache[key] = out
    return out


def marsh_house_share(plan: Plan, e, frame: int) -> tuple[float, int, int]:
    """(arány, mocsáron álló, látható álló ház) a `frame` kockán (k6, #484): a látható, álló
    (timeline.upright) házak közül hány áll mocsáron (_marsh_houses mintapontjai átlagosan legalább
    MARSH_HOUSE_WET erővel a felső él alatt, a sugáron belül, a száraz perem, _marsh_dry nélkül)."""
    import bisect

    from ..marsh import island_extra, island_top, marsh_state, marsh_year
    from ..timeline import upright

    tl, water = plan.timeline, plan.meta["water_level"]
    key = plan.track.get(frame)
    if key is None:
        return 0.0, 0, 0
    year = tl.year_at(frame)  # a házak az év szerint állnak …
    top, amount = marsh_state(e, marsh_year(tl, e, frame), water)  # … a mocsár lassítva (#485)
    extra = island_extra(e, marsh_year(tl, e, frame))
    houses = _marsh_houses(plan, e)
    upto = bisect.bisect_right(houses, year, key=lambda h: h[0])
    dry = _marsh_dry(plan)
    clock = _dry_clock(plan, frame) if dry else 0.0
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    fr = plan_frames(plan)
    seen = wet = 0
    for _start, b, centre, samples in houses[:upto]:
        if not upright(b, year):
            continue
        if not _in_frame(fr.project_key(key, centre, lens_mm=lens, aspect=aspect)):
            continue
        seen += 1
        if amount <= 0:
            continue
        force = 0.0
        for x, y, h, r in samples:
            if (water < h and r is not None and r < island_top(e, top, extra, x, y)
                    and math.hypot(x - e.x, y - e.y) <= e.radius):
                force += amount * (1.0 - (dry(x, y, clock) if dry else 0.0))
        wet += force / len(samples) >= MARSH_HOUSE_WET
    return (wet / seen if seen else 0.0), wet, seen


def check_marsh_houses(plan: Plan) -> list[str]:
    """k6 (#484, kritika-szekesfehervar-k5 P1-1): a mocsár (és a sziget gyűrűje) nem tesz vizet
    az álló házak alá – a film és a visszatekerés kockáin (MARSH_HOUSE_FRAME_STEP-enként, ahol a
    mocsár ereje > 0) a látható, álló házak legfeljebb MARSH_HOUSE_MAX része áll mocsáron
    (marsh_house_share). Városfüggetlen: mocsár nélkül nincs mit mérni."""
    from ..marsh import marsh_effects, marsh_state, marsh_year

    tl, out, water = plan.timeline, [], plan.meta["water_level"]
    for e in marsh_effects(tl):
        worst = (0.0, 0, 0, 0)
        for f in range(tl.frame_start, tl.last_frame + 1, MARSH_HOUSE_FRAME_STEP):
            if marsh_state(e, marsh_year(tl, e, f), water)[1] <= 0:
                continue
            share, wet, seen = marsh_house_share(plan, e, f)
            if seen >= MARSH_HOUSE_MIN and (share, wet, seen) > worst[:3]:
                worst = (share, wet, seen, f)
        share, wet, seen, f = worst
        record("marsh_houses", effect=f"marsh@{e.year:.0f}", frame=f,
               year=round(tl.year_at(f), 1) if f else None, share=round(share, 4),
               wet=wet, seen=seen, limit=MARSH_HOUSE_MAX)
        if share > MARSH_HOUSE_MAX:
            out.append(f"{_clock(plan, f)}: a látható álló házak {share:.0%}-a ({wet}/{seen}, "
                       f"minden {MARSH_HOUSE_STEP}. ház) mocsáron áll (legfeljebb "
                       f"{MARSH_HOUSE_MAX:.0%}): a házak körül száraz perem kell (a jelenet "
                       "`meta.landcover.marsh_dry` rétege, scene.MARSH_DRY_M; "
                       "tools/marsh_measure.py houses)")
    return out


def check_train_in_frame(plan: Plan) -> list[str]:
    """A HÉV-szerelvény a menete nagy részében a képen fut, és a beérkezéskor a kép közepén
    áll (7. kör, a nézők: „túlságosan lent volt a képen”); a fejezetcím kezdetétől a
    beérkezésig a kép belső 60%-ában (TRAIN_INNER), és a menete alatt sehol nem fut át a HUD
    dobozain (k21, kritika-k21 P2-5: a bal alsó sarokban, az évszám mellett futott be)."""
    from ..rail import train_distance
    from ..subject_frame import hud_plane

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    lay = layout(plan.meta.get("format"))
    m = TRAIN_INNER
    for net in plan.data.get("networks", []):
        if not net.get("lines"):
            continue
        length = train_length(net)  # Szfv k16 (#544): a hálózat kocsiszámával
        line = train_line(net, plan.shots)
        frames = train_frames(tl, net["year"])
        cap = tl.visible_caption(net["year"])  # k22 (Google k21 #9): mint a rail.train_frames
        title = tl.title_window(cap)[0] if cap else frames[0]

        def points(f, line=line, frames=frames, length=length):
            d = train_distance(line, frames, f, length)
            return [project(plan.track[f], (x, y, plan.grid.sample(x, y)), lens_mm=lens,
                            aspect=aspect)
                    for x, y in (point_along(list(line), d + k)[0]
                                 for k in (0.0, length / 2, length))]

        # a kép széléről futhat be (filmszerű), de a menet TRAIN_ENTER része után végig látszik
        for f in frames[round(TRAIN_ENTER * (len(frames) - 1)):]:
            x, y = train_head(line, frames, f, length)
            p = project(plan.track[f], (x, y, plan.grid.sample(x, y)), lens_mm=lens,
                        aspect=aspect)
            if p is None or not (0.0 <= p[0] <= 1.0 and 0.0 <= p[1] <= 1.0):
                out.append(f"{_clock(plan, f)}: a szerelvény nincs a képen")
                break
        for f in frames:
            if f < title:
                continue
            q = points(f)
            if not all(_inside(p, m) for p in q):
                where = ", ".join("–" if p is None else f"({p[0]:.2f}, {p[1]:.2f})" for p in q)
                out.append(f"{_clock(plan, f)}: a szerelvény a cím alatt nem a kép belső "
                           f"{1 - 2 * m:.0%}-ában fut (vége, közepe, orra: {where})")
                break
        name = plan.meta.get("title", "")
        for f in frames:
            plane = hud_plane(points(f), lay.frame_half)
            if any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in plane
                   for x0, y0, x1, y1 in hud_boxes(lay, tl, f, name).values()):
                out.append(f"{_clock(plan, f)}: a szerelvény átfut a HUD-on")
                break
        f = frames[-1]
        x, y = train_head(line, frames, f, length)
        p = project(plan.track[f], (x, y, plan.grid.sample(x, y)), lens_mm=lens, aspect=aspect)
        if not _inside(p, *TRAIN_BOX):
            out.append(f"{_clock(plan, f)}: a beérkező szerelvény nem a kép közepén áll ({p})")
    return out


def check_train_on_track(plan: Plan) -> list[str]:
    """A HÉV-szerelvény a vágányon fut (k25, #281, a tulajdonos: „a hév nem a sínen érkezik”):
    az útja a hálózat vonalaitól (a festett vágányoktól) legfeljebb TRAIN_TRACK_TOL_M-re."""
    from ..rail import TRAIN_TRACK_TOL_M, train_off_track

    return [f"a {net['year']}-es szerelvény útja {off:.1f} m-re eltér a vágánytól (legfeljebb "
            f"{TRAIN_TRACK_TOL_M:g})"
            for net in plan.data.get("networks", []) if net.get("lines")
            if (off := train_off_track(net, plan.shots)) > TRAIN_TRACK_TOL_M]


# a falu kinőtt házai együtt legalább a képszélesség ennyi részén (k19: 18–23%, a k20 380 m-es,
# 55°-os képe: 27–30% – a falumag a fejezetcím alatt még kicsi) …
VILLAGE_MIN_WIDTH = 0.25
VILLAGE_CHECK_S = 3.0  # … ennyi másodpercenként mérve, a fejezetcímtől a török kor elejéig


def check_village_size(plan: Plan) -> list[str]:
    """A falu nem vész el a rét közepén (kritika-k20 P1-1, #178: 1146–1506 között a falu a
    képszélesség ~20%-a, a nyitás 25 s-ig rét): a falu fejezetcímétől a pusztulás kezdetéig
    (a török kor, `year + years`), a falumag kinövése után a kinőtt házak vetített kiterjedése
    legalább
    VILLAGE_MIN_WIDTH, VILLAGE_CHECK_S másodpercenként."""
    from ..geo import centroid
    from ..roman import village_build_end, village_houses

    tl, out = plan.timeline, []
    lens, aspect, water = plan.meta["camera"]["lens_mm"], _aspect(plan), plan.meta["water_level"]
    shown = {cap.year for cap in tl.captions if cap.show}
    for e in tl.effects:
        if e.kind != "village" or e.year not in shown:
            continue
        vh = village_houses(e, tl, plan.grid.sample, water)
        done = [h.rise[1] for h in vh]
        houses = [(*centroid(h.block.line), plan.grid.sample(*centroid(h.block.line))) for h in vh]
        # a mag kinövése után (előtte csak a templom és pár kunyhó áll)
        a, end = round(village_build_end(tl, e.year)), round(tl.frame_at(e.year + e.years))
        for f in range(a, end, round(VILLAGE_CHECK_S * tl.fps)):
            if (k := plan.track.get(f)) is None:
                continue
            xs = [q[0] for h, d in zip(houses, done, strict=True) if d <= f
                  and (q := project(k, h, lens_mm=lens, aspect=aspect)) is not None]
            if len(xs) >= 2 and (width := max(xs) - min(xs)) < VILLAGE_MIN_WIDTH:
                out.append(f"{_clock(plan, f)}: a falu a képszélesség {width:.0%}-a "
                           f"(legalább {VILLAGE_MIN_WIDTH:.0%})")
    return out


# k20 (#189, #191; konkurencia-k20 P1-1, P2-3): a várossal változó fák (trees.json) és a szőlő
CITY_TREE_CORE_M = 300.0  # a leendő óváros: a magtól ennyi méteren belül
CITY_TREE_TOWN_M = (300.0, 800.0)  # a 18. századi város kertjei: ebben a sávban
MIN_GROVE_PER_HA = 8.0  # a beépülés előtt a leendő óváros helyén legalább ennyi fa / ha (liget)
MIN_TOWN_TREES_PER_HA = 2.0  # a város kertjeiben legalább ennyi fa / ha …
TOWN_TREE_AFTER_YEARS = 70.0  # … ennyi évvel az első házak után (Szentendrén a templomok kora)
MIN_VINEYARD_HA = 50.0  # a szőlőhegy-réteg legalább ekkora (különben a nagytotálon nem látszik)


def tree_density(plan: Plan, year: float, ring: tuple[float, float]) -> float | None:
    """Az álló városi fák sűrűsége (fa / ha) a mag körüli (belső, külső) sávban az évben
    (vegetation.trees_per_ha, a réteg órájával, mint a tools/tree_census.py); None, ha a
    jelenetben nincs trees.json."""
    from ..landuse import layer_code_from_meta
    from ..vegetation import layer_time, trees_per_ha

    lc = plan.meta.get("landcover") or {}
    if not lc.get("trees") or not (plan.scene_dir / lc["trees"]).exists():
        return None
    if "trees" not in plan.cache:
        plan.cache["trees"] = json.loads((plan.scene_dir / lc["trees"]).read_text())["points"]
    t = layer_time(plan.timeline, layer_code_from_meta(lc), year)
    return trees_per_ha(plan.cache["trees"], lc.get("core") or [0.0, 0.0], t, ring)


def check_city_trees(plan: Plan) -> list[str]:
    """A fák a várossal együtt változnak (k20, #189): a leendő óváros helyén a beépülés előtt
    liget áll (≥ MIN_GROVE_PER_HA), a beépüléssel ritkul, de TOWN_TREE_AFTER_YEARS múlva a város
    kertjeiben marad fa (≥ MIN_TOWN_TREES_PER_HA). A `vegetation` nélküli jelenetet nem nézi (a
    szőlőhegy: check_vineyards)."""
    first = min((b["year"] for b in plan.buildings), default=None)
    if first is None or tree_density(plan, first, (0.0, CITY_TREE_CORE_M)) is None:
        return []
    out = []
    # a török kori visszanövés után, a házak előtt; TikTok-k1 review #5: ha a film később indul
    # (az 1690-es változat a beépülés előtti évet nem mutatja), az első látható évben – a liget
    # és a ritkulás így is mérve, nem kihagyva
    before = max(first - 10.0, plan.timeline.keys[0][1])
    town_year = first + TOWN_TREE_AFTER_YEARS
    # re-review #1: ha a film csak az első ház után indul, nincs „beépülés előtti” látható év – a
    # liget és a ritkulás üzenete hamis volna, ezért csak a kertek fái mérhetők
    if before < first:
        grove = tree_density(plan, before, (0.0, CITY_TREE_CORE_M))
        if grove < MIN_GROVE_PER_HA:
            out.append(f"{before:.0f}: a leendő óváros helyén {grove:.1f} fa/ha (legalább "
                       f"{MIN_GROVE_PER_HA:g}: liget a beépülés előtt)")
        core_after = tree_density(plan, town_year, (0.0, CITY_TREE_CORE_M))
        if core_after >= grove:
            out.append(f"{town_year:.0f}: az óvárosban {core_after:.1f} fa/ha, nem ritkult a "
                       f"beépüléssel ({before:.0f}: {grove:.1f})")
    town = tree_density(plan, town_year, CITY_TREE_TOWN_M)
    if town < MIN_TOWN_TREES_PER_HA:
        out.append(f"{town_year:.0f}: a város kertjeiben {town:.1f} fa/ha (legalább "
                   f"{MIN_TOWN_TREES_PER_HA:g})")
    return out


def check_vineyards(plan: Plan) -> list[str]:
    """A szőlőhegy-réteg (k20, #191; Fowler k20-3 #12: külön tétel) legalább MIN_VINEYARD_HA, és
    a telepítése a filoxéra előtt véget ér (vegetation.vineyard_codes, mint a
    tools/tree_census.py). Szőlőhegy nélküli jelenetet nem néz."""
    from ..landuse import layer_code_from_meta
    from ..png import decode_png
    from ..vegetation import vineyard_codes

    eras = (plan.meta.get("landcover") or {}).get("eras")
    if not eras or not (plan.scene_dir / eras["file"]).exists():
        return []
    out = []
    ha, codes = vineyard_codes(decode_png((plan.scene_dir / eras["file"]).read_bytes()),
                               eras["extent"])
    if ha < MIN_VINEYARD_HA:
        out.append(f"szőlőhegy: {ha:.0f} ha (legalább {MIN_VINEYARD_HA:g})")
    code = layer_code_from_meta(plan.meta["landcover"])
    if codes and code.decode(max(codes)) >= eras["until"]:
        out.append("szőlőhegy: a telepítés a filoxéra után is tart")
    return out


VILLAGE_YARD_MAX = 3.0  # k21 (kritika-k21 P3-10): az udvarfolt a ház alaprajzának legfeljebb 3×


def check_village_yards(plan: Plan) -> list[str]:
    """A falu kunyhói nem világos, nagy udvarfolton állnak (k21, kritika-k21 P3-10: 0:42–0:56,
    1150 körül 30–40 px-es bézs folt minden ház körül): az udvar háznál nagyobb része a ház
    alaprajzának legfeljebb VILLAGE_YARD_MAX-szorosa (roman.village_yard_ratios, a Blender
    foltjával azonos alakkal)."""
    from ..roman import village_blocks, village_yard_ratios

    out, water = [], plan.meta["water_level"]
    for i, e in enumerate(plan.timeline.effects):
        if e.kind != "village":
            continue
        ratios = village_yard_ratios(village_blocks(e, plan.grid.sample, water),
                                     f"VillageYard{i}")
        if ratios and (worst := max(ratios)) > VILLAGE_YARD_MAX:
            out.append(f"a(z) {e.year:g}-es falu udvarfoltja a ház alaprajzának {worst:.1f}× "
                       f"(legfeljebb {VILLAGE_YARD_MAX:g}; roman.YARD_PATCH_M)")
    return out


EPILOGUE_CAMP_S = 3.0  # az epilógusban a kész tábor legfeljebb ennyi ideig áll
EPILOGUE_ERA_TOL = 0.05  # a korszak a kért idő-arányt ennyin belül kapja meg


def check_epilogue_eras(plan: Plan) -> list[str]:
    """Az epilógus újraépülése a korszakoknak időt ad (kritika-k20 P3-8, #185: a kész tábor 5,5
    s-ig állt, utána 100–1661 2 s, 1661–1801 1,5 s alatt – a templomok és a szerb város nem
    voltak kivehetők). A konfig `rebuild_eras`-ából (Fowler k20 review-3 #2: az ellenőrző eddig a
    szentendrei éveket másolta): korszakonként az év első kockájáig ténylegesen eltelt
    újraépülési idő a kért arány ± EPILOGUE_ERA_TOL-on belül (a rebuild_curve → epilogue_parts
    láncon át), és a tábor (a kitartás + az első korszak előtti rész) legfeljebb EPILOGUE_CAMP_S."""
    from ..post import epilogue_parts, epilogue_spec

    spec, tl = _output(plan).get("epilogue"), plan.timeline
    if not spec or not spec.get("rebuild_eras") or not (frames := tl.prologue_render_frames()):
        return []
    parts = epilogue_parts(list(frames), fps=tl.fps, **epilogue_spec(spec))
    # az epilogue_positions az epilogue_parts sorrendjében (a kitartások is; k24, #252;
    # Fowler/Google k24 #5: a szelet a szakaszokból, nem kézi összegből)
    moving = parts.spans()["rebuild"]
    rebuilt = tl.epilogue_positions[moving] if tl.epilogue_positions else parts.rebuild
    years, out = [tl.year_at(f) for f in rebuilt], []
    for year, share in spec["rebuild_eras"]:
        got = sum(1 for y in years if y < year) / max(len(years), 1)
        if abs(got - share) > EPILOGUE_ERA_TOL:
            out.append(f"epilógus: {year:g} előtt az újraépülés {got:.0%}-a telik el (kért "
                       f"{share:.0%} ± {EPILOGUE_ERA_TOL:.0%}; output.epilogue.rebuild_eras)")
    first = spec["rebuild_eras"][0][0]
    camp = (len(parts.hold) + sum(1 for y in years if y < first)) / tl.fps
    if camp > EPILOGUE_CAMP_S:
        out.append(f"epilógus: a tábor {camp:.1f} s-ig áll (legfeljebb {EPILOGUE_CAMP_S:g} s)")
    # a korszaknak nem adható több idő, mint ahány prológuskocka jut rá: különben a kockák
    # ismétlődnek, és a kép akadozik (k20 próbarender: 373–378 s-nál minden második kocka
    # ugyanaz, check_render: 26 „villanás”)
    rb = parts.rebuild
    if tl.epilogue_positions:  # k23 (#234, Codex k23 #1): a saját kockák tört időpontjai
        rb = list(tl.epilogue_positions[moving])
    edge = round(len(rb) * EPILOGUE_EDGE_SHARE)
    repeats = sum(1 for k in range(max(edge, 1), len(rb) - edge) if rb[k] == rb[k - 1])
    if repeats:
        out.append(f"epilógus: az újraépülés közepén {repeats} kocka megismétli az előzőt "
                   "(akadozik: egy korszak több időt kap, mint ahány prológuskocka jut rá – "
                   "output.epilogue.rebuild_eras)")
    return out


EPILOGUE_EDGE_SHARE = 0.05  # az újraépülés elején és végén a lassú indulás/érkezés ismételhet
EPILOGUE_START_YEARS = 10.0  # az epilógus visszaútja ennyi évre megközelíti a kezdő évet


def check_epilogue_reaches_start(plan: Plan) -> list[str]:
    """Az epilógus visszaútja a kezdetekig fut (k14, #45, a tulajdonos: „oda-vissza tekerés a
    végén nem megy vissza az elejéig” – a k13-ban 1365-nél állt meg): az utolsó visszatekert
    kocka éve legfeljebb EPILOGUE_START_YEARS-szel a kezdő év után."""
    from ..post import trimmed_prologue

    spec, tl = _output(plan).get("epilogue"), plan.timeline
    frames = tl.prologue_render_frames()
    if not spec or not frames:
        return []
    last = trimmed_prologue(list(frames), spec.get("trim_s", 0.0), tl.fps)[-1]
    first = tl.keys[0][1]
    if (year := tl.year_at(last)) > first + EPILOGUE_START_YEARS:
        return [f"az epilógus {year:.0f}-ig teker vissza, nem a kezdetekig ({first:.0f}; "
                "output.epilogue.trim_s)"]
    return []


CHURCH_INNER = (0.1, 0.9)  # a templom kinövése a kép belső 80%-án (konkurencia-k13 P1-1)


class ChurchGrowth(NamedTuple):
    """A templom kinövésének mérése: a kocka (a kinövés fele vagy vége), és a templom közepének
    helye a képen (None: nem vetíthető, a kamera mögött vagy kamerapóz nélkül)."""
    building: dict
    frame: float
    where: tuple[float, float] | None

    @property
    def inside(self) -> bool:
        lo, hi = CHURCH_INNER
        return self.where is not None and all(lo <= v <= hi for v in self.where)


def church_growths(plan: Plan) -> list[ChurchGrowth]:
    """A film idővonalán kinövő forrásolt évű templomok (style.is_church) kinövésének felénél és
    végén a templom közepének (fél magasságban) helye a képen – a check_church_growth_in_view és
    a kivételek (church_growth_outside) közös adata (Fowler 14)."""
    from ..geo import centroid
    from ..style import is_church
    from ..timeline import grow_years_of

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    for b in plan.buildings:
        if b.get("year_source") not in ("osm", "forrás") or not is_church(b.get("kind", "yes"),
                                                                 b.get("name")):
            continue
        grow = grow_years_of(b)
        if not tl.keys[0][1] < b["year"] - grow or b["year"] > tl.keys[-1][1]:
            continue
        cx, cy = centroid([tuple(p) for p in b["footprint"]])
        for f in (tl.frame_at(b["year"] - grow / 2), tl.frame_at(b["year"])):
            k = plan.track.get(round(f))
            q = project(k, (cx, cy, b["base_z"] + b["height"] / 2), lens_mm=lens,
                        aspect=aspect) if k else None
            out.append(ChurchGrowth(b, f, q))
    return out


def churches_growing_outside(plan: Plan) -> list[ChurchGrowth]:
    """A kinövésük felénél vagy végén a kép belső CHURCH_INNER sávján kívüli templomok
    (templomonként az első ilyen mérés)."""
    seen, out = set(), []
    for g in church_growths(plan):
        if not g.inside and id(g.building) not in seen:  # a sor (nem minden sornak van id-je)
            seen.add(id(g.building))
            out.append(g)
    return out


def check_church_growth_in_view(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Minden forrásolt évű templom a képen nő ki (k14, #46, #54, a tulajdonos: „templomok
    kiemelkedése nem látszik, mert egy csomó kívül van a kamerán”): a kinövés felénél és végén a
    templom közepe (fél magasságban) a kép belső CHURCH_INNER sávjában van. A változat
    `plan_check.church_growth_outside` templomai (TikTok-k4, ⚑ #300/#301; azonosító és évablak)
    kivételek; hiba, ha a kivétel nem egy, az évablakban kinövő templomra mutat, vagy ha a kivett
    templom már a belső sávban nő ki (elavult kivétel; review Google 1, Codex 4, Fowler 11–12)."""
    from ..config import church_growth_outside

    exempt = {e["id"]: e for e in church_growth_outside(cfg)}
    growths = church_growths(plan)
    out = []
    for i, e in exempt.items():
        mine = [g for g in growths if g.building.get("id") == i]
        b = mine[0].building if mine else None
        if b is None or not e["years"][0] <= b["year"] <= e["years"][1]:
            out.append(f"plan_check.church_growth_outside: a(z) {i} ({e['name']}) nem a "
                       f"{e['years'][0]}–{e['years'][1]} között kinövő templom")
        elif all(g.inside for g in mine):
            out.append(f"plan_check.church_growth_outside: a(z) {e['name']} már a kép belső "
                       f"sávjában nő ki – elavult kivétel")
    for g in churches_growing_outside(plan):
        if g.building.get("id") in exempt:
            continue
        where = "nincs a képen" if not g.where else \
            f"a kép szélén ({g.where[0]:.2f}, {g.where[1]:.2f})"
        out.append(f"{_clock(plan, g.frame)}: a(z) {g.building.get('name')} "
                   f"({g.building['year']:.0f}) kinövése {where}")
    return out


TOUR_SUBJECT_SHARE = 0.5  # a rejtett megállók szakaszában (templomtúra) a kockák legalább ennyi
# részén címkés vagy kinövő műemlék a kép belső 60%-ában (k24, #259, kritika-k23 P3-2: a 41 s-ból
# kb. 11 s-ig volt templomcímke a képen, a többi utazás üres képközéppel)
TOUR_SUBJECT_MARGIN = 0.2
TOUR_STEP = 2
TOUR_MIN_STOPS = 2  # ennyi rejtett megálló két látható cím között: túra (a TikTok egy-egy
# kihagyott fejezete nem az)


def tour_spans(tl, stops: "set[float]") -> list[tuple[float, float]]:
    """A rejtett, felvétellel bíró megállók sorai (a templomtúra): (az előttük álló látható cím
    kezdete, a következő látható cím kezdete) kockában, ha köztük legalább TOUR_MIN_STOPS rejtett
    megálló van. Városfüggetlen: bármely konfig rejtett megállóiból (`show: false` + felvétel,
    `stops`: a felvételek évei) adódik."""
    caps = sorted(tl.captions_in_range(), key=lambda c: c.year)
    count: dict[tuple[float, float], int] = {}
    for i, c in enumerate(caps):
        if c.show or c.year not in stops:
            continue
        before = next((b for b in reversed(caps[:i]) if b.show), None)
        after = next((b for b in caps[i + 1:] if b.show), None)
        if before is None:
            continue
        span = (tl.title_window(before)[0],
                tl.title_window(after)[0] if after else float(tl.frame_end))
        count[span] = count.get(span, 0) + 1
    return [span for span, n in count.items() if n >= TOUR_MIN_STOPS]


def tour_subjects(plan: Plan) -> list[tuple[str, float, float, float, float | None, float | None]]:
    """A túra lehetséges témái: (név, x, y, z, első év, utolsó év). Az évhez vagy fejezethez kötött
    címkék a láthatóságuk idején, és a forrásolt évű templomok és műemlékek a kinövésük
    alatt (a kinövés kezdetétől az elkészültéig)."""
    from ..geo import centroid
    from ..style import is_church
    from ..timeline import grow_years_of

    # Szfv k16 (#556): a fejezethez kötött címke is téma (a `labels_focus_only` mellett minden
    # címke ilyen) – a runtime elhelyezése dönt, mikor látszik
    out = [(lb.text, lb.x, lb.y, plan.grid.sample(lb.x, lb.y) + lb.base_m, None, None)
           for lb in plan.timeline.labels if lb.from_year is not None or lb.chapters]
    for b in plan.buildings:
        # Szfv k16: a konfigban évvel megadott műemlék (landmarks `grow_from` / `chapter`, a
        # forrása ott) is forrásolt évű téma – a Szent Imre-templom és a székesegyház a
        # templomtúrán megálló nélkül nő ki
        lm = b.get("landmark")
        dated = isinstance(lm, dict) and ("grow_from" in lm or "chapter" in lm)
        if (b.get("year_source") not in ("osm", "forrás") and not dated) or not (
                is_church(b.get("kind", "yes"), b.get("name")) or lm):
            continue
        cx, cy = centroid([tuple(p) for p in b["footprint"]])
        out.append((b.get("name") or str(b["id"]), cx, cy, b["base_z"] + b["height"] / 2,
                    b["year"] - grow_years_of(b), b["year"]))
    return out


def tour_subject_share(plan: Plan, a: float, b: float) -> tuple[float, list[int]]:
    """A [a, b) kockák (TOUR_STEP-enként) hányad részén van téma a kép belső 60%-ában, és a téma
    nélküli kockák listája."""
    tl = plan.timeline
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    subjects = tour_subjects(plan)
    index = {lb.text: i for i, lb in enumerate(tl.labels)}
    frames = list(range(round(a), round(b), TOUR_STEP))
    empty = []
    for f in frames:
        year, k = tl.year_at(f), plan.track.get(f)
        hit = False
        for name, x, y, z, y0, y1 in subjects:
            if y0 is None:  # címke: amikor a runtime tényleg kiteszi (Codex k24-2 #2)
                pl = _label_placement(plan, index[name], f)
                if pl is None or pl[1] is None or pl[0] <= LABEL_SEEN_ALPHA:
                    continue
            elif not y0 <= year <= y1:
                continue
            q = k and project(k, (x, y, z), lens_mm=lens, aspect=aspect)
            if _inside(q, TOUR_SUBJECT_MARGIN):
                hit = True
                break
        if not hit:
            empty.append(f)
    return (1 - len(empty) / len(frames) if frames else 1.0), empty


def check_tour_subject(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A rejtett megállók szakaszában (a templomtúra) utazás közben is van téma (k24, #259): a
    kockák legalább TOUR_SUBJECT_SHARE részén címkés vagy kinövő műemlék a kép belső 60%-ában.
    A `plan_check.limits_accepted` `tour_subject` eleme (Szfv k16, rendező 2026-11-21) a túra
    első kockájának évére alacsonyabb arányt fogad el."""
    from .accepted import Accepted

    acc, out = Accepted(cfg, "tour_subject"), []
    for a, b in tour_spans(plan.timeline, {s["year"] for s in plan.shots}):
        share, _ = tour_subject_share(plan, a, b)
        limit = acc.limit(plan.timeline.year_at(a), TOUR_SUBJECT_SHARE, share)
        if share < limit:
            out.append(f"{_clock(plan, a)}–{_clock(plan, b)}: a kockák {share:.0%}-án van téma a "
                       f"kép belső 60%-ában (legalább {limit:.0%})")
    return out + acc.stale()


# k21 (P2-1): eddig az ősi út az egyetlen út a képen (Szentendre: a szerb betelepülés); a konfig
# `ancient_road.until` városonként felülírja (#410, Székesfehérvár: csak az érkezés, 972)
ANCIENT_UNTIL = 1690
ANCIENT_INNER = 0.1  # a kép belső 80%-a (a széltől ennyi)
# a megálló közepén legalább ennyi méter ősi út a kép belső 80%-án (a doc „az út 30%-a” mércéje
# helyett: az 5 km-es lánc a 100-as és az 1146-os közeli megállón nem fér a képbe, ott 240 és
# 100 m látszik; a kamerát ez a kör nem hangolja)
ANCIENT_MIN_M = 80.0
ANCIENT_STEP_M = 10.0  # a mintavétel lépése az út mentén
ANCIENT_DRAWN = 0.9  # az útréteg a minták legalább ennyi részén már az ősi év óta rajzolja


def _ancient_points(plan: Plan) -> list[tuple[float, float]]:
    from ..geo import densify

    spec = plan.meta.get("ancient_road") or {}
    return [p for line in spec.get("paths", []) if len(line) >= 2
            for p in densify([tuple(q) for q in line], ANCIENT_STEP_M)]


ROAD_LAYERS = (("city_streets", "ground_extent"), ("streets", "extent"))  # a városi rács elsőbb


def _drawn_since(plan: Plan, points, when: float) -> float | str | None:
    """A minták mekkora részén rajzolja az útréteg (a városi rácson a city_streets, kívül a
    streets) az utat legkésőbb `when` filmidőre (egy kódlépés ráhagyással). None: évkódos (régi)
    jelenet, nincs mit mérni; szöveg: hiányzik egy útréteg (k22, Codex k21 #4: eddig a mérés
    csendben kimaradt, és a jó vonal-koordináták átmentek)."""
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if lc.get("code") != "clock":
        return None
    code = layer_code_from_meta(lc)
    layers = []
    for key, ext in ROAD_LAYERS:
        if not (lc.get(key) and lc.get(ext) and (path := plan.scene_dir / lc[key]).exists()):
            return f"hiányzik az útréteg: {lc.get(key) or key + '.png'}"
        layers.append((decode_png(path.read_bytes()), lc[ext]))
    if not points:
        return None
    ok = 0
    for x, y in points:
        for img, ext in layers:
            if (px := _extent_pixel(img, ext, x, y)) is not None:
                a = px[3] if len(px) > 3 else 0
                ok += a > 0 and code.decode(a) <= when + code.step
                break
    return ok / len(points)


def _stop_mid_frame(plan: Plan, shot: dict) -> float:
    """A megálló közepe: a kitartás (hold_until) vagy a látható fejezetcím közepe."""
    tl = plan.timeline
    if "hold_until" in shot:
        return (tl.frame_at(shot["year"]) + tl.frame_at(shot["hold_until"])) / 2
    wins = [tl.caption_window(c) for c in tl.captions if c.year == shot["year"] and c.show]
    return (wins[0][0] + wins[0][1]) / 2 if wins else tl.frame_at(shot["year"])


def check_ancient_road(plan: Plan) -> list[str]:
    """k21 (konkurencia-k21 P2-1): az ősi út (a római limes-út, a konfig `ancient_road`) 100-tól
    látszik: az útréteg az ősi évtől rajzolja (a minták ANCIENT_DRAWN részén), az üres-utca mérés
    nem számolja (scene.fixed_roads), és az ANCIENT_UNTIL előtti minden megálló közepén
    legalább ANCIENT_MIN_M hosszan a kép belső 80%-ára vetül."""
    spec = plan.meta.get("ancient_road")
    if spec is None:
        return []
    points = _ancient_points(plan)
    if not points:
        return ["az ősi útnak nincs vonala (ancient_road: names a box-ban) – nézd meg a neveket"]
    tl, out = plan.timeline, []
    share = _drawn_since(plan, points, tl.film_seconds(spec["year"]))
    if isinstance(share, str):
        out.append(f"az ősi út nem mérhető: {share}")
    elif share is not None and share < ANCIENT_DRAWN:
        out.append(f"az ősi útnak csak {share:.0%}-a látszik {spec['year']}-tól az útrétegben "
                   f"(legalább {ANCIENT_DRAWN:.0%})")
    lens, aspect, m = plan.meta["camera"]["lens_mm"], _aspect(plan), ANCIENT_INNER
    for shot in plan.shots:
        if not spec["year"] <= shot["year"] < spec.get("until", ANCIENT_UNTIL):
            continue
        f = _stop_mid_frame(plan, shot)
        key = _key_at(plan, f)
        inside = sum(_inside(project(key, (x, y, plan.grid.sample(x, y)), lens_mm=lens,
                                     aspect=aspect), m) for x, y in points)
        if inside * ANCIENT_STEP_M < ANCIENT_MIN_M:
            out.append(f"{_clock(plan, f)}: az ősi útból csak {inside * ANCIENT_STEP_M:.0f} m van "
                       f"a kép belsejében (legalább {ANCIENT_MIN_M:g} m)")
    return out


# k6 (#486, kritika-szekesfehervar-k5 P2-1): a menetelő sor (`params.march_m`) a cím eleje és az
# érkezés között a képen legalább ennyit (a képszélesség részében) halad – 25%-os kritikus-renderen
# is látható mozgás –, és a `params.label` címkéje legfeljebb SETTLERS_LABEL_M-re áll az érkezés
# helyétől (k5: a FELSŐVÁROS-címke 220 m-re, a sor mellett nem volt semmi)
SETTLERS_MARCH_MIN_SCREEN = 0.03
SETTLERS_MARCH_MIN_SHARE = 0.8  # a sor közepe a világban legalább a march_m ennyiszeresét halad
SETTLERS_LABEL_M = 60.0


def check_settlers(plan: Plan) -> list[str]:
    """k21 (konkurencia-k21 P3-4): a telepesek szekerei és sátrai (citylapse.settlers) a
    határidőre (settlers.ready_frame: álló sornál SETTLERS_LEAD_S-mal a fejezetcím előtt,
    menetelőnél a cím elején) már állnak, az útjuk (settlers.settler_lines: a saját `line` vagy
    az ősi út) SETTLERS_BAND_M-es sávjában érnek célba, és a cím megállójának közepén a kép
    belső 80%-ára vetülnek. k6 (#486): a menetelő sor az érkezéskor is a kép belsejében van, a
    képen legalább SETTLERS_MARCH_MIN_SCREEN-nyit halad, és a `params.label` címkéje az érkezés
    helyén áll. k22 (Google k21 #8): eddig check_arrival – az „arrival” a kameráé."""
    from ..geo import centroid, densify
    from ..settlers import (
        SETTLERS_BAND_M,
        item_level,
        item_position,
        march_m,
        ready_frame,
        settler_frame,
        settler_lines,
        settlers_title_window,
    )

    tl, out = plan.timeline, []
    ancient = (plan.meta.get("ancient_road") or {}).get("paths")
    lens, aspect, m = plan.meta["camera"]["lens_mm"], _aspect(plan), ANCIENT_INNER
    for e in tl.effects:
        if e.kind != "settlers":
            continue
        points = [p for line in settler_lines(e, ancient)
                  for p in densify(list(line), ANCIENT_STEP_M)]
        if not e.items:
            out.append(f"a telepeseknek ({e.year:.0f}) nincs tárgya – futtasd újra a "
                       "prepare_scene-t (az útjuk: `line` vagy ancient_road kell)")
            continue
        window = settlers_title_window(e, tl)
        if window is None:
            out.append(f"a telepesek ({e.year:.0f}) idejében nincs látható fejezetcím")
            continue
        # a határidő kockája, ahogy a tárgyak kulcsai (settler_frame): a 73-as kocka címablaka
        # lebegőpontosan 72,9999999999994, a határidő 24,9999999999994 – a 25-ös kockán kész
        # tárgy ezen 0,99999-es szintű volt (Székesfehérvár k2, #418)
        # k4 (#459): a film első kockájánál korábbi határidő az első kocka (a 2. másodpercben
        # induló nyitócímnél a telepesek a film elejétől állnak, settlers._schedule)
        early = max(settler_frame(ready_frame(e, window, tl.fps)), round(tl.frame_start))
        mid = (window[0] + window[1]) / 2
        marching = march_m(e) > 0
        arrive = max((it["track"][-1][0] for it in e.items if it.get("track")), default=mid)
        frames = (mid, arrive) if marching else (mid,)
        for k, it in enumerate(e.items):
            cx, cy = centroid([tuple(p) for p in it["line"]])
            if item_level(it, early) < 1.0:
                when = "a cím elején" if marching else "a cím előtt"
                out.append(f"{_clock(plan, early)}: a telepesek {k}. tárgya ({it['kind']}) "
                           f"még nem áll {when}")
            if not points or min(math.dist((cx, cy), p) for p in points) > SETTLERS_BAND_M:
                out.append(f"a telepesek {k}. tárgya ({it['kind']}) nincs az útjuk (line vagy "
                           f"ősi út) {SETTLERS_BAND_M:g} m-es sávjában")
            if marching and not it.get("track"):
                out.append(f"a telepesek {k}. tárgya ({it['kind']}) nem menetel (params.march_m "
                           "van, track nincs) – futtasd újra a prepare_scene-t")
            for f in frames:
                x, y = item_position(it, f)
                q = project(_key_at(plan, f), (x, y, plan.grid.sample(x, y)), lens_mm=lens,
                            aspect=aspect)
                if not _inside(q, m):
                    where = "a kamera mögött" if q is None else f"x={q[0]:.2f}, y={q[1]:.2f}"
                    out.append(f"{_clock(plan, f)}: a telepesek {k}. tárgya ({it['kind']}) "
                               f"nincs a kép belsejében ({where})")
        if marching:
            out += _settlers_march(plan, e, window, arrive)
            out += _settlers_stay(plan, e)
        else:
            out += _settlers_whole_window(plan, e, early, window)
        if label := (e.params or {}).get("label"):
            out += _settlers_label(plan, e, label, window)
    return out


# Szfv k14 (#534, kritika-szekesfehervar-k13 P2-1: a nyitás tábora a kép jobb felső negyedében állt,
# és 0:07-re kiment a képből; „a tábor 0:00–0:06 minden kockán a képen”): az álló tábor a
# határidőtől (ready_frame, legkorábban a film első kockája) a fejezetcím végéig a képen van, amíg
# áll – nem csak a cím közepén. Szfv k15 (#541, Codex k14 P3, event_checks.py:1904: a k14-es mérés
# minden második kockán csak a tárgyak súlypontját nézte, a méretüket és a 220 m-es füstoszlopot
# nem, és a 8%-os margót a székesfehérvári lépték indokolta): minden kockán a tárgyak vetített
# befoglaló doboza (a talpuk két vége ± a szélességük fele, a talajtól a magasságukig) és a
# tábortűz látható füstje (settlers.smoke_puffs, a SMOKE_VISIBLE_ALPHA-nál fedőbb pamacsok gömbjei)
# egészben a képen, a közös „egészben a képen” margóval (shot_checks.WHOLE_MARGIN); a füst teteje
# a kép felső szélétől legalább SMOKE_TOP_MARGIN-re (kritika-szekesfehervar-k14 P2-1: „a füst
# legfelső látható része a kép felső szélétől ≥ 5%”)
SMOKE_TOP_MARGIN = 0.05


def _box_of(qs) -> tuple[float, float, float, float] | None:
    """A vetített pontok befoglaló doboza (x0, y0, x1, y1), vagy None (egy pont a kamera mögött)."""
    if not qs or any(q is None for q in qs):
        return None
    return (min(q[0] for q in qs), min(q[1] for q in qs), max(q[0] for q in qs),
            max(q[1] for q in qs))


ITEM_BOX_SAMPLE_M = 10.0  # a tárgy alaprajzán legfeljebb ennyi (és fél rácsköz) méterenként
# mintázott terep (Codex k15)


def item_box_points(plan: Plan, it: dict, frame: float) -> list[tuple[float, float, float]]:
    """A telepes-tárgy (sátor, szekér) befoglaló hasábjának nyolc csúcsa a világban a kockán, a
    Blender testje szerint (scenekit effects._strip_object, _march): a talpvonala (`line`) két
    vége ± a szélesség fele a végső helyén; alul az alaprajz alatti legalsó, felül a legfelső
    terep (HeightGrid.sample_bounds, ITEM_BOX_SAMPLE_M-enként – Codex k15 P2,
    event_checks.py:2023: a sarkok mintája a köztes gerincet kihagyta) + a magassága a függőleges
    túlzással (`vertical_exaggeration`, strip_mesh scale_z); a menetelő tárgy merev eltolással a
    `track` szerinti helyén (settlers.item_position, a középpontja terepének különbségével – nem
    a terepre újramintázva)."""
    from ..geo import centroid
    from ..settlers import item_position

    grid, exagg = plan.grid, plan.meta.get("vertical_exaggeration", 1.0)
    (ax, ay), (bx, by) = (tuple(p) for p in it["line"][:2])
    n = math.hypot(bx - ax, by - ay) or 1.0
    ux, uy = (bx - ax) / n, (by - ay) / n
    nx, ny = -uy * it["width"] / 2, ux * it["width"] / 2
    cx, cy = centroid([tuple(p) for p in it["line"]])
    px, py = item_position(it, frame)
    ox, oy, dz = px - cx, py - cy, grid.sample(px, py) - grid.sample(cx, cy)
    space = min(ITEM_BOX_SAMPLE_M, grid.step / 2)  # a rács csúcsai közt is
    steps_l = max(1, math.ceil(n / space))
    steps_w = max(1, math.ceil(it["width"] / space))
    bounds = [grid.sample_bounds(ax + (bx - ax) * i / steps_l + nx * (2 * j / steps_w - 1),
                                 ay + (by - ay) * i / steps_l + ny * (2 * j / steps_w - 1))
              for i in range(steps_l + 1) for j in range(steps_w + 1)]
    lo = min(b[0] for b in bounds) + dz
    hi = max(b[1] for b in bounds) + it["height"] * exagg + dz
    out = []
    for x, y in ((ax + nx, ay + ny), (ax - nx, ay - ny), (bx + nx, by + ny), (bx - nx, by - ny)):
        out += [(x + ox, y + oy, lo), (x + ox, y + oy, hi)]
    return out


def smoke_box_points(plan: Plan, e, frame: int) -> list[tuple[float, float, float]]:
    """A tábortűz látható füstpamacsainak (settlers.smoke_puffs, relatív áttetszőség legalább
    SMOKE_VISIBLE_ALPHA) gömbjeit befoglaló kockák nyolc csúcsa a világban; tűz nélkül üres.
    Szfv k16 (#557, Codex k15 P2, event_checks.py:2039: a gömb hat tengelypontja ferde kamerából
    nem fedi a vetített körvonalat): a gömböt tartalmazó kocka vetülete a gömbét is tartalmazza."""
    from ..settlers import SMOKE_VISIBLE_ALPHA, campfire, campfire_base, smoke_puffs

    if not (campfire(e) and e.items):
        return []
    base = campfire_base(e, plan.grid)
    out = []
    for (x, y, z), r, alpha in smoke_puffs(e, base, frame, plan.timeline):
        if alpha >= SMOKE_VISIBLE_ALPHA and r > 0:
            out += [(x + sx * r, y + sy * r, z + sz * r)
                    for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    return out


def settlers_screen_boxes(plan: Plan, e, frame: int, key=None
                          ) -> list[tuple[str, tuple[float, float, float, float] | None]]:
    """A kockán álló telepes-tárgyak és a látható füst vetített dobozai: (név, doboz vagy None –
    a kamera mögött). A füst egy doboz („füstje”), a tárgyak a sorszámukkal és fajtájukkal."""
    from ..settlers import item_level

    k = plan.track.get(frame) if key is None else key
    if k is None:
        return []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)

    def box(points):
        return _box_of([project(k, p, lens_mm=lens, aspect=aspect) for p in points])
    out = [(f"{n}. tárgya ({it['kind']})", box(item_box_points(plan, it, frame)))
           for n, it in enumerate(e.items) if item_level(it, frame) > 0.0]
    if pts := smoke_box_points(plan, e, frame):
        out.append(("füstje", box(pts)))
    return out


def box_edge(name: str, box) -> float:
    """A doboz legkisebb távolsága a kép szélétől, a közös határhoz (WHOLE_MARGIN) mérhetően: a
    füst tetejénél csak a SMOKE_TOP_MARGIN-en túli rész számít; a kamera mögött −1."""
    from ..shot_checks import WHOLE_MARGIN

    if box is None:
        return -1.0
    x0, y0, x1, y1 = box
    top = y0 - (SMOKE_TOP_MARGIN - WHOLE_MARGIN) if name == "füstje" else y0
    return min(x0, 1 - x1, top, 1 - y1)


def _settlers_whole_window(plan: Plan, e, early: int, window: tuple[float, float]) -> list[str]:
    """Szfv k14 (#534), k15 (#541): az álló tábor tárgyai és a füstje az egész ablakban (a
    határidőtől a cím végéig) minden kockán egészében a képen. Mérés: `settlers_frame`."""
    from ..shot_checks import WHOLE_MARGIN

    last = min(int(window[1]), plan.timeline.frame_end)
    worst, at, what = 1.0, None, ""
    for f in range(early, last + 1):
        for name, box in settlers_screen_boxes(plan, e, f):
            if (edge := box_edge(name, box)) < worst:
                worst, at, what = edge, f, name
    record("settlers_frame", effect=f"settlers@{e.year:.0f}", first=early, last=last,
           worst=round(worst, 3), limit=WHOLE_MARGIN)
    if worst < WHOLE_MARGIN:
        top = (f" (a füst teteje a kép felső szélétől legalább {SMOKE_TOP_MARGIN:.0%})"
               if what == "füstje" else "")
        return [f"{_clock(plan, at)}: a telepesek ({e.year:.0f}) {what} kilóg a képből (a "
                f"doboza a széltől {worst:.1%}, legalább {WHOLE_MARGIN:.0%}){top} – a tábor és a "
                "füstje a határidőtől a fejezetcím végéig egészében a képen legyen (a felvétel "
                "célpontja, a tábor helye vagy settlers.CAMPFIRE_RISE_M)"]
    return []


# Szfv k15 (#538, kritika-szekesfehervar-k14 P2-1: „a vörös pont és a füst töve a sötétkék tófolt
# szélén”; javaslat: a tűz szárazon, a sátrak közt): a tábortűz talppontja (settlers.campfire_base)
# és a körülötte CAMPFIRE_DRY_M-es kör a tábor minden CAMPFIRE_DRY_STEP. álló kockáján szárazföld –
# a terep a vízszint fölött (fleet.HUT_LAND_M, mint a sátraké), nincs a vízmaszkon, és az adott
# évben a mocsár (marsh) felső éle fölött van; a tűz a tárgyak közt (a legközelebbi tárgy
# legfeljebb CAMPFIRE_NEAR_SPACING tárgyköznyire). A tűz a nagyított terepen ül: a k14-es lebegő
# tüzet (a rács még egyszer szorozva a túlzással) a tests/test_repo_rules.py tiltja
CAMPFIRE_DRY_M = 10.0
CAMPFIRE_DRY_STEP = 6  # kocka
CAMPFIRE_NEAR_SPACING = 1.5


def _water_mask(plan: Plan):
    """(x, y) → a vízmaszkon van-e (flood.wet_lookup, a Blenderrel közös szabály), vagy None
    (nincs vízmaszk, vagy üres); a terv gyorsítótárában."""
    from ..flood import wet_lookup
    from ..png import decode_png

    cache = getattr(plan, "cache", None)
    if cache is not None and "water_mask" in cache:
        return cache["water_mask"]
    lc = plan.meta.get("landcover") or {}
    got = None
    if lc.get("water") and (path := plan.scene_dir / lc["water"]).exists():
        img = decode_png(path.read_bytes())
        red = img.data[0::img.channels]
        w, h = img.width, img.height
        got = wet_lookup(lambda i, j: red[(h - 1 - j) * w + i] / 255.0, (w, h), lc["extent"],
                         any(v > 127 for v in red))
    if cache is not None:
        cache["water_mask"] = got
    return got


def campfire_wet(plan: Plan, e, frame: int) -> list[tuple[float, float, str]]:
    """A tábortűz körének (talppont és a CAMPFIRE_DRY_M-es kör nyolc pontja) vizes pontjai a
    kockán: (x, y, miért)."""
    from ..fleet import HUT_LAND_M
    from ..marsh import island_extra, island_top, marsh_effects, marsh_state, marsh_year
    from ..settlers import campfire_base

    water, k = plan.meta["water_level"], plan.meta.get("vertical_exaggeration", 1.0)
    x0, y0, _z = campfire_base(e, plan.grid)
    pts = [(x0, y0)] + [(x0 + CAMPFIRE_DRY_M * math.cos(a * math.pi / 4),
                         y0 + CAMPFIRE_DRY_M * math.sin(a * math.pi / 4)) for a in range(8)]
    mask = _water_mask(plan)
    g, out = plan.grid, []
    marshes = [(m, _relief(plan, m)) for m in marsh_effects(plan.timeline)]
    for x, y in pts:
        if water + (g.sample(x, y) - water) / k <= water + HUT_LAND_M:
            out.append((x, y, "a vízszinten"))
            continue
        if mask is not None and mask(x, y):
            out.append((x, y, "a vízmaszkon"))
            continue
        for m, rel in marshes:
            year = marsh_year(plan.timeline, m, frame)
            top, amount = marsh_state(m, year, water)
            i = min(max(round((x - g.x0) / g.step), 0), g.nx - 1)
            j = min(max(round((y - g.y0) / g.step), 0), g.ny - 1)
            h = rel.at(i, j)
            if (amount > 0 and h is not None and math.hypot(x - m.x, y - m.y) <= m.radius
                    and h < island_top(m, top, island_extra(m, year), x, y)):
                out.append((x, y, f"a mocsárban ({year:.0f})"))
                break
    return out


def check_campfire(plan: Plan) -> list[str]:
    """Szfv k15 (#538): a tábortűz szárazon ég, a tábor tárgyai közt (a füstje a képen: a
    `_settlers_whole_window`). Mérés: `campfire`."""
    from ..geo import centroid
    from ..settlers import (
        SETTLERS_SPACING_M,
        campfire,
        campfire_base,
        campfire_frames,
        item_scale,
    )

    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind != "settlers" or not (campfire(e) and e.items):
            continue
        frames = campfire_frames(e, tl)
        sample = sorted({*frames[::CAMPFIRE_DRY_STEP], frames[0], frames[-1]}) if frames else []
        wet = next(((f, w) for f in sample if (w := campfire_wet(plan, e, f))), None)
        x, y, _z = campfire_base(e, plan.grid)
        near = min(math.dist((x, y), centroid([tuple(p) for p in it["line"]])) for it in e.items)
        limit = CAMPFIRE_NEAR_SPACING * SETTLERS_SPACING_M * item_scale(e)
        record("campfire", effect=f"settlers@{e.year:.0f}", wet_frame=wet[0] if wet else None,
               near_m=round(near, 1), limit_m=round(limit, 1))
        if wet:
            f, pts = wet
            px, py, why = pts[0]
            out.append(f"{_clock(plan, f)}: a telepesek ({e.year:.0f}) tábortüze vízen ég "
                       f"({len(pts)} pont a {CAMPFIRE_DRY_M:g} m-es körből, pl. ({px:.0f}, "
                       f"{py:.0f}) {why}) – a tűz a tábor szárazon álló tárgyai közé kerüljön "
                       "(settlers.campfire_point, a tábor helye)")
        if near > limit:
            out.append(f"a telepesek ({e.year:.0f}) tábortüze {near:.0f} m-re van a "
                       f"legközelebbi tárgytól (legfeljebb {limit:.0f} m): a tűz a sátrak közt "
                       "égjen")
    return out


def _settlers_stay(plan: Plan, e) -> list[str]:
    """k7 (#493) → k8 (#499, kritika-szekesfehervar-k7 P2-2: a k7-es szabály a 120 m-es körben
    bárhol kinövő házat elfogadta, és 5 s után ház nélkül is elengedte – a sor nyomtalanul tűnt
    el): a menetelő sor minden tárgya a megérkezése (a `track` vége) után legalább
    settlers.SETTLERS_STAY_MIN_S-ig teljesen áll, és a süllyedése alatt (± 1 kocka) a
    SETTLERS_HOME_M-es körében egy ház kinövése kezdődik; a sor helyén SETTLERS_HOMES ház nő ki –
    record("settlers_stay")."""
    from ..geo import centroid
    from ..settlers import (
        SETTLERS_HOME_AT_M,
        SETTLERS_HOME_M,
        SETTLERS_HOME_MIN_PX,
        SETTLERS_HOME_PEER_SHARE,
        SETTLERS_HOME_READABLE,
        SETTLERS_HOME_RED,
        SETTLERS_SETTLE_S,
        SETTLERS_STAY_MIN_S,
        home_range,
        settle_s,
    )
    from ..style import roof_rgb_of
    from ..timeline import grow_start_year

    tl, out = plan.timeline, []
    lo, hi = home_range(e)
    least = settle_s(e) - (SETTLERS_SETTLE_S - SETTLERS_STAY_MIN_S)  # k9: effektenkénti állás
    stays, gone, homes = [], 0, set()
    starts = [(centroid([tuple(p) for p in b["footprint"]]), tl.frame_at(grow_start_year(b)),
               b["id"]) for b in plan.data["buildings"]]
    for k, it in enumerate(e.items):
        if not it.get("track"):
            continue
        arrive, x, y = it["track"][-1]
        (s0, s1), place = it["sink"], centroid([tuple(p) for p in it["line"]])
        stay = (s0 - arrive) / tl.fps
        stays.append(stay)
        if stay < least - 1.0 / tl.fps:
            out.append(f"{_clock(plan, s0)}: a telepesek ({e.year:.0f}) {k}. tárgya "
                       f"({it['kind']}) a megérkezése után {stay:.1f} s-mal süllyedni kezd "
                       f"(legalább {least:g} s: settlers.settle_frame – futtasd "
                       "újra a prepare_scene-t)")
        mine = {i for c, f, i in starts
                if s0 - 1 <= f <= s1 + 1 and math.dist(c, place) <= SETTLERS_HOME_M}
        homes |= mine
        if not mine:
            gone += 1
            out.append(f"{_clock(plan, s1)}: a telepesek ({e.year:.0f}) {k}. tárgya "
                       f"({it['kind']}) nyomtalanul tűnik el: a süllyedése alatt a "
                       f"{SETTLERS_HOME_M:g} m-es körében nem nő ki ház (settlers.settle_homes)")
    if stays and not lo <= len(homes) <= hi:
        out.append(f"a telepesek ({e.year:.0f}) helyén {len(homes)} ház nő ki (legalább "
                   f"{lo}, legfeljebb {hi}; settlers.settle_homes)")
    rows = [b for b in plan.data["buildings"] if b["id"] in homes]
    for b in rows:  # k9 (Codex k8 P2, settlers.py:285): a korábbra hozott ház évkorlátja
        if b["year"] < b.get("year_floor", -math.inf):
            out.append(f"a telepesek ({e.year:.0f}) {b['id']} háza {b['year']:.1f}-ben nő ki, a "
                       f"helyi évkorlátja (year_floor) {b['year_floor']:g} – a settle_homes "
                       "csak a korlátját tartó házat hozhatja korábbra")
    sizes = settler_home_sizes(plan, e, rows) if stays else {}
    # k10 (#512, kritika k9 P2-2): az olvasható ház a tárgyak egyikének helyén álljon
    # (SETTLERS_HOME_AT_M); a k9 259 m²-es háza 28 m-re, a képen 15 px-re nőtt ki
    places = [centroid([tuple(p) for p in it["line"]]) for it in e.items if it.get("track")]
    at = {b["id"]: min((math.dist(centroid([tuple(p) for p in b["footprint"]]), p)
                        for p in places), default=math.inf) for b in rows}
    # k10 (#512, probe-k10b: a 230 m²-es ház tompa (0,58; 0,36) tetővel a 25%-os képen 0 piros
    # pixel): a tető legalább SETTLERS_HOME_RED-del pirosabb, mint zöld (style.roof_rgb_of)
    red = {b["id"]: (lambda c: c[0] - c[1])(roof_rgb_of(b)) for b in rows}
    ok = [i for i, w in sizes.items()
          if w is not None and w >= SETTLERS_HOME_MIN_PX and at[i] <= SETTLERS_HOME_AT_M
          and red[i] >= SETTLERS_HOME_RED - 1e-9]
    readable = len(ok)
    # k11 (#520, kritika k10: a szélesített ház tetején 16 piros pixel, a szomszéd telepesházén
    # 25 – „a ház a szomszédokkal azonos méretű legyen”): az olvasható ház a képen legalább
    # SETTLERS_HOME_PEER_SHARE-szer akkora, mint a legnagyobb másik telepesház
    peer = {i: max((v for j, v in sizes.items() if j != i and v is not None), default=0.0)
            for i in ok}
    if stays and ok and not any(sizes[i] >= SETTLERS_HOME_PEER_SHARE * peer[i] - 1e-9
                                for i in ok):
        got = ", ".join(f"{i}: {sizes[i]:.0f} px (a szomszéd {peer[i]:.0f} px)" for i in ok)
        out.append(f"a telepesek ({e.year:.0f}) olvasható háza a képen kisebb, mint a szomszéd "
                   f"telepesház ({got}; a szomszéd legalább {SETTLERS_HOME_PEER_SHARE:.0%}-a "
                   "kell) – a settle_homes a szomszéd méretére szélesítse "
                   "(settlers.peer_home_size), ne a határt lazítsd")
    if stays and readable < SETTLERS_HOME_READABLE:
        got = ", ".join(f"{i}: {'–' if w is None else f'{w:.0f}'} px, {at[i]:.0f} m, "
                        f"R−G {red[i]:.2f}" for i, w in sizes.items())
        out.append(f"a telepesek ({e.year:.0f}) helyén {readable} olvasható ház áll (a tető "
                   f"kinőtt, nem takart képterület-gyöke legalább {SETTLERS_HOME_MIN_PX:g} px a "
                   f"teljes képen, egy tárgytól legfeljebb {SETTLERS_HOME_AT_M:g} m-re, a "
                   f"tető R−G-je legalább {SETTLERS_HOME_RED:g}; legalább "
                   f"{SETTLERS_HOME_READABLE} kell; {got}) – a settle_homes a tárgyak helyén "
                   "álló házat válassza vagy szélesítse (settlers.widened_home), ne a határt "
                   "lazítsd")
    record("settlers_stay", effect=e.year, min_s=round(min(stays, default=0.0), 2),
           gone=gone, homes=len(homes), limit_s=least, readable=readable,
           sizes_px={i: None if w is None else round(w, 1) for i, w in sizes.items()},
           at_m={i: round(d, 1) for i, d in at.items()}, limit_px=SETTLERS_HOME_MIN_PX,
           limit_m=SETTLERS_HOME_AT_M, peer_px={i: round(v, 1) for i, v in peer.items()})
    return out


SETTLERS_HOME_LOOK_S = 0.25  # k9 (#506): a tetőszélesség az utolsó tárgy eltűnése után ennyivel


def settler_home_sizes(plan: Plan, e, rows: list[dict]) -> dict[int, float | None]:
    """k9 (#506, kritika-szekesfehervar-k8 P2-2): a telepesházak kész tetejének vetített
    mérete (a tető képterületének gyöke) képpontban a teljes felbontású képen, az utolsó tárgy
    eltűnése után SETTLERS_HOME_LOOK_S-mal, de a következő vágás előtt (Szfv: 2005; a vágás
    utáni képen a ház képen kívül áll). None: nincs póz, vagy a tető nem egészen a képen van
    (_in_frame). A kritikus-render 25%-os: 24 px itt 6 px ott.

    k10 (#512, Codex k9 P2, event_checks.py:1492): a mérés a kocka valódi évét nézi (a k9-es
    `max(év, ház éve)` a még kinövő házat késznek vette), a méretet a kinövés része
    (grown_share) és a tető nem takart része (_roof_visible: a közelebbi, már álló házak vetített
    burka) szorozza."""
    tl = plan.timeline
    end = max(it["sink"][1] for it in e.items if it.get("track"))
    f = min(tl.last_frame, round(end + SETTLERS_HOME_LOOK_S * tl.fps),
            *(c.frame - 1 for c in tl.cuts if c.frame > end))
    k, width = plan.track.get(f), layout(plan.meta.get("format")).resolution[0]
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    now = tl.year_at(f)
    out: dict[int, float | None] = {}
    for b in rows:
        top = grown_top(b, now)
        pts = [] if k is None else [project(k, (x, y, top), lens_mm=lens, aspect=aspect)
                                    for x, y in b["footprint"]]
        if not pts or not all(_in_frame(q) for q in pts):
            out[b["id"]] = None
            continue
        # a vetített tető területének gyöke (px): az elforgatott, keskeny ház befoglaló dobozának
        # szélessége a k8 122 m²-es házánál 34 px volt, a renderen 4–5 px (25%) látszott
        w, h = width, width / aspect
        ring = [(q[0] * w, q[1] * h) for q in pts]
        area = abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1)
                       in zip(ring, ring[1:] + ring[:1], strict=True))) / 2
        seen = _roof_visible(plan, k, b, top, now, lens, aspect)
        out[b["id"]] = math.sqrt(area) * grown_share(b, now) * seen
    return out


def _roof_visible(plan: Plan, k, b: dict, top: float, now: float, lens: float,
                  aspect: float) -> float:
    """k10 (#512): a tető mintapontjainak (a csúcsok a súlypont felé 15%-kal húzva, az
    oldalfelezők és a súlypont) nem takart része. k11 (#518, Codex k10 P2, event_checks.py:1757:
    a 80 m-en túli, a ház és a kamera közt álló takaró kimaradt, a mélység házanként egy szám
    volt): egy pont takart, ha a kamerától hozzá futó sugár (az utolsó 1 m nélkül) átmegy egy
    másik, a `now` évben már álló ház hasábján (alaprajz × alap–tetőmagasság; _ray_hits_prism) –
    a takarók a látósávban, bármilyen messze, a mélység sugaranként."""
    from ..geo import centroid

    ring = [tuple(p) for p in b["footprint"]]
    cx, cy = centroid(ring)
    mids = [((a[0] + c[0]) / 2, (a[1] + c[1]) / 2)
            for a, c in zip(ring, ring[1:] + ring[:1], strict=True)]
    samples = [(cx + 0.85 * (x - cx), cy + 0.85 * (y - cy)) for x, y in [*ring, *mids]]
    samples.append((cx, cy))
    cam = tuple(k.location)
    pts = [(x, y, top) for x, y in samples
           if project(k, (x, y, top), lens_mm=lens, aspect=aspect) is not None]
    if not pts:
        return 0.0
    # a látósáv befoglalója: a kamera és a tető mintapontjai
    xs, ys = [cam[0], *(p[0] for p in pts)], [cam[1], *(p[1] for p in pts)]
    box = (min(xs), min(ys), max(xs), max(ys))
    blockers = []
    for o in plan.data["buildings"]:
        if o is b or o["id"] == b["id"]:
            continue
        fp = [tuple(p) for p in o["footprint"]]
        ox, oy = [p[0] for p in fp], [p[1] for p in fp]
        if min(ox) > box[2] or max(ox) < box[0] or min(oy) > box[3] or max(oy) < box[1]:
            continue
        o_top = grown_top(o, now)
        if o_top <= o["base_z"] + 0.5:
            continue
        blockers.append((fp, (min(ox), min(oy), max(ox), max(oy)), o["base_z"], o_top))
    hidden = sum(1 for p in pts if any(_ray_hits_prism(cam, p, *blk) for blk in blockers))
    return 1.0 - hidden / len(pts)


def _ray_hits_prism(cam, p, fp, bbox, z0: float, z1: float, keep_m: float = 1.0) -> bool:
    """A `cam`-ból `p`-be futó szakasz (a `p` előtti `keep_m` nélkül) átmegy-e a `fp` alaprajzú,
    `z0`–`z1` magas hasábon: a szakasz alaprajzi vetületének az alaprajzon belüli darabjain a
    szakasz magassága metszi-e a [z0, z1] sávot."""
    from ..geo import point_in_ring

    (ax, ay, az), (bx, by, bz) = cam, p
    length = math.dist(cam, p)
    if length <= keep_m:
        return False
    end = 1.0 - keep_m / length
    dx, dy = bx - ax, by - ay
    lo_x, hi_x = sorted((ax, ax + dx * end))
    lo_y, hi_y = sorted((ay, ay + dy * end))
    if bbox[0] > hi_x or bbox[2] < lo_x or bbox[1] > hi_y or bbox[3] < lo_y:
        return False
    cuts = {0.0, end}
    for (x0, y0), (x1, y1) in zip(fp, fp[1:] + fp[:1], strict=True):
        ex, ey = x1 - x0, y1 - y0
        den = dx * ey - dy * ex
        if abs(den) < 1e-12:
            continue
        s = ((x0 - ax) * ey - (y0 - ay) * ex) / den
        u = ((x0 - ax) * dy - (y0 - ay) * dx) / den
        if 0.0 < s < end and 0.0 <= u <= 1.0:
            cuts.add(s)
    cuts = sorted(cuts)
    for s0, s1 in zip(cuts, cuts[1:], strict=False):
        sm = (s0 + s1) / 2
        if not point_in_ring((ax + dx * sm, ay + dy * sm), fp):
            continue
        za, zb = az + (bz - az) * s0, az + (bz - az) * s1
        if min(za, zb) <= z1 and max(za, zb) >= z0:
            return True
    return False


def _settlers_march(plan: Plan, e, window: tuple[float, float], arrive: float) -> list[str]:
    """A sor közepének útja a cím elejétől az érkezésig: a világban (legalább
    SETTLERS_MARCH_MIN_SHARE · march_m) és a képen, az érkezés pózával vetítve (képszélesség-arány,
    legalább SETTLERS_MARCH_MIN_SCREEN) – record("settlers_march")."""
    from ..settlers import item_position, march_m

    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)

    def centre(f: float) -> tuple[float, float]:
        ps = [item_position(it, f) for it in e.items]
        return sum(p[0] for p in ps) / len(ps), sum(p[1] for p in ps) / len(ps)

    def screen(f: float, pose):
        x, y = centre(f)
        return project(pose, (x, y, plan.grid.sample(x, y)), lens_mm=lens, aspect=aspect)

    # Codex k6 P3: a kép mozgása ne számítson menetnek – a két helyet ugyanazzal (az érkezés)
    # pózzal vetítjük (a sor a háttérhez képest halad), és a világbeli elmozdulást is mérjük
    pose = _key_at(plan, arrive)
    a, b = screen(window[0], pose), screen(arrive, pose)
    shift = math.dist(centre(window[0]), centre(arrive))
    # a kép 0..1-es koordinátái: az y a magasság egységében (→ képszélesség: / aspect)
    travel = 0.0 if a is None or b is None else math.hypot(b[0] - a[0], (b[1] - a[1]) / aspect)
    record("settlers_march", effect=e.year, start=round(window[0]), arrive=round(arrive),
           travel=round(travel, 4), shift_m=round(shift, 1), limit=SETTLERS_MARCH_MIN_SCREEN)
    if shift < SETTLERS_MARCH_MIN_SHARE * march_m(e):
        return [f"{_clock(plan, arrive)}: a telepesek ({e.year:.0f}) sora a cím alatt csak "
                f"{shift:.0f} m-t halad (a params.march_m legalább "
                f"{SETTLERS_MARCH_MIN_SHARE:.0%}-a) – futtasd újra a prepare_scene-t"]
    if travel < SETTLERS_MARCH_MIN_SCREEN:
        return [f"{_clock(plan, arrive)}: a telepesek ({e.year:.0f}) sora a cím alatt a képen "
                f"csak {travel:.1%}-nyit halad (legalább {SETTLERS_MARCH_MIN_SCREEN:.0%}: "
                "növeld a params.march_m-et, vagy a kamera kövesse)"]
    return []


def _settlers_label(plan: Plan, e, text: str, window: tuple[float, float]) -> list[str]:
    """A `params.label` címke a telepesek érkezési helyénél (a tárgyak végső közepétől legfeljebb
    SETTLERS_LABEL_M), és meg is jelenik a telepesek címablakában (Codex k6 P2: más fejezethez
    kötött, az évein kívüli vagy a HUD miatt elrejtett címke nem számít; a runtime-mal azonos
    label_checks._label_alpha) – record("settlers_label")."""
    from ..geo import centroid
    from .label_checks import LABEL_SEEN_ALPHA, _label_alpha

    cx, cy = centroid([centroid([tuple(p) for p in it["line"]]) for it in e.items])
    tl = plan.timeline
    labels = [(i, lb) for i, lb in enumerate(tl.labels) if lb.text == text]
    if not labels:
        return [f"a telepesek ({e.year:.0f}) params.label címkéje ({text}) nincs a labels között"]
    frames = range(math.ceil(window[0]), math.floor(window[1]) + 1, 3)
    shown = [(i, lb) for i, lb in labels
             if any((a := _label_alpha(plan, i, f)) is not None and a > LABEL_SEEN_ALPHA
                    for f in frames)]
    d = min((math.dist((lb.x, lb.y), (cx, cy)) for _i, lb in shown), default=math.inf)
    record("settlers_label", effect=e.year, label=text,
           dist_m=round(d, 1) if math.isfinite(d) else None, shown=len(shown),
           limit=SETTLERS_LABEL_M)
    if not shown:
        return [f"{_clock(plan, window[0])}: a(z) {text} címke a telepesek ({e.year:.0f}) "
                "címablakában egyszer sem látszik (a fejezete, az évei vagy a HUD miatt): kösd a "
                "címkét a telepesek fejezetéhez (chapters)"]
    if d > SETTLERS_LABEL_M:
        return [f"a(z) {text} címke {d:.0f} m-re áll a telepesek ({e.year:.0f}) érkezésétől "
                f"(legfeljebb {SETTLERS_LABEL_M:g} m): tedd a címkét a sor végéhez"]
    return []


# Fowler k19 #8: a tűz közepe (ruins.fire_core_spread) és a cserépre váltás (ruins.
# tile_swap_film_rise) mérése tervellenőrzés is, nem csak eszköz (tools/fire_after_check) és teszt
# az égő házak távolságának szórás / átlaga: teli korongon kb. 0,35 (a #145 célja), az üres
# közepű gyűrűn (k18) 0,19–0,26; a jelenlegi kóddal a szentendrei terv 0,39, a TikTok-változat
# 0,34 – a határ a gyűrűt fogja meg, nem a korong-cél tizedeit
FIRE_CORE_MIN_RATIO = 0.30
FIRE_CORE_MIN_INNER = 0.05  # a sugár belső harmadában égők aránya legalább ennyi


def check_fire_core(plan: Plan) -> list[str]:
    """A tűz közepe a csúcs után is ég (k19, #145, kritika-k18 P2-5: üres közepű gyűrű): a lángok
    csúcsa után FIRE_CORE_AFTER_S között az égő házak középponttól mért távolságának szórás /
    átlaga legalább FIRE_CORE_MIN_RATIO, és a sugár belső harmadában legalább FIRE_CORE_MIN_INNER
    részük ég (ruins.fire_core_spread, a scene.json ütemezésén)."""
    from ..geo import centroid
    from ..ruins import MIN_SAMPLE_HOUSES, RuinTimes, fire_core_spread
    from ..timeline import fire_clock_span

    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind != "fire":
            continue
        y_s, y_e = fire_clock_span(tl, e)[2:]
        mine = {b["id"]: RuinTimes(b["burn_from"], b["gone_from"], b.get("rebuild", 0.0))
                for b in plan.buildings if b.get("burn_from") is not None
                and y_s - 1e-6 <= b["burn_from"] <= y_e + 1e-6}
        if len(mine) < MIN_SAMPLE_HOUSES:
            continue
        positions = {b["id"]: centroid([tuple(p) for p in b["footprint"]])
                     for b in plan.buildings if b["id"] in mine}
        spread = fire_core_spread(tl, e, mine, positions)
        if not spread:
            continue
        ratio, inner = min(s[2] for s in spread), min(s[3] for s in spread)
        if ratio < FIRE_CORE_MIN_RATIO or inner < FIRE_CORE_MIN_INNER:
            out.append(f"{_clock(plan, tl.effect_frames(e)[0])}: a tűz közepe a csúcs után "
                       f"kialszik (szórás / átlag {ratio:.2f}, legalább "
                       f"{FIRE_CORE_MIN_RATIO:g}; belső harmad {inner:.0%}, legalább "
                       f"{FIRE_CORE_MIN_INNER:.0%}; ruins.burn_factor)")
    return out


def check_tile_swap(plan: Plan) -> list[str]:
    """A tűz után a fa házak film-időben, egyenletesen váltanak cserépre (k19, #147, kritika-k18
    P3-7: vörös hullám; Codex k19 #4: a megállóban sem egyszerre): a cseréptetős házak aránya
    bármely 3 s alatt legfeljebb TILE_SWAP_MAX_RISE-zal nő, és a váltás 10% → 90%-a legalább
    TILE_SWAP_MIN_SPAN_S (ruins.tile_swap_film_rise, a sorok `wood_until_frame`-je szerint)."""
    from ..ruins import (
        TILE_SWAP_MAX_RISE,
        TILE_SWAP_MIN_SPAN_S,
        swap_frames_of,
        tile_swap_film_rise,
    )

    tl = plan.timeline
    measured = tile_swap_film_rise(tl, plan.buildings, swap_frames_of(plan.buildings, tl))
    if measured is None:  # tűzvész vagy elég (a váltásig megmaradó) fa ház nélkül
        return []
    rise, span = measured
    out = []
    if rise > TILE_SWAP_MAX_RISE:
        out.append(f"a cseréptetős házak aránya 3 s alatt {rise:.0%}-kal nő (legfeljebb "
                   f"{TILE_SWAP_MAX_RISE:.0%}; ruins.TILE_SWAP_S)")
    if span < TILE_SWAP_MIN_SPAN_S:
        out.append(f"a cserépre váltás 10% → 90%-a {span:.1f} s (legalább "
                   f"{TILE_SWAP_MIN_SPAN_S:g} s; ruins.TILE_SWAP_S)")
    return out


DAWN_MIN_S = 2.5  # az utolsó láng kialvásától a teljes nappali fényig legalább ennyi (#184)
# k21 (kritika-k21 P3-7: a 2,5 s-os rámpa közepe meredek, Y 47 → 86 1,25 s alatt, 10–90% 1,6 s): a
# hajnal 10%-ától 90%-áig (night_factor 0,9 → 0,1) legalább ennyi
DAWN_RAMP_MIN_S = 2.0
DAWN_STEP = 0.1  # kocka: a 10–90%-os pontok ennyi lépésben keresve


def dawn_ramp(tl, start: float) -> tuple[float, float, float] | None:
    """A tűz utáni hajnal a `start` kockától (az utolsó láng kialvása): (a teljes nappali fény
    kockája, a 0,9-es és a 0,1-es éjszakai szint kockája); None, ha a film addig véget ér."""
    from ..timeline import night_factor

    f, hi, lo = start, None, None
    while f < tl.frame_end and (d := night_factor(tl, f)) > 0.0:
        if hi is None and d <= 0.9:
            hi = f
        if lo is None and d <= 0.1:
            lo = f
        f += DAWN_STEP
    if f >= tl.frame_end:
        return None
    return f, (f if hi is None else hi), (f if lo is None else lo)


def check_dawn(plan: Plan) -> list[str]:
    """A tűz utáni hajnal nem villan (k20, #184, kritika-k20 P2-7: a fény 1,5 s alatt jött
    vissza; k18, #126: legalább 2 s): az utolsó láng kialvásától (timeline.fire_out_frame) a
    teljes nappali fényig (night_factor 0) legalább DAWN_MIN_S telik el, és a közepe sem meredek
    (k21, kritika-k21 P3-7): 10–90% legalább DAWN_RAMP_MIN_S – ha a film addig tart."""
    from ..timeline import fire_out_frame

    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind != "fire":
            continue
        start = fire_out_frame(tl, e)
        if (ramp := dawn_ramp(tl, start)) is None:
            continue  # a film a hajnal közben ér véget
        f, hi, lo = ramp
        if (dawn := (f - start) / tl.fps) < DAWN_MIN_S - 1e-6:
            out.append(f"{_clock(plan, start)}: a tűz utáni hajnal {dawn:.1f} s (legalább "
                       f"{DAWN_MIN_S:g} s; timeline.NIGHT_DAWN_S)")
        if (mid := (lo - hi) / tl.fps) < DAWN_RAMP_MIN_S - 0.01:
            out.append(f"{_clock(plan, start)}: a tűz utáni hajnal 10–90%-a {mid:.2f} s (legalább "
                       f"{DAWN_RAMP_MIN_S:g} s; timeline.night_factor görbéje)")
    return out


def check_tile_roofs(plan: Plan) -> list[str]:
    """A tűz után a cserép fokozatosan borítja a várost (k20, #184, kritika-k20 P2-7: a #147
    15 s-a helyett kb. 5 s, mert a váltás a hajnal előtt indult, és a leégett mag egyszerre,
    cseréppel épült újra): a cserépre váltás (`wood_until_frame`) a hajnal vége után kezdődik, és
    a cseréptetős – látható, nem fa – házak aránya a tűzvész előtti házakon bármely 3 s alatt
    legfeljebb TILE_SWAP_MAX_RISE-zal nő (ruins.tile_roof_rise, a Blender Grow csoportjával
    azonos fa-szabállyal)."""
    from ..ruins import TILE_SWAP_MAX_RISE, tile_roof_rise
    from ..timeline import dawn_end_frame

    tl, out = plan.timeline, []
    fire = next((e for e in tl.effects if e.kind == "fire"), None)
    if fire is None:
        return []
    dawn = dawn_end_frame(tl, fire)
    swaps = [b["wood_until_frame"] for b in plan.buildings if "wood_until_frame" in b]
    if swaps and min(swaps) < dawn - 0.5:
        out.append(f"{_clock(plan, min(swaps))}: a cserépre váltás a hajnal vége "
                   f"({_clock(plan, dawn)}) előtt indul (ruins.tile_swap_frames)")
    if (measured := tile_roof_rise(tl, plan.buildings)) is not None:
        rise, at = measured
        if rise > TILE_SWAP_MAX_RISE:
            out.append(f"{_clock(plan, at)}: a cseréptetős házak aránya 3 s alatt "
                       f"{rise:.0%}-kal nő (legfeljebb {TILE_SWAP_MAX_RISE:.0%}; a leégett mag "
                       f"újraépülése és a cserépre váltás, ruins.REBUILD_WOOD_SHARE, "
                       f"ruins.TILE_SWAP_S)")
    return out


FIRE_SPREAD_MIN_S = 2.0  # a lángok 10% → 90%-os felfutása legalább ennyi (kritika-k14 P2-4)


def check_fire_spread(plan: Plan) -> list[str]:
    """A tűz terjed, nem egy pillanat alatt gyullad ki (k15, #74, kritika-k14 P2-4: a teljes
    gyűrű 0,25 s alatt): a tűzvész házainak 10%-a és 90%-a között (gyulladás, `burn_from`, a
    lángok órája, ruins.burn_clock szerint) legalább FIRE_SPREAD_MIN_S telik el."""
    from ..ruins import MIN_SAMPLE_HOUSES, burn_clock

    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind != "fire":  # a front becsapódásai egyenként gyújtanak, nem terjednek
            continue
        start, end = (round(v) for v in tl.effect_frames(e))
        y_s, y_e = tl.year_at(start), tl.year_at(end)
        burns = sorted(b["burn_from"] for b in plan.buildings
                       if b.get("burn_from") is not None and y_s - 1e-6 <= b["burn_from"] <= y_e)
        if len(burns) < MIN_SAMPLE_HOUSES:
            continue
        frames = list(range(start, end + 1))
        clocks = burn_clock(tl, frames, [], tail=0.0)  # a Blender lángjainak órája

        def frame_of(year: float, frames=frames, clocks=clocks) -> int:
            return next((f for f, c in zip(frames, clocks, strict=True) if c >= year),
                        frames[-1])
        lo, hi = burns[len(burns) // 10], burns[len(burns) * 9 // 10]
        if (span := (frame_of(hi) - frame_of(lo)) / tl.fps) < FIRE_SPREAD_MIN_S:
            out.append(f"{_clock(plan, start)}: a tűz {span:.2f} s alatt terjed szét (10% → 90%; "
                       f"legalább {FIRE_SPREAD_MIN_S:g} s; ruins.FIRE_SPREAD_SHARE)")
    return out
POP_DECLINE_GROWTH_MAX = 0.05  # … a beépített terület legfeljebb ennyit nőhet (#76)


def check_growth_follows_population(plan: Plan) -> list[str]:
    """A város nem nő, amikor a lakosság fogy (k15, #76, kritika-k14 P2-6: 1720 és 1744 között
    a lakosság 4000 → 2200, a beépített terület mégis 21%-kal nőtt): két népességadat között, ha
    a lakosság legalább POP_DECLINE_MIN-nel csökken, az álló házak alapterülete legfeljebb
    POP_DECLINE_GROWTH_MAX-szal nő."""
    from ..osm import signed_area

    tl, out = plan.timeline, []
    pop = dict(tl.population)
    rows = [(r["year"], r.get("gone_from", math.inf), r.get("rebuild", math.inf),
             abs(signed_area([tuple(q) for q in r["footprint"]]))) for r in plan.buildings]

    def built(year: float) -> float:
        return sum(a for y, g, rb, a in rows if y <= year and not g <= year < rb)
    # #410 review P3: ugyanaz a szakaszkereső, mint a jelenet decline_hold-ja (egymás utáni
    # fogyások egy szakaszban, a ritka adat – DECLINE_MAX_YEARS-nél hosszabb köz – nem fogyás)
    for y0, y1, _end in decline_spans(list(tl.population),
                                      year_range=(tl.keys[0][1], tl.keys[-1][1])):
        p0, p1 = pop[y0], pop[y1]
        a0, a1 = built(y0), built(y1)
        if a0 and (a1 - a0) / a0 > POP_DECLINE_GROWTH_MAX:
            out.append(f"{y0:.0f}–{y1:.0f}: a lakosság {p0:.0f} → {p1:.0f}, a beépített terület "
                       f"mégis {(a1 - a0) / a0:.0%}-kal nő (legfeljebb "
                       f"{POP_DECLINE_GROWTH_MAX:.0%}; scene.population_peak_end)")
    return out


# a visszatekerésben az álló házak legfeljebb ennyi része lóghat ki a képből (k16: 7%)
PROLOGUE_CUT_MAX = 0.02


# a visszatekerés mérése: minden ötödik ház, minden hatodik kocka, legalább ennyi álló ház
REWIND_HOUSE_STEP, REWIND_FRAME_STEP, REWIND_MIN_HOUSES = 5, 6, 20


def rewind_cut_share(plan: Plan, limit=None) -> tuple[float, int]:
    """A visszatekerés (prológus) legrosszabb kockája: az épp álló házak (minden ötödik) mekkora
    része esik a képen kívül, és melyik kockán. Álló a timeline.upright szerint: a kinövése
    kezdetétől (mint a Blenderben, Codex k17 #2), a lebontott, leégett ház a pusztulása és az
    újjáépülése közt nem (review P3, a camera_plan.prologue_fit_keys-zel közösen)."""

    tl, fr = plan.timeline, plan_frames(plan)  # #447
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    from ..timeline import upright

    houses = [(_footprint_centre(b), b["base_z"] + b["height"] / 2, b)
              for b in plan.buildings[::REWIND_HOUSE_STEP]]
    worst = (0.0, 0)
    for f in tl.prologue_render_frames()[::REWIND_FRAME_STEP]:
        if (k := plan.track.get(f)) is None:
            continue
        year = fr.year(f)
        now = [(c, z) for c, z, b in houses if upright(b, year)]
        if len(now) < REWIND_MIN_HOUSES:
            continue
        cut = sum(1 for (x, y), z in now
                  if not _in_frame(fr.project_key(k, (x, y, z), lens_mm=lens, aspect=aspect)))
        share = cut / len(now)
        # `limit` (év, arány) → a kocka határa: a legrosszabb a határhoz mérten (Szfv k16)
        worst = max(worst, (share, f), key=lambda w: (
            w[0] - (limit(fr.year(w[1]), w[0]) if limit else 0.0), w[0]))
    return worst


def check_rewind_keeps_the_city(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A visszatekerés (a prológus, és visszafelé az epilógus) a várost nem vágja le (k17, #97,
    #108, a tulajdonos: „a kamera ahogy közelít a városra, mindig le van vágva a város egy kis
    része” … „visszatekerésnél itt is kilóg a város egy csomó része a képről”): a prológus
    kockáin az épp álló házak legfeljebb PROLOGUE_CUT_MAX része esik a képen kívül
    (rewind_cut_share). A `plan_check.limits_accepted` `rewind_cut` eleme (Szfv k16, rendező
    2026-11-21: a kitöltés nyer) a kocka évének szakaszán nagyobb levágást fogad el."""
    from .accepted import Accepted

    acc = Accepted(cfg, "rewind_cut")
    share, f = rewind_cut_share(plan, lambda year, v: acc.limit(year, PROLOGUE_CUT_MAX, v))
    limit = acc.limit(plan.timeline.year_at(f), PROLOGUE_CUT_MAX) if f else PROLOGUE_CUT_MAX
    if share > limit + 1e-9:
        return [f"a visszatekerés {round(plan.timeline.year_at(f))}-es kockáján ({f}) az álló "
                f"házak {share:.1%}-a a képen kívül (legfeljebb {limit:.2%}; "
                f"camera.prologue_wide_until, timeline.prologue_seconds)"] + acc.stale()
    return acc.stale()


def check_modern_scale(plan: Plan) -> list[str]:
    """Nincs modern léptékű tömb a régi korszakban (k24, #247; a tulajdonos az 1713-as képről:
    „nagy, összefüggő épületek … amik biztosan nem épültek a 20. századig”): becsült évű nagy
    iskola, középület, bolt, garázs vagy nagy, udvaros tömb a fajtája és mérete szerinti határév
    (citylapse.scale.scale_floor, becslés) előtt nem épülhet el. A forrásolt évű ház, a templom
    és a műemlék (`landmark`) kivétel. Városfüggetlen."""
    from ..scale import ScaleRules, landmark_ids, modern_blocks_standing, visible_from

    out = []
    rows = plan.buildings
    data = getattr(plan, "data", None) or {}  # a tesztek egyszerűsített Plan-je meta nélküli
    rules = ScaleRules.from_dict(data.get("meta", {}).get("scale_rules"))
    for r, floor in sorted(modern_blocks_standing(rows, landmark_ids(rows), rules=rules),
                           key=lambda t: t[0]["year"]):
        name = f" ({r['name']})" if r.get("name") else ""
        out.append(f"{r['year']:.0f}: modern léptékű {r.get('kind', 'yes')} #{r['id']}{name} "
                   f"{visible_from(r):.1f}-tól látszik (kinövés), legkorábban {floor:.0f}-ban "
                   f"hihető (scale.scale_floor)")
    return out


# a műemlék vetített magassága a címe alatt legalább ennyi képpont (540 sorban) – a k20-as klipen
# a 32 px-es vetített keresztnek csak 10–15 px-e látszott (a vékony felső rész elvész), a kritika
# 25 látható képpontot kér …
MONUMENT_MIN_PX = 50
MONUMENT_STEP = 6  # ennyi kockánként mérve
MONUMENT_REF_ROWS = 540


def check_monument_size(plan: Plan) -> list[str]:
    """A fejezetcímmel bemutatott műemlék (a pestiskereszt) a kinövése után, a cím végéig
    legalább MONUMENT_MIN_PX képpont magas a MONUMENT_REF_ROWS soros képen (kritika-k20 P2-6,
    #183: 540p-n kb. 10 px-es szürke folt volt, a cím a keresztről szólt, a néző a
    templomokat látta)."""
    from ..monument import monument_height

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    caps = {cap.year: cap for cap in tl.captions if cap.show}
    for e in tl.effects:
        if e.kind != "monument" or (cap := caps.get(e.year)) is None:
            continue
        ground = plan.grid.sample(e.x, e.y)
        foot, top = (e.x, e.y, ground), (e.x, e.y, ground + monument_height())
        a, b = round(effect_done_frame(tl, e)), round(tl.caption_window(cap)[1])
        sizes = []
        for f in range(a, b, MONUMENT_STEP):
            k = plan.track.get(f)
            p0, p1 = (project(k, p, lens_mm=lens, aspect=aspect) for p in (foot, top)) \
                if k else (None, None)
            if p0 and p1:
                sizes.append(abs(p0[1] - p1[1]) * MONUMENT_REF_ROWS)
        if sizes and (px := sorted(sizes)[len(sizes) // 2]) < MONUMENT_MIN_PX:
            out.append(f"{_clock(plan, a)} {cap.title}: a műemlék {px:.0f} képpont magas "
                       f"(legalább {MONUMENT_MIN_PX} a {MONUMENT_REF_ROWS} soros képen)")
    return out


MIN_RISE_TO_PHOTO_S = 1.5  # az esemény vége és a fotója között legalább ennyi szünet


def event_done_frame(plan: Plan, cap) -> float | None:
    """A fejezet látható eseményének vége (kocka), ha van: a műemlék kinő, a mobilgát feláll, a
    töltés kinő, a szerelvény befut, a kiemelt épületek felizzanak; különben None."""
    from ..focus import FOCUS_BG_RAMP

    tl = plan.timeline
    for e in tl.effects:
        if e.year == cap.year and e.kind in ("monument", "wall", "dyke"):
            return effect_done_frame(tl, e)
    if any(n.get("year") == cap.year for n in plan.data.get("networks", [])):
        return float(train_frames(tl, cap.year)[-1])
    shot = (shot_for(plan.shots, cap.year) or {})
    if "focus_id" in shot or "focus_kind" in shot:
        # a kiemelés felizzása, de (Codex k14) a fejezetben kinövő kiemelt épületek elkészülése is
        a, b = tl.caption_window(cap)
        grown = [tl.frame_at(bl["year"]) for bl in _focus_targets(plan, shot)
                 if bl["year"] <= tl.year_at(b)]
        return max([a + FOCUS_BG_RAMP, *(g for g in grown if g > a)])
    return None


def check_event_before_photo(plan: Plan) -> list[str]:
    """Előbb az esemény, a fotó csak utána, szünettel (k14, #54, #67, a tulajdonos: „a vonat
    érkezése és a HÉV-fotó is túlságosan egyszerre van, művésztelep is, mobilgát is”; a
    pestiskeresztnél: „most kb. egyszerre történnek”): a fotókártya legalább
    MIN_RISE_TO_PHOTO_S-mal az esemény vége után úszik be."""
    from ..photos import card_start_frame

    tl, out = plan.timeline, []
    for cap in tl.captions:
        if not cap.photo or cap.photo.get("mode") != "card":
            continue
        if (done := event_done_frame(plan, cap)) is None:
            continue
        gap = (card_start_frame(cap, tl) - done) / tl.fps
        if gap < MIN_RISE_TO_PHOTO_S:
            out.append(f"{cap.title}: a fotó {gap:.1f} s-mal az esemény vége után úszik be "
                       f"(legalább {MIN_RISE_TO_PHOTO_S}; photo.card_start, dwell_seconds)")
    return out


# TikTok-k4 (#300, kritika-tiktok-k3 P2-1, ⚑ rendező: „Mehet a közelítés”): a templomfejezet két
# izzó temploma 2100 m-ről 1080p-n kb. 16 × 10 px-es szikra volt; a `check_title_subject` egy
# 12 px-es (félfelbontású) dobozt is elfogadott. A mért kiemelésű fejezet (_measured_focus:
# szürkítő vagy templomkiemelés – a 2. review, Fowler FR2-1 óta mind a négy kiemelés-ellenőrzés
# ezzel az egy predikátummal dönt, így a kikapcsolt szürkítés egyiket sem ejti ki) címablakában
# kinövő kiemelt épületek (focus_growers) MINDEGYIKE –
# legalább FOCUS_MIN_COUNT – legalább `plan_check.focus_min_px` magas a teljes felbontású képen, és
# a kép belső 60%-án áll (Box.centred), a címablak elvárt mintáinak (SUBJECT_STEP) legalább
# SUBJECT_SHARE részén; a hiányzó kamerapóz nem siker. Review (Google 2, Codex 3): a régi mérés
# minden álló kiemelt templomot
# számolt, a 40 px-t a régi Keresztelő Szent János vitte, a kinövő református a sávon kívül állt.
# A szürkítés nélküli, nem templomos kiemelés (lakótelep-fejezet: a tömbök a kép 6%-án,
# group_min_area) kimarad.
FOCUS_MIN_COUNT = 2
FOCUS_LEAD_S = 1.0  # a címablak előtt ennyivel befejeződő kinövés is a fejezeté


def _is_desaturating_focus(shot: dict | None) -> bool:
    """Szürkítő kiemelés: a kép többi része elhalványul (`desaturate_rest`), és van kiemelt
    épület (`focus_kind` / `focus_id`) – a néző csak azt látja."""
    return bool(shot and shot.get("desaturate_rest")
                and (shot.get("focus_kind") or shot.get("focus_id")))


def _is_church_focus(plan: Plan, shot: dict | None) -> bool:
    """Templomkiemelés: a felvétel kiemelt épületei (`focus_kind` / `focus_id`) közt templom van
    – a szürkítés mértékétől függetlenül (TikTok-k7 review, Codex C1: a `desaturate_rest` 0 /
    false / hiányzó értékénél a szürkítés és a közelség mérése kiesett, a színes város zöld
    lett)."""
    return bool(shot and (shot.get("focus_kind") or shot.get("focus_id"))
                and any(is_church(bl.get("kind", ""), bl.get("name"))
                        for bl in _focus_targets(plan, shot)))


def _measured_focus(plan: Plan, shot: dict | None) -> bool:
    """A kiemelés mérendő fejezete – a fejezetenkénti kiemelés-ellenőrzések (check_focus_size,
    check_focus_growth_in_title, check_desaturation_full) egy predikátuma (2. review, Fowler
    FR2-1): szürkítő kiemelés (_is_desaturating_focus) vagy templomkiemelés (_is_church_focus). A
    check_focus_close a #321 pontosítása óta templomonként mér (church_close_ups), nem
    fejezetenként (3. review, CR3-5)."""
    return _is_desaturating_focus(shot) or _is_church_focus(plan, shot)


def focus_growers(plan: Plan, cap) -> list[dict]:
    """A fejezet kiemelt épületei (_focus_targets), amelyek kinövése a címablakban (vagy legfeljebb
    FOCUS_LEAD_S-mal előtte) fejeződik be – a fejezet „épülő” témája; a régóta álló vagy a cím után
    befejeződő kiemelt épület nem számít."""
    tl = plan.timeline
    a, b = tl.title_window(cap)
    lo, hi = tl.year_at(a - FOCUS_LEAD_S * tl.fps), tl.year_at(b)
    return [bl for bl in _focus_targets(plan, shot_for(plan.shots, cap.year) or {})
            if lo <= bl["year"] <= hi]


def _projected_heights(plan: Plan, buildings: list[dict], window: tuple[float, float], *,
                       rows: float, finished: bool) -> dict[int, dict[int, float | None]]:
    """Az ablak mintakockáin (SUBJECT_STEP) az épületek vetített magassága (azonosító →
    magasság × `rows`); a tető a kinövés szerinti (`finished` False) vagy a kész (True). None, ha a
    kockán nincs kamerapóz, az épület még nem áll, nem vetíthető, vagy nem a kép belső 60%-án
    áll (Box.centred)."""
    from ..timeline import standing

    tl = plan.timeline
    a, b = window
    out: dict[int, dict[int, float | None]] = {}
    for f in range(round(a), round(b), SUBJECT_STEP):
        k, now = plan.track.get(f), tl.year_at(f)
        out[f] = {}
        for bl in buildings:
            box = None if k is None or not standing(bl, now) else _screen_box(
                plan, k, [(x, y, z) for x, y in bl["footprint"]
                          for z in (bl["base_z"],
                                    grown_top(bl, max(now, bl["year"]) if finished else now))])
            out[f][bl["id"]] = (box.y1 - box.y0) * rows if box is not None and box.centred() \
                else None
    return out


def focus_heights(plan: Plan, cap) -> dict[int, dict[int, float | None]]:
    """A címablak (title_window) mintáin a címablakban kinövő kiemelt épületek (focus_growers)
    vetített magassága képpontban a teljes felbontású képen, a kinövés szerinti tetővel
    (_projected_heights; check_focus_size). 2. review (Fowler FR2-8): a közelség mérése külön
    hívja (church_close_ups), nincs kapcsolós közös függvény."""
    return _projected_heights(plan, focus_growers(plan, cap), plan.timeline.title_window(cap),
                              rows=layout(plan.meta.get("format")).resolution[1], finished=False)


def focus_share(heights: dict[int, dict[int, float | None]], least: float,
                min_count: int = FOCUS_MIN_COUNT) -> float:
    """Az elvárt minták aránya, amelyeken minden kinövő kiemelt épület legalább `least` magas és
    a belső sávban áll (legalább `min_count` épülettel, alapból FOCUS_MIN_COUNT; k29:
    `plan_check.focus_min_count`; üres minta: 0)."""
    if not heights:
        return 0.0
    ok = sum(1 for hs in heights.values()
             if len(hs) >= min_count and all(h is not None and h >= least
                                                   for h in hs.values()))
    return ok / len(heights)


def growth_share(tl: Timeline, bl: dict, window: tuple[float, float]) -> float:
    """Az épület kinövésének (filmidőben, a `grow_years`-ből) a `window`-ba eső része (0..1).
    A pillanatnyi (0 hosszú) kinövés 1, ha az ablakban van, különben 0; a fordított (negatív
    `grow_years`-ű) kinövés 0 – nem mérhető, nem fogadható el (review Codex P2, Google P3-4b)."""
    from ..timeline import grow_years_of

    a, b = window
    g0, g1 = tl.frame_at(bl["year"] - grow_years_of(bl)), tl.frame_at(bl["year"])
    if g1 < g0 or grow_years_of(bl) < 0:
        return 0.0
    if g1 == g0:
        return 1.0 if a <= g1 <= b else 0.0
    return max(0.0, min(b, g1) - max(a, g0)) / (g1 - g0)


def focus_subjects(plan: Plan, cap) -> list[dict]:
    """A fejezet mért kiemelt épületei: a címablakban kinövők (focus_growers) és a fejezethez
    rendelt műemlékek (`landmark.chapter`) – ez utóbbi akkor is, ha jóval a cím előtt kinőtt (review
    Google P3-4a: épp ez volt az eredeti hibaosztály)."""
    rows = {bl["id"]: bl for bl in focus_growers(plan, cap)}
    for bl in _focus_targets(plan, shot_for(plan.shots, cap.year) or {}):
        if (bl.get("landmark") or {}).get("chapter") == cap.year:
            rows.setdefault(bl["id"], bl)
    return list(rows.values())


def focus_growth_shares(plan: Plan, cap, window: tuple[float, float] | None = None
                        ) -> dict[int, tuple[str, float]]:
    """A szürkítő kiemelésű fejezet mért kiemelt épületei (focus_subjects): azonosító → (név, a
    kinövés filmidejének a címablakba – `window`, alapból a title_window – eső része,
    growth_share). TikTok-k6 (#319)."""
    window = window or plan.timeline.title_window(cap)
    return {bl["id"]: (bl.get("name") or str(bl["id"]), growth_share(plan.timeline, bl, window))
            for bl in focus_subjects(plan, cap)}


def check_focus_growth_in_title(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k6 (#319, kritika-tiktok-k5 P3-2 ⚑, rendező: mehet): a „TEMPLOMOK ÉPÜLNEK” előtt a
    nagyobb, fehér templom (Keresztelő Szent János) már kinőtt, a címablakban csak felizzott. A
    `plan_check.focus_grow_in_title_min` (alapból nem mér) bekapcsolja – a mért kiemelésű
    fejezet (_measured_focus) kiemelt épületeinek (focus_subjects) kinövése (filmidőben)
    legalább ennyi részben a címablakba esik (focus_growth_shares)."""
    if (least := pc_limit(cfg, "focus_grow_in_title_min")) is None:
        return []
    tl, out = plan.timeline, []
    for cap in tl.captions_in_range():
        if not cap.show or not _measured_focus(plan, shot_for(plan.shots, cap.year)):
            continue
        window = tl.title_window(cap)  # review Fowler P3-9: egyszer számolva
        for name, share in focus_growth_shares(plan, cap, window).values():
            if share < least - 1e-9:
                out.append(f"{_clock(plan, window[0])} {cap.title}: a(z) {name} "
                           f"kinövésének csak {share:.0%}-a esik a címablakba (legalább "
                           f"{least:.0%}; landmark_overrides grow_years, auto_keys)")
    return out


def check_focus_size(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k4 (#300): a mért kiemelésű fejezet (_measured_focus) címablakának legalább
    SUBJECT_SHARE részén minden, a címablakban kinövő kiemelt épület (legalább
    FOCUS_MIN_COUNT) legalább `plan_check.focus_min_px` magas (1080p; alapból nem mér) és a
    kép belső 60%-án áll – telefonon is épület, ne szikra."""
    if (least := pc_limit(cfg, "focus_min_px")) is None:
        return []
    count = int(pc_limit(cfg, "focus_min_count"))
    out = []
    for cap in plan.timeline.captions_in_range():
        if not cap.show or not _measured_focus(plan, shot_for(plan.shots, cap.year)):
            continue
        heights = focus_heights(plan, cap)
        if (share := focus_share(heights, least, count)) < SUBJECT_SHARE:
            n = len(next(iter(heights.values()), {}))
            out.append(f"{cap.title}: a cím ablakának csak {share:.0%}-án áll mind a(z) {n} "
                       f"kinövő kiemelt épület {least:g} px magasan a kép belső 60%-án (legalább "
                       f"{count} épület, a minták {SUBJECT_SHARE:.0%}-án; a felvétel "
                       f"célpontja és távolsága)")
    return out


CHURCH_CLOSE_SEEN_S = 1.0  # #321 (rendező 2026-11-05): a templom a kinövése alatt legalább
# ennyi ideig egyfolytában középen, közelről – „egyszerre egy van a középpontban, kinő, kamera
# gyorsan fordul a következőre”; a k7-es „egyszerre legalább két templom” (GR2-5) elvetve. A közös
# kép is jó (3. review, CR3-1: a Keresztelő és a Blagovesztyenszka együtt nő ki)
CHURCH_CENTRE_MAX = 0.2  # 3. review (GR3-2, CR3-1, FR3-4): a templom közepe legfeljebb ennyire
# a kép közepétől (a kép 0..1-ében) – a belső 60% sarka 0,42 lenne, a Belgrád 0,246-on állt


Sample = tuple[float | None, float | None]  # (vetített magasság | None, távolság a középtől | None)


class ChurchCloseUp(NamedTuple):
    """Egy templom kinövése a templomszakaszon (church_close_ups): a leghosszabb közeli, középen
    álló szakasz (close_run, CHURCH_CENTRE_MAX) ideje (s), első és utolsó mintája (kocka), a
    kinövés kockái és mintái (church_close_samples). 4. review (FR4-2): egy mező egy jelentés – a
    szakasz garantált értékei (`run_dist`: a templom közepének legnagyobb távolsága a kép
    közepétől, a kép 0..1-ében; `run_size`: a legkisebb vetített magassága, a képmagasság
    arányában, a kész tetővel; szakasz nélkül None) és a kinövés legjobb értékei (`best_dist`,
    `best_size`) külön."""
    building: dict
    run_s: float
    run: tuple[int, int] | None
    growth: tuple[float, float]
    samples: dict[int, Sample]

    def _in_run(self) -> list[Sample]:
        return [v for f, v in self.samples.items() if self.run and self.run[0] <= f <= self.run[1]]

    @property
    def run_dist(self) -> float | None:
        return max((d for _, d in self._in_run()), default=None)

    @property
    def run_size(self) -> float | None:
        return min((h for h, _ in self._in_run()), default=None)

    @property
    def best_dist(self) -> float | None:
        return min((d for _, d in self.samples.values() if d is not None), default=None)

    @property
    def best_size(self) -> float | None:
        return max((h for h, _ in self.samples.values() if h is not None), default=None)


def close_run(samples: dict[int, Sample], least: float, centre_max: float = CHURCH_CENTRE_MAX
              ) -> tuple[int, int] | None:
    """A leghosszabb egybefüggő jó mintasor első és utolsó kockája (None: nincs jó minta): a
    templom legalább `least` magas (a képmagasság arányában; None: nem a belső 60%-on áll) és a
    közepe legfeljebb `centre_max`-ra van a kép közepétől."""
    best, start = None, None
    for f in sorted(samples):
        h, d = samples[f]
        if h is not None and h >= least - 1e-9 and d is not None and d <= centre_max + 1e-9:
            start = f if start is None else start
            if best is None or f - start > best[1] - best[0]:
                best = (start, f)
        else:
            start = None
    return best


def close_run_s(run: tuple[int, int] | None, fps: float) -> float:
    """A jó mintasor ideje: az első és az utolsó minta közti idő ((n − 1) lépés; 3. review, GR3-3,
    CR3-4: egy minta 0 s)."""
    return (run[1] - run[0]) / fps if run else 0.0


def church_close_samples(plan: Plan, b: dict, window: tuple[float, float]) -> dict[int, Sample]:
    """A templom mintái (SUBJECT_STEP) az ablakban: a kész tetővel vetített magasság
    (_projected_heights; a közelség a kamera távolsága, nem a kinövés állása) és a templom
    (alaprajz-közép, félmagasság) távolsága a kép közepétől."""
    from ..geo import centroid

    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    cx, cy = centroid([tuple(p) for p in b["footprint"]])
    centre = (cx, cy, b["base_z"] + b["height"] / 2)
    out = {}
    for f, hs in _projected_heights(plan, [b], window, rows=1.0, finished=True).items():
        q = project(plan.track[f], centre, lens_mm=lens, aspect=aspect) if f in plan.track \
            else None
        out[f] = (hs.get(b["id"]), math.dist(q, (0.5, 0.5)) if q else None)
    return out


def church_close_years(cfg: dict | None, plan: Plan | None = None) -> tuple[float, float] | None:
    """A `plan_check.church_close_years` ([tól, ig]: a templomszakasz évei, #321); ennek híján
    (Szfv k16, #564, K6: a szabály minden városra) a `plan` templomtúrájának (tour_spans) évei,
    az első túra elejétől az utolsó végéig; None, ha egyik sincs."""
    if years := pc_value(cfg, "church_close_years"):
        return float(years[0]), float(years[1])
    if plan is None or not (spans := tour_spans(plan.timeline, {s["year"] for s in plan.shots})):
        return None
    tl = plan.timeline
    return tl.year_at(min(a for a, _ in spans)), tl.year_at(max(b for _, b in spans))


# Szfv k16 (#564): a CHURCH_CLOSE_SEEN_S-nél rövidebb kinövés (a Szfv Szemináriumi temploma 0,71 s
# alatt nő ki, ebből 0,62 s-ig közelről, középen) a kinövés ennyi részéig álljon közelről
CHURCH_CLOSE_SHARE = 0.8


def close_need_s(row: "ChurchCloseUp", fps: float) -> float:
    """A templom ennyi ideig álljon közelről, középen: CHURCH_CLOSE_SEEN_S, a rövidebb kinövésnél
    annak CHURCH_CLOSE_SHARE része."""
    return min(CHURCH_CLOSE_SEEN_S, CHURCH_CLOSE_SHARE * (row.growth[1] - row.growth[0]) / fps)


def church_close_ups(plan: Plan, cfg: dict | None = None) -> list[ChurchCloseUp]:
    """A templomszakasz (church_close_years) forrásolt évű templomai (mint a church_growths: a
    film idővonalán kinőnek, és a kész évük a szakaszba esik) a kinövésük sorrendjében, a
    kinövés kockáin (a kezdetétől a végéig) mért közelséggel (church_close_samples, close_run)."""
    from ..style import is_church
    from ..timeline import grow_years_of

    years, least = church_close_years(cfg, plan), pc_limit(cfg, "focus_close_min")
    if years is None or least is None:
        return []
    tl, out = plan.timeline, []
    for b in plan.buildings:
        if b.get("year_source") not in ("osm", "forrás") or not is_church(
                b.get("kind", "yes"), b.get("name")) or not years[0] <= b["year"] <= years[1]:
            continue
        f0, f1 = tl.frame_at(b["year"] - grow_years_of(b)), tl.frame_at(b["year"])
        samples = church_close_samples(plan, b, (f0, f1 + 1))
        run = close_run(samples, least)
        out.append(ChurchCloseUp(b, close_run_s(run, tl.fps), run, (f0, f1), samples))
    return sorted(out, key=lambda r: r.growth)


def _fmt(v: float | None, spec: str = ".2f") -> str:
    return "nincs" if v is None else format(v, spec)


def check_focus_close(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k7 (#321; rendező pontosítása 2026-11-05: „szeretném a templomok kinövését
    közelebbről látni, nekem tökéletes olyan is, hogy egyszerre egy van a középpontban, kinő,
    kamera gyorsan forul a következőre”): a `plan_check.focus_close_min` és a
    templomszakasz (church_close_years; Szfv k16, #564, K6 óta alapból 0,15, és a szakasz a
    konfig híján a templomtúra) mellett – a templomszakasz minden
    forrásolt évű temploma a saját kinövése alatt legalább CHURCH_CLOSE_SEEN_S ideig
    egyfolytában középen áll (a közepe legfeljebb CHURCH_CENTRE_MAX-ra a kép közepétől; 3. review,
    GR3-2, CR3-1), és a kész teteje a képmagasság `focus_close_min` részénél magasabb
    (church_close_ups). Hogy egyenként vagy közös képen nőnek-e ki, azt nem méri (CR3-1: a
    Keresztelő és a Blagovesztyenszka közös képe elfogadott). A `plan_check.church_close_outside`
    templomai (rendező döntése 2026-11-05, „1: amit elér”: a kamera időben nem éri el őket)
    kivételek; hiba, ha a kivétel nem a szakasz egy templomára mutat, vagy a templom már
    teljesíti (elavult). A `plan_check.church_close_off_centre` templomai (rendező döntése
    2026-11-05, „Mindkettő marad”: a Belgrád 0,244-re a középtől, közelről) a saját `centre_max`-
    ukkal mérnek: a kinövésük alatt legközelebb ennyire a kép közepétől, a képmagasság
    `focus_close_min` részénél magasabban; ugyanígy elavult, ha a templom már 0,2-n belül nő ki."""
    if (least := pc_limit(cfg, "focus_close_min")) is None:
        return []
    if church_close_years(cfg, plan) is None:  # nincs templomszakasz és templomtúra
        return []
    exempt = {e["id"]: e for e in pc_entries(cfg, "church_close_outside")}
    off_centre = {e["id"]: e for e in pc_entries(cfg, "church_close_off_centre")}
    rows = church_close_ups(plan, cfg)
    out = []
    for i, e in [*exempt.items(), *off_centre.items()]:
        key = "church_close_outside" if i in exempt else "church_close_off_centre"
        mine = next((r for r in rows if r.building.get("id") == i), None)
        if mine is None or not e["years"][0] <= mine.building["year"] <= e["years"][1]:
            out.append(f"plan_check.{key}: a(z) {i} ({e['name']}) nem a "
                       f"templomszakasz {e['years'][0]}–{e['years'][1]} között kinövő temploma")
        elif mine.run_s >= close_need_s(mine, plan.timeline.fps) - 1e-9:
            out.append(f"plan_check.{key}: a(z) {e['name']} már közelről, középen "
                       f"nő ki – elavult kivétel")
        elif i in off_centre and (s := close_run_s(close_run(
                mine.samples, least, e["centre_max"]), plan.timeline.fps)) < \
                CHURCH_CLOSE_SEEN_S - 1e-9:
            # 4. review (CR4-1 = FR4-1 = GR4-1): a kivétel is egyszerre teljesülő szakaszt kér –
            # a saját centre_max-án belül ÉS legalább `least` magasan, legalább 1 s-ig
            b = mine.building
            out.append(f"{_vclock(plan, mine.growth[0])}–{_vclock(plan, mine.growth[1])}: a(z) "
                       f"{b.get('name')} ({b['year']:.0f}) a kinövése alatt csak {s:.2f} s-ig "
                       f"áll legfeljebb {e['centre_max']:g}-re a kép közepétől (a kivétele) a "
                       f"képmagasság {least:.0%}-ánál magasabban (legalább "
                       f"{CHURCH_CLOSE_SEEN_S:g} s; a kinövés alatt legközelebb "
                       f"{_fmt(mine.best_dist)}, legnagyobb {_fmt(mine.best_size, '.0%')}; "
                       f"plan_check.church_close_off_centre)")
    for r in rows:
        # k27 (#328, FR4-meg.): a kivétel csak a saját feltételét engedi el (a fenti ciklus méri),
        # a ciklusban nincs a később hozzáadott ellenőrzéseket is átugró `continue`
        own_exception = r.building.get("id") in exempt or r.building.get("id") in off_centre
        if not own_exception and r.run_s < (need := close_need_s(r, plan.timeline.fps)) - 1e-9:
            b = r.building
            out.append(f"{_vclock(plan, r.growth[0])}–{_vclock(plan, r.growth[1])}: a(z) "
                       f"{b.get('name')} ({b['year']:.0f}) a kinövése alatt csak {r.run_s:.2f} "
                       f"s-ig áll legfeljebb {CHURCH_CENTRE_MAX:g}-re a kép közepétől a "
                       f"képmagasság {least:.0%}-ánál magasabban (legalább "
                       f"{need:.2g} s; a kinövés alatt legközelebb "
                       f"{_fmt(r.best_dist)}, legnagyobb {_fmt(r.best_size, '.0%')}; a megállók, a "
                       f"felvétel célpontja és távolsága, a min_frames)")
    return out


def check_desaturation_full(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k7 (#321, a tulajdonos: „legyen szürkeárnyalatos a város többi része a
    kiemelkedésük alatt”): a `plan_check.desaturate_min` (Szfv k16, #564, E9 óta alapból 1,0)
    mellett – a mért kiemelésű fejezet (_measured_focus: a templomkiemelés kikapcsolt
    szürkítéssel is, review Codex C1) kiemelésének (a kiemelt házak izzásának,
    focus.focus_window) teljes ideje alatt, a be- és kiúszást (focus.GLOW_RAMP) leszámítva, a
    szürkítés (a Blender SceneDesat kulcsai, focus.desaturation_keys) legalább ennyi. 3. review
    (GR3-1, CR3-2): a templomszakasz (church_close_ups) minden elért, nem kivételes templomának
    kinövése alatt is – a temploma izzik (focus.focus_windows), a kép többi része legalább
    ennyire szürke (a Belgrád a cím vége után nőtt ki, színesben)."""
    from ..focus import GLOW_RAMP, desaturation_keys, focus_window, focus_windows
    from ..interp import piecewise

    if (least := pc_limit(cfg, "desaturate_min")) is None:
        return []
    tl, out = plan.timeline, []
    keys = desaturation_keys(plan.shots, tl)

    def grey(f: int) -> float:
        return piecewise(keys, f) if keys else 0.0

    for cap in tl.captions_in_range():
        if not cap.show or not _measured_focus(plan, shot := shot_for(plan.shots, cap.year)):
            continue
        a, b = focus_window(shot, cap, tl)
        frames = range(round(a) + GLOW_RAMP[0], round(b) - GLOW_RAMP[1] + 1)
        if not frames:  # Google P3-5: a be- és kiúszásnál rövidebb ablak nem mérhető, nem siker
            out.append(f"{_vclock(plan, a)} {cap.title}: a kiemelés ablaka ({(b - a) / tl.fps:.1f}"
                       f" s) rövidebb a be- és kiúszásnál, a szürkítés nem mérhető")
            continue
        low = [f for f in frames if grey(f) < least - 1e-6]
        if low:
            out.append(f"{_vclock(plan, low[0])} {cap.title}: a kiemelés alatt a kép többi része "
                       f"csak {grey(low[0]):.0%}-ig szürke (legalább {least:.0%}, {len(low)} "
                       f"kocka; shot.desaturate_rest)")
    exempt = {e["id"] for e in pc_entries(cfg, "church_close_outside")}
    rows = [r for r in church_close_ups(plan, cfg) if r.building.get("id") not in exempt]
    windows = focus_windows(plan.buildings, plan.shots, tl) if rows else {}
    for r in rows:
        own = windows.get(r.building["id"], [])
        frames = [f for f in range(round(r.growth[0]), round(r.growth[1]) + 1)
                  if not any(round(w0) <= f < round(w0) + GLOW_RAMP[0] for w0, _ in own)]
        dark = [f for f in frames  # a beúszás nem számít; a teljes fény a kiúszásig
                if not any(round(w0) <= f <= round(w1) - GLOW_RAMP[1] for w0, w1 in own)]
        low = [f for f in frames if grey(f) < least - 1e-6]
        name = f"{r.building.get('name')} ({r.building['year']:.0f})"
        if dark:
            out.append(f"{_vclock(plan, dark[0])}: a(z) {name} a kinövése alatt nem izzik "
                       f"({len(dark)} kocka; shot.focus_until, focus_radius)")
        if low:
            out.append(f"{_vclock(plan, low[0])}: a(z) {name} kinövése alatt a kép többi része "
                       f"csak {grey(low[0]):.0%}-ig szürke (legalább {least:.0%}, {len(low)} "
                       f"kocka; shot.focus_until)")
    return out


MAX_EVENT_LEAD_S = 0.5  # k21 (kritika-k21 P3-8): az esemény legfeljebb ennyivel a cím előtt


def check_event_before_title(plan: Plan) -> list[str]:
    """Az esemény a címével együtt indul, legfeljebb MAX_EVENT_LEAD_S-mal előtte (k21,
    kritika-k21 P3-8: az elkerülő út halvány nyomvonala 2 s-mal a „MEGÉPÜL AZ ELKERÜLŐ ÚT” előtt
    rajzolódott ki; mint a telkeknél, #187): minden effektre (út, kereszt, fal, gát, tűz…),
    amelynek évében látható fejezetcím van; a film legelső kockáján induló esemény kivétel."""
    tl, out = plan.timeline, []
    for e in tl.effects:
        if (cap := tl.visible_caption(e.year)) is None:  # k22 (Google k21 #9)
            continue
        seen = max(effect_visible_frame(tl, e), float(tl.frame_start))
        if seen <= tl.frame_start:
            continue
        lead = (tl.title_window(cap)[0] - seen) / tl.fps
        if lead > MAX_EVENT_LEAD_S + 1e-6:
            out.append(f"{_clock(plan, seen)} ({e.year}): a(z) {e.kind} {lead:.1f} s-mal a "
                       f"„{cap.title}” cím előtt látszik (legfeljebb {MAX_EVENT_LEAD_S})")
    return out


CASTRUM_MAX_STEP_S = 0.5  # a tábor alakja ennél gyorsabban nem változhat teljesen (kockánként)
CASTRUM_BLINK_S = 3.0  # 1→0→1 ennyin belül: eltűnt és visszaugrott


def check_castrum_continuity(plan: Plan) -> list[str]:
    """A római tábor nem tűnik el és nem ugrik vissza (kritika-k10 P1-1: a nyitás
    visszatekerésének végén 1–2 kockán eltűnt, az epilógus üres réten állt, majd visszaugrott):
    a videó kockasorrendjén a tábor alakja (roman.castrum_prologue_level, a filmben az omlás,
    roman.castrum_film_standing) kockánként legfeljebb 1/(CASTRUM_MAX_STEP_S·fps)-et változik, és
    nincs 1→0→1 CASTRUM_BLINK_S-en belül."""
    from .. import roman

    tl, out = plan.timeline, []
    fps = tl.fps
    for e in tl.effects:
        if e.kind != "castrum":
            continue
        abandoned = e.year + e.years

        def level(f: int, e=e, abandoned=abandoned) -> float:
            if f > tl.frame_end:
                return roman.castrum_prologue_level(f, tl, abandoned)
            return roman.castrum_film_standing(f, tl, abandoned)  # a film elején már áll (#121)
        order = video_frame_order(plan)
        seq = [level(f) for f in order]
        step = max(abs(b - a) for a, b in zip(seq, seq[1:], strict=False)) if len(seq) > 1 else 0
        if step > 1.0 / (CASTRUM_MAX_STEP_S * fps) + 1e-9:
            i = max(range(len(seq) - 1), key=lambda k: abs(seq[k + 1] - seq[k]))
            out.append(f"tábor: a videó {i / fps:.1f} s-ánál egy kockán {step:.0%}-ot változik "
                       f"(legfeljebb {1 / (CASTRUM_MAX_STEP_S * fps):.0%})")
        window = round(CASTRUM_BLINK_S * fps)
        for i, v in enumerate(seq):
            if v < 0.95:
                continue
            ahead = seq[i + 1:i + 1 + window]
            gone = next((j for j, w in enumerate(ahead) if w <= 0.05), None)
            if gone is not None and any(w >= 0.95 for w in ahead[gone:]):
                out.append(f"tábor: a videó {i / fps:.1f} s-ánál eltűnik és {CASTRUM_BLINK_S:.0f} "
                           f"s-on belül visszaugrik")
                break
    return out


EVENT_AFTER_ARRIVAL_S = 0.8  # arXiv-k11 J6: a figyelem az érkezés után kb. 1 s-mal áll be


def check_event_after_arrival(plan: Plan) -> list[str]:
    """A fejezet eseménye a kamera megérkezése után indul (arXiv-k11 J6, issue #19): az effekt
    kezdete legalább EVENT_AFTER_ARRIVAL_S-mal az érkezés (camera_plan.arrival) után van; a
    film legelső kockáján induló esemény (a nyitás folytatása) kivétel."""
    from ..camera_plan import arrival

    tl, out = plan.timeline, []
    shown = {c.year for c in tl.captions if c.show}
    for e in tl.effects:
        if e.year not in shown:
            continue
        start = tl.effect_frames(e)[0]
        if start <= tl.frame_start:
            continue
        lead = (start - arrival(tl, e.year)) / tl.fps
        if lead < EVENT_AFTER_ARRIVAL_S:
            out.append(f"{_clock(plan, start)} ({e.year}): a(z) {e.kind} {lead:.2f} s-mal a "
                       f"kamera érkezése után indul (legalább {EVENT_AFTER_ARRIVAL_S})")
    return out


MAX_FLOOD_STEP = 0.1  # az árvíz látszó vízfelülete egy kocka alatt legfeljebb ennyit változik
# (a legnagyobb területhez képest; a rendes emelkedés a YouTube-változatban kb. 0,04, a rövidebb
# TikTok-árvízben 0,08; a 9. körös ugrás 0,16 volt)


def flood_water_steps(plan: Plan) -> list[tuple[int, float]]:
    """Az árvíz kockáin (kocka, a látszó vízfelület változása az előzőhöz képest): a rács
    celláinak száma, ahol a faragott terep a vízsík alatt van, a sík átlátszatlanságával
    súlyozva (water_offset, water_alpha). Közelítés: a medret a vízszint alatti rács adja a
    vízmaszk helyett, és a faragás igen/nem (citylapse.flood.carved_height) – a Blender a maszk
    arányával lejtő partot farag (carved_height_frac, #70), a part csak a széleken tér el.
    A visszahúzódó víz halványulását (recede_alpha) nem számolja: az a terület változásán nem
    látszik."""
    import bisect

    from ..flood import WATER_PLANE_DROP_M, carved_height, water_alpha, water_offset

    tl, g = plan.timeline, plan.grid
    floods = [e for e in tl.effects if e.kind == "flood"]
    if not floods:
        return []
    water = plan.meta["water_level"]
    ex = plan.meta.get("vertical_exaggeration", 1.0)
    masked = bool((plan.meta.get("landcover") or {}).get("water"))
    drop = WATER_PLANE_DROP_M if masked else 0.0
    heights = sorted(carved_height(g.at(i, j), water, (g.at(i, j) < water) if masked else None)
                     for j in range(g.ny) for i in range(g.nx))
    frames = sorted({f for e in floods for f in range(math.floor(tl.effect_frames(e)[0]) - 1,
                                                      math.ceil(tl.effect_frames(e)[1]) + 2)})
    seen = []
    for f in frames:
        off = water_offset(tl, f, ex, drop)
        level = water - drop + off
        seen.append((f, water_alpha(off, drop) * bisect.bisect_left(heights, level)))
    top = max((v for _, v in seen), default=0.0) or 1.0
    return [(f, abs(v - u) / top) for (_, u), (f, v) in zip(seen, seen[1:], strict=False)]


def check_flood_water(plan: Plan) -> list[str]:
    """Az árvíz vize nem ugrik egy kockán (9. kör, próbarender 2:24,2: apadáskor a vízsík
    egy kocka alatt átlépte a medret és a lapos parti sávot – a víz hirtelen kiszélesedett, a
    partvonal lépcsőssé vált)."""
    return [f"{_clock(plan, f)}: az árvíz látszó vízfelülete egy kocka alatt {step:.0%}-kal "
            f"változik (legfeljebb {MAX_FLOOD_STEP:.0%})"
            for f, step in flood_water_steps(plan) if step > MAX_FLOOD_STEP]


# Az árvíz kiöntésének üteme (#248) az erősség legnagyobb kockánkénti lépéséhez (dk) mérve – így a
# rövidebb (TikTok-) árvízre is ugyanaz a mérce: egyenletes kiöntésnél a szárazföld egy kocka alatt
# legfeljebb dk része kerül víz alá.
MAX_FLOOD_LAND_PACE = 1.5  # az árvíz körüli szárazföldé: a #248 előtt 2,2 (TikTok 1,7), most 1,1
MAX_FLOOD_TILE_PACE = 10.0  # egy FLOOD_TILE_M-es négyzeté: a #248 előtt 20 (TikTok 13; a lapos
# völgyek), most 7,5 (6,5) – az eltérő szintű völgyek miatt ennél lejjebb csak lassabb árvízzel
FLOOD_TILE_M = 500.0
FLOOD_TILE_MIN_SHARE = 0.03  # ennél kisebb elöntött részű négyzet nem számít (néhány cella)


def flood_land_steps(plan: Plan) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Az árvíz kockáin a szárazföld elöntött részének változása az előzőhöz képest (kocka,
    ütem: az arány az árvíz erősségének legnagyobb kockánkénti lépéséhez mérve): az árvíz
    körüli LEVEL_CURVE_RADIUS_M sugarú négyzetben egészben, és FLOOD_TILE_M-es négyzetenként
    (a legnagyobb), a Blenderével azonos faragott terepen (flood.carved_terrain, a vízmaszkkal).
    #248 (a tulajdonos: „tud-e a duna egy picit kisebb lépésekben, folyamatosabban kiönteni és
    visszamenni, főleg a pataknál látványos ez”)."""
    from ..flood import carved_terrain

    tl, g = plan.timeline, plan.grid
    floods = [e for e in tl.effects if e.kind == "flood"]
    if not floods:
        return [], []
    water = plan.meta["water_level"]
    ex = plan.meta.get("vertical_exaggeration", 1.0)
    lc = plan.meta.get("landcover") or {}
    png = plan.scene_dir / lc["water"] if lc.get("water") else None
    z_at, drop = carved_terrain(g, water, png.read_bytes() if png and png.exists() else None,
                                lc.get("extent"))
    whole, tile = [], []
    for e in floods:  # árvizenként a saját helye, ideje és üteme (Codex k24 #3)
        w, t = _flood_land_steps_one(plan, e, z_at, drop, water, ex)
        whole += w
        tile += t
    return whole, tile


def _flood_land_steps_one(plan: Plan, e, z_at, drop: float, water: float, ex: float
                          ) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Egy árvíz (`e`) kiöntésének lépései a saját helye körül, a saját kockáin, a saját
    erősséglépéséhez (dk) mérve (flood_land_steps)."""
    import bisect

    from ..flood import LEVEL_CURVE_RADIUS_M, land_heights, water_offset

    tl, g, half = plan.timeline, plan.grid, FLOOD_TILE_M / 2
    n = round(LEVEL_CURVE_RADIUS_M / half)
    tiles = [land_heights(z_at, g, (e.x + a * half, e.y + b * half), half, water)
             for a in range(1 - n, n, 2) for b in range(1 - n, n, 2)]
    a0, a1 = tl.effect_frames(e)
    frames = list(range(math.floor(a0) - 1, math.ceil(a1) + 2))
    levels = [water - drop + water_offset(tl, f, ex, drop) for f in frames]
    counts = [[bisect.bisect_left(zs, lv) for lv in levels] for zs in tiles]
    total = [sum(c[t] for c in counts) for t in range(len(frames))]
    top = max(total, default=0) or 1
    dk = max(abs(tl.effect_intensity(e, f) - tl.effect_intensity(e, f - 1))
             for f in frames) or 1.0
    whole = [(frames[t], abs(total[t] - total[t - 1]) / top / dk) for t in range(1, len(frames))]
    big = [c for c in counts if max(c) >= FLOOD_TILE_MIN_SHARE * top]
    tile = [(frames[t], max((abs(c[t] - c[t - 1]) / max(c) / dk for c in big), default=0.0))
            for t in range(1, len(frames))]
    return whole, tile


MAX_FLOOD_COLLAPSE_PACE = 5.0  # az árvíz házai közül egy kockán legfeljebb ennyiszer dk része dől
# össze: a k23-ban a két tizedesre kerekített év (0,01 év kb. 5 kocka) 72 házat (10,4) döntött
# egy kockára, négy tizedessel 18 (2,6; TikTok 2,2)


def flood_collapse_pace(plan: Plan) -> list[tuple[int, float]]:
    """(kocka, ütem): az árvíz alatt összedőlő házak (tűz és elvándorlás nélkül) kockánként, az
    összesük és az erősség legnagyobb kockánkénti lépésének (dk) szorzatához mérve (#248)."""
    from collections import Counter

    tl = plan.timeline
    floods = [e for e in tl.effects if e.kind == "flood"]
    if not floods:
        return []
    spans = [tl.effect_frames(e) for e in floods]
    frames = [round(tl.frame_at(b["gone_from"])) for b in plan.buildings
              if b.get("ruin_cause") == RUIN_FLOOD  # Fowler k24 #11 (scene.apply_ruins)
              and any(a <= tl.frame_at(b["gone_from"]) <= z for a, z in spans)]
    if not frames:
        return []
    dk = max(abs(tl.effect_intensity(e, f) - tl.effect_intensity(e, f - 1)) for e in floods
             for f in range(math.floor(tl.effect_frames(e)[0]),
                            math.ceil(tl.effect_frames(e)[1]) + 2)) or 1.0
    return sorted((f, n / len(frames) / dk) for f, n in Counter(frames).items())


def check_flood_land(plan: Plan) -> list[str]:
    """Az árvíz egyenletesen önt ki és húzódik vissza (#248): egy kocka alatt az árvíz körüli
    szárazföld legfeljebb az erősség lépésének MAX_FLOOD_LAND_PACE-szeresét, egy FLOOD_TILE_M-es
    négyzeté legfeljebb MAX_FLOOD_TILE_PACE-szeresét önti el vagy szárítja ki, és a házai sem
    dőlnek össze csoportosan (MAX_FLOOD_COLLAPSE_PACE)."""
    whole, tile = flood_land_steps(plan)
    out = [f"{_clock(plan, f)}: az árvíz a szárazföldet egy kocka alatt az erősségénél "
           f"{s:.1f}-szer gyorsabban önti el vagy szárítja ki (legfeljebb {MAX_FLOOD_LAND_PACE:g})"
           for f, s in whole if s > MAX_FLOOD_LAND_PACE]
    out += [f"{_clock(plan, f)}: az árvíz egy {FLOOD_TILE_M:.0f} m-es négyzet szárazföldjét egy "
            f"kocka alatt az erősségénél {s:.1f}-szer gyorsabban önti el vagy szárítja ki "
            f"(legfeljebb {MAX_FLOOD_TILE_PACE:g})" for f, s in tile if s > MAX_FLOOD_TILE_PACE]
    out += [f"{_clock(plan, f)}: az árvíz házai egy kockán az erősségénél {s:.1f}-szer "
            f"gyorsabban dőlnek össze (legfeljebb {MAX_FLOOD_COLLAPSE_PACE:g})"
            for f, s in flood_collapse_pace(plan) if s > MAX_FLOOD_COLLAPSE_PACE]
    return out


def check_fleet(plan: Plan) -> list[str]:
    """Az első flotta (Sydney k2 #349, citylapse.fleet): a szakasz a következő szakasz kezdete
    előtt ér a végére (különben a hajók ugranának), és a hajók a film első kockáján már a képen
    vannak (a nyitás nem üres)."""
    from ..fleet import legs_of

    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind != "fleet" or not (e.paths and e.legs):
            continue
        legs = legs_of(e, tl)
        for a, b in zip(legs, legs[1:], strict=False):
            if a.frame + a.frames > b.frame:
                out.append(f"a flotta {a.end:.0f} m-es szakasza "
                           f"{_clock(plan, a.frame + a.frames)}-kor ér véget, a következő "
                           f"{_clock(plan, b.frame)}-kor indul "
                           "(a sail_s legyen rövidebb vagy a fejezet hosszabb)")
        for leg, spec in list(zip(legs, e.legs, strict=True))[1:]:
            # a fejezet címe alatt a hajók már horgonyoznak (állóképek 2026-11-08: a Sydney
            # Cove címe alatt még Botany Bayben jártak – a `lead_s` indítja őket korábban).
            # Vágásos fejezetnél (Sydney k3 P2-1) a hajók a kép alatt futhatnak be: a
            # jump-szakasz a feketében viszi őket a fejezet helyére, a képen maradást
            # shot_checks.check_fleet_anchored méri
            if spec.get("jump") or tl.transition_before(spec["year"]) == CUT:
                continue
            title = tl.frame_at(spec["year"])
            if leg.frame + leg.frames > title + tl.fps:
                out.append(f"a flotta {leg.end:.0f} m-es szakasza "
                           f"{_clock(plan, leg.frame + leg.frames)}-kor ér célba, a fejezete "
                           f"{_clock(plan, title)}-kor kezdődik (a lead_s indítsa korábban)")
        if legs[0].frame > tl.frame_start:
            out.append(f"a flotta csak {_clock(plan, legs[0].frame)}-kor indul (a film elején)")
    return out


LANDFILL_WET_MIN = 0.5  # a feltöltés cellájának közepe legalább ennyire vizes a vízmaszkban


def check_landfill_before_fill(plan: Plan) -> list[str]:
    """Sydney k3 (kritika-sydney-k3 P1-5: 1788-ban és 1794-ben a mai Circular Quay és a Walsh Bay
    ujjmólói látszottak): a feltöltés (`structure` / `landfill`) helyén a kezdete előtt víz van.
    A tábla cellái (a körvonalon belüli mai szárazföld, scene.landfill_cells) a vízmaszkban
    vizesek, a körvonalon belül nem kezd kinőni ház a feltöltés kezdete előtt, és a flotta
    sátrai és kunyhói (fleet.tents / huts, a Blenderrel azonos `camp_land_test`-tel) sem állnak
    rajta."""
    from ..flood import mask_red, wet_fraction_lookup
    from ..geo import centroid, point_in_ring
    from ..timeline import grow_years_of

    tl, out = plan.timeline, []
    fills = [e for e in tl.effects if e.kind == "structure" and e.shape == "landfill" and e.paths]
    if not fills:
        return []
    lc = plan.meta.get("landcover") or {}
    png = plan.scene_dir / lc["water"] if lc.get("water") else None
    frac = None
    if png is not None and png.exists() and lc.get("extent"):
        red, size, wet = mask_red(png.read_bytes())
        frac = wet_fraction_lookup(red, size, tuple(lc["extent"]), wet)
    camps = _camp_points(plan)
    for e in fills:
        ring = [tuple(p) for p in e.paths[0]]
        name = f"a(z) {e.year:.0f}–{e.year + e.years:.0f}-es feltöltés"
        cells = (e.params or {}).get("cells", [])
        if frac is not None and cells:
            # a körvonal szélén a vízmaszk pixele (20 m) és a cella közepe eltérhet: a széltől
            # egy pixelen belüli cella nem számít (Sydney: 1 / 22 cella, 0,33)
            px = (lc["extent"][2] - lc["extent"][0]) / size[0]
            dry = [c for c in cells
                   if frac(*(mid := ((c[0] + c[2]) / 2, (c[1] + c[3]) / 2))) < LANDFILL_WET_MIN
                   and _ring_edge_m(mid, ring) > px]
            if dry:
                out.append(f"{name}: {len(dry)} / {len(cells)} cellája a vízmaszkon kívül "
                           "(a mai part látszik a feltöltés előtt)")
        early = [b for b in plan.buildings if b["year"] - grow_years_of(b) < e.year
                 and point_in_ring(centroid([tuple(q) for q in b["footprint"]]), ring)]
        if early:
            first = min(early, key=lambda b: b["year"] - grow_years_of(b))
            out.append(f"{name}: {len(early)} ház már előtte kinő a helyén (a legkorábbi "
                       f"{first['id']}, {first['year'] - grow_years_of(first):.1f})")
        wet_camp = [(kind, since) for kind, x, y, since in camps
                    if since < e.year and point_in_ring((x, y), ring)]
        if wet_camp:
            out.append(f"{name}: {len(wet_camp)} sátor vagy kunyhó áll a helyén előtte "
                       f"({', '.join(sorted({k for k, _ in wet_camp}))})")
    return out


def _ring_edge_m(p: tuple[float, float], ring: list[tuple[float, float]]) -> float:
    """A pont távolsága a körvonal legközelebbi oldalától (belül is)."""
    from ..landuse import _point_segment_m
    return min(_point_segment_m(p, a, b) for a, b in zip(ring, ring[1:] + ring[:1], strict=True))


def _camp_points(plan: Plan) -> list[tuple[str, float, float, float]]:
    """A flotta táborának sátrai és kunyhói: (fajta, x, y, a megjelenés éve), a Blenderrel
    azonos helyeken (effects.build_fleet és ez is: fleet.camp_land_test)."""
    from ..fleet import camp_land_test, huts, tents

    tl, out = plan.timeline, []
    for f in tl.effects:
        if f.kind != "fleet" or not f.camp:
            continue
        on_land = camp_land_test(f, tl.effects, plan.grid.sample, plan.meta["water_level"])
        out += [("sátor", t["x"], t["y"], tl.year_at(t["rise"][0]))
                for t in tents(f, tl, on_land)]
        out += [("kunyhó", t["x"], t["y"], tl.year_at(t["rise"][0]))
                for t in huts(f, tl, on_land)]
    return out


def check_no_houses_before_landing(plan: Plan) -> list[str]:
    """Sydney k3 (#353, kritika-sydney-k2 „ismert”): a flotta partraszállása (az utolsó
    szakaszának éve, a SYDNEY COVE fejezet) előtt – a BOTANY BAY fejezetben – nem nő ki ház: a
    gyarmat előtt nincs európai épület. Flotta nélküli városra nem vonatkozik."""
    from ..timeline import grow_years_of

    out = []
    for f in plan.timeline.effects:
        if f.kind != "fleet" or not f.legs:
            continue
        landing = max(float(leg["year"]) for leg in f.legs)
        early = [b for b in plan.buildings if b["year"] - grow_years_of(b) < landing]
        if early:
            first = min(early, key=lambda b: b["year"] - grow_years_of(b))
            out.append(f"{len(early)} ház már a partraszállás ({landing:g}) előtt kinő (a "
                       f"legkorábbi {first['id']}, {first['year'] - grow_years_of(first):.2f}, "
                       f"{first.get('year_source')})")
    return out


MAX_HEAD_AREA = 0.03
MIN_ARROW_SAT = 0.6
# TikTok-k2 (#274, kritika-tiktok-k1 P3-3: a frontnyíl hegye x ≈ 0,82, y ≈ 0,42-n a jobb oldali
# ikonsor mellett): függőleges képen a nyíl minden pontja ennyi ráhagyással (a képszélesség
# arányában, 1080p-n 54 px) a jobb oldali gombsortól (TIKTOK_UI, y 840 px alatt x 900 px) – a hegy
# rámutató jel, a gombok mellett az ikonra mutat
ARROW_UI_MARGIN = 0.05


def check_front_arrow(plan: Plan) -> list[str]:
    """A frontnyíl feje a kirajzolódás végétől legfeljebb a kép 3%-a, függőleges képen nem ér a
    TikTok-gombsor mellé, és a színe a szürkítés után is telített piros (kritika-k8 P2-4). A HUD-dal
    való átfedést és a nyílfej HUD-távolságát egy ellenőrzés nézi: „a frontnyíl távol a HUD-tól”
    (check_arrow_head_hud, k4)."""
    import colorsys

    from ..subject_frame import ARROW_SAMPLE_FRAMES, dense_outline, hud_plane
    from ..war import (
        ARROW_DRAW,
        ARROW_RGB,
        WAR_DESAT_DEPTH,
        armies,
        arrow_shape,
        arrow_window,
        arrow_z,
    )

    tl, out = plan.timeline, []
    fronts = armies(tl)
    if not fronts:
        return out
    lay = layout(plan.meta.get("format"))
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    hw, _hh = lay.frame_half
    # a szín a szürkítés után: a grade alap-telítettsége (compose.SATURATION ~0,98) és a
    # front alatti mélység együtt csökkenti (közelítés HSV-ben)
    srgb = [c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in ARROW_RGB]
    h, sat, _ = colorsys.rgb_to_hsv(*srgb)
    sat *= 0.98 * (1 - WAR_DESAT_DEPTH)
    if sat < MIN_ARROW_SAT or not (h < 10 / 360 or h > 350 / 360):
        out.append(f"a frontnyíl a szürkítés után nem telített piros (telítettség {sat:.2f}, "
                   f"legalább {MIN_ARROW_SAT})")
    vertical = lay.resolution[0] < lay.resolution[1]
    m = ARROW_UI_MARGIN * 2 * hw
    for i, e in fronts:
        polys = arrow_shape(e)
        z = arrow_z(e, plan.grid)
        # a körvonal sűrítve (a gombsor sarkát az él közepe is érje), a teljes nyíl
        outline = [p for poly in polys for p in dense_outline(poly)] if vertical else []
        start, end = arrow_window(e, tl)
        worst_head, ui = 0.0, None
        for f in range(round(start + ARROW_DRAW * (end - start)), round(end),
                       ARROW_SAMPLE_FRAMES):
            if (k := plan.track.get(f)) is None:
                continue
            # csak a jobb oldali gombsor (y 840 px alatt x 900 px-től): a nyíl szára a kép bal
            # széléről szándékosan fut be
            if vertical and ui is None:
                plane = hud_plane([project(k, (x, y, z), lens_mm=lens, aspect=aspect)
                                   for x, y in outline], lay.frame_half)
                if any(y - m < TIKTOK_UI["low"] and x + m > TIKTOK_UI["right_low"]
                       for x, y in plane):
                    ui = f
            head = [project(k, (x, y, z), lens_mm=lens, aspect=aspect) for x, y in polys[-1]]
            if all(head):
                (ax, ay), (bx, by), (cx, cy) = head
                worst_head = max(worst_head,
                                 abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2)
        if ui is not None:
            out.append(f"{_clock(plan, ui)}: a frontnyíl a TikTok-felület (gombsor) mellé ér "
                       f"(ráhagyás {ARROW_UI_MARGIN:.0%} képszélesség)")
        record("front_arrow_head", effect=i, area=worst_head, limit=MAX_HEAD_AREA)  # #448
        if worst_head > MAX_HEAD_AREA:
            out.append(f"{_clock(plan, start)}: a frontnyíl feje a kép {worst_head:.1%}-a "
                       f"(legfeljebb {MAX_HEAD_AREA:.0%})")
    return out


def subject_chapters(plan: Plan) -> list[tuple[int, object, object]]:
    """A látható fejezetek eseménytárgyai (#462): (effektsorszám, effekt, felirat) minden army,
    fire és flood effektre, amelynek évében látható fejezetcím áll (az idővonal évein belül)."""
    from ..subject_frame import SUBJECT_EVENTS

    tl, out = plan.timeline, []
    for i, e in enumerate(tl.effects):
        if e.kind not in SUBJECT_EVENTS or not tl.keys[0][1] <= e.year <= tl.keys[-1][1]:
            continue
        if e.kind == "army" and e.from_x is None:
            continue
        cap = next((c for c in tl.captions if c.show and abs(c.year - e.year) < 0.5), None)
        if cap is not None:
            out.append((i, e, cap))
    return out


def check_subject_inner(plan: Plan, *, box: float | None = None,
                        head_box: float | None = None) -> list[str]:
    """#462 (k4): a fejezet eseményének tárgya a kép belső részén. A cím ablakának közepén (mint a
    fejezetkép-optimalizáló állóképe) a tárgy súlypontja (subject_frame.event_subject) a kép
    középső `box` részében (alapból SUBJECT_BOX); a front nyílfejének minden csúcsa a nyíl
    kirajzolódásának végétől (ARROW_DRAW) a nyíl ablakának végéig (war.arrow_window: legfeljebb a
    cím végéig) ARROW_SAMPLE_FRAMES kockánként a belső `head_box` részben (alapból HEAD_BOX).
    A mérés: `subject_inner` (súlypont, és frontnál a fej: `head_inside`, `head_first_out`)."""
    from ..subject_frame import (
        ARROW_SAMPLE_FRAMES,
        HEAD_BOX,
        SUBJECT_BOX,
        box_bounds,
        event_subject,
        inside_box,
        screen_centroid,
    )
    from ..war import ARROW_DRAW, arrow_window

    box = SUBJECT_BOX if box is None else box
    head_box = HEAD_BOX if head_box is None else head_box
    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    lo, hi = box_bounds(box)
    for i, e, cap in subject_chapters(plan):
        a, b = tl.caption_window(cap)
        f = round((a + b) / 2)
        subj = event_subject(i, e, tl, plan.grid, plan.buildings)
        key = _key_at(plan, f)
        c = screen_centroid([project(key, p, lens_mm=lens, aspect=aspect)
                             for p in subj["points"]])
        first_out = None
        if subj["head"] is not None:
            start, end = arrow_window(e, tl)
            for g in range(round(start + ARROW_DRAW * (end - start)), round(end),
                           ARROW_SAMPLE_FRAMES):
                if (k := plan.track.get(g)) is None:
                    continue
                if not all(inside_box(project(k, p, lens_mm=lens, aspect=aspect), head_box)
                           for p in subj["head"]):
                    first_out = g
                    break
        record("subject_inner", year=cap.year, effect=i, centroid=c, box=box,
               **({} if subj["head"] is None else
                  {"head_inside": first_out is None, "head_first_out": first_out}))
        if not inside_box(c, box):
            where = "a kamera mögött" if c is None else f"x={c[0]:.2f}, y={c[1]:.2f}"
            out.append(f"{_clock(plan, f)}: a(z) {e.kind} ({e.year:.0f}) tárgyának súlypontja "
                       f"nem a kép középső {box:.0%}-ában ({where}; {lo:.1f}..{hi:.1f})")
        if first_out is not None:
            out.append(f"{_clock(plan, first_out)}: a frontnyíl ({e.year:.0f}) feje kilóg a kép "
                       f"belső {head_box:.0%}-ából")
    return out


def _title_text_boxes(plan: Plan, cap) -> list[tuple[float, float, float]]:
    """A fejezetcím és (ha kiírja az elrendezés) az alcím szövegdoboza a képen: (x0, x1, alsó
    szél) 0..1-ben, y lefelé – a szélesség a check_overlay_layout modellje (karakterszám ×
    caption_em_w × méret, az alcímé 0,85-szörös), align_y CENTER."""
    from .label_checks import caption_em_w

    lay = layout(plan.meta.get("format"))
    hw, hh = lay.frame_half
    em, out = caption_em_w(lay), []
    texts = [("caption", cap.title, 1.0)]
    if cap.subtitle and lay.subtitles:
        texts.append(("subtitle", cap.subtitle, 0.85))
    for name, text, k in texts:
        (x, y), size = getattr(lay, name)
        w = len(text) * k * em * size
        x0, x1 = (x, x + w) if lay.aligns.get(name) == "LEFT" else (x - w / 2, x + w / 2)
        out.append((0.5 + x0 / (2 * hw), 0.5 + x1 / (2 * hw), 0.5 - (y - size / 2) / (2 * hh)))
    return out


def _below_text(q, boxes) -> float:
    """A képpont és a fölötte álló szövegdobozok alsó széle közti függőleges távolság
    (képmagasság; negatív: a pont a dobozba ér); a dobozok szélességén kívül végtelen."""
    return min((q[1] - bottom for x0, x1, bottom in boxes if x0 <= q[0] <= x1),
               default=math.inf)


def fire_structure_flames(tl, e, flaming: list[dict]) -> list[dict]:
    """Szfv k9 (#508, Codex k8 P2): a `flaming` (war.scene_flames) szerkezeti lángjai
    (structures.STRUCTURE_FLAME_ID), amelyek a tűz órájának éveiben gyulladnak és a tűz körében
    (`radius`) égnek – a burning_houses csak a házakat adta, a bazilika lángjait nem."""
    from ..geo import centroid
    from ..structures import STRUCTURE_FLAME_ID
    from ..timeline import fire_clock_span

    y_s, y_e = fire_clock_span(tl, e)[2:]
    return [b for b in flaming if b["id"] <= -STRUCTURE_FLAME_ID
            and y_s - 1e-6 <= b["burn_from"] <= y_e + 1e-6
            and math.dist(centroid([tuple(p) for p in b["footprint"]]), (e.x, e.y)) <= e.radius]


def check_subject_title_band(plan: Plan, *, gap: float | None = None) -> list[str]:
    """k7 (#494): a fejezet eseményének tárgya nem ér fel a címsávba. Amíg a cím látszik
    (caption_at_frame, a ki- és beúszással), ARROW_SAMPLE_FRAMES kockánként a tárgy
    minden képpontja, amely a cím vagy az alcím szövegdobozának szélességébe esik, legalább
    `gap`-pel (alapból SUBJECT_TITLE_GAP, képmagasság) a doboz alsó széle alatt. A tűznél az épp
    égő házak lángjának burka (subject_frame.flame_envelope: a kilengő nyelvek csúcsai és a kúpok
    pereme), a frontnál a kockán látható nyíl (war.arrow_shape_at) és az épp égő front-tüzek, az
    árvíznél az event_subject pontjai; csak a képen belüli pontok. Hogy ég-e a ház, azt a Blender
    lángjainak órája dönti el (war.scene_burn_clock, k8 #501, Codex k7: nem az évszám – a
    fejezet megállójában a tűz órája halad, az évszám áll). Mérés: `subject_title_band` (a
    legkisebb távolság és a kockája)."""
    from ..subject_frame import (
        ARROW_SAMPLE_FRAMES,
        SUBJECT_TITLE_GAP,
        burning_houses,
        event_subject,
        flame_alive,
        flame_envelope,
    )
    from ..war import arrow_shape_at, arrow_z, scene_burn_clock, scene_flames, war_fires

    gap = SUBJECT_TITLE_GAP if gap is None else gap
    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    chapters, clock, flaming = list(subject_chapters(plan)), {}, []
    if chapters:  # az egész filmre, mint a Blender (a kifutás a korábbi kockákon múlik)
        frames = list(range(tl.frame_start, tl.last_frame + 1))
        flaming = scene_flames(tl, plan.grid, plan.meta["water_level"], plan.buildings)
        clock = dict(zip(frames, scene_burn_clock(tl, frames, flaming), strict=True))
    for i, e, cap in chapters:
        a, b = tl.caption_window(cap)
        boxes = _title_text_boxes(plan, cap)
        army = e.kind == "army"
        if army:  # a kockán látható nyíl és az épp égő front-tüzek
            houses, z = war_fires(i, e, tl, plan.buildings), arrow_z(e, plan.grid)
        elif e.kind == "fire":  # a jelenet tényleges lánglistája (Codex k8 P2, #508): a tűz
            # házai és a vele égő szerkezetek (a bazilika) lángjai, ahogy a Blender kapja
            houses = (burning_houses(tl, e, plan.buildings)
                      + fire_structure_flames(tl, e, flaming))
        else:
            houses = []
        static = None if houses or army else event_subject(i, e, tl, plan.grid,
                                                           plan.buildings)["points"]
        worst = (math.inf, None)
        for f in range(math.ceil(a), math.floor(b) + 1, ARROW_SAMPLE_FRAMES):
            shown = tl.caption_at_frame(f)
            if (k := plan.track.get(f)) is None or shown is None or shown[0] is not cap \
                    or shown[1] <= 0.0:
                continue
            y = clock.get(f, tl.year_at(f))
            pts = static if static is not None else [p for h in houses if flame_alive(h, y)
                                                      for p in flame_envelope(h)]
            if army:
                pts = pts + [(x, yy, z) for poly in arrow_shape_at(e, tl, f) for x, yy in poly]
            qs = [q for p in pts if (q := project(k, p, lens_mm=lens, aspect=aspect)) is not None
                  and 0.0 <= q[0] <= 1.0 and 0.0 <= q[1] <= 1.0]
            if qs and (d := min(_below_text(q, boxes) for q in qs)) < worst[0]:
                worst = (d, f)
        d, f = worst
        if f is None:
            continue
        record("subject_title_band", year=cap.year, effect=i, gap=round(d, 4), frame=f,
               limit=gap)
        if d < gap:
            out.append(f"{_clock(plan, f)}: a(z) {e.kind} ({e.year:.0f}) tárgyának teteje "
                       f"{d:.1%} képmagasságra a fejezetcím ({cap.year}) sávja alatt (legalább "
                       f"{gap:.0%}, amíg a cím látszik): fordítsd lejjebb a fejezet képét (a shot "
                       "célpontja előrébb, tools/shot_optimize.py)")
    return out


def check_arrow_head_hud(plan: Plan, *, margin: float | None = None) -> list[str]:
    """#467 (k4): a frontnyíl és a HUD egyetlen közelségi ellenőrzése. A nyíl teljes látható
    ideje alatt (war.arrow_window; a haladó fej és a kirajzolt szár is, war.arrow_shape_at),
    ARROW_SAMPLE_FRAMES kockánként: a nyíl egyik sokszöge sem metszi és nem fedi a HUD dobozait
    („átfut a HUD-on”), és a feje legalább `margin`-nyira (alapból HEAD_HUD_MARGIN, a
    képszélesség arányában) marad tőlük. A távolság a vetített sokszög és a doboz pontos
    távolsága (subject_frame.poly_box_gap). A mérés: `front_head_hud` (a legkisebb fejtávolság)."""
    from ..subject_frame import ARROW_SAMPLE_FRAMES, HEAD_HUD_MARGIN, head_hud_gap
    from ..war import armies, arrow_shape_at, arrow_window, arrow_z

    margin = HEAD_HUD_MARGIN if margin is None else margin
    tl, out = plan.timeline, []
    lay = layout(plan.meta.get("format"))
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    title = plan.meta.get("title", "")
    for i, e in armies(tl):
        z = arrow_z(e, plan.grid)
        start, end = arrow_window(e, tl)
        worst, crossed = (math.inf, None, None), None
        for f in range(math.ceil(start), round(end), ARROW_SAMPLE_FRAMES):
            if (k := plan.track.get(f)) is None or not (polys := arrow_shape_at(e, tl, f)):
                continue
            boxes = hud_boxes(lay, tl, f, title)
            gaps = [head_hud_gap([project(k, (x, y, z), lens_mm=lens, aspect=aspect)
                                  for x, y in poly], boxes, lay.frame_half) for poly in polys]
            if crossed is None and any(g is not None and g[0] == 0.0 for g in gaps[:-1]):
                crossed = f
            if (g := gaps[-1]) is not None and g[0] < worst[0]:
                worst = (g[0], g[1], f)
        if crossed is not None:
            out.append(f"{_clock(plan, crossed)}: a frontnyíl ({e.year:.0f}) átfut a HUD-on")
        gap, name, f = worst
        if f is None:
            continue
        record("front_head_hud", effect=i, gap=gap, box=name, limit=margin)
        if gap < margin:
            out.append(f"{_clock(plan, f)}: a frontnyíl ({e.year:.0f}) feje {gap:.1%} "
                       f"képszélességre a HUD-tól ({name}; legalább {margin:.0%})")
    return out


def check_marsh_view(plan: Plan, cfg: dict | None) -> list[str]:
    """k4 (#459, Codex P2): a képcél (`plan_check.shot_goals`) `marsh_min`-je a kész pályán is
    teljesül: a fejezet címablakának közepén (a fejezetkép-optimalizáló állóképének kockáján) a
    látható terep legalább ekkora része mocsár (marsh_screen_share, a legnagyobb mocsár-effekt
    szerint). A mérés: `marsh_view`."""
    from ..marsh import marsh_effects
    from ..shot_checks import is_chapter_year

    tl, out = plan.timeline, []
    goals = [g for g in ((cfg or {}).get("plan_check") or {}).get("shot_goals", [])
             if g.get("marsh_min")]
    for g in goals:
        cap = next((c for c in tl.captions if is_chapter_year(c.year, [g["year"]])), None)
        if cap is None:
            out.append(f"{g['year']:g}: a képcél mocsárarányt kér, de nincs ilyen fejezet")
            continue
        a, b = tl.caption_window(cap)
        f = round((a + b) / 2)
        share = max((marsh_screen_share(plan, e, f) for e in marsh_effects(tl)), default=0.0)
        record("marsh_view", year=cap.year, share=share, limit=g["marsh_min"])
        if share < g["marsh_min"]:
            out.append(f"{_clock(plan, f)} ({cap.year:g}): a látható terep {share:.1%}-a mocsár "
                       f"(a képcél legalább {g['marsh_min']:.0%})")
    return out


TANK_STOP_SHARE = 0.1  # a megállás előtti utolsó kockán a sebesség legfeljebb a csúcs ennyiszerese
# a csúcssebesség ennyiszerese alatt a tank áll (lebegőpontos zaj, nem mozgás)
TANK_STILL_SHARE = 1e-6
TANK_AFTER_REST_FRAMES = 2  # a megállás után ennyi kockán méri, hogy valóban áll


class ColumnStop(NamedTuple):
    """Az oszlop hibás megállása: a kocka és az ok (column_stops_early)."""
    frame: int
    reason: str


COLUMN_STOPS_EARLY = "a front vége előtt megáll"
COLUMN_MOVES_AFTER_REST = "a megállása után is mozog"
COLUMN_BRAKES_HARD = "hirtelen fékez (nem lassulva áll meg)"


def column_stops_early(e, tl) -> ColumnStop | None:
    """Az első tank hibás megállása az okával (Fowler k19-3 #12): a megállása (war.column_frames
    `rest`) előtt megáll (COLUMN_STOPS_EARLY), a megállás után még mozog
    (COLUMN_MOVES_AFTER_REST), vagy az utolsó mozgó kockán sem lassult le (COLUMN_BRAKES_HARD);
    None, ha az oszlop végig halad és lassulva áll meg. Kockánként méri a war.tank_pose-t, így a
    nyíl ablakának hosszától független (Codex k19-2 #7, Fowler k19-2 #3)."""
    from ..war import column_frames, tank_pose

    start, _draw, rest, _end = column_frames(e, tl)
    frames = list(range(math.ceil(start), math.ceil(rest) + TANK_AFTER_REST_FRAMES + 1))
    lead = [tank_pose(e, tl, 0, f) for f in frames]
    speeds = [math.dist((a.x, a.y), (b.x, b.y)) for a, b in zip(lead, lead[1:], strict=False)]
    top = max(speeds, default=0.0)
    if top <= 0:
        return ColumnStop(frames[0], COLUMN_STOPS_EARLY)
    still = TANK_STILL_SHARE * top
    moving = [(f, v) for f, v in zip(frames, speeds, strict=False) if f + 1 <= rest]
    for f, v in moving:
        if v <= still:
            return ColumnStop(f, COLUMN_STOPS_EARLY)
    for f, v in zip(frames, speeds, strict=False):
        if f >= math.ceil(rest) and v > still:
            return ColumnStop(f, COLUMN_MOVES_AFTER_REST)
    if moving and moving[-1][1] > TANK_STOP_SHARE * top:
        return ColumnStop(moving[-1][0], COLUMN_BRAKES_HARD)
    return None


def check_front_tanks(plan: Plan) -> list[str]:
    """A harckocsik (k19, #160, a tulajdonos: „fura, hogy ennyire picik a tankok … mozognak egy
    darabig, aztán megállnak”): a képen legalább war.TANK_MIN_PX méretűek (1080p), a lebegő nyíl
    nem takarja őket (k19-2: „ablakok egy piros csíkon”), az oszlop a nyíl idejének végéig halad
    és csak lassulva áll meg (column_stops_early), és egy tank sem előzi meg a nyíl hegyét."""
    from ..geo import point_in_ring
    from ..war import (
        TANK_COUNT,
        TANK_HEIGHT_M,
        TANK_LENGTH_M,
        TANK_MIN_PX,
        armies,
        arrow_shape_at,
        arrow_tip_along,
        arrow_z,
        column_frames,
        has_tanks,
        tank_appear_frame,
        tank_footprint,
        tank_pose,
        tank_z,
    )

    tl, out = plan.timeline, []
    lay = layout(plan.meta.get("format"))
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    res_w, res_h = lay.resolution
    px_w, px_h = res_w * 1080 / min(res_w, res_h), res_h * 1080 / min(res_w, res_h)  # 1080p
    for _i, e in armies(tl):
        if not has_tanks(e):  # k3 (#437): a harckocsi előtti kor serege tank nélkül (war.has_tanks)
            continue
        z_arrow = arrow_z(e, plan.grid)
        start, _draw, _rest, end = column_frames(e, tl)
        appear = [tank_appear_frame(e, tl, k) for k in range(TANK_COUNT)]
        smallest, ahead, hidden = None, None, None
        for f in range(math.ceil(start), round(end), 4):
            if (key := plan.track.get(f)) is None:
                continue
            arrow = [[project(key, (x, y, z_arrow), lens_mm=lens, aspect=aspect)
                      for x, y in poly] for poly in arrow_shape_at(e, tl, f)]
            arrow = [p for p in arrow if all(p)]
            for k in range(TANK_COUNT):
                if appear[k] is None or f < appear[k]:
                    continue
                p = tank_pose(e, tl, k, f)
                if ahead is None and p.along + TANK_LENGTH_M / 2 > arrow_tip_along(e, tl, f):
                    ahead = f
                z = tank_z(plan.grid, p, e)
                corners = [(x, y, z + c) for x, y in tank_footprint(p)
                           for c in (0.0, TANK_HEIGHT_M)]
                pts = [project(key, c, lens_mm=lens, aspect=aspect) for c in corners]
                if not all(pts) or not all(0 <= x <= 1 and 0 <= y <= 1 for x, y in pts):
                    continue  # a képen kívül
                size = max((max(x for x, _ in pts) - min(x for x, _ in pts)) * px_w,
                           (max(y for _, y in pts) - min(y for _, y in pts)) * px_h)
                if smallest is None or size < smallest[0]:
                    smallest = (size, f)
                # a tank teteje (a közepe) a képen a nyíl sokszögei alá esik: a nyíl takarja
                top = project(key, (p.x, p.y, z + TANK_HEIGHT_M), lens_mm=lens, aspect=aspect)
                if hidden is None and top and any(point_in_ring(top, poly) for poly in arrow):
                    hidden = f
        if smallest is not None and smallest[0] < TANK_MIN_PX:
            out.append(f"{_clock(plan, smallest[1])}: a tank a képen {smallest[0]:.0f} px "
                       f"(1080p; legalább {TANK_MIN_PX:g}; war.TANK_LENGTH_M)")
        if ahead is not None:
            out.append(f"{_clock(plan, ahead)}: a tank megelőzi a frontnyíl hegyét")
        if hidden is not None:
            out.append(f"{_clock(plan, hidden)}: a tankot takarja a frontnyíl (war.TANK_SIDE_M)")
        if (stop := column_stops_early(e, tl)) is not None:
            out.append(f"{_clock(plan, stop.frame)}: a harckocsioszlop {stop.reason} "
                       f"(war.column_ease)")
    return out


# Szfv k16 (#549, rendező: „nyilak szélessége azonos legyen”): a frontnyilak szára és feje a képen
# (1080p, a kirajzolás végétől a nyíl ablakának végéig mért medián) legfeljebb ennyiszer tér el
ARROW_SIZE_TOL = 1.15


def arrow_screen_sizes(plan: Plan, e) -> tuple[float, float] | None:
    """(a szár szélessége, a fej hossza) px-ben 1080p-n a nyíl kirajzolódása után, a kép kockáin
    mért mediánként (a szár a tengely 30, 50, 70%-ánál); None, ha egy kocka sincs a pályán."""
    import statistics

    from ..war import ARROW_DRAW, arrow_window, arrow_z, column_axis, head_len, shaft_width

    tl = plan.timeline
    lay = layout(plan.meta.get("format"))
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    res_w, res_h = lay.resolution
    px_w, px_h = res_w * 1080 / min(res_w, res_h), res_h * 1080 / min(res_w, res_h)
    sx, sy, ux, uy, shaft = column_axis(e)
    w, z = shaft_width(e), arrow_z(e, plan.grid)
    start, end = arrow_window(e, tl)
    widths, heads = [], []

    def px(a, b):
        return math.hypot((a[0] - b[0]) * px_w, (a[1] - b[1]) * px_h)

    for f in range(round(start + ARROW_DRAW * (end - start)), round(end), 6):
        if (key := plan.track.get(f)) is None:
            continue
        for share in (0.3, 0.5, 0.7):
            cx, cy = sx + ux * shaft * share, sy + uy * shaft * share
            a = project(key, (cx - uy * w / 2, cy + ux * w / 2, z), lens_mm=lens, aspect=aspect)
            b = project(key, (cx + uy * w / 2, cy - ux * w / 2, z), lens_mm=lens, aspect=aspect)
            if a and b:
                widths.append(px(a, b))
        base = project(key, (sx + ux * shaft, sy + uy * shaft, z), lens_mm=lens, aspect=aspect)
        tip = project(key, (sx + ux * (shaft + head_len(e)), sy + uy * (shaft + head_len(e)), z),
                      lens_mm=lens, aspect=aspect)
        if base and tip:
            heads.append(px(base, tip))
    if not widths or not heads:
        return None
    return statistics.median(widths), statistics.median(heads)


def check_arrow_sizes(plan: Plan) -> list[str]:
    """A frontnyilak a képen egyformák (Szfv k16, #549): a szár szélessége és a fej hossza a
    kirajzolás után (arrow_screen_sizes) nyilanként legfeljebb ARROW_SIZE_TOL-szor tér el. A
    különböző távolságú fejezetképeken egyforma világméretű nyíl a képen nem egyforma (1944: 2800
    m, 1543: 1600 m) – az üzenet nyilanként megadja, mire állítsd az `army.params.shaft_scale`-t
    és `head_scale`-t, hogy a nyilak a mediánjukhoz igazodjanak."""
    import statistics

    from ..war import armies

    sizes = {}
    for i, e in armies(plan.timeline):
        if (got := arrow_screen_sizes(plan, e)) is not None:
            sizes[i] = (e, *got)
            record("front_arrow_size", effect=i, year=e.year, shaft_px=round(got[0], 1),
                   head_px=round(got[1], 1))
    if len(sizes) < 2:
        return []
    out = []
    for n, what, key in ((1, "szára", "shaft_scale"), (2, "feje", "head_scale")):
        vals = [v[n] for v in sizes.values()]
        if max(vals) <= ARROW_SIZE_TOL * min(vals):
            continue
        mid = statistics.median(vals)
        fix = ", ".join(f"{v[0].year:g}: {(v[0].params or {}).get(key, 1.0) * mid / v[n]:.2f}"
                        for v in sizes.values())
        seen = ", ".join(f"{v[0].year:g}: {v[n]:.0f} px" for v in sizes.values())
        out.append(f"a frontnyilak {what} a képen nem egyforma ({seen}; legfeljebb "
                   f"{ARROW_SIZE_TOL:g}-szoros eltérés): állítsd az army.params.{key}-t így: {fix}")
    return out


# a troops elemei és az álló elemek fajtái (siege.Item.kind), amelyekből legalább egy a képen áll
TROOP_ITEM_KIND = {"guns": "gun", "camp": "tent", "wagons": "wagon", "fascines": "fascine"}


def check_front_troops(plan: Plan) -> list[str]:
    """A kora újkori sereg (Szfv k16, #549, citylapse.siege): a gyalog- és lovasoszlop tömbjei a
    képen legalább siege.TROOP_MIN_PX méretűek (1080p), a nyíl nem takarja őket, és nem előzik
    meg a nyíl hegyét (a tankokéval közös pálya: war.tank_pose); a `troops` minden álló eleméből
    (ágyú, sátor, szekér, fascina) legalább egy elkészül (száraz, háztól szabad, illetve mocsaras
    helyen) és a nyíl kirajzolása után a képen áll. Ha nem: mozgasd a tábort (`army.camp`), vagy
    vedd ki az elemet a `troops`-ból."""
    from ..geo import point_in_ring
    from ..siege import (
        TROOP_MIN_PX,
        column_kind,
        column_slots,
        ground_state,
        item_z,
        siege_items,
        standing_houses,
        troops_of,
        unit_footprint,
        unit_size,
        unit_z,
    )
    from ..war import (
        ARROW_DRAW,
        armies,
        arrow_shape_at,
        arrow_tip_along,
        arrow_window,
        arrow_z,
        tank_appear_frame,
        tank_pose,
    )

    tl, out = plan.timeline, []
    lay = layout(plan.meta.get("format"))
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    res_w, res_h = lay.resolution
    px_w, px_h = res_w * 1080 / min(res_w, res_h), res_h * 1080 / min(res_w, res_h)
    water, k = plan.meta["water_level"], plan.meta.get("vertical_exaggeration", 1.0)
    for i, e in armies(tl):
        if not (kinds := troops_of(e)):
            continue
        start, end = arrow_window(e, tl)
        drawn = round(start + ARROW_DRAW * (end - start))
        z_arrow = arrow_z(e, plan.grid)
        slots = [(s, tank_appear_frame(e, tl, s)) for s in column_slots(e)]
        smallest, ahead, hidden = None, None, None
        for f in range(math.ceil(start), round(end), 4):
            if (key := plan.track.get(f)) is None:
                continue
            arrow = [[project(key, (x, y, z_arrow), lens_mm=lens, aspect=aspect)
                      for x, y in poly] for poly in arrow_shape_at(e, tl, f)]
            arrow = [p for p in arrow if all(p)]
            for s, appear in slots:
                if appear is None or f < appear:
                    continue
                kind, p = column_kind(s), tank_pose(e, tl, s, f)
                if ahead is None and p.along + unit_size(kind)[1] / 2 > arrow_tip_along(e, tl, f):
                    ahead = f
                z = unit_z(plan.grid, p, e, kind)
                pts = [project(key, (x, y, z + c), lens_mm=lens, aspect=aspect)
                       for x, y in unit_footprint(p, kind) for c in (0.0, unit_size(kind)[2])]
                if not all(pts) or not all(_in_frame(q) for q in pts):
                    continue
                size = max((max(x for x, _ in pts) - min(x for x, _ in pts)) * px_w,
                           (max(y for _, y in pts) - min(y for _, y in pts)) * px_h)
                if smallest is None or size < smallest[0]:
                    smallest = (size, f, kind)
                top = project(key, (p.x, p.y, z + unit_size(kind)[2]), lens_mm=lens,
                              aspect=aspect)
                if hidden is None and top and any(point_in_ring(top, poly) for poly in arrow):
                    hidden = f
        if smallest is not None and smallest[0] < TROOP_MIN_PX:
            out.append(f"{_clock(plan, smallest[1])}: a {smallest[2]} tömbje a képen "
                       f"{smallest[0]:.0f} px (1080p; legalább {TROOP_MIN_PX:g}; siege.unit_size)")
        if ahead is not None:
            out.append(f"{_clock(plan, ahead)}: egy oszlop megelőzi a frontnyíl hegyét")
        if hidden is not None:
            out.append(f"{_clock(plan, hidden)}: egy oszlopot takar a frontnyíl (war.TANK_SIDE_M)")
        items = siege_items(e, tl, ground_state(tl, plan.grid, water, k, e.year),
                            standing_houses(plan.buildings, e.year))
        seen: dict[str, int] = {}
        for it in items:
            frames = [f for f in range(max(drawn, math.ceil(it.rise[1])), round(end), 6)
                      if plan.track.get(f) is not None]
            z = item_z(plan.grid, it)
            if any(_in_frame(project(plan.track[f], (it.x, it.y, z), lens_mm=lens,
                                     aspect=aspect)) for f in frames):
                seen[it.kind] = seen.get(it.kind, 0) + 1
        made = {it.kind for it in items}
        record("front_troops", effect=i, items={kd: sum(it.kind == kd for it in items)
                                                for kd in sorted(made)}, in_frame=seen)
        for troop in kinds:
            if (kd := TROOP_ITEM_KIND.get(troop)) is None:
                continue
            if kd not in made:
                out.append(f"{e.year:g}: a sereg {troop} eleméből egy sem készül (nincs száraz, "
                           f"háztól szabad, illetve mocsaras hely; siege.siege_items): mozgasd "
                           f"a tábort (army.camp), vagy vedd ki a troops-ból")
            elif not seen.get(kd):
                out.append(f"{e.year:g}: a sereg {troop} eleméből egy sincs a képen a nyíl "
                           f"kirajzolása után (siege.CAMP_*, GUN_*; army.camp)")
    return out


FRONT_RUIN_MIN = 3  # a front tüzeinél legalább ennyi ház dőljön össze a képen (k25, #284)


# a romot az összedőlése után ennyivel mérjük (a láng kialudt, a romfal áll; review Codex 2)
RUIN_LOOK_S = 0.5


def front_ruin_sizes(plan: Plan, look_s: float | None = None) -> dict[int, list[float]]:
    """Frontonként (war.armies sorszáma) a front romjainak (`ruin_cause` RUIN_WAR, csak ennek a
    frontnak a tüzeiről: war.war_fires `source`) mérete a végleges (1080p-s) képen (px, a doboz
    nagyobbik oldala), csökkenő sorrendben. TikTok-k5 (#309, kritika-tiktok-k4 P3-3): a mérési
    felbontás egységesítése – eddig félfelbontásban mért (a próbarender mérete, határa 10 px), most
    a végleges képen, mint a többi px-es határ (pl. focus_min_px); a határ értelme nem változott
    (10 px félfelbontáson = 20 px 1080p-n). A rom: az alaprajz és a RUIN_FACTOR-nyi romfal
    (timeline.building_z), az összedőlése (`gone_from`) után RUIN_LOOK_S-mal – review (Codex 2,
    Google 1, Fowler 1): eddig a lángok kialvásakor, még álló házat, ép magassággal, minden front
    romjait együtt mérte. TikTok-k6 (#315, kritika-tiktok-k5 P3-4: a félfelbontású próbán a lángok
    kialvása után rom a helyükön nem vált ki; a front a #303 óta 4 s-mal később van): csak az a
    rom számít, amelyet a kamera még nyugodt képen mutat – a nézés kockáján a kép mozgása
    legfeljebb TITLE_FLOW (a cím alatti határ); az elinduló vagy elrepülő kamera alatt
    összedőlő ház nem „válik ki” a lángok helyén.
    `look_s` (`plan_check.front_ruin_look_s`, Szfv k16, rendező 2026-11-22: „Külön közeli kép”):
    a rom az összedőlésétől legfeljebb ennyi s-ig (az újjáépülése előtt) bármely nyugodt képen
    számít, a legnagyobb méretével – a front utáni közelebbi megálló is mutathatja; alapból
    (None) csak az összedőlés után RUIN_LOOK_S-mal."""
    from ..timeline import RUIN_FACTOR
    from ..war import armies, burns_houses, war_fires

    tl = plan.timeline
    cols, rows = layout(plan.meta.get("format")).resolution
    ruins = {b["id"]: b for b in plan.buildings if b.get("ruin_cause") == RUIN_WAR}
    out: dict[int, list[float]] = {}
    for i, e in armies(tl):
        sizes = []
        fires = war_fires(i, e, tl, plan.buildings)
        if not fires and not burns_houses(e):
            continue  # a vonuló menetoszlop nem gyújt, romja sincs
        for f in fires:
            if (b := ruins.get(f["source"])) is None:
                continue
            first = round(tl.frame_at(b["gone_from"]) + RUIN_LOOK_S * tl.fps)
            last = first if look_s is None else min(
                round(tl.frame_at(b["gone_from"]) + look_s * tl.fps),
                math.floor(tl.frame_at(b["rebuild"])) - 1
                if math.isfinite(b.get("rebuild", math.inf)) else tl.frame_end)
            frames = [f for f in range(first, max(first, last) + 1) if f in plan.track]
            flow = screen_flow(plan, frames)
            pts = [(x, y, z) for x, y in b["footprint"]
                   for z in (b["base_z"], b["base_z"] + RUIN_FACTOR * b["height"])]
            seen = []
            for frame in frames:
                if flow.get(frame, 0.0) > TITLE_FLOW:
                    continue
                box = _screen_box(plan, plan.track[frame], pts)
                if box is not None and box.within((0.0, 1.0)):
                    seen.append(max((box.x1 - box.x0) * cols, (box.y1 - box.y0) * rows))
            if seen:
                sizes.append(max(seen))
        out[i] = sorted(sizes, reverse=True)
    return out


def check_front_ruin_size(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k3 (#291, kritika-tiktok-k2 P3-4: a lángok jók, de a romok nem látszanak):
    frontonként legalább FRONT_RUIN_MIN rom legalább `plan_check.front_ruin_min_px` méretű a
    végleges (1080p-s) képen az összedőlése után (front_ruin_sizes; Szfv k16, #564, E6 óta minden
    városon, alapból 20 px). A `plan_check.front_ruin_look_s` (alapból nincs) a nézés ablakát
    nyújtja: a front utáni közeli megálló is mutathatja a romot (front_ruin_sizes)."""
    if (least := pc_limit(cfg, "front_ruin_min_px")) is None:
        return []
    out = []
    for i, sizes in front_ruin_sizes(plan, pc_value(cfg, "front_ruin_look_s")).items():
        big = [s for s in sizes if s >= least]
        if len(big) < FRONT_RUIN_MIN:
            out.append(f"a(z) {i}. front romjai közül {len(big)} legalább {least:g} px a képen "
                       f"(legalább {FRONT_RUIN_MIN}; a legnagyobbak: "
                       f"{', '.join(f'{s:.1f}' for s in sizes[:4])} px)")
    return out


def check_front_ruins(plan: Plan) -> list[str]:
    """A front tüzeinél néhány ház leég, és a front után újjáépül (k25, #284, a tulajdonos: „a
    frontnál, ahol égett a tűz, ott rombolódjon el pár ház, amik épüljenek újra a front után, mint
    a tűzvésznél”): frontonként legalább FRONT_RUIN_MIN lerombolt ház (`ruin_cause` RUIN_WAR),
    mind égő ház (war.war_fires; láng nélküli front-rom hiba, Fowler/Google k25 #5) a saját
    lángja kialvásakor dől össze, a front vége után és a film vége előtt épül újra (Codex k25
    C3), és a lángok kialvásakor (war.front_fire_out_frame) a képen van."""
    from ..war import burning_fronts, front_fire_out_frame, war_fires

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    last = tl.keys[-1][1]
    ruins = {b["id"]: b for b in plan.buildings if b.get("ruin_cause") == RUIN_WAR}
    fires = {}
    for i, e in burning_fronts(tl):
        mine = {f["source"]: f for f in war_fires(i, e, tl, plan.buildings)}
        fires.update(mine)
        end = tl.effect_window_years(e)[1]
        f = round(front_fire_out_frame(e, tl))
        seen = 0
        for k, b in ruins.items():
            if k not in mine:
                continue
            fire = mine[k]
            if abs(b["gone_from"] - fire["gone_from"]) > 1e-6:
                out.append(f"a(z) {k} ház nem a lángja kialvásakor dől össze")
            if not end < b["rebuild"] <= last:
                out.append(f"a(z) {k} ház újjáépülése ({b['rebuild']:.1f}) nem a front vége "
                           f"({end:.1f}) és a film vége ({last:.0f}) közé esik")
            p = project(plan.track[f], (fire["x"], fire["y"], plan.grid.sample(fire["x"],
                                                                                fire["y"])),
                        lens_mm=lens, aspect=aspect)
            seen += p is not None and _inside(p, FRAME_MARGIN)
        if seen < FRONT_RUIN_MIN:
            out.append(f"{_clock(plan, f)}: a front ({e.year:.0f}) tüzeinél {seen} lerombolt ház "
                       f"látszik (legalább {FRONT_RUIN_MIN}; war.FRONT_RUIN_HOUSES)")
    out += [f"a(z) {k} ház front-rom, de nem ég rajta a front tüze (war.war_fires)"
            for k in sorted(set(ruins) - set(fires))]
    return out


FRONT_FIRE_MIN_FOCI = 3  # a front mentén legalább ennyi gócban égjen (#159)
# TikTok-k4 (#297, kritika-tiktok-k3 P3-2: „a nyíl szára 45,5–47 s között a bal felső lángok egy
# részét takarja”): a láng mintapontjainak legfeljebb ennyi része esik a képen a (kamerához
# közelebbi) nyíl alá, egyetlen kockán sem
ARROW_FLAME_COVER_MAX = 0.2
ARROW_FLAME_STEP = 3


def _in_poly(p: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    x, y, inside = p[0], p[1], False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1], strict=True):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


class FlameCover(NamedTuple):
    """A nyíl és egy láng a kockán: a takart rész (0–1); `fire` None, ha a nyíl látható része
    nem vetíthető (a kamera mögött), és így a takarás nem mérhető (review Google 8)."""
    frame: int
    fire: int | None
    share: float


def _flame_samples(fire: dict) -> list[tuple[float, float, float]]:
    """A front lángjának mintapontjai: a Blender láng-pontja (effects.build_burning: a ház
    közepe, base_z + 0,8 × height) körül a láng méretében (war.FRONT_FIRE_SIZE_M) – vízszintesen
    ±negyed méret, függőlegesen a tövétől fél méretig (review Codex 2, Fowler 10)."""
    from ..war import FRONT_FIRE_SIZE_M

    h = FRONT_FIRE_SIZE_M / 2
    z0 = fire["base_z"] + 0.8 * fire["height"]
    return [(fire["x"] + dx, fire["y"] + dy, z0 + dz)
            for dx in (-h / 2, 0.0, h / 2) for dy in (-h / 2, 0.0, h / 2) for dz in (0.0, h)]


def arrow_flame_cover(plan: Plan) -> list[FlameCover]:
    """A front lángjai, amíg a Blender lángja látszik (a tűz órája burn_from és flame_out_year
    között; review Codex 2: nem gone_from-ig) és a nyíl látszik (war.arrow_shape_at): a láng
    mintapontjai (_flame_samples) közül hány esik a képen a kamerához közelebbi nyíl sokszögeibe.
    A tűz órája (ruins.burn_clock) csak a mintavett kockákra; a nyílnál távolabbi láng vetítés
    nélkül kimarad (Fowler 10)."""
    from ..ruins import burn_clock, flame_out_year
    from ..timeline import SMOKE_TAIL
    from ..war import armies, arrow_shape_at, arrow_z, flaming_houses, war_fires

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    fronts = armies(tl)
    fires = {i: war_fires(i, e, tl, plan.buildings) for i, e in fronts}
    sampled = list(range(tl.frame_start, tl.last_frame + 1, ARROW_FLAME_STEP))
    houses = [(b["burn_from"], b["gone_from"])
              for b in flaming_houses(plan.buildings, sum(fires.values(), []))
              if "burn_from" in b]
    clock = dict(zip(sampled, burn_clock(tl, sampled, houses, tail=SMOKE_TAIL), strict=True))
    for i, e in fronts:
        z = arrow_z(e, plan.grid)
        lit = [(f, flame_out_year(f["burn_from"], f["gone_from"])) for f in fires[i]]
        for f in sampled:
            if not (polys := arrow_shape_at(e, tl, f)) or (k := plan.track.get(f)) is None:
                continue
            burning = [fire for fire, done in lit if fire["burn_from"] <= clock[f] < done]
            if not burning:
                continue
            arrow_dist = min(math.dist(k.location, (x, y, z)) for poly in polys for x, y in poly)
            near = [fire for fire in burning if math.dist(
                k.location, (fire["x"], fire["y"], fire["base_z"] + fire["height"])) > arrow_dist]
            if not near:
                continue
            shapes = [[project(k, (x, y, z), lens_mm=lens, aspect=aspect) for x, y in poly]
                      for poly in polys]
            if not all(all(shape) for shape in shapes):
                out.append(FlameCover(f, None, math.nan))
                continue
            for fire in near:
                pts = [project(k, q, lens_mm=lens, aspect=aspect) for q in _flame_samples(fire)]
                hit = sum(1 for p in pts if p and any(_in_poly(p, sh) for sh in shapes))
                if hit:
                    out.append(FlameCover(f, fire["id"], hit / len(pts)))
    return out


def check_arrow_clear_of_flames(plan: Plan) -> list[str]:
    """TikTok-k4 (#297): a frontnyíl nem takarja a front lángjait (arrow_flame_cover): egyik láng
    mintapontjainak legfeljebb ARROW_FLAME_COVER_MAX része esik a nyíl alá; a nem vetíthető nyíl
    is hiba (nem mérhető)."""
    worst: dict[int, tuple[float, int]] = {}
    out = []
    for c in arrow_flame_cover(plan):
        if c.fire is None:
            out.append(f"{_clock(plan, c.frame)}: a frontnyíl egy része nem vetíthető (a kamera "
                       f"mögött), a lángok takarása nem mérhető")
        elif c.share > worst.get(c.fire, (0.0, 0))[0]:
            worst[c.fire] = (c.share, c.frame)
    return out[:1] + [
        f"{_clock(plan, f)}: a frontnyíl a(z) {fid}. láng {share:.0%}-át takarja (legfeljebb "
        f"{ARROW_FLAME_COVER_MAX:.0%}; a fej szélessége war.ARROW_HEAD_WIDTH_M, a láng háza a "
        f"tengelytől legalább war.FRONT_FIRE_AXIS_MIN_M)"
        for fid, (share, f) in sorted(worst.items()) if share > ARROW_FLAME_COVER_MAX]


def check_front_fires(plan: Plan) -> list[str]:
    """A front tüze (k19, #159, a tulajdonos: „hiányzik a tűz a frontnál … csak sűrű füst
    nélkül”): legalább FRONT_FIRE_MIN_FOCI gócban ég (war.war_fires), füst nélkül, a nyíl hegye
    mögött gyullad (kritika-k7: „a robbanások megelőzik a nyilat”), a lángok a nyíl kiúszásáig
    kialszanak, és a gócok gyulladáskor a képen vannak. A gyulladást és a kialvást a Blender
    lángjainak óráján méri (ruins.burn_clock, fire_houses, flame_out_year; Fowler k19-2 #4)."""
    from ..ruins import burn_clock, fire_houses, flame_out_year
    from ..timeline import SMOKE_TAIL
    from ..war import (
        ARROW_FADE_FRAMES,
        arrow_tip_along,
        burning_fronts,
        column_axis,
        column_frames,
        flaming_houses,
        war_fires,
    )

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    fronts = burning_fronts(tl)
    fires = {i: war_fires(i, e, tl, plan.buildings) for i, e in fronts}
    # a lángok órája úgy, ahogy a Blender kulcsolja (build_scene: a házak és a front tüze együtt)
    frames = list(range(tl.frame_start, tl.last_frame + 1))
    # a front romja a front tüzével ég (k25, war.flaming_houses: a build_scene is ebből)
    houses = [(b["burn_from"], b["gone_from"])
              for b in flaming_houses(plan.buildings, sum(fires.values(), []))
              if "burn_from" in b]
    clock = burn_clock(tl, frames, houses, tail=SMOKE_TAIL)
    for i, e in fronts:
        mine = fires[i]
        if (n := len({f["focus"] for f in mine})) < FRONT_FIRE_MIN_FOCI:
            out.append(f"a front mentén csak {n} gócban ég ház (legalább {FRONT_FIRE_MIN_FOCI}; "
                       f"war.FRONT_FIRE_FOCI)")
        lit_houses = fire_houses(tl, e, [(f["burn_from"], f["gone_from"]) for f in mine])
        if len(lit_houses) < len(mine):
            out.append(f"a front {len(mine) - len(lit_houses)} háza a tűz óráján kívül gyullad "
                       f"(ruins.fire_houses)")
        sx, sy, ux, uy, _shaft = column_axis(e)
        start, _draw, _rest, end = column_frames(e, tl)
        fade = end - ARROW_FADE_FRAMES
        for f in mine:
            lit = next((fr for fr, c in zip(frames, clock, strict=True)
                        if start <= fr and c >= f["burn_from"]), None)
            if lit is None:
                out.append(f"a front {f['focus'] + 1}. gócának háza nem gyullad meg")
                continue
            if f["smoke_share"] > 0:
                out.append(f"{_clock(plan, lit)}: a front tüze füstöl (war.FRONT_FIRE_SMOKE)")
            if arrow_tip_along(e, tl, lit) < (f["x"] - sx) * ux + (f["y"] - sy) * uy:
                out.append(f"{_clock(plan, lit)}: a front tüze a nyíl előtt gyullad")
            done = flame_out_year(f["burn_from"], f["gone_from"])
            out_at = next((fr for fr, c in zip(frames, clock, strict=True)
                           if fr >= lit and c >= done - 1e-9), None)
            if out_at is None or out_at > fade + 1:
                out.append(f"{_clock(plan, lit)}: a front tüze a nyíl kiúszása után is ég")
            key = plan.track.get(lit)
            pt = key and project(key, (f["x"], f["y"], f["base_z"] + f["height"]), lens_mm=lens,
                                 aspect=aspect)
            if key:  # #448: a mért eredmény
                record("front_fire_in_frame", effect=i, focus=f["focus"],
                       inside=bool(pt and 0 <= pt[0] <= 1 and 0 <= pt[1] <= 1))
            if key and not (pt and 0 <= pt[0] <= 1 and 0 <= pt[1] <= 1):
                out.append(f"{_clock(plan, lit)}: a front {f['focus'] + 1}. tűzgóca a képen kívül")
    return out


MAX_POP_GAP_YEARS = 30  # a lakosságszám legfeljebb ennyivel az első városfejezet után induljon


def check_population(plan: Plan, cfg: dict) -> list[str]:
    """A lakosságszám a város első fejezetétől (a házak évtartományának elejétől) látszik
    (kritika-k6, -k7, -k8: csak 1788-tól jelent meg)."""
    tl = plan.timeline
    # Szfv k12 (#523): a `population_from` az első adat elé is eshet (ott „~” becslés) – a mérce
    # az az év, amikortól a számláló valóban látszik (timeline.population_shown_year)
    shown = tl.population_shown_year()
    # TikTok-k2 (#278, ⚑; review F1): a változat a számlálót szándékosan később mutatja
    # (`timeline.population_from`) – ilyenkor ehhez az évhez mér, nem a város kezdetéhez
    first = tl.population_from if tl.population_from is not None \
        else cfg.get("year_range", [None])[0]
    if shown is not None and first is not None and shown - first > MAX_POP_GAP_YEARS:
        return [f"a lakosságszám csak {shown:g}-tól látszik (a város {first}-tól; legfeljebb "
                f"{MAX_POP_GAP_YEARS} év késés)"]
    return []


def check_house_collisions(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Két pusztító esemény (tűz, árvíz, front, bontás, elvándorlás) nem viszi el ugyanazt a házat
    (#448, Székesfehérvár k3: az 1843-as tűzkör első változata elvitte az 1543-as front romjait;
    csak a teljes prepare után derült ki). A konfig eseményeiből és a scene.json házaiból, terepre
    ültetés és kamerapálya nélkül (citylapse.event_collisions). Minden ütközés hiba, a prepare
    után is (Codex #448 P2-2); a szándékosat a `plan_check.collisions_accepted` kivétele fedi
    (`loser`, `winner`, `max`, `reason`), a semmit nem fedő kivétel elavult – az is hiba."""
    from ..event_collisions import check, judge

    accepted = pc_entries(cfg, "collisions_accepted")
    if not cfg or not ((cfg.get("timeline") or {}).get("effects") or accepted):
        return []
    found = check(cfg, plan.data) if (cfg.get("timeline") or {}).get("effects") else []
    open_, stale = judge(found, accepted)
    return ([f"{c.message()}{' [új]' if c.new else ''} – ha szándékos: "
             f"plan_check.collisions_accepted ({{loser: {c.loser.id}, winner: {c.winner.id}, "
             f"max: {len(c.houses)}, reason}})" for c in open_]
            + [f"plan_check.collisions_accepted: a(z) {e['loser']} ← {e['winner']} kivétel nem "
               f"fed ütközést (legfeljebb {e['max']} ház) – elavult kivétel" for e in stale])
