"""A vágásos film képeinek ellenőrzései (Sydney k3 kritika, 2026-11-10; plan_check.check_all a
vágásos filmen futtatja, a vágás nélküli film kimenete változatlan).

A „kép” a vágások közti szakasz (Timeline.segments); a „közeli kép” a látható (show) fejezettel
induló szakasz, a „nagytotál” a rejtett (show: false) fejezettel induló. A fejezetek témáját a
konfig `plan_check.shots` listája adja (config._check_shot_specs):

    {"year": <a fejezet éve>, "theme": [<épület-id> | {"shape": …, "year": …}], "whole": [...]}

– `theme`: ami a fejezet alatt kinő (épület a scene.json `id`-jével, vagy `structure` effekt a
  `shape`-jével, opcionálisan az `year`-ével és a darabjai `material`-jával – a híd íve a
  „steel”, a felhajtó gránitja nélkül);
– `whole`: aminek a cím alatt teljes egészében a képen kell lennie (ugyanilyen elemek).

Mérések (a határok a modul elején):
- a téma kinövésének legalább THEME_SPAN_MIN része a kép szakaszára, THEME_TITLE_MIN része a
  címablakra essen (P1-2: „a wonder-képek az esemény elején induljanak”);
- álló témán a kép legfeljebb STATIC_MAX_S (P2-1);
- a közeli kép évüteme legfeljebb CLOSE_RATE_SHARE-szerese a szomszédos nagytotálénak (P2-8);
- repülve érkező fejezetnél a téma a cím elején a kép belső 60%-ában, a lassuló érkezés
  legfeljebb ARRIVAL_EASE_MAX_S (P2-3);
- a `whole` elemei a címablakban végig a képen (P2-4);
- a flotta a megérkezése után a kép belső 80%-ában marad a kép végéig (vagy a következő címig),
  horgonyon legfeljebb FLEET_ANCHOR_PX px/kocka elmozdulással (P1-1).
"""

import math

from .plan_check import (
    Plan,
    _aspect,
    _clock,
    apparent_speed,
    growth_share,
    layout,
    project,
)
from .timeline import CUT, grow_years_of

THEME_SPAN_MIN = 0.8
THEME_TITLE_MIN = 0.5
STATIC_MAX_S = 8.0
CLOSE_RATE_SHARE = 0.5
ARRIVAL_PRE_S = 3.0  # repülve érkező fejezet képe ennyivel a cím előtt kezdődik (a téma mérésére)
# Szfv k16 (#564, vágási elv K4, 2026-11-13: „az a rész nagyon lassú, amikor lefékezünk egy-egy
# wonderhez”): 3,0 → 2,0 s, a docs/kamera-fekezes.md javaslata (megállás ≤ 2,0 s); a Sydney-terven
# a THE HARBOUR BRIDGE (1929) 2,5 s, a ST JAMES' CHURCH 1,5 s, a Szfv-nek nincs repülve érkező
# fejezete
ARRIVAL_EASE_MAX_S = 2.0
ARRIVAL_EASE_SHARE = 0.3  # a lassulás eleje: a sebesség a repülés csúcsának ennyi része alá esik
INNER_60 = (0.2, 0.8)
INNER_80 = (0.1, 0.9)
WHOLE_MARGIN = 0.01
FLEET_ANCHOR_PX = 2.0
FLEET_STEP = 6  # kockánként mérni drága: ennyi kockánként (a px/kocka a szomszédos kockapárból)


def shot_specs(cfg: dict | None) -> list[dict]:
    return list(((cfg or {}).get("plan_check") or {}).get("shots") or [])


SHOT_YEAR_TOL = 1e-6  # a `shots[].year` és a fejezet éve ennyin belül ugyanaz (1962.45)


def is_chapter_year(year: float, chapter_years) -> bool:
    """A `plan_check.shots` éve fejezetév-e (lebegőpontos tűréssel; config._check_shot_specs)."""
    return any(math.isclose(year, y, rel_tol=0.0, abs_tol=SHOT_YEAR_TOL) for y in chapter_years)


def _caption(tl, year: float):
    return next((c for c in tl.captions_in_range() if is_chapter_year(year, [c.year])), None)


def _segment_of(tl, frame: float) -> tuple[int, int]:
    return next(((a, b) for a, b in tl.segments() if a <= frame <= b), tl.segments()[-1])


def shot_span(tl, cap) -> tuple[float, float]:
    """A fejezet képe kockában: vágásnál a fekete végétől, repülésnél ARRIVAL_PRE_S-sel a cím
    előttől; a végét a szakasz vége vagy a következő látható cím eleje adja."""
    title = tl.title_window(cap)[0]
    if tl.transition_before(cap.year) == CUT:
        cut = next(c for c in tl.cuts if c.year == cap.year)
        start = float(cut.frame + cut.fade_frames(tl.fps)[1])
    else:
        start = title - ARRIVAL_PRE_S * tl.fps
    a, b = _segment_of(tl, title)
    later = [tl.title_window(c)[0] for c in tl.captions_in_range()
             if c.year > cap.year and c.show and a <= tl.title_window(c)[0] <= b]
    return max(start, float(a)), min([float(min(b, tl.frame_end)), *later])


def _structures(plan: Plan, item: dict) -> list:
    from .structures import pieces

    out = []
    for e in plan.timeline.effects:
        if e.kind == "structure" and e.shape == item["shape"] and \
                ("year" not in item or e.year == item["year"]):
            out += [p for p in pieces(e, plan.grid.sample, plan.meta["water_level"])
                    if "material" not in item or p.material == item["material"]]
    return out


def theme_rows(plan: Plan, items: list) -> list[tuple[str, object]]:
    """A téma elemei: ("building", sor) vagy ("piece", Piece); a nem talált elem hiba."""
    by_id = {str(b["id"]): b for b in plan.buildings}
    out = []
    for item in items:
        if isinstance(item, dict):
            found = _structures(plan, item)
            if not found:
                raise KeyError(f"nincs ilyen szerkezet: {item!r}")
            out += [("piece", p) for p in found]
        else:
            if str(item) not in by_id:
                raise KeyError(f"nincs ilyen épület: {item!r}")
            out.append(("building", by_id[str(item)]))
    return out


def _piece_share(tl, piece, window: tuple[float, float]) -> float:
    a, b = window
    g0, g1 = tl.frame_at(piece.grow[0]), tl.frame_at(piece.grow[1])
    if piece.mode == "appear" or g1 <= g0:
        return 1.0 if a <= g1 <= b else 0.0
    return max(0.0, min(b, g1) - max(a, g0)) / (g1 - g0)


def theme_share(plan: Plan, rows: list, window: tuple[float, float]) -> float:
    """A téma kinövésének az ablakba eső része (elemenként átlagolva, 0..1)."""
    tl = plan.timeline
    shares = [growth_share(tl, r, window) if kind == "building" else _piece_share(tl, r, window)
              for kind, r in rows]
    return sum(shares) / len(shares) if shares else 0.0


def _growing(plan: Plan, rows: list, frame: float) -> bool:
    year = plan.timeline.year_at(frame)
    for kind, r in rows:
        if kind == "building":
            lo, hi = r["year"] - grow_years_of(r), r["year"]
        else:
            lo, hi = r.grow if r.mode == "rise" else (r.grow[1] - 0.05, r.grow[1] + 0.05)
        if lo <= year <= hi:
            return True
    return False


def check_theme_growth(plan: Plan, cfg: dict | None) -> list[str]:
    tl, out = plan.timeline, []
    for spec in shot_specs(cfg):
        if not spec.get("theme") or (cap := _caption(tl, spec["year"])) is None:
            continue
        rows = theme_rows(plan, spec["theme"])
        span = shot_span(tl, cap)
        whole = theme_share(plan, rows, span)
        title = theme_share(plan, rows, tl.title_window(cap))
        if whole < THEME_SPAN_MIN or title < THEME_TITLE_MIN:
            out.append(f"{cap.title} ({cap.year:g}): a téma kinövésének {whole:.0%}-a esik a "
                       f"képre (legalább {THEME_SPAN_MIN:.0%}), {title:.0%}-a a címablakra "
                       f"(legalább {THEME_TITLE_MIN:.0%}); a kép "
                       f"{tl.year_at(span[0]):.1f}–{tl.year_at(span[1]):.1f}")
    return out


def _fleet_moving(plan: Plan, frame: float) -> bool:
    from .fleet import legs_of, motion_end_frame

    for e in plan.timeline.effects:
        if e.kind == "fleet" and e.paths and e.legs:
            legs = legs_of(e, plan.timeline)
            if any(lg.frame <= frame <= lg.frame + lg.frames for lg in legs) or \
                    legs[-1].frame + legs[-1].frames <= frame <= motion_end_frame(e, plan.timeline):
                return True
    return False


def check_static_shots(plan: Plan, cfg: dict | None) -> list[str]:
    """Álló témán (sem a téma nem nő, sem a flotta nem mozog) a közeli kép leghosszabb álló
    szakasza legfeljebb STATIC_MAX_S. Csak a témás (`theme`) fejezeteken: a zárókép (csak
    `whole`) a város végeredménye, nem közeli kép."""
    tl, out = plan.timeline, []
    for spec in shot_specs(cfg):
        if not spec.get("theme") or (cap := _caption(tl, spec["year"])) is None or \
                not cap.show:
            continue
        rows = theme_rows(plan, spec["theme"])
        a, b = shot_span(tl, cap)
        run = best = 0
        f = a
        while f <= b:
            if _growing(plan, rows, f) or _fleet_moving(plan, f):
                run = 0
            else:
                run += 1
                best = max(best, run)
            f += 1
        if best / tl.fps > STATIC_MAX_S:
            out.append(f"{cap.title} ({cap.year:g}): {best / tl.fps:.1f} s álló téma a képen "
                       f"(legfeljebb {STATIC_MAX_S:g} s)")
    return out


def segment_rate(tl, seg: tuple[int, int]) -> float:
    a, b = seg[0], min(seg[1], tl.frame_end)
    return (tl.year_at(b) - tl.year_at(a)) / max((b - a + 1) / tl.fps, 1e-9)


def _segment_caption(tl, seg: tuple[int, int]):
    a, b = seg
    caps = [c for c in tl.captions_in_range() if a <= tl.chapter_frame(c.year) <= b + 1]
    return min(caps, key=lambda c: c.year) if caps else None


def check_close_rate(plan: Plan) -> list[str]:
    """A közeli kép (látható fejezettel induló szakasz) évüteme legfeljebb CLOSE_RATE_SHARE-szerese
    a szomszédos nagytotálokénak (rejtett fejezettel induló szakasz).

    k4 (#460): a túra (plan_check.tour_spans: legalább TOUR_MIN_STOPS rejtett, felvétellel bíró
    megálló két látható cím közt) vágással induló megállói a látható fejezet közeli képének
    folytatásai, nem nagytotálok. A fejezet és a megállói egy sorozat: mindegyik szakasza a
    sorozatot körülvevő nagytotálokhoz mérődik (a belső megálló is, Codex k4). A felvétel nélküli
    rejtett fejezet a túra ablakában is nagytotál."""
    from .plan_check import tour_spans

    tl, out = plan.timeline, []
    segs = tl.segments()
    stops = {s["year"] for s in plan.shots}
    tours = tour_spans(tl, stops)
    kinds = []
    for seg in segs:
        cap = _segment_caption(tl, seg)
        if cap is None:
            kinds.append(None)
        elif cap.show:
            kinds.append("close")
        elif cap.year in stops and any(a <= tl.chapter_frame(cap.year) < b for a, b in tours):
            kinds.append("stop")
        else:
            kinds.append("wide")
    for i, seg in enumerate(segs):
        if kinds[i] not in ("close", "stop") or seg[0] > tl.frame_end:
            continue
        # a sorozat: a látható fejezet és az utána álló túra-megállók
        a = i
        while kinds[a] == "stop" and a > 0 and kinds[a - 1] in ("close", "stop"):
            a -= 1
        b = i
        while b + 1 < len(segs) and kinds[b + 1] == "stop":
            b += 1
        rate = segment_rate(tl, seg)
        for j in (a - 1, b + 1):
            if 0 <= j < len(segs) and kinds[j] == "wide" and segs[j][0] <= tl.frame_end:
                wide = segment_rate(tl, segs[j])
                if rate > CLOSE_RATE_SHARE * wide + 1e-9:
                    cap = _segment_caption(tl, seg)
                    name = cap.title or f"{cap.year:g} (a túra megállója)"
                    out.append(f"{_clock(plan, seg[0])} {name}: a közeli kép {rate:.2f} "
                               f"év/s, a szomszédos nagytotál {wide:.2f} év/s (legfeljebb "
                               f"{CLOSE_RATE_SHARE:.0%})")
    return out


def _points(plan: Plan, rows: list) -> list[tuple[float, float, float]]:
    pts = []
    for kind, r in rows:
        if kind == "building":
            z0 = r.get("base_z", 0.0)
            pts += [(x, y, z) for x, y in r["footprint"] for z in (z0, z0 + r["height"])]
        else:
            pts += [tuple(v) for v in r.verts]
    return pts


def check_arrivals(plan: Plan, cfg: dict | None) -> list[str]:
    """Repülve érkező (nem vágásos) fejezetnél a téma közepe a cím elején a kép belső 60%-ában,
    és a lassuló érkezés (a sebesség a repülés csúcsának ARRIVAL_EASE_SHARE része alá esésétől
    a címig) legfeljebb ARRIVAL_EASE_MAX_S."""
    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    for spec in shot_specs(cfg):
        cap = _caption(tl, spec["year"])
        if cap is None or not cap.show or not spec.get("theme") or \
                tl.transition_before(cap.year) == CUT:
            continue
        rows = theme_rows(plan, spec["theme"])
        pts = _points(plan, rows)
        cx, cy, cz = (sum(p[i] for p in pts) / len(pts) for i in range(3))
        title = int(tl.title_window(cap)[0])
        # a pályán kívüli kocka (pl. a film vége után) nem mérhető: kimarad, mint a
        # check_fleet_anchored-ben (k3 review P2-7: a project(None, …) elszállt)
        k = plan.track.get(title)
        q = None if k is None else project(k, (cx, cy, cz), lens_mm=lens, aspect=aspect)
        lo, hi = INNER_60
        if k is not None and (q is None or not (lo <= q[0] <= hi and lo <= q[1] <= hi)):
            where = "a kamera mögött" if q is None else f"({q[0]:.2f}, {q[1]:.2f})"
            out.append(f"{cap.title} ({cap.year:g}): a téma a cím elején {where}, nem a kép "
                       "belső 60%-ában")
        a, _b = _segment_of(tl, title)
        prev = [tl.title_window(c)[1] for c in tl.captions_in_range()
                if c.year < cap.year and c.show and tl.title_window(c)[1] >= a]
        start = int(max([a, *prev]))
        speeds = [(f, apparent_speed(plan.track[f - 1], plan.track[f], tl.fps))
                  for f in range(start + 1, title + 1) if f - 1 in plan.track and f in plan.track]
        if not speeds:
            continue
        peak = max(v for _f, v in speeds)
        fast = [f for f, v in speeds if v >= ARRIVAL_EASE_SHARE * peak]
        ease = (title - max(fast)) / tl.fps if fast else 0.0
        if ease > ARRIVAL_EASE_MAX_S:
            out.append(f"{cap.title} ({cap.year:g}): a fékezés {ease:.1f} s (legfeljebb "
                       f"{ARRIVAL_EASE_MAX_S:g} s): fast_motion.arrive_share, land_s")
    return out


def check_whole_in_frame(plan: Plan, cfg: dict | None) -> list[str]:
    """A `whole` elemei a címablak elején, közepén és végén teljes egészükben a képen."""
    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    m = WHOLE_MARGIN
    for spec in shot_specs(cfg):
        if not spec.get("whole") or (cap := _caption(tl, spec["year"])) is None:
            continue
        a, b = tl.title_window(cap)
        for item in spec["whole"]:
            pts = _points(plan, theme_rows(plan, [item]))
            for f in (a, (a + b) / 2, b - 1):
                if (k := plan.track.get(int(f))) is None:
                    continue  # a pályán kívüli kocka nem mérhető (mint check_fleet_anchored)
                qs = [project(k, p, lens_mm=lens, aspect=aspect) for p in pts]
                if any(q is None or not (m <= q[0] <= 1 - m and m <= q[1] <= 1 - m)
                       for q in qs):
                    xs = [q[0] for q in qs if q]
                    ys = [q[1] for q in qs if q]
                    out.append(f"{cap.title} ({cap.year:g}): a(z) {item} {_clock(plan, f)}-kor "
                               f"kilóg a képből (x {min(xs, default=0):.2f}–"
                               f"{max(xs, default=0):.2f}, y {min(ys, default=0):.2f}–"
                               f"{max(ys, default=0):.2f})")
                    break
    return out


def check_fleet_anchored(plan: Plan) -> list[str]:
    """A flotta a (nem jump) szakasza végétől a kép végéig vagy a következő látható címig a kép
    belső 80%-ában van, és a mozgás vége után legfeljebb FLEET_ANCHOR_PX px/kocka mozdul a képen
    – mindkettő csak ott, ahol a kamera áll (a látszó sebessége STILL_REL alatt): a következő
    fejezet felé induló kamera alól a hajók kiúszhatnak."""
    from .fleet import SHIPS, legs_of, motion_end_frame, ship_pose
    from .plan_check import STILL_REL

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    width, height = layout(plan.meta.get("format")).resolution
    water = plan.meta["water_level"]
    for e in tl.effects:
        if e.kind != "fleet" or not (e.paths and e.legs):
            continue
        legs = legs_of(e, tl)
        moving_until = motion_end_frame(e, tl)
        for n, (leg, spec) in enumerate(zip(legs, e.legs, strict=True)):
            if spec.get("jump"):
                continue
            arrive = leg.frame + leg.frames
            if n + 1 < len(legs) and legs[n + 1].frame <= arrive:
                continue
            seg = _segment_of(tl, min(max(arrive, tl.frame_start), tl.frame_end))
            later = [tl.title_window(c)[0] for c in tl.captions_in_range() if c.show
                     and arrive < tl.title_window(c)[0] <= seg[1]
                     and c.year > spec["year"]]
            stop = min([float(seg[1]), *later])
            # a képen belül a következő fejezetre induló kamera alól kiúszhatnak: csak a
            # szakasz fejezetének címablakáig mérünk (vágásig tartó képnél a kép végéig)
            chapter = _caption(tl, spec["year"])
            if later and chapter is not None:
                stop = min(stop, tl.title_window(chapter)[1])
            if n + 1 < len(legs):
                stop = min(stop, legs[n + 1].frame)
            worst_in, worst_px, f = None, 0.0, max(arrive, float(seg[0]))
            while f <= stop - 1:
                k0, k1 = plan.track.get(int(f)), plan.track.get(int(f) + 1)
                if k0 is None or k1 is None or apparent_speed(k0, k1, tl.fps) > STILL_REL:
                    f += FLEET_STEP
                    continue
                for s in range(SHIPS):
                    x, y, _h = ship_pose(e, tl, s, int(f), legs)
                    q0 = project(k0, (x, y, water), lens_mm=lens, aspect=aspect)
                    lo, hi = INNER_80
                    if (q0 is None or not (lo <= q0[0] <= hi and lo <= q0[1] <= hi)) and \
                            worst_in is None:
                        worst_in = (int(f), s, q0)
                    if f >= moving_until and q0 is not None:
                        x1, y1, _ = ship_pose(e, tl, s, int(f) + 1, legs)
                        q1 = project(k1, (x1, y1, water), lens_mm=lens, aspect=aspect)
                        if q1 is not None:
                            px = math.hypot((q1[0] - q0[0]) * width, (q1[1] - q0[1]) * height)
                            worst_px = max(worst_px, px)
                f += FLEET_STEP
            if worst_in is not None:
                f, s, q = worst_in
                where = "a kamera mögött" if q is None else f"({q[0]:.2f}, {q[1]:.2f})"
                out.append(f"a flotta {s + 1}. hajója {_clock(plan, f)}-kor {where}, nem a kép "
                           "belső 80%-ában")
            if worst_px > FLEET_ANCHOR_PX:
                out.append(f"a horgonyzó flotta {worst_px:.1f} px/kocka mozdul a képen "
                           f"(legfeljebb {FLEET_ANCHOR_PX:g})")
    return out
