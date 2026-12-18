"""A kinövés és az épületek ellenőrzései (#447): kinövési villanás és ütem, tömeges és
csoportos kinövés, a kinövő házak és csoportok a képen, a kezdő állomány és a betelepülés,
pangás, falak, lábazatok, a földbe süllyedt épület és a geometria.
"""

import bisect
import math
import statistics
from dataclasses import dataclass

from ..camera_plan import FLOW_STEP
from ..config import pc_entries, pc_limit
from ..geo import point_along
from ..rail import train_frames, train_length, train_line
from ..rhythm import mmss
from ..screen_motion import project
from .core import (
    FRAME_MARGIN,
    HOOK_S,
    INNER_60,
    TITLE_FLOW,
    Plan,
    _aspect,
    _clock,
    _first_stock_year,
    _footprint_centre,
    _in_frame,
    _screen_box,
    apparent_speed,
    effect_done_frame,
    effect_visible_frame,
    grown_share,
    screen_flow,
    video_intro_s,
)
from .frames import plan_frames

MAX_POP_PER_S = 60  # ennél több „azonnal” (POP_FRAMES alatt) kinövő ház másodpercenként: villanás
POP_FRAMES = 3


def check_pop_in(plan: Plan) -> list[str]:
    """A házak nem „villannak” elő: ha egy ház kinövése (GROW_YEARS) a gyors idővonalon
    POP_FRAMES kockánál rövidebb, egyszerre bukkan fel; ha sok ilyen esik egy másodpercbe,
    a kép villan (6. kör: a tulajdonos a földből kivillanó dolgokat látott)."""
    import bisect

    from ..timeline import grow_years_of

    tl = plan.timeline
    frames = list(range(tl.frame_start, tl.frame_end + 1))
    years = [tl.year_at(f) for f in frames]

    def frame_of(year: float) -> int:
        return frames[min(bisect.bisect_left(years, year), len(frames) - 1)]
    lo = tl.keys[0][1]
    per_second: dict[int, int] = {}
    for b in plan.buildings:
        end = b["year"]
        start = end - grow_years_of(b)
        if start <= lo:  # a film elején már álló (vagy a kezdettel együtt induló) házak
            continue
        f0, f1 = frame_of(start), frame_of(end)
        if any(c.frame - 1 <= f0 < c.frame + c.fade_frames(tl.fps)[1] for c in tl.cuts):
            continue  # Sydney k3: a vágás feketéjében ugró évek házai (auto_keys.skip)
        if f1 - f0 < POP_FRAMES:
            per_second[f0 // tl.fps] = per_second.get(f0 // tl.fps, 0) + 1
    return [f"{_clock(plan, s * tl.fps)}: {n} ház bukkan fel egyszerre ebben a másodpercben "
            f"(legfeljebb {MAX_POP_PER_S})"
            for s, n in sorted(per_second.items()) if n > MAX_POP_PER_S]


def check_slow_rise(plan: Plan) -> list[str]:
    """2026-11-02 (a tulajdonos a végleges filmről: a Belgrád-székesegyház mellett a házak „a
    földben vannak javarészt, csak a tetejük lóg ki”): egy ház kinövése, újjáépülése és az
    elhagyott ház süllyedése sem tart RISE_MAX_S filmmásodpercnél (és egy kockánál) tovább
    (scene.cap_rise; a szakaszok: timeline.rise_spans). A műemlék (timeline.rises) a
    fejezetéhez kötött idővel nő ki, az kimarad."""
    from ..timeline import RISE_MAX_S, rise_spans, rises

    tl = plan.timeline
    limit = RISE_MAX_S + 1.0 / tl.fps
    lo = tl.keys[0][1]
    out = []
    for b in plan.buildings:
        if rises(b):
            continue
        for what, a, z in rise_spans(b):
            if a <= lo:  # a film elején már álló házak
                continue
            fa, fz = tl.frame_at(a), tl.frame_at(z)
            if (s := (fz - fa) / tl.fps) > limit:
                out.append(f"{_clock(plan, fz)} #{b['id']}: a ház {what} {s:.1f} s "
                           f"(legfeljebb {RISE_MAX_S:g} s) – félig a földben ül")
    return _capped(out)


# TikTok-k3 (#286, kritika-tiktok-k2 P2-1: a falu az 1690-es fejezetben a kép 10%-án nőtt):
# a betelepülés fejezetének címe végén a kezdő állomány már álló házainak doboza legalább ennyi
SETTLING_MIN_AREA = 0.2


def settling_area(plan: Plan) -> tuple[object, float] | None:
    """(fejezet, a dobozterület része) a betelepülés fejezetére – az utolsó látható fejezet,
    amelynek éve legfeljebb a kezdő állomány (`plot_with_house`) első háza (review Fowler 10) –:
    az álló házak vetületének befoglalója a cím ablakának végén. Kezdő állomány nélkül None;
    ha nincs ilyen fejezet, (None, 0)."""
    from ..timeline import standing

    tl = plan.timeline
    stock = _stock_rows(plan)
    if not stock:
        return None
    first = _first_stock_year(plan, stock)
    cap = max((c for c in tl.captions if c.show and c.year <= first),
              key=lambda c: c.year, default=None)
    if cap is None:
        return None, 0.0
    end = round(tl.title_window(cap)[1])
    now, key = tl.year_at(end), plan.track.get(end)
    pts = [(x, y, r["base_z"]) for r in stock if standing(r, now) for x, y in r["footprint"]]
    box = _screen_box(plan, key, pts) if key is not None else None
    if box is None:
        return cap, 0.0
    area = (min(box.x1, 1) - max(box.x0, 0)) * (min(box.y1, 1) - max(box.y0, 0))
    return cap, max(area, 0.0)


def check_settling_size(plan: Plan) -> list[str]:
    """A betelepülés a kép nagy részén látszik (#286): a fejezet címének végén a kezdő állomány
    álló házainak doboza (a képre vágva) legalább SETTLING_MIN_AREA; ha a kezdő állománynak nincs
    fejezete (az első háza előtt egy látható cím sem), az is hiba (Fowler 10)."""
    if (got := settling_area(plan)) is None:
        return []
    cap, area = got
    if cap is None:
        return ["a kezdő állomány első háza előtt nincs látható fejezetcím: a betelepülés "
                "fejezet nélkül nő ki (auto_keys.settle_from_s, keep_captions)"]
    return [] if area >= SETTLING_MIN_AREA else [
        f"{cap.title}: a betelepülők házai a cím végén a kép {area:.0%}-án (legalább "
        f"{SETTLING_MIN_AREA:.0%}; auto_keys.min_frames, settle_from_s, a fejezet távolsága)"]


def _building_on_screen(plan: Plan, key, bl: dict) -> tuple[float, float] | None:
    """Az épület talppontjának (alaprajz-közép, `base_z`) vetülete a `key` kameraállásból, ha a
    képre esik; különben None."""
    x, y = _footprint_centre(bl)
    q = project(key, (x, y, bl["base_z"]), lens_mm=plan.meta["camera"]["lens_mm"],
                aspect=_aspect(plan))
    return q if _in_frame(q) else None


STOCK_WINDOW_S = 2.0  # a kezdő állomány ennyi idő alatt …
STOCK_MAX_SHARE = 0.16  # … legfeljebb ekkora részében nőhet ki (#88; k15: 26,6%)
# TikTok-k3 (#285, kritika-tiktok-k2 P2-1: a falu „lassan nő”): a határ az egyenletesség mércéje –
# a rövidebb kinövésnél (a terv saját hossza, `span`) az egyenletes ütem is több egy ablakban; a
# határ legalább az egyenletes ütem ennyiszerese (a hosszú film 18,8 s-os kinövésénél 13,8% < 16%)
STOCK_EVEN_FACTOR = 1.3
# TikTok-k3 review (Codex 1, Google 4): a rövid kinövésnél a képlet 100% fölé nőne, és az egész
# állomány egyszerre megjelenése is átmenne – felső korlát (a TikTok 7,8 s-ánál a határ 33%)
STOCK_SHARE_CAP = 0.35


def stock_max_share(span_s: float) -> float:
    """A kezdő állomány egy STOCK_WINDOW_S-os ablakra jutó legnagyobb része a kinövés `span_s`
    hosszánál: STOCK_MAX_SHARE, rövid kinövésnél az egyenletes ütem STOCK_EVEN_FACTOR-szorosa,
    de legfeljebb STOCK_SHARE_CAP."""
    even = STOCK_EVEN_FACTOR * STOCK_WINDOW_S / max(span_s, 1e-9)
    return max(STOCK_MAX_SHARE, min(even, STOCK_SHARE_CAP))


def check_initial_stock_even(plan: Plan) -> list[str]:
    """A kezdő állomány (scene.settle_initial_stock, a `plot_with_house` házak) egyenletesen nő
    ki (k16, #88, kritika-k15 P2-5: 1710 és 1719 között 2,5 s alatt megduplázódott a város – az
    1690-es képen kívüli házak a végére torlódtak): egyetlen STOCK_WINDOW_S-os ablakban sem nő ki
    az alapterülete stock_max_share-nél nagyobb része (a kinövés hosszából, TikTok-k3)."""
    from ..osm import signed_area

    tl = plan.timeline
    rows = [(tl.frame_at(r["year"]), abs(signed_area([tuple(q) for q in r["footprint"]])))
            for r in plan.buildings if r.get("plot_with_house") and r["year"] > tl.keys[0][1]]
    total = sum(a for _, a in rows)
    if not rows or not total:
        return []
    window = STOCK_WINDOW_S * tl.fps
    rows.sort()
    worst, j, area = (0.0, 0.0), 0, 0.0
    for f, a in rows:  # csúszó ablak a kinövés kockáin
        area += a
        while rows[j][0] < f - window:
            area -= rows[j][1]
            j += 1
        worst = max(worst, (area / total, f))
    limit = stock_max_share((rows[-1][0] - rows[0][0]) / tl.fps)
    if worst[0] > limit:
        return [f"{_clock(plan, worst[1])}: a kezdő állomány {worst[0]:.0%}-a "
                f"{STOCK_WINDOW_S:g} s alatt nő ki (legfeljebb {limit:.0%}; "
                f"scene.SCREEN_WEIGHT_FLOOR)"]
    return []


# TikTok-k4 (#299, kritika-tiktok-k3 P3-4: a film előtt indult betelepülés házai a film első
# kockáján félig kinőve „vártak”, majd 0,5 s alatt egyszerre nőttek ki – előbb halvány gyűrűként):
# ha a kezdő állomány a film előtt kezd nőni (negatív auto_keys.settle_from_s), a kinőtt terület
# növekedéséből a film első STOCK_START_S-ában egyetlen STOCK_START_WIN_S-os ablakra legfeljebb
# STOCK_START_MAX_SHARE jut (egyenletesen 1/6); review (Codex 1, Google 9): a medián-arány a
# [100, 0, 0, …] sort átengedte volna. A film után induló kinövés (a hosszú film) ennek a
# hibaosztálynak nem része: azt a check_initial_stock_even méri
STOCK_START_S, STOCK_START_WIN_S, STOCK_START_MAX_SHARE = 3.0, 0.5, 0.25


def _stock_rows(plan: Plan) -> list[dict]:
    """A kezdő állomány (scene.settle_initial_stock: a `plot_with_house` házak)."""
    return [r for r in plan.buildings if r.get("plot_with_house")]


def settles_before_start(cfg: dict | None) -> bool:
    """A konfig a kezdő állományt a film előtt indítja (negatív auto_keys.settle_from_s). Codex
    TikTok-k4 re-review: a mérést a kért ütemezés kapcsolja be, nem a kimenet – a film első
    kockájára vágott kinövés (a regresszió maga) különben kikapcsolta volna."""
    from_s = ((cfg or {}).get("timeline") or {}).get("auto_keys", {}).get("settle_from_s")
    return isinstance(from_s, (int, float)) and from_s < 0


def stock_start_steps(plan: Plan, *, before_start: bool = False) -> list[float]:
    """A kezdő állomány kinőtt alapterületének növekménye (m²; a kinövés aránya × alapterület, a
    renderrel közös GrowRow-magasság szerint) STOCK_START_WIN_S-os ablakonként a film első
    kockájától STOCK_START_S-ig; üres, ha nincs kezdő állomány, vagy – ha a konfig nem kér film
    előtti indulást (`before_start`) – az a film első kockája után kezd nőni."""
    from ..osm import signed_area
    from ..timeline import grow_start_year, standing

    tl = plan.timeline
    rows = [(r, abs(signed_area([tuple(q) for q in r["footprint"]]))) for r in _stock_rows(plan)]
    if not rows:
        return []
    if not before_start and min(grow_start_year(r) for r, _ in rows) >= tl.year_at(tl.frame_start):
        return []
    start = float(tl.frame_start)

    def grown(f: float) -> float:
        now = tl.year_at(f)
        return sum(a * grown_share(r, now) for r, a in rows if standing(r, now))
    step = STOCK_START_WIN_S * tl.fps
    values = [grown(start + k * step) for k in range(round(STOCK_START_S / STOCK_START_WIN_S) + 1)]
    return [b - a for a, b in zip(values, values[1:], strict=False)]


def check_stock_starts_evenly(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k4 (#299): a film előtt indult kezdő állomány a film elején egyetlen
    STOCK_START_WIN_S-os ablakra sem kapja a növekedés STOCK_START_MAX_SHARE-nél nagyobb részét
    (stock_start_steps); ha a film első STOCK_START_S-ában egyáltalán nem nő, az is hiba."""
    steps = stock_start_steps(plan, before_start=settles_before_start(cfg))
    if not steps:
        return []
    if (total := sum(steps)) <= 0:
        return [f"a film előtt indult kezdő állomány a film első {STOCK_START_S:g} s-ában nem nő "
                f"(scene.settle_initial_stock)"]
    worst = max(range(len(steps)), key=lambda k: steps[k])
    if (share := steps[worst] / total) > STOCK_START_MAX_SHARE:
        return [f"a kezdő állomány a film {worst + 1}. {STOCK_START_WIN_S:g} s-ában a film első "
                f"{STOCK_START_S:g} s-ának növekedéséből {share:.0%}-ot kap (legfeljebb "
                f"{STOCK_START_MAX_SHARE:.0%}; auto_keys.settle_from_s, "
                f"scene.settle_initial_stock)"]
    return []


# TikTok-k5 (#308, kritika-tiktok-k4 P3-2: a betelepülés az 1 s-os szünet után 0,25 s-ra kb.
# 1,7-szer gyorsabban nőtt, mint utána): a kezdő állomány növekedése az indulásától
# SETTLE_ONSET_S-ig SETTLE_STEP_S-os ablakokban, mindegyik legfeljebb SETTLE_ONSET_MAX-szorosa a
# következő SETTLE_REF_S növekményei mediánjának (a kritikus: 8,4–9,5 s a 9,5–11 s mediánjához)
SETTLE_STEP_S, SETTLE_ONSET_S, SETTLE_REF_S, SETTLE_ONSET_MAX = 0.25, 1.0, 1.5, 1.3


def settle_onset_steps(plan: Plan) -> tuple[float | None, list[float]] | None:
    """(az indulás kockája; a kinőtt alapterület és az udvarok növekményei SETTLE_STEP_S-os
    ablakonként az indulástól SETTLE_ONSET_S + SETTLE_REF_S-ig) a kezdő állományra; az indulás
    az első ablak, amelyben a kinőtt terület nő (a film első kockájánál nem korábbi). Kezdő
    állomány nélkül None; ha a kezdő állomány a filmben egyáltalán nem nő, (None, []) – a film
    vége utáni kockákat nem méri (review Fowler P3-6), a filmvégi részablakot igen (Codex
    re-review P3). A növekmények csak a filmen belül teljes ablakokra: késői indulásnál a sor
    rövidebb (check_settle_onset: mérési hiba)."""
    from ..landuse import GROUND_FADE_S
    from ..osm import signed_area
    from ..scene import yard_area
    from ..timeline import standing

    tl = plan.timeline
    rows = [(r, abs(signed_area([tuple(q) for q in r["footprint"]]))) for r in _stock_rows(plan)]
    if not rows:
        return None
    # az udvar (a talajréteg halvány alaprajza) a terep órájával úszik be; a film előtti ideje a
    # film első kockájára esik (a kritikus „alaprajz-gyűrűje”, #308)
    yards = [(max(_plot_frame(plan, r), tl.frame_start), yard_area(r["footprint"]) - a)
             for r, a in rows]
    fade = GROUND_FADE_S * tl.fps

    def grown(f: float) -> float:
        now = tl.year_at(f)
        houses = sum(a * grown_share(r, now) for r, a in rows if standing(r, now))
        return houses + sum(a * min(max((f - t) / fade, 0.0), 1.0) for t, a in yards)
    step = SETTLE_STEP_S * tl.fps
    n = round((SETTLE_ONSET_S + SETTLE_REF_S) / SETTLE_STEP_S)
    f, prev = float(tl.frame_start), grown(tl.frame_start)
    end = float(tl.frame_end)
    while True:  # az első ablak (a filmvégi részablak is), amelyben nő
        if f >= end:
            return None, []
        nxt_f = min(f + step, end)
        nxt = grown(nxt_f)
        if nxt > prev + 1e-6:
            break
        f, prev = nxt_f, nxt
    # csak a filmen belül teljes ablakok (Codex re-review P3: a filmvégre szorított minták nulla
    # növekményei hamis referenciát adtak) – a rövidebb sort a check_settle_onset jelzi
    frames = [f + k * step for k in range(n + 1) if f + k * step <= end + 1e-9]
    values = [grown(x) for x in frames]
    return f, [b - a for a, b in zip(values, values[1:], strict=False)]


def onset_problems(steps: list[float], at) -> list[str]:
    """A check_settle_onset szabálya a növekményekre: az első SETTLE_ONSET_S ablakai közül egyik
    sem nagyobb a következők mediánjának (statistics.median) SETTLE_ONSET_MAX-szorosánál; ha a
    referencia-medián 0, de az első ablakokban van növekedés, az is lépcső (review Codex P2,
    Google P3-1: eddig csendben zöld volt). `at(i)`: az i. ablak kezdete szövegként."""
    import statistics

    k = round(SETTLE_ONSET_S / SETTLE_STEP_S)
    early, ref = steps[:k], steps[k:]
    if not ref:
        return []
    median = statistics.median(ref)
    if median <= 0:
        return [f"a betelepülés {at(i)}-kor {SETTLE_STEP_S:g} s alatt nő, utána "
                f"{SETTLE_REF_S:g} s-ig (mediánban) alig – egyetlen lépcső "
                f"(scene.settle_initial_stock)" for i, s in enumerate(early) if s > 0][:1]
    return [f"a betelepülés {at(i)}-kor {SETTLE_STEP_S:g} s alatt "
            f"{s / median:.2f}-szer gyorsabban nő, mint utána (legfeljebb {SETTLE_ONSET_MAX:g}; "
            f"scene.settle_initial_stock)"
            for i, s in enumerate(early) if s > SETTLE_ONSET_MAX * median]


def check_settle_onset(plan: Plan) -> list[str]:
    """TikTok-k5 (#308): a betelepülés egyenletesen indul – az első SETTLE_ONSET_S egyik
    SETTLE_STEP_S-os ablakában sem nő a kinőtt terület SETTLE_ONSET_MAX-szorosánál gyorsabban,
    mint utána (settle_onset_steps, onset_problems); a filmben egyáltalán nem növő kezdő
    állomány is hiba."""
    if (got := settle_onset_steps(plan)) is None:
        return []
    f0, steps = got
    if f0 is None:
        return ["a kezdő állomány a filmben nem nő (scene.settle_initial_stock)"]
    if len(steps) < round((SETTLE_ONSET_S + SETTLE_REF_S) / SETTLE_STEP_S):
        return [f"a betelepülés {_clock(plan, f0)}-kor, a film vége előtt "
                f"{(plan.timeline.frame_end - f0) / plan.timeline.fps:.2f} s-mal indul – az "
                f"indulás és a referencia ({SETTLE_ONSET_S:g} + {SETTLE_REF_S:g} s) nem mérhető "
                f"(scene.settle_initial_stock, auto_keys.min_frames)"]
    win = SETTLE_STEP_S * plan.timeline.fps
    return onset_problems(steps, lambda i: _clock(plan, f0 + i * win))
# review (Codex 4): ha a horogban alig tűnik el épület, a „közép” aránya semmit sem mond – az
# ellenőrzés legalább ennyi eltűnő, a képre eső épületet kér
HOOK_MIN_CHANGES = 50


def hook_change_share(plan: Plan) -> tuple[int, float] | None:
    """(az eltűnő, a képre eső épületek száma, ezek belső 60%-ra vetülő része; eltűnő épület
    nélkül 0) a visszatekerés (prológus) első HOOK_S-ában, a szakasz közepének kameraállásából;
    prológus nélkül None."""
    from ..timeline import standing

    tl = plan.timeline
    if not tl.prologue_frames:
        return None
    f0 = tl.frame_end + 1
    f1 = min(f0 + round(HOOK_S * tl.fps), tl.last_frame)
    y0, y1 = tl.year_at(f0), tl.year_at(f1)
    key = plan.track.get((f0 + f1) // 2)
    if key is None:
        return 0, 0.0
    pts = [q for b in plan.buildings if standing(b, y0) and not standing(b, y1)
           if (q := _building_on_screen(plan, key, b)) is not None]
    lo, hi = INNER_60
    inner = sum(lo <= x <= hi and lo <= y <= hi for x, y in pts)
    return len(pts), inner / len(pts) if pts else 0.0


def check_hook_change_centred(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A horog változása a kép közepén is látszik (#288): a `plan_check.hook_centre_min` (alapból
    nem mér) legalább ekkora része a visszatekerés első HOOK_S-ában eltűnő épületeknek a belső
    60%-ban, és legalább HOOK_MIN_CHANGES épület tűnik el (review Codex 4)."""
    if (least := pc_limit(cfg, "hook_centre_min")) is None or (
            got := hook_change_share(plan)) is None:
        return []
    n, share = got
    if n < HOOK_MIN_CHANGES:
        return [f"a visszatekerés első {HOOK_S:g} s-ában csak {n} épület tűnik el a képen "
                f"(legalább {HOOK_MIN_CHANGES}): a horogban alig változik a kép"]
    return [] if share >= least else [
        f"a visszatekerés első {HOOK_S:g} s-ában az eltűnő {n} épület {share:.0%}-a a kép "
        f"belső 60%-án (legalább {least:.0%}; camera.prologue_wide_until, prologue_drift)"]


# TikTok-k3 (#286, kritika-tiktok-k2 P2-1: a visszatekerés végén 1,2 s-ig üres rét – a falu
# összezsugorodott, a szünet alatt nem állt egy ház sem, a film első kockájától nőtt újra): a film
# első kockáján (a visszatekerés vége és a szünet ugyanez a kép) legalább ennyi álló épület a képen
OPENING_MIN_BUILDINGS = 10


def opening_buildings(plan: Plan) -> int:
    """A film első kockáján (a kezdőévben) álló, legalább félig kinőtt (grown_share), a képre
    vetülő épületek száma (a kinövés elején álló ház még a földben van)."""
    from ..timeline import standing

    tl = plan.timeline
    key = plan.track.get(tl.frame_start)
    if key is None:
        return 0
    now = tl.keys[0][1]
    return sum(_building_on_screen(plan, key, bl) is not None for bl in plan.buildings
               if standing(bl, now) and grown_share(bl, now) >= 0.5)


def check_opening_not_empty(plan: Plan) -> list[str]:
    """A visszatekerés nem üres réten ér véget (#286): a film első kockáján legalább
    OPENING_MIN_BUILDINGS épület áll a képen (a betelepülés első házai: auto_keys.settle_from_s),
    vagy egy már az első kockán látszó építmény (effekt, pl. a hosszú film kész római tábora)."""
    tl = plan.timeline
    if any(effect_visible_frame(tl, e) <= tl.frame_start for e in tl.effects):
        return []
    n = opening_buildings(plan)
    return [] if n >= OPENING_MIN_BUILDINGS else [
        f"a visszatekerés vége és a szünet üres rét: a film első kockáján {n} épület a képen "
        f"(legalább {OPENING_MIN_BUILDINGS}; auto_keys.settle_from_s)"]


def check_pop_on_screen(plan: Plan) -> list[str]:
    """A kapcsolóval (beúszás nélkül) megjelenő tárgy – a HÉV-szerelvény – az első kockáján a
    képen kívül van, nem a kép közepén „pattan” elő (6. kör, a tulajdonos: „kivillanó dolgok”)."""
    from ..rail import train_distance

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    g = plan.grid.sample
    for net in plan.data.get("networks", []):
        if not net.get("lines"):
            continue
        line = train_line(net, plan.shots)
        frames = train_frames(tl, net["year"])
        f = frames[0]
        d = train_distance(line, frames, f, train_length(net))
        for k in (0.0, train_length(net) / 2, train_length(net)):
            x, y = point_along(list(line), d + k)[0]
            q = project(plan.track[f], (x, y, g(x, y)), lens_mm=lens, aspect=aspect)
            if q is not None and 0.02 < q[0] < 0.98 and 0.02 < q[1] < 0.98:
                out.append(f"{_clock(plan, f)}: a szerelvény a kép közepén jelenik meg "
                           f"({q[0]:.2f}, {q[1]:.2f}) – a képen kívülről fusson be")
                break
    return out


MAX_PLINTH_SHARE = 0.6  # a lábazat a ház teljes magasságának legfeljebb ennyi része …
MAX_TALL_PLINTHS = 0.005  # … a házak legfeljebb ennyi részénél lehet több (a túlhangsúlyozott
# lejtőn; 9. kör: 16 / 11 618)


def check_plinths(plan: Plan) -> list[str]:
    """A lejtő miatti lábazat nem nyeli el a házat (kritika-k9 P1-3: „nagy, ablaktalan doboz”):
    a házak legfeljebb MAX_TALL_PLINTHS részénél nagyobb a magasság MAX_PLINTH_SHARE-énél."""
    tall = [b for b in plan.buildings if b.get("plinth", 0.0) > MAX_PLINTH_SHARE * b["height"]]
    share = len(tall) / max(len(plan.buildings), 1)
    if share > MAX_TALL_PLINTHS:
        return [f"{len(tall)} háznál ({share:.1%}) a lábazat a magasság "
                f"{MAX_PLINTH_SHARE:.0%}-ánál nagyobb (legfeljebb {MAX_TALL_PLINTHS:.1%})"]
    return []


APPEAR_GRID = (128, 72)  # a képrács, amin a megjelenő terület uniója mérődik
APPEAR_WINDOW_S = 0.5  # az ablak hossza; az ablakok fél ablaknyit lépnek (csúszó ablak)
# ennyi időn belül a kép legfeljebb ötödén jelenhet meg új elem: a javított 1690-es betelepülés
# csúcsa 0,15 (előtte 0,35–0,45 – az volt a „beborul a kép”), a 0,2 erre ad tartalékot
MAX_APPEAR_SHARE = 0.2


def appearing_area(plan: Plan) -> dict[int, float]:
    """APPEAR_WINDOW_S-es (fél ablaknyit csúszó) ablakonként a kép mekkora részén jelenik meg új
    elem: a ház a kinövése kezdetén, az udvara (telek) a `scene.plot_year`-kor (az udvar
    egyszerre ugrik be) – az alaprajz befoglaló téglalapja (az udvarnál YARD_M-mel bővítve) a kép
    rácsán, unióval. A kulcs az ablak első kockája."""
    from ..scene import YARD_M, plot_year
    from ..timeline import grow_years_of

    tl, fr = plan.timeline, plan_frames(plan)  # #447
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    nx, ny = APPEAR_GRID
    window = max(round(APPEAR_WINDOW_S * tl.fps), 2)
    hop = window // 2
    lo = tl.keys[0][1]
    cells: dict[int, set] = {}  # ablakkezdő kocka → a rácscellák
    for b in plan.buildings:
        xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
        grow = grow_years_of(b)
        for year, pad, frame in ((b["year"] - grow, 0.0, None),
                                 (plot_year(b), YARD_M, _plot_frame(plan, b))):
            if year <= lo:
                continue
            f = round(tl.frame_at(year) if frame is None else frame)
            if not tl.frame_start <= f <= tl.frame_end or (k := plan.track.get(f)) is None:
                continue
            corners = [(x, y) for x in (min(xs) - pad, max(xs) + pad)
                       for y in (min(ys) - pad, max(ys) + pad)]
            q = [fr.project_key(k, (x, y, b["base_z"]), lens_mm=lens, aspect=aspect)
                 for x, y in corners]
            if any(v is None for v in q):
                continue
            i0, i1 = max(int(min(a for a, _ in q) * nx), 0), min(int(max(a for a, _ in q) * nx),
                                                                  nx - 1)
            j0, j1 = max(int(min(c for _, c in q) * ny), 0), min(int(max(c for _, c in q) * ny),
                                                                  ny - 1)
            if i0 > i1 or j0 > j1:
                continue
            box = {(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)}
            w = (f - tl.frame_start) // hop
            for start in (w, w - 1):  # a kocka két egymást fedő ablakba esik
                if start >= 0:
                    cells.setdefault(tl.frame_start + start * hop, set()).update(box)
    return {w: len(c) / (nx * ny) for w, c in cells.items()}


def check_appearing_area(plan: Plan) -> list[str]:
    """Egyszerre nem jelenik meg túl nagy terület (9. kör, a tulajdonos: „nincs-e olyan, amikor
    túl sok, vagy túl nagy területű dolog jelenik meg a képen egyszerre … inkább felbontjuk, hogy
    graduálisan jelenjen meg”) – a képterület alapján, nem darabszámra (`tömeges kinövés`)."""
    return [f"{_clock(plan, f)}: {APPEAR_WINDOW_S:g} s alatt a kép "
            f"{share:.0%}-án jelenik meg új ház vagy udvar (legfeljebb {MAX_APPEAR_SHARE:.0%})"
            for f, share in sorted(appearing_area(plan).items()) if share > MAX_APPEAR_SHARE]


STAGNANT_MAX_S = 4.0  # ennél tovább nem állhat minden, miközben az év fut …
STAGNANT_MIN_YEARS = 20.0  # … legalább ennyit (a fejezetek megállásai nem számítanak)
STAGNANT_STEP = 6  # kockánként
STAGNANT_CAMERA = 0.2  # … és a kamera legfeljebb sodródik (látszó mozgás 1/s; kritika-k12 P1-1:
# 0,05-nél a lassan sodródó kamera kiskaput adott – utazás közben a kép tényleg változik)


def _changing_years(plan: Plan) -> list[tuple[float, float]]:
    """Az évtartományok, amikor valami látszóan változik: ház nő (timeline.growth_factor), a tábor
    épül vagy omlik, a falu hanyatlik, a romok halványulnak, a lakott hely földje megjelenik vagy
    eltűnik, effekt (tűz, árvíz, gát …) zajlik."""
    from .. import roman
    from ..timeline import grow_years_of, regrow_years_of

    tl, spans = plan.timeline, []
    for b in plan.buildings:
        gy = grow_years_of(b)
        spans.append((b["year"] - gy, b["year"]))
        # pusztulás (tűz, árvíz) és újjáépülés (review k11: ezek is látszó változások)
        if (gone := b.get("burn_from", b.get("gone_from"))) is not None:
            spans.append((gone, gone + 1.0))
        if (rebuild := b.get("rebuild")) is not None:
            spans.append((rebuild - regrow_years_of(b), rebuild))
    for net in plan.data.get("networks", []):  # a kiemelt hálózat felizzik
        if net.get("year") is not None:
            spans.append((net["year"], net["year"] + 1.0))
    for e in tl.effects:
        if e.kind == "castrum":
            # a film a kész táborral indul (k18, #121): csak az omlás látszó változás
            spans += [(e.year + e.years - roman.CASTRUM_DECAY_YEARS, e.year + e.years)]
        elif e.kind == "village":  # a mag, majd a házak évszázadokon át (issue #27); a mag a
            # fejezet előtt kezd nőni (village_start; k19: a 1146 előtti kinövést pangásnak vette)
            spans += [(tl.year_at(roman.village_start(tl, e.year)),
                       e.year + roman.VILLAGE_GROW_YEARS),
                      (e.year + e.years, roman.VILLAGE_END)]
        else:
            spans.append((e.year, e.year + max(e.years, 1.0)))
    spans.append((roman.RUIN_UNTIL, roman.RUIN_UNTIL + roman.RUIN_FADE_YEARS))
    if any(e.kind == "castrum" for e in tl.effects):  # a tábor romjainak széthordása
        spans.append(roman.QUARRY_YEARS)
    merged: list[tuple[float, float]] = []  # összevonva: a keresés felezéssel megy
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def check_stagnation(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Nincs STAGNANT_MAX_S-nél (a változat `plan_check.stagnant_max_s`-énél) hosszabb szakasz,
    amikor az év legalább STAGNANT_MIN_YEARS-t halad, a kamera közel áll, nincs látható
    fejezetcím, és semmi nem változik a képen
    (kritika-k10 P2-4, issue #7: 1177 és 1541 között a falu 4,6 s-ig állt, miközben a HUD-év
    futott)."""
    tl, out = plan.timeline, []
    limit = pc_limit(cfg, "stagnant_max_s") or STAGNANT_MAX_S  # TikTok-k2 (#267, review F14)
    spans = _changing_years(plan)
    # a látható fejezetcím alatt a néző olvas, a kamera szándékosan áll („a kamera áll a címek
    # alatt”): ez nem pangás (k18: a kész táborral induló film első címe alatt a tábornak nincs
    # mit változnia)
    titles = [tl.title_window(c) for c in tl.captions if c.show]
    starts = [a for a, _b in spans]

    def changing(year: float) -> bool:
        i = bisect.bisect_right(starts, year) - 1
        return i >= 0 and year <= spans[i][1]
    run: list[int] = []
    for f in [*range(tl.frame_start, tl.frame_end + 1, STAGNANT_STEP), None]:
        still = f is not None and (k0 := plan.track.get(f)) is not None and \
            (k1 := plan.track.get(f + 1)) is not None and \
            apparent_speed(k0, k1, tl.fps) < STAGNANT_CAMERA
        reading = f is not None and any(a <= f < b for a, b in titles)
        if f is not None and still and not changing(tl.year_at(f)) and not reading:
            run.append(f)
            continue
        # a pangás a következő (változó vagy mozgó) mintáig tart (kritika-k12 P1-1: az utolsó
        # pangó mintáig mérve a 4,3 s-os szakasz 4 s alá csúszott)
        end = f if f is not None else (run[-1] if run else 0)
        if run and (end - run[0]) / tl.fps > limit and \
                tl.year_at(end) - tl.year_at(run[0]) >= STAGNANT_MIN_YEARS:
            out.append(f"{_clock(plan, run[0])}–{_clock(plan, end)}: "
                       f"{(end - run[0]) / tl.fps:.1f} s alatt semmi nem változik, az év "
                       f"{tl.year_at(end) - tl.year_at(run[0]):.0f}-t halad (legfeljebb "
                       f"{limit:g} s)")
        run = []
    return out


MAX_GROW_STARTS_PER_S = 650  # ennél több ház kezd nőni egy másodperc alatt: „egyszerre jelenik
# meg egy csomó dolog” (9. kör, a tulajdonos 1690-nél: 1594/s; a film többi része ≤ 600/s)


def check_mass_growth(plan: Plan) -> list[str]:
    """Egy másodperc alatt legfeljebb MAX_GROW_STARTS_PER_S ház kezd nőni – akkor is, ha
    egyenként lassan nőnek (a `check_pop_in` csak a túl gyorsan kinövőket számolja)."""
    from ..timeline import grow_start_year

    tl, per = plan.timeline, {}
    lo = tl.keys[0][1]
    for b in plan.buildings:
        start = grow_start_year(b)
        if start <= lo:
            continue
        sec = int((tl.frame_at(start) - tl.frame_start) // tl.fps)
        per[sec] = per.get(sec, 0) + 1
    return [f"{_clock(plan, tl.frame_start + s * tl.fps)}: {n} ház kezd nőni ebben a "
            f"másodpercben (legfeljebb {MAX_GROW_STARTS_PER_S})"
            for s, n in sorted(per.items()) if n > MAX_GROW_STARTS_PER_S]


MAX_PLOTS_PER_FRAME = 400  # ennél több udvar egy kockán: a talaj villan (8. kör: 2046, 1676-nál)


def _plot_frame(plan: Plan, b: dict) -> float:
    """A ház telkének (udvarának) megjelenési kockája, ahogy a terep rétege rajzolja: filmidő-
    kódnál scene.plot_clock (legfeljebb PLOT_LEAD_MAX_S-mal a ház előtt), évkódnál plot_year
    (Codex k16 #3: a render már a plot_clock-ot használta, az ellenőrzések még a plot_year-t)."""
    from ..scene import plot_year, yard_clock

    tl = plan.timeline
    if (plan.meta.get("landcover") or {}).get("code") == "clock":  # k24 (#253): yard_clock
        return tl.frame_start + yard_clock(b, tl.film_seconds) * tl.fps
    return tl.frame_at(plot_year(b))


def check_plot_flash(plan: Plan) -> list[str]:
    """Az udvarok (a terep évszámos földrétege, scene.plot_year) nem bukkannak fel tömegesen
    egy kockán: az udvar nem nő, hanem megjelenik, így ha sok esik egy kockára, a kép villan
    (8. kör, check_render: villanás 31,96 s-nál – a kezdő állomány 2046 udvara egyszerre). A
    megjelenés kockája a renderével azonos (_plot_frame)."""
    from ..scene import plot_year

    tl = plan.timeline
    frames = list(range(tl.frame_start, tl.frame_end + 1))
    lo, per_frame = tl.keys[0][1], {}
    for b in plan.buildings:
        if plot_year(b) > lo:
            f = min(max(round(_plot_frame(plan, b)), frames[0]), frames[-1])
            per_frame[f] = per_frame.get(f, 0) + 1
    return [f"{_clock(plan, f)}: {n} udvar jelenik meg egy kockán (legfeljebb "
            f"{MAX_PLOTS_PER_FRAME})" for f, n in sorted(per_frame.items())
            if n > MAX_PLOTS_PER_FRAME]


# --- geometria és kiadás ---

def check_geometry(plan: Plan) -> list[str]:
    """A part menti effektek (gát, mobilgát) a víz mellett futnak; a szárazföldi
    építmények (tábor, falu) nem lógnak a vízbe."""
    water = plan.meta["water_level"]
    tl, out = plan.timeline, []
    for e in tl.effects:
        if e.kind in ("dyke", "wall") and e.paths:
            far = [p for p in e.paths[0] if not any(
                plan.grid.sample(p[0] + dx, p[1] + dy) < water + 0.5
                for dx in range(-120, 121, 20) for dy in range(-120, 121, 20))]
            if far:
                out.append(f"{e.kind} ({e.year:.0f}): {len(far)} pontja 120 m-en belül nem "
                           f"éri a vizet")
            wet = [p for p in e.paths[0] if plan.grid.sample(*p) < water]
            if wet:
                out.append(f"{e.kind} ({e.year:.0f}): {len(wet)} pontja a vízben áll")
        if e.kind in ("castrum", "village"):
            pts = e.paths[0] if e.paths else [(e.x, e.y)]
            if any(plan.grid.sample(*p) < water + 1.0 for p in pts):
                out.append(f"{e.kind} ({e.year:.0f}): a vízbe lóg")
    return out


SUBJECT_IN_FRAME = 0.7  # a kinövő vonalas téma legalább ennyi része a képen


ROUTE_IN_FRAME = 0.95  # a kiemelt út (11-es) szinte egészében a képen (k14, #51)


def check_growth_in_view(plan: Plan) -> list[str]:
    """A kinövő vonalas téma (gát, mobilgát; k14, #51: a kiemelt út ROUTE_IN_FRAME-ben, a
    tulajdonos: „most nem fér bele a képbe”) a kinövés végén legalább 70%-ban a képen
    van, és a kamera a kinövés vége után még legalább 1 s-ig áll (kritika-k8 P2-3: a töltés
    a kép alsó szélén épült, és a kamera közben már távolodott)."""

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    for e in tl.effects:
        # a gát, a mobilgát és (k14, #51) a kiemelt út is
        if not (e.paths and e.kind in ("dyke", "wall", "route")
                and tl.keys[0][1] <= e.year <= tl.keys[-1][1]):
            continue
        done = round(effect_done_frame(tl, e))
        if (k := plan.track.get(done)) is None:
            out.append(f"a(z) {e.kind} ({e.year:.0f}) kinövésének vége ({done}) nincs a pályán")
            continue
        pts = [(x, y, plan.grid.sample(x, y)) for x, y in e.paths[0]]
        inside = [p for p in pts if (q := project(k, p, lens_mm=lens, aspect=aspect))
                  and FRAME_MARGIN <= q[0] <= 1 - FRAME_MARGIN
                  and FRAME_MARGIN <= q[1] <= 1 - FRAME_MARGIN]
        need = ROUTE_IN_FRAME if e.kind == "route" else SUBJECT_IN_FRAME
        if pts and len(inside) / len(pts) < need:
            out.append(f"{_clock(plan, done)}: a(z) {e.kind} ({e.year:.0f}) csak "
                       f"{len(inside) / len(pts):.0%}-ban van a képen a kinövése végén")
        flow = screen_flow(plan, range(done, done + tl.fps, FLOW_STEP))
        if flow and max(flow.values()) > TITLE_FLOW:
            out.append(f"{_clock(plan, done)}: a(z) {e.kind} ({e.year:.0f}) kinövése után 1 s-on "
                       f"belül elindul a kamera")
    return out


GROWTH_MIN_COUNT = 3  # az ennél kevesebb kinövő házas ablak aránya zaj (1 ház: 0 vagy 100%)
MIDDLE_THIRD = (1 / 3, 2 / 3)


@dataclass(frozen=True)
class GrowthWindow:
    """Egy `window_s` hosszú filmablak kinövő házai (growth_framing): a kinövésük közepén járó
    házak (a scene.json épületei, az újjáépülők is, és a falu házai) száma, a képen lévők aránya,
    és a súlypontjuk a képen (a kamera előtti házak koordinátánkénti mediánja; None, ha egy sincs
    előtte). A növekedés üteme (rate) a darabszámból jön, nem külön mező (review Fowler P3-6)."""
    frame0: int
    frame1: int  # az ablak utáni kocka
    count: int
    inside: float
    centre: tuple[float, float] | None
    window_s: float = 1.0

    @property
    def mid_frame(self) -> float:
        return (self.frame0 + self.frame1) / 2

    @property
    def rate(self) -> float:
        """Kinövő ház/s."""
        return self.count / self.window_s


def _growth_points(plan: Plan) -> list[tuple[float, tuple[float, float, float]]]:
    """A filmben kinövő házak (kocka, talppont): a scene.json épületeinek kinövése (és
    újjáépülése) a felénél, a falu (village effekt) házaié a kinövésük közepén."""
    from ..geo import centroid
    from ..roman import village_houses
    from ..timeline import grow_years_of, regrow_years_of

    tl, g = plan.timeline, plan.grid.sample
    y0, y1 = tl.keys[0][1], tl.keys[-1][1]
    out = []
    for b in plan.buildings:
        mids = [b["year"] - grow_years_of(b) / 2]
        if math.isfinite(rebuild := b.get("rebuild", math.inf)):
            mids.append(rebuild - regrow_years_of(b) / 2)
        x, y = _footprint_centre(b)
        out += [(tl.frame_at(m), (x, y, b["base_z"])) for m in mids if y0 < m < y1]
    for e in tl.effects:
        if e.kind != "village":
            continue
        for h in village_houses(e, tl, g, plan.meta["water_level"]):
            c = centroid(h.block.line)
            out.append(((h.rise[0] + h.rise[1]) / 2, (c[0], c[1], g(*c))))
    return out


def growth_framing(plan: Plan, window_s: float = 1.0) -> list[GrowthWindow]:
    """k26 (#325, #326; a tulajdonos: „házak nőnek ki a képernyőn kívül”, „nagyon látványos, h
    elkezd nőni a város, de a videó nem mutatja”): a film `window_s`-os ablakaiban a kinövésük
    közepén járó házak (_growth_points) aránya a képen és a súlypontjuk, a házankénti kinövési
    kocka kamerapózából. Csak a kinövő házas ablakok."""
    if (hit := plan.cache.get(("growth_framing", window_s))) is not None:
        return hit
    tl = plan.timeline
    lens, aspect, step = plan.meta["camera"]["lens_mm"], _aspect(plan), tl.fps * window_s
    buckets: dict[int, list] = {}
    for f, p in _growth_points(plan):
        if not tl.frame_start <= f < tl.frame_end:
            continue
        k = plan.track.get(round(f))
        q = project(k, p, lens_mm=lens, aspect=aspect) if k else None
        buckets.setdefault(int((f - tl.frame_start) // step), []).append(q)
    out = []
    for i in sorted(buckets):
        qs = buckets[i]
        front = [q for q in qs if q is not None]
        # koordinátánként a medián: a kamera síkjához közeli ház vetülete a képtől messze esik,
        # és egymaga elhúzná az átlagot
        centre = (statistics.median(q[0] for q in front),
                  statistics.median(q[1] for q in front)) if front else None
        f0 = tl.frame_start + round(i * step)
        out.append(GrowthWindow(f0, tl.frame_start + round((i + 1) * step), len(qs),
                                sum(_in_frame(q) for q in qs) / len(qs), centre, window_s))
    plan.cache[("growth_framing", window_s)] = out
    return out


def check_growth_view(plan: Plan, cfg: dict | None = None, *,
                      windows: list[GrowthWindow] | None = None) -> list[str]:
    """k26 (#325, #326): a `plan_check.growth_view` szakaszain ({from_year, to_year, min_inside,
    centre?, centre_band?, min_rate?}; alapból, és null-lal sem mér) minden 1 s-os ablakban,
    amelyben legalább max(GROWTH_MIN_COUNT, `min_rate` · ablakhossz) ház nő ki (egyetlen szűrő:
    review Fowler P3-6), a kinövő házak legalább `min_inside` része a képen van, és `centre`-rel a
    súlypontjuk a kép középső harmadában (vízszintesen és függőlegesen). Az ablakok alapból a
    growth_framing-ből jönnek; a `windows` a teszté (review Fowler P3-5: ne a gyorsítótár kulcsán
    át). A `centre_band` ([tól, ig]) mellett a súlypont mindkét tengelyen a sávban (TikTok-k7/k26 3.
    review, FR3-2: a hosszú film 110 ház/s-os ablakában y 0,08, a kép tetején)."""
    views = pc_entries(cfg, "growth_view")
    if not views:
        return []
    tl, out = plan.timeline, []
    lo, hi, intro = *MIDDLE_THIRD, video_intro_s(plan)
    used: set[tuple[int, int]] = set()

    def accepted(v: dict, year: float, centre) -> int | None:
        """A súlypont-sáv kivétele (rendező 2026-11-05, „Mindkettő marad”), ha az ablak éve és mért
        súlypontja a kivételé (súlypont nélküli ablak sosem; 4. review, GR4-2)."""
        for k, a in enumerate(v.get("centre_accepted") or []):
            (x0, y0), (x1, y1) = a["centre_box"]
            if a["years"][0] <= year <= a["years"][1] and centre and x0 <= centre[0] <= x1 \
                    and y0 <= centre[1] <= y1:
                return k
        return None

    for w in growth_framing(plan) if windows is None else windows:
        year = tl.year_at(w.mid_frame)
        for n, v in enumerate(views):
            least = max(GROWTH_MIN_COUNT, (v.get("min_rate") or 0) * w.window_s)
            if not (v["from_year"] <= year <= v["to_year"] and w.count >= least):
                continue
            where = (f"{_clock(plan, w.frame0)}, videó {mmss(intro + tl.seconds_at(w.frame0))}: "
                     f"{w.count} kinövő ház ({w.rate:.0f}/s)")
            if w.inside < v["min_inside"] - 1e-9:
                out.append(f"{where}, {w.inside:.0%} a képen (legalább {v['min_inside']:.0%}; "
                           f"a felvétel lat/lon, distance, hold_until)")
            if v.get("centre") and not (w.centre and all(lo <= c <= hi for c in w.centre)):
                at = f"{w.centre[0]:.2f}, {w.centre[1]:.2f}" if w.centre else "nincs"
                out.append(f"{where}, a súlypontjuk ({at}) nem a kép középső harmadában")
            band = v.get("centre_band")
            if band and not (w.centre and all(band[0] <= c <= band[1] for c in w.centre)):
                if (k := accepted(v, year, w.centre)) is not None:
                    used.add((n, k))  # FR4-meg.: nincs continue, a később felvett mérés is fut
                else:
                    at = f"{w.centre[0]:.2f}, {w.centre[1]:.2f}" if w.centre else "nincs"
                    out.append(f"{where}, a súlypontjuk ({at}) nem a kép {band[0]:g}–{band[1]:g}"
                               f" sávjában (a felvétel célpontja, hold_until)")
    for n, v in enumerate(views):
        for k, a in enumerate(v.get("centre_accepted") or []):
            if (n, k) not in used:
                out.append(f"plan_check.growth_view centre_accepted: {a['years'][0]:g}–"
                           f"{a['years'][1]:g} között nincs a sávon kívüli, a centre_box-ba eső "
                           f"gyors ablak – elavult kivétel")
    return out


# a csoport közepe a belső 60%-ban (INNER_60; k11: 0,175-nél a szélen ült)
GROUP_MIN_WIDTH = 0.08  # … és a befoglaló doboza legalább ennyi képszélesség
GROUP_IN_FRAME, GROUP_EDGE = 0.98, 0.03  # az alaprajzpontok ennyi része a szélső sávon belül


def check_group_centred(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A fejezetben kinövő épületcsoport (`grow_here`, `focus_kind`) a kép belsejében, elég nagyon
    látszik (kritika-k10 P2-6, issue #8; kritika-k11 P2-4, issue #13: a cím ablakának közepén
    mért házközéppontok átengedték, pedig a csoport a kép bal 0–36%-án ült): a cím teljes
    ablakában (1 s-onként) a csoport alaprajzpontjainak legalább GROUP_IN_FRAME része a kép
    szélső GROUP_EDGE sávján belül, a befoglaló doboz közepe INNER_60-on belül, a szélessége
    legalább GROUP_MIN_WIDTH.

    TikTok-k2 (#270, kritika-tiktok-k1 P2-3: a lakótelep tömbjei a kép 4%-át fedték, a bal felső
    sarokban): a változat `plan_check.group_min_area`-ja (alapból nincs; a hosszú film 2–3%)
    mellett a befoglaló doboz legalább ekkora része a képnek, és egésze az INNER_60-ban. Review
    F11: a két feltétel egy kulcson, szándékosan – a kritikus egy mérése („a befoglaló a kép ≥ 6%-át
    fedje, és a belső 60%-ban legyen”): a nagy, de a kép szélére lógó doboz ugyanaz a hiba (a
    tömbök a sarokban), és a méret csak a látszó dobozra értelmes."""
    from ..focus import focus_centre, matches_focus_kind

    tl, out = plan.timeline, []
    min_area = pc_limit(cfg, "group_min_area")
    caps = {c.year: c for c in tl.captions}
    for s in plan.shots:
        if not s.get("grow_here") or not (kind := s.get("focus_kind")) or s["year"] not in caps:
            continue
        cx, cy = focus_centre(s)
        reach = s.get("focus_radius", 300.0)
        group = [bl for bl in plan.buildings if matches_focus_kind(bl, kind) and math.dist(
            (sum(p[0] for p in bl["footprint"]) / len(bl["footprint"]),
             sum(p[1] for p in bl["footprint"]) / len(bl["footprint"])), (cx, cy)) <= reach]
        a, b = tl.caption_window(caps[s["year"]])
        for f in range(round(a), round(b) + 1, tl.fps):
            if (k := plan.track.get(f)) is None:
                continue
            box = _screen_box(plan, k, [(x, y, bl["base_z"]) for bl in group
                                        for x, y in bl["footprint"]])
            if box is None:
                out.append(f"{_clock(plan, f)} ({s['year']}): a kinövő csoport nincs a képen")
                break
            lo, hi = GROUP_EDGE, 1.0 - GROUP_EDGE
            inside = sum(1 for q in box.pts if lo <= q[0] <= hi and lo <= q[1] <= hi) \
                / len(box.pts)
            x0, y0, x1, y1 = box.x0, box.y0, box.x1, box.y1
            mx, my = box.centre
            if inside < GROUP_IN_FRAME or not box.centred() or x1 - x0 < GROUP_MIN_WIDTH:
                out.append(f"{_clock(plan, f)} ({s['year']}): a kinövő csoport {inside:.0%}-a a "
                           f"képen, közepe ({mx:.2f}, {my:.2f}), szélessége {x1 - x0:.0%} – "
                           f"legalább {GROUP_IN_FRAME:.0%} a képen, a közepe a belső 60%-ban, "
                           f"legalább {GROUP_MIN_WIDTH:.0%} szélesen")
                break
            if min_area is not None and ((x1 - x0) * (y1 - y0) < min_area or not box.within()):
                out.append(f"{_clock(plan, f)} ({s['year']}): a kinövő csoport doboza "
                           f"({x0:.2f}–{x1:.2f}, {y0:.2f}–{y1:.2f}) a kép "
                           f"{(x1 - x0) * (y1 - y0):.1%}-a – legalább {min_area:.0%}, egészében "
                           f"a belső 60%-ban")
                break
    return out


# egy csoport (falu, tábor) épületeinek legfeljebb ennyi része nő ki 0,5 s alatt
MAX_GROUP_POP = 0.4


def check_group_pop_in(plan: Plan) -> list[str]:
    """Egy előtörténeti csoport (a falu házai) nem bukkan fel egyszerre: 0,5 s alatt legfeljebb a
    40%-a nő ki (kritika-k8 P2-9: 34 doboz egyszerre; a tábor a k18 óta a film előtt felépül)."""
    from ..roman import village_houses, village_start

    tl, out = plan.timeline, []
    water = plan.meta["water_level"]
    half = 0.5 * tl.fps
    for e in tl.effects:
        if not tl.keys[0][1] <= e.year <= tl.keys[-1][1]:
            continue
        if e.kind == "village":
            start = village_start(tl, e.year)
            rises = sorted(h.rise[1] for h in village_houses(e, tl, plan.grid.sample, water))
        else:  # a tábor a film előtt felépül (k18, #121), a filmben nem nő ki
            continue
        if not rises:
            continue
        worst = max(sum(1 for r in rises if a <= r < a + half) for a in rises)
        if worst / len(rises) > MAX_GROUP_POP:
            out.append(f"{_clock(plan, start)}: a(z) {e.kind} darabjainak "
                       f"{worst / len(rises):.0%}-a 0,5 s alatt nő ki "
                       f"(legfeljebb {MAX_GROUP_POP:.0%})")
    return out


BURIED_MAX = 0.2  # az épület (eredeti) magasságának legfeljebb ennyi része lehet a föld alatt


def _capped(out: list[str], shown: int = 10) -> list[str]:
    """Az első `shown` tétel, a többi csak megszámolva (Fowler/Google k23 #14: három helyen
    állt ugyanez)."""
    return out[:shown] + ([f"… és még {len(out) - shown}"] if len(out) > shown else [])


def check_buried(plan: Plan) -> list[str]:
    """Egy épület se álljon félig a földben (8. kör, a tulajdonos: „az egyik templom félig
    földben van”): a telek legmagasabb pontja fölött az eredeti magasság legalább 80%-a
    látszik (terrain.seat_buildings: lejtőn lábazattal)."""
    raw = {b["id"]: b["height"] for b in plan.data["buildings"]}
    out = []
    for b in plan.buildings:
        top_ground = max(plan.grid.sample(x, y) for x, y in b["footprint"])
        visible = b["base_z"] + b["height"] - top_ground
        if raw[b["id"]] >= 2.0 and visible < (1 - BURIED_MAX) * raw[b["id"]]:
            out.append(f"{b.get('name') or b['id']}: {raw[b['id']] - visible:.1f} m a föld alatt "
                       f"({raw[b['id']]:.1f} m-ből)")
    return _capped(out)


MIN_VISIBLE_WALL_M = 1.5  # a ház fala a telek legmagasabb pontja fölött legalább ennyi
# #452: a zárt alakú szűrő tartaléka (m) a lebegőpontos kerekítésre: a fal és a korlát eltérése
# néhány ulp (100–1000 m-es magasságon ~1e-13 m), ez hat nagyságrenddel több
WALL_FIRST_EPS_M = 1e-7


def check_wall_first(plan: Plan) -> list[str]:
    """k24 (#253, kritika-k23 P2-1: „a ház az első fél másodpercben lapos tetőként fekszik a
    füvön”): a kinövő és az újjáépülő ház teteje egyetlen kockán sem látszik úgy, hogy a fala
    (az eresznél) a telek legmagasabb terepponja fölött WALL_FIRST_M-nél alacsonyabb. A fedél
    láthatósága a Grow node modellje (grow.GrowRow.lid; a node-dal a
    tests/fixtures/grow_cases.json `lid_cases` veti össze), a terep viszont a rácsból mérve
    (HeightGrid.sample_bounds az alaprajz mintapontjain), nem a modell `slope_top`-jából –
    Fowler/Google k24 #2: a korábbi változat a lid_shown-nal azonos képletből számolta a falat,
    ezért nem lehetett piros; így 961 háznál nem vette észre, hogy a modell a SLOPE_MIN_M alatti
    esést (lábazat nélkül) nem számolja. A műemlék kimarad, és az a ház is, amelynek a kész fala
    sem ilyen magas (lapos tetős melléképület)."""
    from ..grow import GrowRow
    from ..terrain import footprint_samples
    from ..timeline import WALL_FIRST_M, rise_spans, rises

    tl, out = plan.timeline, []
    fr = plan_frames(plan)  # #447
    lo = tl.keys[0][1]
    for b in plan.buildings:
        if rises(b):
            continue
        g = GrowRow.from_row(b)
        ring = [tuple(p) for p in b["footprint"]]
        ground = max(plan.grid.sample_bounds(x, y)[1] for x, y in footprint_samples(ring,
                                                                                    plan.grid))
        if g.top - ground < WALL_FIRST_M:
            continue
        # #452: zárt alakú szűrő a kockánkénti kiértékelés előtt. Látszó fedélnél a fal teteje
        # legalább g.lid_wall_floor() (kerekítésen belül); ha ez a terep fölött is legalább
        # WALL_FIRST_M − 1e-6 (+ WALL_FIRST_EPS_M tartalék a néhány ulp-os kerekítésre), egyetlen
        # kockán sem lehet hiba, a kimenet ugyanaz. Az ültetett háznál (slope_top a terep
        # legmagasabb pontja a talp fölött, ugyanebből a rácsból) ez a szokásos eset; a
        # kockánkénti modell csak a hibás vagy hiányzó slope_top-ú házon fut.
        if g.lid_wall_floor() - ground >= WALL_FIRST_M - 1e-6 + WALL_FIRST_EPS_M:
            continue
        for what, a, z in rise_spans(b):
            if what == "süllyedése" or a <= lo:
                continue
            for f in range(math.floor(tl.frame_at(a)), math.ceil(tl.frame_at(z)) + 1):
                now = fr.year(f)
                wall = g.wall_top(now) - ground
                if wall < WALL_FIRST_M - 1e-6 and g.lid(now):
                    out.append(f"{_clock(plan, f)} #{b['id']}: a ház {what} közben a teteje "
                               f"{wall:.1f} m fallal látszik (legalább {WALL_FIRST_M:g} m)")
                    break
    return _capped(out)


def check_wall_visible(plan: Plan) -> list[str]:
    """A lejtős telken a ház fala a lejtő felől is látszik, a tető nem fut a földbe (2026-11-02,
    a tulajdonos: „a földben vannak javarészt, csak a tetejük lóg ki”; a MIN_WALL_M a talptól
    számított, 820 háznál 1,5 m-nél kevesebb fal látszott). A Blenderével azonos tetőprofil
    (roofs.building_roof)."""
    from ..roofs import building_roof

    out = []
    for b in plan.buildings:
        if (prof := building_roof(b)) is None or prof[1] is None:
            continue
        ring = [tuple(p) for p in b["footprint"]]
        wall = prof[0] - max(plan.grid.sample(x, y) for x, y in ring)
        if wall < MIN_VISIBLE_WALL_M:
            out.append(f"{b.get('name') or b['id']}: a lejtő felől {wall:.1f} m fal látszik "
                       f"(legalább {MIN_VISIBLE_WALL_M:g})")
    return _capped(out)


# k6 (#488, Fowler k5 P3-15): a nagy alapterületű, proxy-évű épület (a terület beépülésének éve,
# nem a házé: a #481 bevásárlóközpontjai, a k6 Ikarus-csarnoka) ne nőjön ki óriás tömbként az
# előtérben. A kinövése kockáin a vetület konvex burka legfeljebb BIG_PROXY_SCREEN_MAX a képből (a
# k5-ben 1973-ban az OSM 218129039, 37 710 m², 5,9%: a kritikus „a kép kb. 15%-a” tömböt látott;
# a nem kifogásolt legnagyobb 1994-ben 4,0%; Sydney legnagyobbja 0,6%). Mérés: proxy_big_buildings.
BIG_PROXY_M2 = 8000.0
BIG_PROXY_SCREEN_MAX = 0.05
BIG_PROXY_SAMPLES = 6  # a kinövés kockáiból ennyi minta


def polygon_area(ring) -> float:
    """Előjeles terület (cipőfűző-képlet; az óramutatóval ellentétes körüljárás pozitív)."""
    return sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(ring, [*ring[1:], ring[0]], strict=True)) / 2


def convex_hull(points) -> list[tuple[float, float]]:
    """A pontok konvex burka (Andrew-féle monoton lánc), az óramutatóval ellentétesen."""
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def chain(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and ((out[-1][0] - out[-2][0]) * (p[1] - out[-2][1])
                                     - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out
    lo, hi = chain(pts), chain(reversed(pts))
    return lo[:-1] + hi[:-1]


NEAR_M = 1.0  # a vetítés közeli síkja (m a kamera előtt): ami mögötte van, le van vágva


def _clip_halfplane(poly, inside, cross) -> list:
    """Sutherland–Hodgman egy félsíkra: `inside(p)` a megtartott oldal, `cross(a, b)` a határ
    metszéspontja az a–b szakaszon."""
    out = []
    for k, cur in enumerate(poly):
        prev = poly[k - 1]
        if inside(cur):
            if not inside(prev):
                out.append(cross(prev, cur))
            out.append(cur)
        elif inside(prev):
            out.append(cross(prev, cur))
    return out


def clip_to_viewport(poly) -> list[tuple[float, float]]:
    """A (konvex) képsokszög a [0, 1]² képre vágva (Codex k6 P2: nem a csúcsok szorítása, az a
    kilógó sokszög területét torzítja)."""
    for axis in (0, 1):
        for bound, keep in ((0.0, lambda v, b: v >= b), (1.0, lambda v, b: v <= b)):
            def inside(p, axis=axis, bound=bound, keep=keep):
                return keep(p[axis], bound)

            def cross(a, b, axis=axis, bound=bound):
                t = (bound - a[axis]) / (b[axis] - a[axis])
                return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            poly = _clip_halfplane(poly, inside, cross)
            if not poly:
                return []
    return poly


def building_screen_share(plan: Plan, key, bl: dict) -> tuple[float, tuple[float, float]] | None:
    """Az épület (talp és teljes magasság) vetületének konvex burka a kép részében és a burok
    súlypontja (0..1); None, ha nem látszik. Codex k6 P2: a kamera mögötti csúcs nem dobja el az
    épületet – a csúcsok és a NEAR_M-es közeli sík metszéspontjai (minden elölről hátra futó
    csúcspáron) vetülnek, és a burok a képre vágva (clip_to_viewport) számít (tools/
    frame_buildings.py is ezzel számol)."""
    from ..screen_motion import project_basis

    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    loc, f, r, u = project_basis(key)
    cam = []
    for x, y in bl["footprint"]:
        for z in (bl["base_z"], bl["base_z"] + bl["height"]):
            v = (x - loc[0], y - loc[1], z - loc[2])
            cam.append((sum(a * b for a, b in zip(v, r, strict=True)),
                        sum(a * b for a, b in zip(v, u, strict=True)),
                        sum(a * b for a, b in zip(v, f, strict=True))))
    front = [c for c in cam if c[2] >= NEAR_M]
    if not front:
        return None
    pts = list(front)
    behind = [c for c in cam if c[2] < NEAR_M]
    for a in front:
        for b in behind:
            t = (a[2] - NEAR_M) / (a[2] - b[2])
            pts.append(tuple(a[i] + (b[i] - a[i]) * t for i in range(3)))
    scale = lens / 36.0
    screen = []
    for x, y, z in pts:
        if aspect >= 1:
            screen.append((0.5 + x / z * scale, 0.5 - y / z * scale * aspect))
        else:
            screen.append((0.5 + x / z * scale / aspect, 0.5 - y / z * scale))
    hull = clip_to_viewport(convex_hull(screen))
    if len(hull) < 3:
        return None
    return (abs(polygon_area(hull)), (sum(p[0] for p in hull) / len(hull),
                                       sum(p[1] for p in hull) / len(hull)))


def check_big_proxy_buildings(plan: Plan) -> list[str]:
    """A legalább BIG_PROXY_M2-es, proxy-évű épület kinövése (grow_start_year → year) a film
    kockáin a kép legfeljebb BIG_PROXY_SCREEN_MAX-át foglalja; record("proxy_big_buildings")
    épületenként (a legnagyobb képarány és kockája)."""
    from ..timeline import grow_start_year
    from .measure import record

    tl, out = plan.timeline, []
    for bl in plan.buildings:
        if bl.get("year_source") != "proxy":
            continue
        area = abs(polygon_area([tuple(p) for p in bl["footprint"]]))
        if area < BIG_PROXY_M2:
            continue
        lo = max(math.floor(tl.frame_at(grow_start_year(bl))), tl.frame_start)
        hi = min(math.ceil(tl.frame_at(bl["year"])), tl.frame_end)
        frames = [f for f in range(lo, hi + 1) if f in plan.track]
        step = max(1, len(frames) // BIG_PROXY_SAMPLES)
        worst = (0.0, None)
        for f in frames[::step]:
            got = building_screen_share(plan, plan.track[f], bl)
            if got is not None and got[0] > worst[0]:
                worst = (got[0], f)
        record("proxy_big_buildings", id=bl["id"], area_m2=round(area), year=round(bl["year"], 1),
               frame=worst[1], share=round(worst[0], 4), limit=BIG_PROXY_SCREEN_MAX)
        if worst[0] > BIG_PROXY_SCREEN_MAX:
            out.append(f"{_clock(plan, worst[1])}: a(z) {bl['id']} épület ({area:.0f} m², "
                       f"proxy-év {bl['year']:.0f}) a kép {worst[0]:.1%}-án nő ki (legfeljebb "
                       f"{BIG_PROXY_SCREEN_MAX:.0%}): azonosítsd (tools/frame_buildings.py), és "
                       "adj neki year_overrides-évet forrással vagy [becslés]-sel")
    return out


# k7 (#492, kritika-szekesfehervar-k6 P2-2: az Ikarus-csarnok lapos teteje a GYÁRVÁROS teljes
# második felében egy tagolatlan barna lap; a check_big_proxy_buildings csak a kinövés kockáit
# mérte): a legalább BIG_PROXY_M2-es, lapos és tagolatlan tetejű épület (roofs.building_roof
# nélküli tető, roofs.hall_teeth nélkül) a film egyetlen kockáján sem foglalja a kép
# FLAT_ROOF_SCREEN_MAX-ánál többet, amíg áll – nem csak a kinövésekor. A határ a mért esetekből:
# a kifogásolt Ikarus-csarnok 6,2% (1973), a nem kifogásolt legnagyobbak 4,3% (Szfv 221576699) és
# 4,5% (Sydney stadionja). Mérés: flat_roofs.
FLAT_ROOF_SCREEN_MAX = 0.05
FLAT_ROOF_FRAME_STEP = 12


# k8 (#502, Codex k7 P2: a mentesség a jogosultságot nézte, egy 3000 × 7 m-es csarnok 0 foggal is
# mentes lett): a csarnoktető akkor tagolt, ha a fogak vagy a bevilágító sávok alaprajza a tető
# legalább FLAT_ROOF_COVER_MIN-át ténylegesen lefedi (roofs.hall_roof_cover). A mért értékek
# (Szfv): a fűrészfogas csarnokok 0,34–0,42 (Ikarus 0,42), a bevilágító sávosak 0,08–0,10.
FLAT_ROOF_COVER_MIN = 0.05


def flat_roof_buildings(plan: Plan) -> list[dict]:
    """A legalább BIG_PROXY_M2-es, lapos, tagolatlan tetejű épületek (check_flat_roofs): a
    csarnoktető (roofs.hall_roof_faces) csak a ténylegesen lefedett részével mentesít."""
    from ..roofs import building_roof, hall_roof_cover

    return [b for b in plan.buildings
            if abs(polygon_area([tuple(p) for p in b["footprint"]])) >= BIG_PROXY_M2
            and building_roof(b)[1] is None and hall_roof_cover(b) < FLAT_ROOF_COVER_MIN]


def check_flat_roofs(plan: Plan) -> list[str]:
    """A nagy, lapos, tagolatlan tetejű épület (flat_roof_buildings) a film FLAT_ROOF_FRAME_STEP-
    enkénti kockáin, amíg áll (timeline.standing), a kép legfeljebb FLAT_ROOF_SCREEN_MAX-át
    foglalja (building_screen_share); record("flat_roofs") a legrosszabb épületre."""
    from ..timeline import standing
    from .measure import record

    tl, out = plan.timeline, []
    big = flat_roof_buildings(plan)
    worst = (0.0, None, None)
    for f in range(tl.frame_start, tl.frame_end + 1, FLAT_ROOF_FRAME_STEP):
        if (key := plan.track.get(f)) is None:
            continue
        year = tl.year_at(f)
        for b in big:
            if standing(b, year) and (got := building_screen_share(plan, key, b)) is not None \
                    and got[0] > worst[0]:
                worst = (got[0], f, b)
    share, f, b = worst
    record("flat_roofs", id=b["id"] if b else None, frame=f, share=round(share, 4),
           buildings=len(big), limit=FLAT_ROOF_SCREEN_MAX)
    if share > FLAT_ROOF_SCREEN_MAX:
        area = abs(polygon_area([tuple(p) for p in b["footprint"]]))
        out.append(f"{_clock(plan, f)}: a(z) {b['id']} épület ({area:.0f} m², {b.get('kind')}) "
                   f"lapos, tagolatlan teteje a kép {share:.1%}-a (legfeljebb "
                   f"{FLAT_ROOF_SCREEN_MAX:.0%}): csarnoknál tagolt tető (a konfig hall_roofs "
                   "szabálya forrással, roofs.hall_roof_faces), máskor a kamera ne erre "
                   "közelítsen (tools/frame_buildings.py)")
    return out
