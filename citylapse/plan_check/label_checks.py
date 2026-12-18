"""A címkék, címek, a HUD és a feliratok ellenőrzései (#447): évszám és városrész, címkék
megjelenése, villogása, helye és olvasási ideje, címritmus, a címsáv és a felső HUD-sor, a
fotókártyák elrendezése, a szövegek nyelve és olvashatósága.
"""

import bisect
import math
import re
from pathlib import Path
from typing import NamedTuple

from ..blender_contract import layout
from ..camera_plan import is_street_shot, shot_for
from ..config import TITLE_GAP_MAX_S, pc_entries, pc_limit  # noqa: F401 (újraexport)
from ..focus import focus_centre
from ..geo import densify
from ..photos import CARD_MAX_TILT_DEG, PHOTO_BORDER
from ..rail import train_frames, train_head, train_length, train_line
from ..scene import MIN_PHOTO_GAP_S, _card_start_s, crowded_photos, slow_reading
from ..screen_motion import project
from ..timeline import Caption, Timeline
from .core import (
    LABEL_LIFT_M,
    LABEL_SEEN_ALPHA,
    TIKTOK_UI,
    Plan,
    _aspect,
    _clock,
    _effect_point,
    _hud_boxes,
    _inside,
    _intro,
    _label_items,
    _label_motion,
    _label_placement,
    _output,
    _photo_size,
    _vclock,
    video_frame_order,
)
from .measure import record

# --- szöveg ---
EN_WORDS = re.compile(r"\b(THE|OF|AND|TODAY|CHURCH|SITE|ARMY|FROM|ROUTE|WALL)\b")
# tulajdonnév + kor kötőjeles („HABSBURG-KOR”); a melléknév külön („RÓMAI KOR”, „TÖRÖK KOR”)
KOR_COMPOUND = re.compile(r"\b(HABSBURG|ÁRPÁD|ANJOU|HUNYADI|JAGELLÓ|HORTHY|RÁKOSI|KÁDÁR) KOR\b")


def check_reading(plan: Plan) -> list[str]:
    """A feliratok elolvashatók, a fotók nem torlódnak (a prepare_scene figyelmeztetései
    itt hibák)."""
    tl = plan.timeline
    photos = sorted((c.year, _card_start_s(c, tl)) for c in tl.captions if c.photo and c.show)
    return slow_reading(tl) + crowded_photos(
        photos, min_gap=min(MIN_PHOTO_GAP_S, tl.keys[-1][0] / tl.fps / 4))


def check_texts(plan: Plan, language: str = "hu") -> list[str]:
    """Magyar nyelvű film: nincs angol szó a feliratokban, a „… KOR” kötőjeles."""
    if language != "hu":
        return []
    tl, out = plan.timeline, []
    texts = [(f"{c.year} cím", c.title) for c in tl.captions if c.show]
    texts += [(f"{c.year} alcím", c.subtitle.upper()) for c in tl.captions if c.show]
    texts += [(f"címke {lb.text}", lb.text) for lb in tl.labels]
    texts += [(f"címke {lb.text} ténysora", (lb.fact or "").upper()) for lb in tl.labels]
    texts += [(f"éra {e.year}", e.label or "") for e in tl.eras]
    texts += [(f"effekt {e.kind}", e.label or "") for e in tl.effects]
    texts += [("horogsor", plan.meta.get("prologue_tagline", "").upper())]  # TikTok-k2 (#266)
    for where, text in texts:
        if m := EN_WORDS.search(text):
            out.append(f"{where}: angol szó a magyar filmben: {m.group(0)!r} ({text})")
        if m := KOR_COMPOUND.search(text):
            out.append(f"{where}: kötőjel kell: {m.group(0)!r} → "
                       f"{m.group(0).replace(' KOR', '-KOR')!r}")
    return out


# --- az évszám a címek alatt, árva hivatkozások (7. kör, a tulajdonos: „mind”) ---

MAX_YEAR_DRIFT = 3.0  # a cím alatt az évszám legfeljebb ennyivel futhat túl a cím évén


class TitleYears(NamedTuple):
    """A HUD évei egy látható fejezetcím ablakában (title_window, a filmre metszve)."""
    cap: Caption
    start: float  # a címablak első kockája
    lo: float
    hi: float


def title_year_ranges(plan: Plan, include_flow: bool = True) -> list[TitleYears]:
    """A látható fejezetcímek ablakában a HUD legkisebb és legnagyobb éve (review Fowler P2-3: a
    check_year_under_titles és a check_title_year_hold közös mérése, és a mérőeszköz is ezt
    írja ki); `include_flow=False`: a `flow` fejezetek (a cím alatt is megy az idő) nélkül."""
    tl, out = plan.timeline, []
    for cap in tl.captions_in_range():
        if not cap.show or (cap.flow and not include_flow):
            continue
        a, b = tl.title_window(cap)
        years = [tl.year_at(f) for f in range(max(round(a), tl.frame_start),
                                               min(round(b), tl.frame_end + 1))]
        if years:
            out.append(TitleYears(cap, a, min(years), max(years)))
    return out


def check_year_under_titles(plan: Plan, max_drift: float = MAX_YEAR_DRIFT) -> list[str]:
    """Amíg a fejezetcím látszik, a sarokban álló évszám ne fusson el a cím évétől (7. kör:
    „SZENT ANDRÁS FALVA 1146” alatt 1432-ig pörgött). A `lead_s`-es cím előbb jelenik meg,
    mint az éve: az odáig hátralévő évek nem számítanak. A `flow` fejezetek (a tulajdonos
    kérésére megy az idő, #115) kimaradnak – a változat a check_title_year_hold-dal méri őket."""
    out = []
    for r in title_year_ranges(plan, include_flow=False):
        if (drift := r.hi - r.cap.year) > max_drift:
            out.append(f"{_clock(plan, r.start)} {r.cap.title}: a cím alatt az évszám "
                       f"{r.cap.year}-ről {r.cap.year + drift:.0f}-ig fut (legfeljebb "
                       f"+{max_drift:g}; hosszabb dwell_seconds kell)")
    return out


def check_year_dim(plan: Plan) -> list[str]:
    """k21 (konkurencia-k21 P2-2): minden `flow` nélküli tartásban (`dwell_seconds`) legalább
    YEAR_DIM_MIN_S-nyi halvány évszám van, és két halványítás között legalább ennyi telik el
    (nem villog)."""
    from ..timeline import YEAR_DIM_MIN_S

    tl, out = plan.timeline, []
    spans, need = tl.year_dim_spans(), YEAR_DIM_MIN_S * tl.fps
    for cap in tl.captions_in_range():
        if cap.flow or not cap.dwell_seconds:
            continue
        a = tl.frame_at(cap.year)
        b = a + cap.dwell_seconds * tl.fps
        dim = sum(max(0.0, min(b, y) - max(a, x)) for x, y in spans)
        if dim < need:
            out.append(f"{_clock(plan, a)} {cap.title}: a tartásban {dim / tl.fps:.1f} s halvány "
                       f"évszám (legalább {YEAR_DIM_MIN_S:g} s)")
    for (_, b), (c, _) in zip(spans, spans[1:], strict=False):
        if c - b < need:
            out.append(f"{_clock(plan, b)}: a halvány évszám {(c - b) / tl.fps:.1f} s után "
                       f"újra elhalványul (legalább {YEAR_DIM_MIN_S:g} s; villogás)")
    return out


def shown_year_runs(timeline: Timeline) -> list[tuple[int, int, str]]:
    """A HUD-on kijelzett évszám (`hud_state`: egészre vágva) egymást követő azonos szakaszai a
    film kockáin: (első kocka, utolsó utáni kocka, a szám). Codex k12 (P2, label_checks.py:156):
    a tört év meredeksége (year_dim_spans) a nézőnek nem mérce – 0,4 év/s mellett a kijelzett
    szám 2,5 s-onként vált, az 1601 így 5,96 s-ig állt."""
    out: list[list] = []
    for f in range(timeline.frame_start, timeline.last_frame + 1):
        text = str(int(timeline.year_at(f)))
        if out and out[-1][2] == text:
            out[-1][1] = f + 1
        else:
            out.append([f, f + 1, text])
    return [tuple(r) for r in out]


def check_year_stand(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Szfv k12 (#527b, kritika-szekesfehervar-k11 ritmus 4.: az álló évszámok együtt a film 21%-a,
    1601 7 s, 2026 8 s, 1327 és 1843 5–6 s): a kijelzett évszám (`shown_year_runs`, Szfv k13:
    Codex k12 P2) legfeljebb `plan_check.year_stand_max_s`-ig ugyanaz (alapból nem mér). A film
    végének zárókép-megállása (az utolsó kulcsév) kivétel: ott az idő nem futhat a film éve fölé.
    Javítás: `auto_keys.stand_s` (a megállás eleje) és `auto_keys.run_rate` (utána év/s)."""
    if (limit := pc_limit(cfg, "year_stand_max_s")) is None:
        return []
    tl = plan.timeline
    end_text = str(int(tl.keys[-1][1]))
    # Szfv k16 (#543, a k16-os ellentmondás (a)): a tűz alatt az év rendező kérésére áll
    # (timeline.fire_stops_time) – az égési ablakot érintő futás nem hiba
    fires = tl.fire_stand_spans()
    return [f"{_clock(plan, a)}: a kijelzett évszám ({text}) {(b - a) / tl.fps:.1f} s-ig "
            f"ugyanaz (legfeljebb {limit:g} s) – auto_keys.stand_s, auto_keys.run_rate"
            for a, b, text in shown_year_runs(tl)
            if (b - a) / tl.fps > limit + 1e-9 and text != end_text
            and not any(a < fb and fa < b for fa, fb in fires)]


PLACE_INNER = 0.2  # a városrész középpontja a megálló közepén a kép belső 60%-án (margó)


# Szfv k16 (#563, vágási elv T7): a városrész neve (ÓVÁROS, SZIGET, …VÁROS, …TELEP) címkeként
# sem áll a nyitó-/záróképen és a visszatekerésben (#96, #107); a templom- és eseménycímke igen
DISTRICT_LABEL = re.compile(r"(VÁROS|TELEP|SZIGET|NEGYED)\b")
BOOKEND_CLOSING_S = 3.0  # a zárókép: a film utolsó ennyi másodperce (és a záró cím kockái)
BOOKEND_STEP = 3  # a nyitás és a zárás kockái ennyiével


def is_district_label(lb) -> bool:
    """A címke városrésznév-e: a szövege városrész-utótagra végződik (DISTRICT_LABEL), vagy
    fejezet- és záróév nélkül a film végéig áll (a Sydney-s THE ROCKS, NORTH SYDNEY: egy terület
    neve, nem egy esemény)."""
    return bool(DISTRICT_LABEL.search(lb.text)) or (lb.chapters is None and lb.to_year is None)


def check_place_names(plan: Plan) -> list[str]:
    """Szfv k16 (#563, T7; rendező k23, decisions/2026-11-02-hud-csak-allamforma): a HUD-on az
    évszám mellett csak az államforma áll. Hiba, ha a jelenetben HUD-városrész van (a k21-es
    `hud_places`, #215 – a k23-as döntés kivette, a konfig már megtagadja), ha a HUD szövege
    „KORSZAK · HELY” alakú, vagy ha a korszak „MA” (1989-től KÖZTÁRSASÁG)."""
    from ..timeline import PLACE_SEP

    tl, out = plan.timeline, []
    if places := plan.data["timeline"].get("places", []):
        out.append(f"a HUD-on városrész áll ({', '.join(sorted({p['place'] for p in places}))}): "
                   "a HUD csak államformát mutat (rendező, #96, #107) – vedd ki a hud_places-t, "
                   "és futtasd újra a prepare_scene-t")
    for e in tl.eras:
        name = e.label or e.name
        if PLACE_SEP.strip() in name or name.strip().upper() == "MA":
            out.append(f"a(z) {name!r} korszakcímke nem államforma (a HUD csak államformát "
                       "mutat; 1989-től KÖZTÁRSASÁG) – timeline.eras")
    return out


def bookend_frames(plan: Plan) -> dict[str, list[int]]:
    """A nyitó-/záróképek timeline-kockái a kész videó sorrendjében: a nyitás (a mai város és a
    visszatekerés, video_frame_order), és a zárókép (a film utolsó BOOKEND_CLOSING_S
    másodperce, a záró cím kockái és az epilógus)."""
    tl = plan.timeline
    order = video_frame_order(plan)
    n_intro = len(_intro(plan).order)
    film_end = n_intro + tl.frame_end - tl.frame_start + 1
    tail = set(range(max(tl.frame_start, tl.frame_end - round(BOOKEND_CLOSING_S * tl.fps)),
                     tl.frame_end + 1))
    closing = sorted(tail | set(tl.closing_title_frames()) | set(order[film_end:]))
    return {"a nyitásban és a visszatekerésben": order[:n_intro],
            "a záróképen": closing}


def check_bookend_place_labels(plan: Plan) -> list[str]:
    """Szfv k16 (#563, T7; rendező k16-próbarender, #96: „nyitóképernyőn ne legyenek városrészek
    (óváros, szentendrei sziget) kiírva”, #107: „a visszatekerésnél … se előtte, se közbe, se a
    végén”): városrész-címke (is_district_label) a nyitás, a visszatekerés és a zárókép egyik
    kockáján sem látszik (a runtime-mal azonos _label_alpha szerint)."""
    tl, out = plan.timeline, []
    districts = [(i, lb) for i, lb in enumerate(tl.labels) if is_district_label(lb)]
    if not districts:
        return out
    for where, frames in bookend_frames(plan).items():
        for i, lb in districts:
            seen = [f for f in frames[::BOOKEND_STEP]
                    if (a := _label_alpha(plan, i, f)) is not None and a > LABEL_SEEN_ALPHA]
            if seen:
                out.append(f"városrész-címke {lb.text} {where} ({len(seen) * BOOKEND_STEP} "
                           f"kockán, először a(z) {seen[0]}. kockán): "
                           "a címke `from_year`/`to_year`-ját vagy `chapters`-ét "
                           "szűkítsd a filmre")
    return out


CAPTION_PLACE_INNER = PLACE_INNER  # a megnevezett hely a cím alatt a kép belső 60%-án
# a címablak mintái (az ablak arányában): eleje, közepe, vége (review Fowler P3-5, Google P3-3:
# a középső kocka egymagában egy átúszó helyet is elfogadott)
CAPTION_PLACE_SAMPLES = (0.0, 0.5, 1.0)
NO_POSE = "nincs kamerapóz"  # a mintakockán nincs track-kulcs (nem „a kamera mögött”)


def caption_sample_frames(tl: Timeline, a: float, b: float) -> list[int]:
    """A címablak [a, b) mintakockái (CAPTION_PLACE_SAMPLES arányban), a film kockatartományával
    (frame_start..frame_end) metszve: a film első kockája elé nyúló ablak (negatív lead_s) ott nem
    keres kamerapózt (Codex TikTok-k5 re-review P2); tört kezdőnél az ablakon belüli első egész
    kocka. Üres, ha az ablak a filmen kívül esik."""
    first = math.ceil(max(a, tl.frame_start))
    last = math.ceil(min(b, tl.frame_end + 1)) - 1
    if last < first:
        return []
    return sorted({round(first + t * (last - first)) for t in CAPTION_PLACE_SAMPLES})


def caption_place_points(plan: Plan, cfg: dict | None) -> list[tuple[int, str, list]]:
    """(fejezetév, hely, [(mintakocka, vetített pont / None: a kamera mögött / NO_POSE)]) a
    látható fejezetcímekben és -alcímekben megnevezett `plan_check.caption_places` helyekre, a
    címablak CAPTION_PLACE_SAMPLES kockáin. Az egyezés kisbetűs részszöveg (szótő: a
    „Püspökmajor” a „PÜSPÖKMAJORI”-ban is), és csak a listán szereplő helyekre mér (zárt lista;
    wiki: render előtti ellenőrzés)."""
    from ..geo import LocalProjection

    places = pc_entries(cfg, "caption_places")
    if not places or "center" not in (cfg or {}):
        return []
    tl, out = plan.timeline, []
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    for cap in tl.captions_in_range():
        if not cap.show:
            continue
        text = f"{cap.title} {cap.subtitle or ''}".lower()
        frames = caption_sample_frames(tl, *tl.title_window(cap))
        for p in places:
            if p["name"].lower() not in text:
                continue
            x, y = proj.to_xy(p["lat"], p["lon"])
            point = (x, y, plan.grid.sample(x, y))
            samples = []
            for f in frames:
                key = plan.track.get(f)
                samples.append((f, NO_POSE if key is None else
                                project(key, point, lens_mm=lens, aspect=aspect)))
            out.append((cap.year, p["name"], samples))
    return out


def check_caption_places(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k5 (#307, a tulajdonos: „ha csak a püspökmajort mutatod, ne legyen kiírva, hogy
    rózsakert”): a fejezetcímben vagy az alcímben megnevezett hely (`plan_check.caption_places`)
    a címablak elején, közepén és végén is a kép belső 60%-ára vetül – a felirat nem nevez meg
    olyat, ami nem látszik. A hiányzó kamerapóz külön hiba."""
    out = []
    for year, name, samples in caption_place_points(plan, cfg):
        for f, q in samples:
            if q == NO_POSE:
                out.append(f"{year} „{name}”: {_clock(plan, f)} – a címablak mintakockáján "
                           f"{NO_POSE} (a terv hiányos)")
            elif not _inside(q, CAPTION_PLACE_INNER):
                where = "a kamera mögött" if q is None else f"({q[0]:.2f}, {q[1]:.2f})"
                out.append(f"{year} „{name}”: a felirat megnevezi, de {_clock(plan, f)} {where} "
                           f"– nem a kép belső 60%-án")
    return out


def _label_alpha(plan: Plan, i: int, f: int) -> float | None:
    """Az `i`. címke végső átlátszósága a kockán, ahogy a runtime rajzolja (labels.place_labels,
    label_fade, a kamera nyugalma, a felirat nélküli zárás, a fotó és a prológuscím takarása);
    None: a kockának nincs kamerapózosa."""
    placement = _label_placement(plan, i, f)
    return None if placement is None else placement[0]


def _label_frames(tl, lb) -> list[int]:
    """A címke fejezetének, illetve éveinek (a prológusban is az év szerint) kockái, hármasával."""
    if lb.chapters:
        caps = {cap.year: cap for cap in tl.captions}
        return [f for y in lb.chapters if (cap := caps.get(y)) is not None
                for f in range(*(round(v) for v in tl.caption_window(cap)), 3)]
    if lb.from_year is None or lb.to_year is None:
        return []
    frames = list(range(round(tl.frame_at(lb.from_year)), round(tl.frame_at(lb.to_year)), 3))
    if lb.prologue_s is None:  # a prológusban is az év szerint (12. kör, issue #17)
        frames += [f for f in tl.prologue_render_frames()[::3]
                   if lb.from_year <= tl.year_at(f) <= lb.to_year]
    return frames


def check_labels_show(plan: Plan) -> list[str]:
    """Minden fejezethez vagy évekhez (from_year–to_year; 9. kör: a templomok) kötött címke
    meg is jelenik a fejezete, illetve az évei alatt (a runtime-mal azonos _label_alpha szerint),
    amikor a kamera áll. A `prologue_s` címke (k15, #71) a nyitás ablakának minden kockáján
    látszik – a hiányzó pályakocka is hiány (Google k15 #9) –, és a filmbeli éveiben is."""
    from ..timeline import LABEL_OUT_S

    tl, out = plan.timeline, []
    for i, lb in enumerate(tl.labels):
        if lb.prologue_s is not None:
            window = range(tl.frame_end + 1,
                           tl.frame_end + 1 + round((lb.prologue_s - LABEL_OUT_S) * tl.fps))
            gaps = [f for f in window if (a := _label_alpha(plan, i, f)) is None
                    or a <= LABEL_SEEN_ALPHA]
            if gaps:
                out.append(f"címke {lb.text}: a nyitásban (prologue_s {lb.prologue_s:g} s) "
                           f"{len(gaps)} kockán nem látszik (először a(z) {gaps[0]}. kockán)")
        frames = _label_frames(tl, lb)
        if frames and not any((a := _label_alpha(plan, i, f)) is not None
                              and a > LABEL_SEEN_ALPHA for f in frames):
            when = (f"a fejezete ({lb.chapters})" if lb.chapters
                    else f"az évei ({lb.from_year:.0f}–{lb.to_year:.0f})")
            out.append(f"címke {lb.text}: {when} alatt egyszer sem jelenik "
                       f"meg (a képen kívül, a HUD-on/címen, vagy egy másik takarja)")
    return out


LABEL_SUBJECT_COVER_MAX = 0.10  # a falu-fejezet címkéje a látható kunyhók legfeljebb ennyit takarja


LABEL_SAMPLE_STEP = 6  # a címke-takarás mérése ennyi kockánként (Fowler k24 #8)


def _label_cover(plan: Plan, i: int, frames, points_at) -> tuple[float, int]:
    """A(z) `i`. címke dobozába (labels.label_box, a runtime helyén) eső vetített pontok
    legnagyobb aránya a `frames` kockáin, és a kocka. `points_at(f)`: az ekkor mért 3D pontok.
    Csak a látható címke takar (Codex k16 #5); a kamera mögötti pontok kimaradnak (Codex k16 #2).
    A falu és a fejezet épületeinek takarás-ellenőrzése közös ciklusa (Fowler k24 #8)."""
    from .. import blender_contract as c
    from ..labels import label_box, project

    tl, lay = plan.timeline, layout(plan.meta.get("format"))
    lens, lb = plan.meta["camera"]["lens_mm"], plan.timeline.labels[i]
    worst = (0.0, frames[0] if frames else tl.frame_start)
    for f in frames:
        k, pl = plan.track.get(f), _label_placement(plan, i, f)
        if k is None or pl is None or pl[1] is None or pl[0] <= LABEL_SEEN_ALPHA:
            continue
        pts = [q for t in points_at(f) if (q := project(t, cam=k.location, target=k.target,
                                                         lens_mm=lens,
                                                         overlay_lens_mm=c.OVERLAY_LENS_MM))]
        if not pts:
            continue
        x0, y0, x1, y1 = label_box(*pl[1], lb.lines, lay.label_size)
        share = sum(1 for x, y in pts if x0 <= x <= x1 and y0 <= y <= y1) / len(pts)
        worst = max(worst, (share, f))
    return worst


def check_label_clear_of_village(plan: Plan) -> list[str]:
    """A falu fejezetének címkéje nem takarja el a falut (k16, #85, kritika-k15 P2-2: 1146-ban a
    SZENT ANDRÁS-TEMPLOM címkedoboza a 8 kunyhóból 4-et eltakart): a fejezetcím alatt a már
    kinőtt házak (roman.village_rise) képpontjainak legfeljebb LABEL_SUBJECT_COVER_MAX része
    esik a címke dobozába (_label_cover)."""
    from ..geo import centroid
    from ..roman import village_houses

    tl, out = plan.timeline, []
    caps = {cap.year: cap for cap in tl.captions}
    water = plan.meta["water_level"]
    for e in tl.effects:
        if e.kind != "village" or (cap := caps.get(e.year)) is None:
            continue
        # a Blenderrel azonos ütemezés (Codex k17 #1; Fowler k20-3 #11: roman.village_houses)
        vh = village_houses(e, tl, plan.grid.sample, water)
        done = [h.rise[1] for h in vh]
        houses = [(*centroid(h.block.line), plan.grid.sample(*centroid(h.block.line))) for h in vh]

        def seen(f, houses=houses, done=done):
            return [h for h, d in zip(houses, done, strict=True) if d <= f]

        a, b = (round(v) for v in tl.caption_window(cap))
        worst = (0.0, a, "")
        for i, lb in enumerate(tl.labels):
            if lb.chapters and e.year in lb.chapters:
                share, f = _label_cover(plan, i, range(a, b, LABEL_SAMPLE_STEP), seen)
                worst = max(worst, (share, f, lb.text))
        if worst[0] > LABEL_SUBJECT_COVER_MAX:
            out.append(f"{_clock(plan, worst[1])}: a(z) {worst[2]} címke a falu kinőtt házainak "
                       f"{worst[0]:.0%}-át takarja (legfeljebb {LABEL_SUBJECT_COVER_MAX:.0%}; "
                       f"a címke lift_m-je)")
    return out


LABEL_CHAPTER_COVER_MAX = 0.20  # a fejezetcímke a fejezet épületeinek legfeljebb ennyit takar
LABEL_CHAPTER_NEAR_M = 300.0  # a címkétől ennyin belüli épület a fejezet témája


def check_label_clear_of_chapter_buildings(plan: Plan) -> list[str]:
    """A fejezethez kötött címke nem ül a fejezet épületein (k24, #256, kritika-k23 P3-6: a
    RÓZSAKERT-címke a kinövő blokksor felső felét takarta; a k22 P2-3 óta a PÜSPÖKMAJOR-é
    40 m-rel feljebb áll): a fejezetcím alatt a címkétől LABEL_CHAPTER_NEAR_M-en belül a fejezet
    éveiben elkészülő épületek tetőpontjainak (style.massing, templomnál a toronnyal) legfeljebb
    LABEL_CHAPTER_COVER_MAX része esik a látható címke dobozába (_label_cover). A falu fejezetét
    a check_label_clear_of_village méri."""
    from ..geo import centroid
    from ..style import massing

    tl, out = plan.timeline, []
    caps = {cap.year: cap for cap in tl.captions}
    villages = {e.year for e in tl.effects if e.kind == "village"}
    for i, lb in enumerate(tl.labels):
        for year in lb.chapters or ():
            if (cap := caps.get(year)) is None or year in villages:
                continue
            a, b = (round(v) for v in tl.caption_window(cap))
            y0, y1 = tl.year_at(a), tl.year_at(b)
            tops = []
            for r in plan.buildings:
                x, y = centroid(r["footprint"])
                if y0 <= r["year"] <= y1 and math.dist((x, y), (lb.x, lb.y)) <= \
                        LABEL_CHAPTER_NEAR_M:
                    tops.append((x, y, r["base_z"] + massing(r)[0]))
            if not tops:
                continue
            share, f = _label_cover(plan, i, range(a, b, LABEL_SAMPLE_STEP),
                                    lambda _f, tops=tops: tops)
            if share > LABEL_CHAPTER_COVER_MAX:
                out.append(f"{_clock(plan, f)}: a(z) {lb.text} címke a(z) {year}-es "
                           f"fejezet épületeinek {share:.0%}-át takarja (legfeljebb "
                           f"{LABEL_CHAPTER_COVER_MAX:.0%}; a címke lift_m-je)")
    return out


VILLAGE_LABEL_TOP_TOL_M = 1.0  # a tű talppontja legfeljebb ennyivel a torony csúcsa alatt


def check_village_label(plan: Plan) -> list[str]:
    """A falu templomcímkéje úgy áll, mint a többi templomé (k24, #245, a tulajdonos: „csak
    kinövés után jelenjen meg a táblája, és az épület mögött legyen, mint a többi templomnál”):
    a falu templomcímkéje (roman.village_label, `anchor: "village"`; Fowler k24 #6: eddig a
    60 m-es távolság döntött, a scene a horgonyt nézte) a templom (hajó és torony) kinövése előtt
    nem látszik, a tű talppontja a torony alaprajzán belül áll (geo.point_in_ring, nem a gyártó
    centroid-képlete), és legfeljebb VILLAGE_LABEL_TOP_TOL_M-rel a sisak csúcsa alatt
    (roman.belfry_top – a Blender ültetése; a gyártó, scene.anchor_village_labels is ezt
    hívja). A konfigban `anchor: "village"` nélküli, a falu fejezetéhez kötött és a templom
    közelében álló címke is piros: annak a horgonya hiányzik."""
    from ..geo import point_in_ring
    from ..roman import belfry_top, block_corners, church_and_belfry, village_houses, village_label

    tl, out = plan.timeline, []
    water, k = plan.meta["water_level"], plan.meta.get("vertical_exaggeration", 1.0)
    for e in tl.effects:
        if e.kind != "village":
            continue
        _x, _y, top, done = belfry_top(e, tl, plan.grid, water, k)
        belfry = church_and_belfry(village_houses(e, tl, plan.grid.sample, water))[1]
        ring = block_corners(belfry.block.line, belfry.block.width)
        for i, lb in enumerate(tl.labels):
            if not lb.chapters or e.year not in lb.chapters:
                continue
            if not village_label(lb, e):
                if math.dist((lb.x, lb.y), (e.x, e.y)) <= VILLAGE_LABEL_NEAR_M:
                    out.append(f"címke {lb.text}: a falu temploma mellett áll, de nem a tornyára "
                               f"horgonyzott (anchor: village kell)")
                continue
            frames = [f for cap in tl.captions if cap.year in lb.chapters
                      for f in range(math.floor(tl.caption_window(cap)[0]), math.ceil(done))]
            if frames and any(tl.label_visibility(frames)[i]):
                out.append(f"címke {lb.text}: a templom kinövése előtt ({_clock(plan, done)}) "
                           f"már látszik (anchor: village)")
            if not point_in_ring((lb.x, lb.y), ring) \
                    or plan.grid.sample(lb.x, lb.y) + lb.base_m < top - VILLAGE_LABEL_TOP_TOL_M:
                out.append(f"címke {lb.text}: a tűje nem a torony csúcsából indul "
                           f"(anchor: village)")
    return out


VILLAGE_LABEL_NEAR_M = 60.0  # a falu fejezetének ennyin belüli címkéje a templom mellett áll


LABEL_BLINK_S = 1.0  # ennyin belül be → ki → be: villog (a tűje a tetőn)
LABEL_BLINK_STEP = 2


def _label_alphas(plan: Plan, frames, final: bool = False
                  ) -> dict[int, list[tuple[int, float]]]:
    """Címkénként (sorszám) a (kocka, átlátszóság) sor a futásidejű place_labels szerint;
    `final`: a runtime végső átlátszósága (labels.label_fade: a fotó és a prológuscím
    takarása, mint a _label_alpha; Fowler k21-1 #3: a két mérés eltért)."""
    from .. import blender_contract as c
    from ..labels import label_fade, label_scale, place_labels, title_box
    from ..photos import photo_cover

    lay = layout(plan.meta.get("format"))
    lens, out = plan.meta["camera"]["lens_mm"], {}
    motion = _label_motion(plan)
    for f in frames:
        if (k := plan.track.get(f)) is None:
            continue
        calm = {j: label_scale(w[f], f, clear_frame=plan.timeline.closing_clear_frame(),
                               clear_fade=c.LABEL_CLEAR_FADE, frame_end=plan.timeline.frame_end)
                for j, w in motion.items()}
        items = _label_items(plan, f, LABEL_LIFT_M)
        placed = place_labels(
            items, cam=k.location, target=k.target, lens_mm=lens,
            overlay_lens_mm=c.OVERLAY_LENS_MM, ref_distance=c.LABEL_REF_DISTANCE,
            near=c.LABEL_NEAR, fade=c.LABEL_FADE, size=lay.label_size, safe=lay.safe,
            caption_left=lay.aligns.get("caption") == "LEFT",
            caption_top=lay.caption[0][1] > 0, max_labels=c.MAX_LABELS, alpha_scale=calm)
        for i, *_r in items:
            alpha = placed[i][0] if i in placed else 0.0
            if final and i in placed:
                alpha = label_fade(alpha, cover=photo_cover(plan.timeline, f),
                                   title_w=plan.timeline.title_weight(f),
                                   top=placed[i][1], box=title_box(lay),
                                   text=plan.timeline.labels[i].text, size=lay.label_size)
            out.setdefault(i, []).append((f, alpha))
    return out


def check_label_blink(plan: Plan) -> list[str]:
    """A címke nem villog (11. kör, a tulajdonos: „villogott az egyik templom teteje, miközben
    nőtt”, issue #3 – a k10-ben a Blagovesztyenszka címkéjének fehér tűje a tetőn ki-be úszott):
    LABEL_BLINK_S-en belül nincs be (≥ 0,6) → ki (≤ 0,2) → be."""
    tl, out = plan.timeline, []
    window = round(LABEL_BLINK_S * tl.fps)
    alphas = _label_alphas(plan, range(tl.frame_start, tl.frame_end + 1, LABEL_BLINK_STEP))
    for i, seq in alphas.items():
        on = [f for f, a in seq if a >= 0.6]
        off = [f for f, a in seq if a <= 0.2]
        for f0 in on:  # felezéses keresés (review k12: négyzetes volt)
            j = bisect.bisect_right(off, f0)
            gone = off[j] if j < len(off) and off[j] <= f0 + window else None
            k = bisect.bisect_right(on, gone) if gone is not None else len(on)
            if gone is not None and k < len(on) and on[k] <= f0 + window:
                out.append(f"címke {tl.labels[i].text}: {_clock(plan, f0)}-tól "
                           f"{LABEL_BLINK_S:.0f} s-on belül eltűnik és visszajön (villog)")
                break
    return out


# Szfv k16 (#559: a k14-es próbarenderen a CISZTERCI TEMPLOM címkéje a to_year-jénél (1754) egy
# kocka alatt tűnt el, a check_render „villanás / fényességugrás 117,92 s”-ként jelezte): a címke
# az éve vagy a fejezetablaka határán – a vágás áttűnésén (Timeline.cut_zones) kívül – a látható
# oldalon legfeljebb LABEL_EDGE_MAX átlátszósággal áll (a LABEL_FADE_S-es áttűnés első kockája
# 0,1); a javítás a timeline.label_edge_fade (labels.motion_weights `fade_hidden`)
LABEL_EDGE_MAX = 0.35


def label_edges(plan: Plan) -> list[tuple[int, int, int]]:
    """A címkék láthatóságának (Timeline.label_visibility: év, fejezetablak) határai a vágások
    áttűnésén kívül: (címke sorszáma, a látható oldali kocka, a rejtett oldali kocka)."""
    tl = plan.timeline
    frames = list(range(tl.frame_start, tl.frame_end + 1))
    zones = tl.cut_zones()
    out = []
    for i, vis in enumerate(tl.label_visibility(frames)):
        for k in range(1, len(vis)):
            if vis[k] == vis[k - 1]:
                continue
            seen, gone = (frames[k - 1], frames[k]) if vis[k - 1] else (frames[k], frames[k - 1])
            if not any(a <= f < b for a, b in zones for f in (seen, gone)):
                out.append((i, seen, gone))
    return out


def check_label_edge(plan: Plan) -> list[str]:
    """Szfv k16 (#559): a címke az éve, fejezetablaka határán nem pattan el és nem pattan be – a
    határ melletti látható kockán a végső átlátszósága legfeljebb LABEL_EDGE_MAX. Mérés:
    `label_edge`."""
    tl, out = plan.timeline, []
    edges = label_edges(plan)
    alphas = _label_alphas(plan, sorted({f for _i, f, _g in edges}), final=True)
    worst = (0.0, None, None)
    for i, f, gone in edges:
        a = dict(alphas.get(i, [])).get(f, 0.0)
        worst = max(worst, (a, f, i), key=lambda w: w[0])
        if a > LABEL_EDGE_MAX:
            how = "eltűnik" if gone > f else "megjelenik"
            out.append(f"{_clock(plan, f)}: a(z) {tl.labels[i].text} címke egy kocka alatt {how} "
                       f"(a határ melletti kockán {a:.2f}, legfeljebb {LABEL_EDGE_MAX:g}; az éve "
                       "vagy a fejezetablaka határán) – timeline.label_edge_fade: true "
                       "(LABEL_FADE_S-es áttűnés a határon)")
    record("label_edge", edges=len(edges), alpha=round(worst[0], 3), frame=worst[1],
           label=None if worst[2] is None else tl.labels[worst[2]].text, limit=LABEL_EDGE_MAX)
    return out


STILL_YEAR_S = 2.5  # cím (és címke) nélkül egy év legfeljebb ennyi ideig tart …
STILL_RUN_YEARS, STILL_RUN_S = 3, 10.0  # … és ennyi egymás utáni ilyen év együtt legfeljebb ennyi


STILL_STEP = 3  # ennyi kockánként mérve


def _uncovered_seconds(plan: Plan) -> dict[int, tuple[float, float]]:
    """Évenként (az év hossza, ebből a fedetlen idő, s): fedett az a kocka, amelyen látható
    fejezetcím fut, vagy egy évhez kötött címke látszik (a runtime-mal azonos átlátszósággal;
    Codex k20-3 #7: az évet egy cím egyetlen kockája, vagy egy képen kívüli címke is fedte)."""
    tl = plan.timeline
    # a cím látszásának ablaka (`lead_s`-sel korábban, Codex k21-1 #4), nem a fejezeté
    wins = [tl.title_window(c) for c in tl.captions if c.show]
    first, last = math.ceil(tl.year_at(tl.frame_start)), math.floor(tl.year_at(tl.frame_end))
    years = {y: (round(tl.frame_at(y)), round(tl.frame_at(y + 1))) for y in range(first, last)}
    bare = {y: [f for f in range(a, b, STILL_STEP)
                if not any(w0 <= f < w1 for w0, w1 in wins)] for y, (a, b) in years.items()}
    # minden fedetlen kockán (Fowler k21-1 #2: a rövidebb évek a 3 éves összegbe fedetlenül
    # számítottak), a runtime végső átlátszóságával
    need = sorted({f for fs in bare.values() for f in fs})
    year_labels = {i for i, lb in enumerate(tl.labels) if not lb.chapters
                   and lb.from_year is not None and lb.to_year is not None}
    seen = {f for i, seq in _label_alphas(plan, need, final=True).items() if i in year_labels
            for f, alpha in seq if alpha > LABEL_SEEN_ALPHA}
    return {y: ((b - a) / tl.fps, sum(1 for f in bare[y] if f not in seen) * STILL_STEP / tl.fps)
            for y, (a, b) in years.items()}


def check_still_years(plan: Plan) -> list[str]:
    """Cím nélkül nem áll az idő (kritika-k20 P1-2, #179: 1968–1980 46 s, benne 1971–1973 és
    1976–1977 együtt 20 s cím nélkül, a film leglassabb szakasza): egy év fedetlen ideje (sem
    fejezetcím, sem látható évhez kötött címke) legfeljebb STILL_YEAR_S, és STILL_RUN_YEARS
    egymás utáni év fedetlen ideje együtt legfeljebb STILL_RUN_S."""
    tl, out = plan.timeline, []
    seconds = _uncovered_seconds(plan)
    for y, (_total, bare) in seconds.items():
        if bare > STILL_YEAR_S:
            out.append(f"{_clock(plan, round(tl.frame_at(y)))}: {y} cím nélkül {bare:.1f} s-ig "
                       f"tart (legfeljebb {STILL_YEAR_S:g} s)")
    # STILL_RUN_YEARS egymás utáni év csúszó ablaka; az egymást átfedő hibás ablakok egy
    # jelzés (Fowler k20-3 #4)
    ys = sorted(seconds)
    bad = [(ys[i], ys[i + STILL_RUN_YEARS - 1], tot) for i in range(len(ys) - STILL_RUN_YEARS + 1)
           if ys[i + STILL_RUN_YEARS - 1] - ys[i] == STILL_RUN_YEARS - 1
           and (tot := sum(seconds[y][1] for y in ys[i:i + STILL_RUN_YEARS])) > STILL_RUN_S]
    merged: list[list[float]] = []
    for y0, y1, tot in bad:
        if merged and y0 <= merged[-1][1]:
            merged[-1][1], merged[-1][2] = y1, max(merged[-1][2], tot)
        else:
            merged.append([y0, y1, tot])
    out += [f"{y0}–{y1}: {STILL_RUN_YEARS} egymás utáni év cím nélkül {tot:.1f} s (legfeljebb "
            f"{STILL_RUN_S:g} s)" for y0, y1, tot in merged]
    return out


# két látható fejezetcím között legfeljebb TITLE_GAP_MAX_S (config.py; a változat
# `plan_check.title_gap_max_s`-e lazíthat, Szfv k16 #555)
# … és az utolsó cím után a film végéig (k24, #254, kritika-k23 P3-3: a mobilgát után 22,4 s)
# TITLE_TAIL_MAX_S (az utolsó cím utáni rész határa, k24 #254) a config.py-ban (review F5)


def check_title_gaps(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A címritmus (konkurencia-k22 1.: a referenciában ~10 s-onként jön felirat, a leghosszabb
    szünet ~16 s; nálunk a k21-es filmen a mobilgát után 27,4 s): két látható fejezetcím között
    legfeljebb TITLE_GAP_MAX_S; kivétel a rés, amelyben rejtett, felvétellel bíró megálló van
    (a templomtúra megállói), vagy megállás nélküli templompálya (k29, `shot.path`). Az utolsó
    cím után a film végéig legfeljebb TITLE_TAIL_MAX_S (k24,
    #254); a változat `plan_check.title_tail_max_s`-e szigoríthat (TikTok-k2, #271, kritika-
    tiktok-k1 P2-4: a rövid film utolsó harmadában 19 s cím nélkül – a TikTokon 15 s)."""
    tl, out = plan.timeline, []
    tail_max = pc_limit(cfg, "title_tail_max_s")
    gap_max = pc_limit(cfg, "title_gap_max_s")
    stops = {s["year"] for s in plan.shots}
    caps = sorted(tl.captions_in_range(), key=lambda c: c.year)
    shown = [c for c in caps if c.show]
    # k29 (#344): a megállás nélküli templompálya (shot.path nézési ablakokkal) ugyanaz a
    # templomtúra, mint a rejtett megállók – a résben a templomok sorra kinőnek
    # – a rés a pálya végétől számít (Codex k29-6: egy rövid pálya után a cím nélküli út is mérendő)
    tours = {s["year"]: tl.frame_at(s["path"]["knots"][-1]["year"]) for s in plan.shots
             if (s.get("path") or {}).get("looks")}
    for a, b in zip(shown, shown[1:], strict=False):
        if any(not c.show and c.year in stops and a.year < c.year < b.year for c in caps):
            continue
        since = max([tl.title_window(a)[1]] + [f for y, f in tours.items() if a.year <= y < b.year])
        gap = (tl.title_window(b)[0] - since) / tl.fps
        if gap > gap_max:
            out.append(f"{_clock(plan, round(tl.title_window(a)[1]))}: {a.year} és {b.year} között "
                       f"{gap:.1f} s cím nélkül (legfeljebb {gap_max:g} s)")
    # a záró középső cím is szöveg: a cím nélküli vég ott ér véget, ahol az beúszik
    # (title_alpha > 0; review F10: a runtime feltételéből, nem a képlet másolatából)
    from ..blender_contract import title_alpha

    last = round(tl.title_window(shown[-1])[1]) if shown else tl.frame_end
    end = next((f for f in range(last, tl.frame_end + 1)
                if title_alpha(tl.title_weight(f)) > 0), tl.frame_end)
    if shown and (tail := (end - tl.title_window(shown[-1])[1]) / tl.fps) > tail_max:
        out.append(f"{_clock(plan, round(tl.title_window(shown[-1])[1]))}: a(z) "
                   f"{shown[-1].year}-es cím után a film végéig {tail:.1f} s (legfeljebb "
                   f"{tail_max:g} s)")
    return out


ERA_READ_S = 2.5  # a HUD korszakcímkéje legalább ennyi ideig (k24, #260, kritika-k23 P3-5: a
# FORRADALMAK és a KOALÍCIÓS ÉVEK 1,2–1,4 s-ig villant fel, olvashatatlanul)


def era_label_spans(tl) -> list[tuple[str, int, int]]:
    """A HUD korszakcímkéjének szakaszai a filmen: (címke, első kocka, utolsó utáni kocka). Az
    azonos címkéjű egymást követő korszakok (FORRADALMAK 1918 és 1919) egy szakasz."""
    spans: list[tuple[str, int, int]] = []
    for f in range(tl.frame_start, tl.frame_end + 1):
        era = tl.era_at(tl.year_at(f))
        name = (era.label or era.name) if era else ""
        if spans and spans[-1][0] == name:
            spans[-1] = (name, spans[-1][1], f + 1)
        else:
            spans.append((name, f, f + 1))
    return [s for s in spans if s[0]]


def check_era_read_time(plan: Plan) -> list[str]:
    """Minden korszakcímke legalább ERA_READ_S-ig áll a HUD-on (k24, #260): a rövid korszakban
    az idő lassul (`auto_keys` `key_years` + `min_frames`), a korszak nem marad ki, és évszámláló
    sincs."""
    tl = plan.timeline
    return [f"{_clock(plan, a)}: a(z) „{name}” korszakcímke {(b - a) / tl.fps:.1f} s-ig látszik "
            f"(legalább {ERA_READ_S:g} s)"
            for name, a, b in era_label_spans(tl) if (b - a) / tl.fps < ERA_READ_S - 1e-9]


LABEL_READ_S = 2.5  # az évhez kötött címke legalább ennyi ideig teljes fedéssel álljon …
LABEL_READ_ALPHA = 0.9  # … (ennél nem átlátszóbban)
LABEL_READ_STEP = 2


def check_label_read_time(plan: Plan) -> list[str]:
    """Az évhez kötött (from_year–to_year) címke a filmben legalább LABEL_READ_S-ig
    egyfolytában teljes fedéssel látszik (kritika-k20 P2-5, #182: a Szent János-címke a kinövés
    végén, a fejezetcím kiúszása után kb. 1 s-ig állt, el sem lehetett olvasni)."""
    from ..timeline import LABEL_OUT_S

    tl, out = plan.timeline, []
    for i, lb in enumerate(tl.labels):
        if lb.chapters or lb.from_year is None or lb.to_year is None:
            continue
        # a `to_year` után a címke még LABEL_OUT_S-ig úszik ki: ennyivel tovább mérjük
        a = round(tl.frame_at(lb.from_year))
        b = round(tl.frame_at(lb.to_year) + LABEL_OUT_S * tl.fps)
        best = run = 0
        # a végső átlátszóság, a fotó és a cím takarásával (Codex k20-3 #6), egyszerre mérve
        seq = _label_alphas(plan, range(a, min(b, tl.frame_end) + 1, LABEL_READ_STEP),
                            final=True).get(i, [])
        for _f, alpha in seq:
            run = run + 1 if alpha >= LABEL_READ_ALPHA else 0
            best = max(best, run)
        if (shown := best * LABEL_READ_STEP / tl.fps) < LABEL_READ_S:
            out.append(f"címke {lb.text}: {_clock(plan, a)}-tól legfeljebb {shown:.1f} s-ig "
                       f"látszik teljesen (legalább {LABEL_READ_S:g} s)")
    return out


LABEL_SHOWN_ALPHA = 0.1  # Szfv k12 (#526b): ettől számít a címke a képen lévőnek


def label_shown_spans(plan: Plan) -> list[tuple[str, int, float]]:
    """Szfv k12 (#526b): minden címke (az évhez és a fejezethez kötött is) leghosszabb
    egyfolytában látszó szakasza a filmen (LABEL_SHOWN_ALPHA fölött, a végső átlátszósággal):
    (szöveg, első kocka, másodperc)."""
    tl = plan.timeline
    alphas = _label_alphas(plan, range(tl.frame_start, tl.frame_end + 1, LABEL_READ_STEP),
                           final=True)
    out = []
    for i, lb in enumerate(tl.labels):
        best = run = 0
        start = best_at = tl.frame_start
        for f, alpha in alphas.get(i, []):
            if alpha >= LABEL_SHOWN_ALPHA:
                start = f if run == 0 else start
                run += 1
                if run > best:
                    best, best_at = run, start
            else:
                run = 0
        if best:
            out.append((lb.text, best_at, best * LABEL_READ_STEP / tl.fps))
    return out


def check_label_max_time(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Szfv k12 (#526b, kritika-szekesfehervar-k11 HUD 5.: a címkék 2–7 s-ig, a PALOTAVÁROS 20 s-ig
    állt – következetlen): egy címke sem látszik `plan_check.label_max_s`-nél (alapból nem mér)
    tovább egyfolytában. Javítás: a címke `to_year`-e."""
    if (limit := pc_limit(cfg, "label_max_s")) is None:
        return []
    return [f"címke {text}: {_clock(plan, f)}-tól {s:.1f} s-ig látszik (legfeljebb {limit:g} s) "
            "– a címke to_year-e" for text, f, s in label_shown_spans(plan) if s > limit + 1e-9]


def tiktok_ui_overlap(box: tuple[float, float, float, float]) -> bool:
    """A doboz (x0, y0, x1, y1; az 1 m-es feliratsíkon, a kép közepe 0,0, y felfelé) kilóg-e a
    TikTok biztonsági zónájából: x 120–960, y 240–1260 px, y 840 px alatt x legfeljebb 900 px.

    A helyszíncímkék sávja ennek durvább, szimmetrikus leírása: a `layout("vertical").safe[0]`
    a `right_low`-ból (x 900 px) számolt ±x-határ (review #9; a runtime egy határt olvas), ezért
    a címkék a bal oldalon x 180 px-ig érnek, nem 120-ig."""
    x0, y0, x1, y1 = box
    ui = TIKTOK_UI
    return (x0 < -ui["right"] or x1 > ui["right"] or y0 < ui["bottom"] or y1 > ui["top"]
            or (y0 < ui["low"] and x1 > ui["right_low"]))


# a fejezetcím karakterenkénti szélessége a betűmérethez mérve, szóközzel együtt (TikTok-k1,
# 2026-11-03, Blender-állóképen mérve: az „ELÉRI A VÁROST A FRONT” 0,040-es méretben 524 px a
# 1080 px-es képen, karakterenként 0,32 – a LABEL_EM_W 0,52-je a címkék verzáljáé, a címre 112–968
# px-es dobozt becsült a valódi 278–802 helyett); 0,36: a mért érték és 12% ráhagyás. Csak a
# függőleges elrendezésre mérve (TikTok-k1 review #1): a fekvő (YouTube) változat a régi
# LABEL_EM_W-vel számol, hogy a közös kód ne lazítsa csendben a hosszú változat ellenőrzését
CAPTION_EM_W = 0.36


def caption_em_w(lay) -> float:
    """A fejezetcím és az alcím karakterenkénti szélessége az elrendezésben: függőlegesen a
    mért CAPTION_EM_W, fekvőben (YouTube) a LABEL_EM_W."""
    from ..labels import LABEL_EM_W

    return CAPTION_EM_W if lay.resolution[0] < lay.resolution[1] else LABEL_EM_W


# TikTok-k2 (#275, kritika-tiktok-k1 P3-4): a függőleges kép film-szövegeinek betűmérete (az 1 m-es
# síkon) legalább ennyi, a képmagasság kb. 2,3%-a – a 0,0175-ös korszakcímke a 1080×1920-as képen
# kb. 18 px-es nagybetű volt, telefonon alig olvasható. A városnév (bal fent) márkajel, a nyitásban
# nagyban is látszik: nem tartozik ide
MIN_VERTICAL_TEXT = 0.024
VERTICAL_TEXTS = ("caption", "subtitle", "year", "era", "population")
# TikTok-k3 (#293, kritika-tiktok-k2 P3-6: a 0,026-os alcím kisbetűje a 1080p-s képen kb. 18 px,
# a korszakcímke nagybetűje 27 px): a kisbetűs (vegyes) szövegnél a kisbetű magassága (a betűméret
# kb. X_HEIGHT része) érje el a MIN_VERTICAL_TEXT-et – mint a nagybetűs szövegek
X_HEIGHT = 0.75
VERTICAL_MIXED_TEXTS = ("subtitle",)


def min_vertical_size(name: str) -> float:
    """A függőleges kép `name` szövegének legkisebb betűmérete (az 1 m-es síkon)."""
    return MIN_VERTICAL_TEXT / (X_HEIGHT if name in VERTICAL_MIXED_TEXTS else 1.0)


# TikTok-k2 (#277, kritika-tiktok-k1 P3-6): a HUD és a fejezetcím sötét, áttetsző sávja között
# világosabb rés volt – a kritikus a 540 px-es próbán kb. 8 px-et becsült; a terv szerint 0,015 a
# síkon (a próbán 14 px, 1080p-n 28 px). Ennél (BAND_GAP_MAX; 1080p-n kb. 90 px) közelebbi
# sávoknak össze kell érniük; átfedni sem szabad (ott a két sáv együtt sötétebb csíkot ad)
BAND_GAP_MAX = 0.05
BAND_TOL = 1e-6


def band_problems(lay) -> list[str]:
    """A HUD-sáv és a fejezetcím-sáv (`hud_band`, `caption_band`: középvonal, magasság) vagy
    összeér, vagy legalább BAND_GAP_MAX-nyira van egymástól, és nem fedik egymást."""
    from ..blender_contract import band_edges

    lo, hi = sorted([band_edges(lay.hud_band), band_edges(lay.caption_band)])
    gap = hi[0] - lo[1]
    if gap < -BAND_TOL:
        return [f"a HUD-sáv és a címsáv átfedi egymást ({-gap:.3f}; sötétebb csík)"]
    if BAND_TOL < gap < BAND_GAP_MAX:
        return [f"világos rés a HUD-sáv és a címsáv között ({gap:.3f}; összeérjenek, vagy "
                f"legalább {BAND_GAP_MAX} legyen köztük)"]
    return []


# TikTok-k7 (#320, a tulajdonos: „a fekete csík úgy legyen méretezve, h a benne lévő szövegek
# súlya rendben legyen (most pl. az alján kisebb a hely, mint a tetején)”): az egybefüggő, kemény
# szélű sötét sávban (HUD + címsáv) a szöveg fölötti és alatti hely legfeljebb ennyivel tér el
BAND_BALANCE_TOL = 0.10
STRIP_TEXTS = ("title", "era", "population", "year", "caption", "subtitle")


DIGIT_TEXTS = ("population", "year")  # csak számjegyek


def _row_lift(lay, texts: "dict[str, str] | None", flag, lift: float | None) -> float:
    """A felső HUD-sor emelése: a megadott (a kártyán a Timeline.hud_row_lift, korszakonként
    állandó; 4. review, GR4-4), vagy a szövegekből (top_row_lift) – egy helyen (FR4-5)."""
    from ..blender_contract import top_row_lift

    if lift is not None:
        return lift
    texts = texts or {}
    return top_row_lift(lay, texts.get("era"), flag=flag,
                        population=texts.get("population") != "")


def strip_margins(lay, *, subtitles: bool, texts: "dict[str, str] | None" = None,
                  flag: "list[list[str]] | None" = None, lift: float | None = None
                  ) -> list[tuple[float, float]]:
    """A kemény szélű (nem `soft_bands`) sötét sávok – az összeérő HUD- és címsáv egy sáv –
    felső és alsó belső margója az 1 m-es síkon: a sáv széle és a benne álló szövegek tintája
    (blender_contract.text_rows) közti hely. A sor teteje a legmagasabb karaktere (TikTok-k7
    review, Google G3: az ékezetes nagybetű 0,89–0,91, a nagybetű 0,7 betűméret): a `texts`
    (szövegfajta → az egyszerre látható szövege; "" = nem látszik) szerint; ami hiányzik, az a
    legrosszabb eset (a számjegyes HUD-elem számjegy, a többi ékezetes nagybetű). A felső HUD-sor
    (TOP_ROW, a korszak `flag` zászlajával) a runtime-mal közös eltolással áll (top_row_lift; 2.
    review, CR2-1, GR2-1), a LÁTHATÓ tintával: a zászlóból csak a világos sávok (3. review,
    FR3-1). Az alcím csak `subtitles` mellett számít; a kisbetűs alcím szára a talpvonal alá ér.
    A lágy szélű sávoknak (YouTube) nincs mérhető margója."""
    from ..blender_contract import TOP_ROW, dark_strips, text_rows, top_row_inks

    if lay.soft_bands:
        return []
    lift = _row_lift(lay, texts, flag, lift)
    texts = texts or {}
    strips = dark_strips(lay)
    era, pop = texts.get("era"), texts.get("population") != ""  # "" = a lakosság nem látszik
    rows = [(a + lift, b + lift) for a, b in top_row_inks(lay, era, flag=flag, population=pop)]
    rows += [text_rows(y, size, descenders=name == "subtitle",
                       text=texts.get(name, "0" if name in DIGIT_TEXTS else None))
             for name in STRIP_TEXTS if hasattr(lay, name) and name not in TOP_ROW
             and texts.get(name) != "" and (subtitles or name != "subtitle")
             for (_, y), size in [getattr(lay, name)]]
    out = []
    for lo, hi in strips:
        inside = [r for r in rows if lo <= (r[0] + r[1]) / 2 <= hi]
        if inside:
            out.append((hi - max(r[1] for r in inside), min(r[0] for r in inside) - lo))
    return out


FLAG_FRAME_MARGIN_MIN = 0.6  # 4. review (GR4-3): a zászló sötét kerete is látszik az áttetsző
# sávon – a keret és a sáv széle közti hely legalább ennyi része a szöveg-margónak (ma 0,0122 a
# 0,0167 mellett: 73%)


def flag_frame_margins(lay, *, texts: "dict[str, str] | None" = None,
                       flag: "list[list[str]] | None" = None, lift: float | None = None
                       ) -> tuple[float, float] | None:
    """A zászló (a sötét keretével, flag_extent) és a sötét sáv széle közti hely (felül, alul) az
    1 m-es síkon, a közös emelt helyen (top_row_positions); None: nincs zászló vagy kemény szélű
    sáv. Negatív: kilóg."""
    from ..blender_contract import dark_strips, flag_extent, top_row_positions

    if not flag or lay.soft_bands:
        return None
    lo, hi = flag_extent(top_row_positions(lay, _row_lift(lay, texts, flag, lift))["flag"])
    for a, b in dark_strips(lay):
        if a <= (lo + hi) / 2 <= b:
            return b - hi, lo - a
    return None


def band_balance_problems(lay, *, subtitles: bool, texts: "dict[str, str] | None" = None,
                          flag: "list[list[str]] | None" = None, lift: float | None = None
                          ) -> list[str]:
    """A kemény szélű sávok szövege függőlegesen kiegyensúlyozott: felül és alul van hely, és a
    kettő legfeljebb BAND_BALANCE_TOL-lal tér el (TikTok-k7, #320; a sor legmagasabb karakterével,
    strip_margins). A zászló a sötét keretével együtt is a sávban áll (3. review, FR3-1: a keret
    nem tinta, a mérlegben nem szerepel, de kilógni nem lóghat), és a keret margója legalább
    FLAG_FRAME_MARGIN_MIN része a szövegének (4. review, GR4-3). Az emelés a kártyán a
    Timeline.hud_row_lift (`lift`), szövegek alapján csak nélküle (FR4-5: egy helyen, _row_lift)."""
    margins = strip_margins(lay, subtitles=subtitles, texts=texts, flag=flag, lift=lift)
    out = []
    if (frame := flag_frame_margins(lay, texts=texts, flag=flag, lift=lift)) is not None:
        if min(frame) < 0:
            out.append(f"a zászló a keretével kilóg a sötét sávból (felül {frame[0]:.4f}, alul "
                       f"{frame[1]:.4f})")
        elif margins and min(frame) < (least := FLAG_FRAME_MARGIN_MIN * min(map(min, margins))):
            out.append(f"a zászló kerete túl közel a sáv széléhez (felül {frame[0]:.4f}, alul "
                       f"{frame[1]:.4f}; legalább a szöveg-margó {FLAG_FRAME_MARGIN_MIN:.0%}-a, "
                       f"{least:.4f})")
    for top, bottom in margins:
        if top <= 0 or bottom <= 0:
            out.append(f"a szöveg kilóg a sötét sávból (felül {top:.3f}, alul {bottom:.3f})")
        elif abs(top - bottom) > BAND_BALANCE_TOL * max(top, bottom):
            out.append(f"a sötét sáv szövege kiegyensúlyozatlan: felül {top:.3f}, alul "
                       f"{bottom:.3f} (legfeljebb {BAND_BALANCE_TOL:.0%} eltérés)")
    return out


def card_texts(plan: Plan, cap) -> "tuple[dict[str, str], list[list[str]] | None]":
    """A fejezetkártyán (a címablak közepén) egyszerre látható sávszövegek és a korszak zászlaja
    (None: nincs) – ahogy a runtime írja (korszak a városrésszel, évszám, lakosság, ha látszik; a
    sarokbeli városnév a filmben rejtett). TikTok-k7 2. review (CR2-1, GR2-1): kártyánként mérünk,
    nem az összes korszaknév összefűzésével."""
    a, b = plan.timeline.caption_window(cap)
    st = plan.timeline.hud_state((a + b) / 2)  # 3. review (FR3-3): a runtime-mal közös
    return ({"caption": cap.title, "era": st.era_text, "year": st.year,
             "population": st.population if st.population_visible else "", "title": ""},
            st.flag)


def _card_bands(plan: Plan):
    """Látható fejezetkártyánként (fejezet, a band_balance_problems / strip_margins kulcsszavas
    argumentumai: `subtitles`, `texts`, `flag`, `lift` – a runtime korszakonként állandó emelése a
    kártya közepén, Timeline.hud_row_lift; 4. review, GR4-4)."""
    lay, tl = layout(plan.meta.get("format")), plan.timeline
    for cap in tl.captions:
        if cap.show:
            texts, flag = card_texts(plan, cap)
            subs = bool(cap.subtitle) and lay.subtitles
            if subs:
                texts["subtitle"] = cap.subtitle
            a, b = tl.caption_window(cap)
            yield cap, {"subtitles": subs, "texts": texts, "flag": flag,
                        "lift": tl.hud_row_lift(lay, (a + b) / 2)}


def band_card_margins(plan: Plan) -> list[tuple[int, str, float, float]]:
    """Fejezetkártyánként (év, cím, felső, alsó margó) a kemény szélű sávban (strip_margins)."""
    lay = layout(plan.meta.get("format"))
    return [(cap.year, cap.title, top, bottom) for cap, kw in _card_bands(plan)
            for top, bottom in strip_margins(lay, **kw)]


def check_band_balance(plan: Plan) -> list[str]:
    """A fejezetkártya sávja (TikTok-k7, #320): alcím nélküli elrendezésben (`Layout.subtitles`
    False, a függőleges kép) egyetlen látható fejezetnek sincs alcíme, és a sötét sávban a
    szöveg fölött és alatt egyforma a hely – kártyánként, az aznap együtt látható szövegekkel
    (band_card_margins; 2. review, CR2-1, GR2-1)."""
    lay, tl = layout(plan.meta.get("format")), plan.timeline
    subs = sorted(c.year for c in tl.captions if c.show and c.subtitle)
    out = []
    if subs and not lay.subtitles:
        out.append("alcím az alcím nélküli elrendezésben (a fejezetkártyán csak cím): "
                   + ", ".join(str(y) for y in subs))
    out += [f"{cap.year} {cap.title}: {p}" for cap, kw in _card_bands(plan)
            for p in band_balance_problems(lay, **kw)]
    return out


def check_top_row_steady(plan: Plan) -> list[str]:
    """A felső HUD-sor (korszak, zászló, a sorában álló lakosság) kockáról kockára nem mozdul,
    amíg a korszakszöveg ugyanaz (4. review, GR4-4: a HABSBURG-KOR-on belül a lakosság
    feltűnésekor 2,7 px-t ugrott); a korszak cseréjekor, a szöveg cseréjével egy kockán szabad.
    Szakaszonként az első ugrás."""
    from ..blender_contract import px_to_plane

    lay, tl = layout(plan.meta.get("format")), plan.timeline
    if lay.soft_bands:
        return []
    px = 1.0 / (px_to_plane(lay, 0, 0)[1] - px_to_plane(lay, 0, 1)[1])
    out, prev, jumped = [], None, set()
    for f in range(tl.frame_start, tl.frame_end + 1):
        text, lift = tl.hud_state(f).era_text, tl.hud_row_lift(lay, f)
        if prev and prev[0] == text and abs(lift - prev[1]) > 1e-9 and text not in jumped:
            jumped.add(text)
            out.append(f"{_vclock(plan, f)}: a felső HUD-sor a(z) {text} alatt "
                       f"{(lift - prev[1]) * px:+.1f} px-t ugrik ({prev[1]:.5f} → {lift:.5f}; "
                       f"Timeline.hud_row_lift)")
        prev = (text, lift)
    return out


PHOTO_MAX_TILT_DEG = CARD_MAX_TILT_DEG  # a kártya legnagyobb dőlése (photos.card_pose)
CREDIT_W, CREDIT_H = 0.30, 0.016  # a forrássor becsült kiterjedése az 1 m-es síkon


def _photo_aspect(path: Path) -> float | None:
    """A JPEG szélesség/magasság aránya (a SOF-blokkból, stdlib)."""
    size = _photo_size(path)
    return size[0] / size[1] if size and size[1] else None


def check_overlay_layout(plan: Plan) -> list[str]:
    """Az elrendezés dobozai (fejezetcím, alcím, évszám, fotókártya, prológuscím) a képen
    belül vannak, nem fedik egymást, és függőleges képen a TikTok-felület (gombsor, leírás)
    alá sem kerülnek."""
    lay, out = layout(plan.meta.get("format")), []
    hw, hh = lay.frame_half
    boxes = {}  # név → (x0, y0, x1, y1)
    from ..labels import LABEL_EM_W
    tl = plan.timeline
    widest = {  # a leghosszabb szöveg az adott helyen (betűköz-ráhagyással)
        "caption": max((len(c.title) for c in tl.captions if c.show), default=0),
        "subtitle": max((len(c.subtitle) for c in tl.captions if c.show), default=0) * 0.85,
        "year": 4, "prologue_title": len(plan.meta.get("title", "")) * 1.6, "prologue_year": 4}
    tagline = plan.meta.get("prologue_tagline", "")
    if tagline and lay.prologue_tagline is not None:  # TikTok-k2 (#266): a horogsor (ui-betű)
        widest["prologue_tagline"] = len(tagline)
    for name in ("caption", "subtitle", "year", "prologue_title", "prologue_year",
                 *(["prologue_tagline"] if "prologue_tagline" in widest else [])):
        (x, y), size = getattr(lay, name)
        em = caption_em_w(lay) if name in ("caption", "subtitle", "prologue_tagline") \
            else LABEL_EM_W
        w = widest[name] * em * size
        # TikTok-k1 review #3b: mind az öt szöveg align_y="CENTER"-rel áll (overlay.text_object,
        # build_overlay_scene), a doboz y ± méret/2 (eddig y … y + méret, mint a HUD-é #3 előtt)
        y0, y1 = y - size / 2, y + size / 2
        if lay.aligns.get(name) == "LEFT":
            boxes[name] = (x, y0, x + w, y1)
        else:
            boxes[name] = (x - w / 2, y0, x + w / 2, y1)
    ax, ay = lay.photo_anchor
    for cap in tl.captions:  # a fotókártya a valódi képaránnyal, kerettel és döntve
        if not (cap.photo and cap.show and cap.photo.get("mode", "card") == "card"):
            continue
        aspect = _photo_aspect(plan.scene_dir / cap.photo["file"]) or 1.5
        h = lay.photo_height + 2 * PHOTO_BORDER
        w = lay.photo_height * aspect + 2 * PHOTO_BORDER
        t = math.radians(PHOTO_MAX_TILT_DEG)
        bw, bh = w * math.cos(t) + h * math.sin(t), h * math.cos(t) + w * math.sin(t)
        boxes[f"photo {cap.year}"] = (ax - bw / 2, ay - bh / 2, ax + bw / 2, ay + bh / 2)
    cx, cy = lay.credit  # a forrássor jobbra igazítva, a kártya alatt
    boxes["credit"] = (cx - CREDIT_W, cy, cx, cy + CREDIT_H)
    vertical = lay.resolution[0] < lay.resolution[1]
    if vertical:  # TikTok-k1: a HUD (városnév, korszak, lakosság) is a biztonsági zónában
        hud = _hud_boxes(lay, tl, title=plan.meta.get("title", ""))
        boxes.update({n: hud[n] for n in ("title", "era", "population") if n in hud})
        out += [f"{n}: a betű telefonon apró ({getattr(lay, n)[1]:.4f}, legalább "
                f"{min_vertical_size(n):.4f})" for n in VERTICAL_TEXTS
                if getattr(lay, n)[1] < min_vertical_size(n) - 1e-9]
    for name, (x0, y0, x1, y1) in boxes.items():
        if x0 < -hw or x1 > hw or y0 < -hh or y1 > hh:
            out.append(f"{name}: kilóg a képből ({x0:.3f}, {y0:.3f}, {x1:.3f}, {y1:.3f})")
        # a horogsor (review F12) a TikTok-zónában legyen: nem kivétel, mint a városnév és évszám
        if vertical and name not in ("prologue_title", "prologue_year") \
                and tiktok_ui_overlap((x0, y0, x1, y1)):
            out.append(f"{name}: a TikTok-felület (fülek/gombsor/leírás) alá kerül "
                       f"({x0:.3f}, {y0:.3f}, {x1:.3f}, {y1:.3f})")
    out += band_problems(lay)
    if "prologue_tagline" in boxes:  # a horogsor a városnév fölött, a címsáv alatt (#266)
        (a0, a1, a2, a3), (b0, b1, b2, b3) = boxes["prologue_tagline"], boxes["prologue_title"]
        if a0 < b2 and b0 < a2 and a1 < b3 and b1 < a3:
            out.append("prologue_tagline és prologue_title fedi egymást")
        if a3 > lay.caption_band[0] - lay.caption_band[1] / 2:
            out.append("prologue_tagline: a fejezetcím sávjába ér")
    # a film alatt együtt látszók nem fedhetik egymást (a prológuscím külön, áttűnve jön)
    # TikTok-k2 (#275): függőlegesen a korszakcímke az évszám alatt áll, a kettő sem fedheti egymást
    # TikTok-k5 (#304): a korszakcímke a lakosságszám magasságában – a kettő sem fedheti egymást
    film = ["caption", "subtitle", "year",
            *(n for n in ("era", "population") if n in boxes),
            *(n for n in boxes if n.startswith("photo "))]
    for i, a in enumerate(film):
        for b in film[i + 1:]:
            (a0, a1, a2, a3), (b0, b1, b2, b3) = boxes[a], boxes[b]
            if a0 < b2 and b0 < a2 and a1 < b3 and b1 < a3 and {a, b} != {"caption",
                                                                         "subtitle"} \
                    and not (a.startswith("photo ") and b.startswith("photo ")):
                out.append(f"{a} és {b} fedi egymást")
    return out


# --- a téma nincs takarásban, nincs „villanás” ---

def _card_box(plan: Plan, cap) -> tuple[float, float, float, float]:
    """A fotókártya doboza a kép elrendezési koordinátáiban (középpont 0, y felfelé), a
    kerettel és a legnagyobb döntéssel (mint a `check_overlay_layout`)."""
    lay = layout(plan.meta.get("format"))
    ax, ay = lay.photo_anchor
    aspect = _photo_aspect(plan.scene_dir / cap.photo["file"]) or 1.5
    h = lay.photo_height + 2 * PHOTO_BORDER
    w = lay.photo_height * aspect + 2 * PHOTO_BORDER
    t = math.radians(PHOTO_MAX_TILT_DEG)
    bw, bh = w * math.cos(t) + h * math.sin(t), h * math.cos(t) + w * math.sin(t)
    return ax - bw / 2, ay - bh / 2, ax + bw / 2, ay + bh / 2


def _subjects(plan: Plan, cap, frame: int) -> list[tuple[str, tuple[float, float, float]]]:
    """A fejezet témái egy kockán: a kamera célpontja, a fejezet eseményei (a nyomvonaluk
    pontjai is), a műemléke, a címkéi és a szerelvény orra."""
    g = plan.grid.sample
    out = []
    shot = shot_for(plan.shots, cap.year)
    if shot is not None and not is_street_shot(shot):
        out.append(("a felvétel célpontja", (shot["x"], shot["y"], g(shot["x"], shot["y"]))))
        if "focus_x" in shot:  # a kinövő csoport közepe, ha nem a célpont (9. kör)
            fx, fy = focus_centre(shot)
            out.append(("a kinövő csoport", (fx, fy, g(fx, fy))))
    for e in plan.timeline.effects:
        if round(e.year) != cap.year:
            continue
        out.append((e.kind, _effect_point(e, plan.grid)))
        for line in e.paths or ():
            out += [(e.kind, (x, y, g(x, y))) for x, y in line[::max(len(line) // 6, 1)]]
    for b in plan.buildings:
        if (b.get("landmark") or {}).get("chapter") == cap.year:
            xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
            out.append((b.get("name") or "műemlék", (sum(xs) / len(xs), sum(ys) / len(ys),
                                                     b["base_z"] + b["height"] / 2)))
    for lb in plan.timeline.labels:
        if lb.chapters and cap.year in lb.chapters:
            out.append((f"címke {lb.text}", (lb.x, lb.y, g(lb.x, lb.y))))
    for net in plan.data.get("networks", []):
        if net.get("lines") and net["year"] == cap.year:
            line = train_line(net, plan.shots)
            frames = train_frames(plan.timeline, net["year"])
            if frames and frames[0] <= frame:
                x, y = train_head(line, frames, min(frame, frames[-1]), train_length(net))
                out.append(("a szerelvény", (x, y, g(x, y))))
    return out


CARD_CHECK_STEP = 6  # a kártya látható ideje alatt minden ennyiedik kockán


def check_card_covers_subject(plan: Plan) -> list[str]:
    """A beúszó fotókártya nem takarja a fejezet témáját (9. kör, a tulajdonos: „nem hiszem
    el, hogy nem tudunk tesztet írni arra, hogy a fő eseményt ne takarja ki egy beúszó kép”;
    kritika-k9 P2-4: a HÉV beérkezését takarta): a kártya teljes láthatósága alatt a témák
    vetülete a dobozán kívül esik – a be- és kiúszásnak attól a részétől, ahol már félig
    látszik (photos.card_pose alfa > 0,5)."""
    from ..photos import CARD_DELAY, card_pose

    tl, out = plan.timeline, []
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    hw, hh = layout(plan.meta.get("format")).frame_half
    for cap in tl.captions:
        if not (cap.photo and cap.show and cap.photo.get("mode", "card") == "card"):
            continue
        x0, y0, x1, y1 = _card_box(plan, cap)
        a, b = tl.caption_window(cap)
        start = cap.photo.get("card_start", CARD_DELAY)
        hit = None
        for f in range(round(a), round(b), CARD_CHECK_STEP):
            if card_pose((f - a) / max(b - a, 1.0), start,
                         seconds=(b - a) / tl.fps).alpha <= 0.5:
                continue
            if (k := plan.track.get(f)) is None:
                continue
            for name, pt in _subjects(plan, cap, f):
                q = project(k, pt, lens_mm=lens, aspect=aspect)
                if q is None:
                    continue
                lx, ly = (q[0] - 0.5) * 2 * hw, (0.5 - q[1]) * 2 * hh
                if x0 <= lx <= x1 and y0 <= ly <= y1:
                    hit = (f, name)
                    break
            if hit:
                break
        if hit:
            out.append(f"{_clock(plan, hit[0])} {cap.title}: a fotókártya takarja a témát "
                       f"({hit[1]})")
    return out


LABEL_HOUSE_M = 25.0  # az évhez kötött címke ennyi méteren belüli épülethez tartozik
LABEL_YEAR_TOL = 0.01  # a scene.roof_label_bases két tizedesre kerekíti a címke évét


def check_label_timing(plan: Plan) -> list[str]:
    """Az évhez kötött címke (pl. a templomoké, 9. kör) nem jelenik meg az épülete előtt: a
    `from_year` legalább a legközelebbi épület kinövésének vége (k20, #166, a tulajdonos: „a
    táblák lehet jobb lenne, ha csak a végén jelennének meg”; előtte a kezdete)."""
    from ..geo import centroid

    out = []
    for lb in plan.timeline.labels:
        if lb.chapters or lb.from_year is None:
            continue
        near = min(((math.dist((lb.x, lb.y), centroid([tuple(p) for p in b["footprint"]])), b)
                    for b in plan.buildings), key=lambda t: t[0], default=(1e9, None))
        if near[1] is None or near[0] > LABEL_HOUSE_M:
            continue
        b = near[1]
        if lb.from_year < b["year"] - LABEL_YEAR_TOL:
            out.append(f"címke {lb.text}: {lb.from_year:g}-ben jelenik meg, de az épülete csak "
                       f"{b['year']:g}-ben nő ki")
    return out


def title_lead_years(cfg: dict | None) -> float:
    """A cím legnagyobb előfutása évben: config.TITLE_LEAD_YEARS, vagy a változat szigorúbb
    `plan_check.title_lead_years`-e (a load_config ellenőrzi)."""
    return pc_limit(cfg, "title_lead_years")


def check_title_year(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k2 (#272, kritika-tiktok-k1 P3-1): a fejezetcím megjelenésekor (title_window eleje,
    a `lead_s`-sel) a HUD éve legfeljebb title_lead_years évvel jár a fejezet éve előtt – a
    rövid filmen a 1,5 s-os előfutás 23 év volt („A NAGY ÁRVÍZ” 1815-nél)."""
    tl, limit, out = plan.timeline, title_lead_years(cfg), []
    for cap in tl.captions_in_range():
        if not cap.show:
            continue
        a = tl.title_window(cap)[0]
        if (year := tl.year_at(a)) < cap.year - limit - 1e-6:
            out.append(f"{_clock(plan, a)} {cap.title}: a cím {cap.year - year:.1f} évvel a "
                       f"fejezet ({cap.year}) előtt jelenik meg (legfeljebb {limit:g}; lead_s)")
    return out


def check_title_year_hold(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k6 (#314, kritika-tiktok-k5 P3-3: a „RÓMAI TÁBOR” alatt a HUD 160 → 541, az
    „ELŐSZÖR EMLÍTIK SZENTENDRÉT” alatt 1156 → 1221, a nyitócím kiúszásakor 111, 128): a
    `plan_check.title_year_max_drift` (alapból nem mér) bekapcsolja – minden látható fejezetcím
    ablakában (title_year_ranges, a `flow` fejezeteknél is) a HUD éve a fejezet évétől legfeljebb
    ennyivel tér el, és amíg a film eleji (nyitó) középső cím látszik, az évszám a film kezdőévén
    áll. Egy hiba egy üzenet (review Fowler P2-3): a nem `flow` címet, amelyet a
    check_year_under_titles már jelez (+MAX_YEAR_DRIFT fölött előre fut), ez nem ismétli; a
    konfigurált, szigorúbb határ viszont minden címre érvényes (Codex re-review P2: 1 éves határral
    az 1690-es cím alatti 1692,5 eddig mindkét ellenőrzésen átment)."""
    if (limit := pc_limit(cfg, "title_year_max_drift")) is None:
        return []
    tl, out = plan.timeline, []
    lead = title_lead_years(cfg)
    for r in title_year_ranges(plan):
        ahead, behind = r.hi - r.cap.year, r.cap.year - r.lo
        # amit egy másik ellenőrzés már jelez, azt ez nem ismétli (egy hiba, egy üzenet): az
        # előrefutást a nem flow címnél a check_year_under_titles, a korai megjelenést (lead_s) a
        # check_title_year (Codex re-review 2, P3: az 1690-es cím 1,5 s-os előfutása kétszer)
        if not r.cap.flow and ahead > MAX_YEAR_DRIFT:
            ahead = 0.0
        if tl.year_at(r.start) < r.cap.year - lead - 1e-6:
            behind = 0.0
        if max(ahead, behind) > limit + 1e-9:
            out.append(f"{_clock(plan, r.start)} {r.cap.title}: a cím alatt a HUD {r.lo:.0f} → "
                       f"{r.hi:.0f} (a fejezet éve {r.cap.year}, legfeljebb ±{limit:g}; "
                       f"dwell_seconds, flow, auto_keys)")
    start, opening = tl.keys[0][1], tl.opening_title_frames()
    if opening and (top := max(tl.year_at(f) for f in opening)) > start + limit + 1e-9:
        out.append(f"{_clock(plan, opening[0])}: a nyitócím kiúszása alatt az évszám {start:.0f} → "
                   f"{top:.0f} (legfeljebb +{limit:g})")
    return out


def title_overlap_seconds(tl: Timeline) -> float:
    """Ennyi ideig (s) látszik a filmben egyszerre a középső cím (a városnév és az évszám, a film
    elején és végén áttűnve, blender_contract.title_alpha) és egy fejezetcím – csúszó címsávnál
    (k28, #331) már a sáv lecsúszásától, nem csak a szöveg beúszásától."""
    from ..blender_contract import title_alpha

    both = [f for f in range(tl.frame_start, tl.frame_end + 1)
            if title_alpha(tl.title_weight(f)) > 0 and tl.caption_band_at_frame(f) > 0]
    return len(both) / tl.fps


def check_closing_title_year(plan: Plan) -> list[str]:
    """TikTok-k2 review C3 (#271): a záró középső cím (`closing_title_s`) a kész, 2026-os képen
    áll – amíg teljesen látszik, az évszám már a film végévén van, nem fut tovább alatta."""
    tl = plan.timeline
    if not tl.closing_title_s:
        return []
    end = math.floor(tl.keys[-1][1])
    # a film eleji (nyitó) cím nem záró cím (Timeline.closing_title_frames: a második fél)
    early = [f for f in tl.closing_title_frames() if tl.year_at(f) < end]
    return [f"{_clock(plan, early[0])}: a záró cím alatt még fut az évszám "
            f"({tl.year_at(early[0]):.1f} → {end}; {len(early)} kocka)"] if early else []


def check_title_overlap(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k2 (#273, kritika-tiktok-k1 P3-2): a középső cím eltűnik, mielőtt a fejezetcím
    beúszik – legfeljebb config.TITLE_OVERLAP_S (vagy a változat `plan_check.title_overlap_s`-e)
    ideig látszanak együtt."""
    limit = pc_limit(cfg, "title_overlap_s")
    secs = title_overlap_seconds(plan.timeline)
    return [] if secs <= limit + 1e-9 else [
        f"a középső cím és a fejezetcím {secs:.2f} s-ig egyszerre látszik (legfeljebb {limit:g})"]


COUNTER_VISIBLE = 0.05  # a középső évszám e fölötti átlátszósággal „látszik”


def visible_runs(alphas: list[float], visible: float = COUNTER_VISIBLE) -> list[int]:
    """A látszó szakaszok (egymást követő, `visible` fölötti értékek) kezdőindexei."""
    starts, prev = [], False
    for i, a in enumerate(alphas):
        now = a > visible
        if now and not prev:
            starts.append(i)
        prev = now
    return starts


def counter_alphas(plan: Plan) -> list[float]:
    """A középső (prológus-) évszám átlátszósága a kész videó kockáin (video_frame_order), a
    runtime-mal azonosan: a cím súlya (title_alpha · title_weight) és a számláló
    (counter_alpha)."""
    from .. import blender_contract as c

    tl = plan.timeline
    return [c.title_alpha(c.title_weight(f, tl.frame_start, tl.frame_end, tl.fps))
            * c.counter_alpha(f, tl.frame_end, tl.title_only_opening, tl.fps)
            for f in video_frame_order(plan)]


def check_counter_once(plan: Plan) -> list[str]:
    """A középső évszám a nyitás és a zárás címe alatt egyszer jelenik meg, nem ugrál (k25, #282,
    a tulajdonos: „a végén a visszatekerés előtt a szentendre feliratnál egy pillanatra felvillan
    a 2026, majd eltűnik, majd újra megjelenik a számolás elején”: a film végén a cím a 2026-tal
    úszott be, a csak városneves kitartáson eltűnt, a visszaszámolás előtt újra megjelent). A
    videó első fele (a nyitás és a film eleje) és a második fele (a film vége és az epilógus)
    külön: mindkettőben legfeljebb egy látszó szakasz (nem 0→1→0→1)."""
    tl = plan.timeline
    alphas = counter_alphas(plan)
    split = len(_intro(plan).order) + (tl.frame_end - tl.frame_start + 1) // 2
    out = []
    for name, part, base in (("a nyitásban", alphas[:split], 0),
                             ("a zárásban", alphas[split:], split)):
        if len(starts := visible_runs(part)) > 1:
            out.append(f"{name} a középső évszám {len(starts)}-szer jelenik meg (a videó "
                       + ", ".join(f"{(base + k) / tl.fps:.2f}" for k in starts) + " s-ánál)")
    return out


EPILOGUE_TITLE_MIN_S = 1.0  # az epilógus elején a cím és 2026 legalább ennyit áll (k19)


def check_epilogue_title_hold(plan: Plan) -> list[str]:
    """A záró visszaszámolás előtt áll a cím (k19, a tulajdonos: „5:40-nél legalább 1
    másodpercre tartsd ki a szentendre 2026 feliratot, és csak utána induljon a
    visszaszámolás”): az epilógus kitartása (post.epilogue_parts) legalább EPILOGUE_TITLE_MIN_S."""
    from ..post import epilogue_parts, epilogue_spec

    tl, out = plan.timeline, _output(plan)
    pro = tl.prologue_render_frames()
    if not (pro and out.get("epilogue")):
        return []
    parts = epilogue_parts(pro, fps=tl.fps, **epilogue_spec(out["epilogue"]))
    still = len(parts.start_hold) / tl.fps
    return [] if still >= EPILOGUE_TITLE_MIN_S else [
        f"az epilógus elején a cím {still:.2f} s-ig áll a visszaszámolás előtt "
        f"(legalább {EPILOGUE_TITLE_MIN_S:g}; output.epilogue.start_hold_s)"]


PROLOGUE_TITLE_TAIL_S = 3.0  # a visszatekerés utolsó ennyi másodpercében (a tábor a képen)


def check_prologue_title(plan: Plan) -> list[str]:
    """A nyitócím (a városnév és a pörgő évszám) nem takarja a tábort (kritika-k11 P2-5, issue
    #14: a cím a kép közepén a táborra úszott): a prológus utolsó PROLOGUE_TITLE_TAIL_S
    másodpercében a cím és az évszám doboza nem fedi a tábor vetített befoglaló dobozát."""
    from .. import blender_contract as c
    from ..labels import LABEL_CAP_H, LABEL_EM_W
    from ..labels import project as overlay_project

    tl, out = plan.timeline, []
    pro = tl.prologue_render_frames()
    castra = [e for e in tl.effects if e.kind == "castrum" and e.paths]
    if not pro or not castra:
        return out
    lay = layout(plan.meta.get("format"))
    boxes = []
    for ((x, y), size), text in ((lay.prologue_title, plan.meta["title"]),
                                 (lay.prologue_year, "2026")):  # a pörgő évszám négy jegy
        half = len(text) * LABEL_EM_W * size / 2
        boxes.append((x - half, y, x + half, y + LABEL_CAP_H * size))
    lens = plan.meta["camera"]["lens_mm"]
    tail = round(PROLOGUE_TITLE_TAIL_S * tl.fps)
    for f in pro[-tail:][::6]:
        k = plan.track[f]
        for e in castra:
            pts = [q for x, y in e.paths[0]
                   if (q := overlay_project((x, y, plan.grid.sample(x, y)), cam=k.location,
                                            target=k.target, lens_mm=lens,
                                            overlay_lens_mm=c.OVERLAY_LENS_MM))]
            if not pts:
                continue
            bx0, bx1 = min(q[0] for q in pts), max(q[0] for q in pts)
            by0, by1 = min(q[1] for q in pts), max(q[1] for q in pts)
            if any(bx0 < x1 and x0 < bx1 and by0 < y1 and y0 < by1 for x0, y0, x1, y1 in boxes):
                return [f"{_clock(plan, f)}: a nyitócím (városnév / évszám) a táborra esik – "
                        f"a prologue_title / prologue_year a tábor fölé kerüljön"]
    return out


def check_title_over_route(plan: Plan) -> list[str]:
    """A fejezetcím nem ül a kiemelt útvonalon (kritika-k11 P3-6, issue #15: az elkerülő út sárga
    vonala átfutott a cím első betűjén): a route-effekt fejezetének címablakában (fél
    másodpercenként) az útvonal vetített pontjai nem esnek a címdobozba (kis ráhagyással)."""
    from .. import blender_contract as c
    from ..labels import LABEL_CAP_H, LABEL_EM_W
    from ..labels import project as overlay_project

    tl, out = plan.timeline, []
    lay = layout(plan.meta.get("format"))
    (cx, cy), size = lay.caption
    lens, pad = plan.meta["camera"]["lens_mm"], 0.3 * size
    caps = {cap.year: cap for cap in tl.captions if cap.show}
    for e in tl.effects:
        cap = caps.get(e.year)
        if e.kind != "route" or not e.paths or cap is None:
            continue
        half = len(cap.title) * LABEL_EM_W * size / 2
        x0 = cx - half if lay.aligns.get("caption") != "LEFT" else cx
        box = (x0 - pad, cy - pad, x0 + 2 * half + pad, cy + LABEL_CAP_H * size + pad)
        a, b = tl.title_window(cap)
        for f in range(round(a), round(b), max(tl.fps // 2, 1)):
            if (k := plan.track.get(f)) is None:
                continue
            hit = any(box[0] <= q[0] <= box[2] and box[1] <= q[1] <= box[3]
                      for line in e.paths for x, y in densify(line, 20.0)
                      if (q := overlay_project((x, y, plan.grid.sample(x, y)), cam=k.location,
                                               target=k.target, lens_mm=lens,
                                               overlay_lens_mm=c.OVERLAY_LENS_MM)))
            if hit:
                out.append(f"{_clock(plan, f)} ({e.year}): a kiemelt útvonal a fejezetcímen fut át")
                break
    return out


LABEL_NEAR_SUBJECT_M = 40.0
# a vízen szándékosan álló címkék (folyó, híd, sziget) kivételek
WATER_LABEL = re.compile(r"\b(DUNA|HÍD|LÁNCHÍD|SZIGET|FOLYÓ|ÁG)\b")


def check_label_anchors(plan: Plan) -> list[str]:
    """A címke nem a vízre mutat, és a fejezete vonalas témájához (gát, út) közel van; a
    szövege nem ismétli meg a fejezetcímet (kritika-k8 P2-3, P2-7)."""
    import difflib

    from ..embankment import near_line

    tl, out = plan.timeline, []
    water = plan.meta["water_level"]
    titles = {c.year: c.title for c in tl.captions}

    def bare(text: str) -> str:
        return re.sub(r"^(A|AZ) ", "", text.upper()).strip()
    for lb in tl.labels:
        if plan.grid.sample(lb.x, lb.y) < water and not WATER_LABEL.search(lb.text):
            out.append(f"címke {lb.text}: a vízre mutat")
        for y in lb.chapters or ():
            # vonalas téma (gát, mobilgát, út); a tábor sokszög, a közepére mutató címke jó
            paths = [e.paths[0] for e in tl.effects
                     if e.year == y and e.paths and e.kind in ("dyke", "wall", "route")]
            if paths and not any(near_line((lb.x, lb.y), p, LABEL_NEAR_SUBJECT_M) for p in paths):
                out.append(f"címke {lb.text}: {LABEL_NEAR_SUBJECT_M:g} m-nél messzebb a "
                           f"{y}-es fejezet témájától")
            if (t := titles.get(y)) and difflib.SequenceMatcher(
                    None, bare(lb.text), bare(t)).ratio() >= 0.9:
                out.append(f"címke {lb.text}: megismétli a fejezetcímet ({t})")
    return out


# mai nemzeti zászlók (sávok felülről lefelé): egy történeti korszaknak ne ilyen legyen
MODERN_FLAGS = {
    "Spanyolország": ["#AA151B", "#F1BF00", "#AA151B"], "Németország": ["#000000", "#DD0000",
                                                                       "#FFCE00"],
    "Ausztria": ["#C8102E", "#FFFFFF", "#C8102E"], "Oroszország": ["#FFFFFF", "#0039A6",
                                                                   "#D52B1E"],
    "Szerbia": ["#C6363C", "#0C4076", "#FFFFFF"], "Bulgária": ["#FFFFFF", "#00966E",
                                                               "#D62612"],
    "Litvánia": ["#FDB913", "#006A44", "#C1272D"], "Lettország": ["#9E3039", "#FFFFFF",
                                                                  "#9E3039"],
}
FLAG_DELTA = 60.0  # sávonkénti színeltérés (sRGB 0–255 euklideszi) alatt „ugyanaz”


def check_era_flags(plan: Plan) -> list[str]:
    """A korszakzászló ne legyen összetéveszthető egy mai nemzeti zászlóval (kritika-k8
    P2-8: a „RÓMAI KOR” vörös–sárga–vörös sávja a spanyol zászló). A mai magyar korszakok
    (1918-tól) kivételek: ott a mai magyar zászló a helyes."""
    from ..flags import hex_rgb

    out = []
    for era in plan.timeline.eras:
        if not era.flag or len(era.flag) != 1 or era.year >= 1918:
            continue
        bands = [tuple(c * 255 for c in hex_rgb(h)) for h in era.flag[0]]
        for name, modern in MODERN_FLAGS.items():
            ref = [tuple(c * 255 for c in hex_rgb(h)) for h in modern]
            if len(ref) == len(bands) and all(math.dist(a, b) < FLAG_DELTA
                                              for a, b in zip(bands, ref, strict=True)):
                out.append(f"korszak {era.label or era.name} ({era.year}): a zászlója a mai "
                           f"{name} zászlójára hasonlít")
    return out


def check_cut_years(plan: Plan) -> list[str]:
    """A vágás utáni kép éve nem kisebb, mint az előtte állóé (az év nem mehet vissza)."""
    tl = plan.timeline
    return [f"{_clock(plan, c.frame)}: az év a vágásnál visszaugrik "
            f"({tl.year_at(c.frame - 1):.2f} → {tl.year_at(c.frame):.2f})"
            for c in tl.cuts if tl.year_at(c.frame) < tl.year_at(c.frame - 1) - 1e-9]
