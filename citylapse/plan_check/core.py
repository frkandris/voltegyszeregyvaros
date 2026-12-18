"""A render előtti ellenőrzés közös magja (#447): a terv (Plan, load_plan), a vetítés és az
óra (_clock, _vclock), a vágások szerinti szakaszolás (segment_plans, by_segment), a kamera
látszó sebessége, a felszín- és képmozgás-gyorsítótár (plan_surfaces, _motion), és azok a
segédek, amelyeket több ellenőrzéscsalád is használ. Családmodulból nem importál.
"""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from ..blender_contract import era_text_x, layout, px_to_plane
from ..camera import CameraKey, apparent_change
from ..camera_plan import ARRIVAL_FLOW_FLOOR, ARRIVAL_WINDOW_S, frame_aspect, plan_tracks
from ..focus import focus_centre
from ..post import IntroParts
from ..rhythm import mmss
from ..scene import DECLINE_MIN
from ..screen_motion import Surface, SurfaceCache, _unit, frame_motion, project
from ..terrain import HeightGrid, seat_buildings
from ..timeline import Timeline
from ..video_time import intro_frames, post_output
from .frames import plan_frames

# --- a téma a képen ---


def inside_frame(q, margin: float, margin_y: float | None = None) -> bool:
    """A vetített pont (None: a kamera mögött) a kép belsejében van-e: a széltől legalább
    `margin`-re (függőlegesen `margin_y`-ra, ha más; k22, Fowler k21 #7: négy ellenőrzés
    ismételte). Nyilvános: a mérőeszközök is ezt használják (Fowler/Google k3 P3-3)."""
    my = margin if margin_y is None else margin_y
    return q is not None and margin <= q[0] <= 1 - margin and my <= q[1] <= 1 - my


_inside = inside_frame  # a modul belső hívásai


def _key_at(plan, frame: float):
    """A kamerakulcs a (a filmre szorított, egészre kerekített) kockán (Fowler k21 #7)."""
    tl = plan.timeline
    return plan.track[round(min(max(frame, tl.frame_start), tl.frame_end))]
FRAME_MARGIN = 0.08  # az esemény helye a képen belül, a széltől ennyire (a kép arányában)


@dataclass
class Plan:
    """A render bemenetei, ahogy a Blender is látja őket."""

    data: dict
    timeline: Timeline
    grid: HeightGrid
    buildings: list[dict]
    shots: list[dict]
    track: dict[int, CameraKey]
    scene_dir: Path = Path(".")
    # a drága mérések gyorsítótára (képtérbeli áramlás, tetőrácsok); a track nem változik
    cache: dict = field(default_factory=dict, repr=False, compare=False)
    # #446 (Codex review P2): a geometria (terep, házak) helyben módosításának revíziója
    geometry_rev: int = field(default=0, repr=False, compare=False)

    @property
    def meta(self) -> dict:
        return self.data["meta"]

    def geometry_changed(self) -> None:
        """A terep vagy a házak helyben módosultak: a geometriából számolt gyorsítótárak (felszín,
        képmozgás, tetőrácsok …) elavultak. A pálya (track, raw_track) nem számolódik újra."""
        self.geometry_rev += 1
        keep = {k: v for k, v in self.cache.items() if k == "raw_track"}
        self.cache.clear()
        self.cache.update(keep)


# --- a terv lusta felépítése (#447) ---
# A terv részei, ahogy egymásra épülnek: a scene.json és az idővonal („timeline”), a nagyított terep
# és a terepre ültetett házak („geometry”), a kamerapálya („track”, a geometriára épül). Az
# ellenőrzések deklarált függőségei (registry.NEEDS) ezen felül a konfigot („config”), a
# raszterképeket és a far.bin-t („raster”) és a hangot („audio”) nevezik meg.
PLAN_PARTS = ("timeline", "geometry", "track")


class UndeclaredPlanPart(RuntimeError):
    """A szigorú PlanContext (allow=…) egy nem engedett tervrészt építene fel (#447, Codex P3)."""


class PlanContext:
    """A terv részeinek igény szerinti felépítése (#447): a scene.json és az idővonal, a geometria
    (terep, ültetett házak, felszíncache) és a kamerapálya külön, első kéréskor számolódik, mind a
    load_plan-ével azonos módon. A `built` a felépített részek sora (mérés, tesztek). A
    tools/plan_check.py --only így csak azt építi fel, amit a kiválasztott ellenőrzés kér: egy
    kiadási ellenőrzéshez nem kell a terepre ültetés és a kamerapálya.

    Szigorú mód (tesztek, Codex #447 P3): `allow` mellett a nem engedett rész felépítése
    UndeclaredPlanPart-ot dob, így az ellenőrzés, amely a deklaráltnál (registry.NEEDS) többet
    kér, elbukik, és nem lassul csendben."""

    def __init__(self, scene_path: Path, *, data: dict | None = None,
                 allow: frozenset[str] | None = None):
        self.scene_path = Path(scene_path)
        self.built: list[str] = []
        self.allow = allow
        self._data = data
        self._timeline = self._geometry = self._track = None

    @property
    def data(self) -> dict:
        if self._data is None:
            self._data = json.loads(self.scene_path.read_text())
        return self._data

    @property
    def timeline(self) -> Timeline:
        if self._timeline is None:
            self._admit("timeline")
            self._timeline = Timeline.from_dict(self.data["timeline"])
            self.built.append("timeline")
        return self._timeline

    @property
    def shots(self) -> list[dict]:
        return self.data["timeline"].get("shots", [])

    def geometry(self) -> tuple[HeightGrid, list[dict], SurfaceCache]:
        """(nagyított terep, ültetett házak, a pályaillesztés felszínei)."""
        if self._geometry is None:
            self._admit("geometry")
            meta = self.data["meta"]
            water, k = meta["water_level"], meta.get("vertical_exaggeration", 1.0)
            grid = HeightGrid.from_dict(self.data["terrain"]).exaggerated(water, k)
            buildings = seat_buildings(self.data["buildings"], grid, water, k, cache=True)  # #446
            from ..camera_plan import ROOF_MARGIN

            # #446: a pályaillesztés felszínei a render előtti ellenőrzésben is (plan_surfaces)
            surfaces = SurfaceCache(grid, water, buildings, ROOF_MARGIN, verifiable=True)
            self._geometry = (grid, buildings, surfaces)
            self.built.append("geometry")
        return self._geometry

    def tracks(self) -> tuple[dict[int, CameraKey], dict[int, CameraKey]]:
        """(a simított kamerapálya, a simítatlan) kockánként."""
        if self._track is None:
            self._admit("track")
            meta = self.data["meta"]
            timeline = self.timeline
            grid, buildings, surfaces = self.geometry()
            raw, keys = plan_tracks(meta["camera"], timeline, self.shots, grid, buildings,
                                    water=meta["water_level"],
                                    aspect=frame_aspect(meta.get("format")), surfaces=surfaces)
            self._track = ({k.frame: k for k in keys}, {k.frame: k for k in raw})
            self.built.append("track")
        return self._track

    def _admit(self, part: str) -> None:
        if self.allow is not None and part not in self.allow:
            raise UndeclaredPlanPart(f"a(z) {part} nincs az engedett részek között "
                                     f"({', '.join(sorted(self.allow)) or '–'})")

    def has(self, part: str) -> bool:
        return part in self.built

    def build(self, parts=PLAN_PARTS) -> None:
        """A megnevezett részek felépítése most (a load_plan sorrendjében)."""
        if "timeline" in parts or "track" in parts:
            _ = self.timeline
        if "geometry" in parts or "track" in parts:
            self.geometry()
        if "track" in parts:
            self.tracks()

    def plan(self) -> "Plan":
        """A teljes, egyszerre felépített terv (a load_plan eredménye)."""
        timeline = self.timeline
        grid, buildings, surfaces = self.geometry()
        track, raw = self.tracks()
        plan = Plan(self.data, timeline, grid, buildings, self.shots, track,
                    self.scene_path.parent)
        plan.cache["raw_track"] = raw  # a simítatlan pálya (_raw_speeds)
        plan.cache["surfaces"] = surfaces
        return plan

    def lazy_plan(self) -> "LazyPlan":
        """A terv, amelynek részei első hozzáféréskor épülnek fel (LazyPlan)."""
        return LazyPlan(self)


def load_plan(scene_path: Path) -> Plan:
    """scene.json → a Blenderével azonos rács, házak és kamerapálya (build_scene.main)."""
    return PlanContext(scene_path).plan()


class _LazyCache(dict):
    """A lusta terv gyorsítótára: a load_plan két előre betett értéke (a simítatlan pálya és a
    felszíncache) az első kéréskor kerül bele a PlanContext-ből – egyszer; utána közönséges
    szótár (a Plan.geometry_changed() törölheti a felszíncache-t, az nem jön vissza)."""

    def __init__(self, ctx: PlanContext):
        super().__init__()
        self._ctx = ctx
        self._pending = {"raw_track", "surfaces"}

    def _fill(self, key) -> None:
        if key in self._pending:
            self._pending.discard(key)
            if not dict.__contains__(self, key):
                dict.__setitem__(self, key, self._ctx.tracks()[1] if key == "raw_track"
                                 else self._ctx.geometry()[2])

    def __getitem__(self, key):
        self._fill(key)
        return dict.__getitem__(self, key)

    def __contains__(self, key) -> bool:
        self._fill(key)
        return dict.__contains__(self, key)

    def get(self, key, default=None):
        self._fill(key)
        return dict.get(self, key, default)

    def setdefault(self, key, default=None):
        self._fill(key)
        return dict.setdefault(self, key, default)

    def pop(self, key, *default):
        self._fill(key)
        return dict.pop(self, key, *default)

    def clear(self) -> None:  # geometry_changed: a felszín elavult, a pálya nem
        self._pending.discard("surfaces")
        dict.clear(self)


class LazyPlan(Plan):
    """A Plan, amelynek részei (data, timeline, grid, buildings, shots, track) az első
    hozzáféréskor épülnek fel a PlanContext-ből (#447): egy ellenőrzés csak azt építteti fel, amit
    olvas, így a deklarált függőségek (registry.NEEDS) tévedése sem ad más eredményt, csak lassabb
    lesz. A mezők felülírhatók (a felülírt érték marad); a dataclasses.replace közönséges,
    mezőkkel megadott tervet ad (a segment_plans így használja)."""

    def __init__(self, ctx: PlanContext | None = None, /, **fields):
        self._ctx = ctx
        if ctx is None:  # dataclasses.replace: minden mező megadva
            super().__init__(**fields)
            return
        self.scene_dir = ctx.scene_path.parent
        self.cache = _LazyCache(ctx)
        self.geometry_rev = 0

    def built(self, part: str) -> bool:
        """A rész (PLAN_PARTS) felépült-e már (a felülírt mező is felépültnek számít)."""
        if self._ctx is None:
            return True
        names = {"timeline": ("timeline",), "geometry": ("grid", "buildings"),
                 "track": ("track",)}[part]
        return self._ctx.has(part) or all(f"_f_{n}" in self.__dict__ for n in names)

    def build(self, parts=PLAN_PARTS) -> None:
        """A részek felépítése most (mérés: a tools/plan_check_profile.py)."""
        if self._ctx is not None:
            self._ctx.build(parts)


def _lazy_field(name: str, get):
    def getter(self):
        try:
            return self.__dict__[f"_f_{name}"]
        except KeyError:
            return get(self._ctx)

    def setter(self, value):
        self.__dict__[f"_f_{name}"] = value

    return property(getter, setter)


for _name, _get in (("data", lambda c: c.data), ("timeline", lambda c: c.timeline),
                    ("grid", lambda c: c.geometry()[0]),
                    ("buildings", lambda c: c.geometry()[1]), ("shots", lambda c: c.shots),
                    ("track", lambda c: c.tracks()[0])):
    setattr(LazyPlan, _name, _lazy_field(_name, _get))
del _name, _get


# --- vetítés ---

def plan_aspect(plan: Plan) -> float:
    """A terv képaránya (szélesség / magasság) a formátum felbontásából (nyilvános: a
    mérőeszközök is ezt használják, Fowler/Google k3 P3-3)."""
    w, h = layout(plan.meta.get("format")).resolution
    return w / h


_aspect = plan_aspect  # a modul belső hívásai és a régebbi eszközök


def _clock(plan: Plan, frame: float) -> str:
    t = plan.timeline.seconds_at(frame)
    year = plan.timeline.year_at(frame)
    return f"{mmss(t)} (kocka {round(frame)}, {year:.0f})"


def _vclock(plan: Plan, frame: float) -> str:
    """Mint a _clock, a videó idejével is (a nyitással; 4. review, GR4-5: a néző a videót látja)."""
    video = video_intro_s(plan) + plan.timeline.seconds_at(frame)
    return f"{_clock(plan, frame)}, videó {mmss(video)}"


# --- kamera ---

def apparent_speed(ka: CameraKey, kb: CameraKey, fps: int) -> float:
    """A kép látszó változása két kocka közt (1/s): a kamera oldalirányú elmozdulása a
    célponttávolsághoz mérve, és a közelítés/távolodás aránya (logaritmikusan: a kétszeresre
    hátrálás ugyanannyi, akárhonnan indul), ezek eredője. Az egyenes kizoomolás így nem
    számít gyors oldalmozgásnak."""
    return apparent_change(ka.location, ka.target, kb.location, kb.target) * fps


def _speeds(track: dict[int, CameraKey], fps: int):
    frames = sorted(track)
    speed, turn = {}, {}
    for a, b in zip(frames, frames[1:], strict=False):
        ka, kb = track[a], track[b]
        speed[b] = apparent_speed(ka, kb, fps)
        da = _unit([t - c for t, c in zip(ka.target, ka.location, strict=True)])
        db = _unit([t - c for t, c in zip(kb.target, kb.location, strict=True)])
        dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(da, db, strict=True))))
        turn[b] = math.degrees(math.acos(dot)) * fps
    return speed, turn


def segment_plans(plan: Plan) -> list[Plan]:
    """A terv a vágások közti szakaszonként (Timeline.segments, 2026-11-09): a szakasz kockái és
    a simítatlan pályája; a kockapárokat mérő ellenőrzések így a vágáson át nem mérnek (ott a póz
    szándékosan ugrik), a repülő átmeneteket viszont ugyanúgy mérik. Vágás nélkül maga a terv.
    A plan_check szakaszolásának egyetlen helye (Fowler/Google P1-2): a több kockán mérő
    ellenőrzések a `by_segment`-tel (a check_all-ban), a kockánkénti sebesség a
    `segment_speeds`-zel, a képmozgás (`_motion`) a `Timeline.crosses_cut`-tal."""
    tl = plan.timeline
    closing = tl.closing_rewind_render_frames()
    if not tl.cuts and not closing:
        return [plan]
    raw = plan.cache.get("raw_track", plan.track)
    # a saját záró visszatekerés (Szfv k16, #547) külön kép: a film vége után jön, nem a
    # prológus után (a renderazonosítója mégis a prológusé után következik)
    spans = [*tl.segments(), *([(closing[0], closing[-1])] if closing else [])]
    return [replace(plan, track={f: k for f, k in plan.track.items() if a <= f <= b},
                    cache={"raw_track": {f: k for f, k in raw.items() if a <= f <= b}})
            for a, b in spans]


def by_segment(plan: Plan, check: "Callable[[Plan], list[str]]") -> list[str]:
    """A `check` a vágások közti szakaszonként (segment_plans), a hibák egy listában."""
    return [p for sub in segment_plans(plan) for p in check(sub)]


def segment_speeds(plan: Plan) -> dict[int, float]:
    """Kockánként a látszó sebesség (`_speeds`, a kocka és az előző közt) szakaszonként
    (segment_plans): a vágás kockáján nincs érték (a póz ugrása nem mozgás; Codex P2-4: a
    check_timing a vágást 120 1/s-os kameramozgásnak mérte). Gyorsítótárazva."""
    if (speed := plan.cache.get("segment_speed")) is None:
        fps = plan.timeline.fps
        speed = {f: v for sub in segment_plans(plan) for f, v in _speeds(sub.track, fps)[0].items()}
        plan.cache["segment_speed"] = speed
    return speed


def _effect_point(e, grid: HeightGrid):
    if e.kind == "fleet" and e.paths:  # a flotta a vonala végén horgonyoz (citylapse.fleet)
        x, y = e.paths[0][-1]
    elif e.paths:  # út, gát: a nyomvonal közepe
        line = e.paths[len(e.paths) // 2]
        x, y = line[len(line) // 2]
    elif e.from_x is not None and e.kind in ("wall", "dyke"):
        x, y = (e.x + e.from_x) / 2, (e.y + e.from_y) / 2
    else:
        x, y = e.x, e.y
    return x, y, grid.sample(x, y)


def year_dim_report(plan: Plan) -> list[str]:
    """A halvány évszám szakaszai filmidővel (k21 P2-2): a kész próbán ezeken kell szürkének
    lennie (tools/plan_check.py kiírja)."""
    tl = plan.timeline
    return [f"{mmss(tl.seconds_at(a))}–{mmss(tl.seconds_at(b))} ({tl.year_at(a):.0f}, "
            f"{(b - a) / tl.fps:.1f} s)" for a, b in tl.year_dim_spans()]


# --- a feliratok a képen ---

def _label_items(plan: Plan, frame: int, lift: float):
    tl = plan.timeline
    visible = tl.visible_labels_at(frame)
    return [(i, lb.lines, lb.near, (lb.x, lb.y,
                                   plan.grid.sample(lb.x, lb.y) + lb.base_m + lift + lb.lift_m,
                                   plan.grid.sample(lb.x, lb.y) + lb.base_m), lb in visible)
            for i, lb in enumerate(tl.labels)]


LABEL_LIFT_M = 25.0  # = blender/scenekit/overlay.LABEL_LIFT_M (a címke a talaj fölött)


LABEL_SEEN_ALPHA = 0.3  # ennél átlátszóbb címke nem számít megjelentnek (k14, #56)


def _label_motion(plan: Plan) -> dict[int, dict[int, float]]:
    """Címkénként (sorszám) a mozgás szerinti átlátszósági szorzó kockánként – a runtime-mal
    azonos `labels.label_motion` (k19, arXiv-k19 P1-3: a címke a saját képi sebessége szerint
    látszik, nem a kamera nyugalma szerint); gyorsítótárazva."""
    if "label_motion" in plan.cache:
        return plan.cache["label_motion"]
    from .. import blender_contract as c
    from ..labels import track_label_motion

    frames = sorted(plan.track)
    poses = [(plan.track[f].location, plan.track[f].target) for f in frames]
    anchors = {item[0]: item[3] for item in _label_items(plan, frames[0], LABEL_LIFT_M)}
    weights = track_label_motion(plan.timeline, anchors, frames, poses, contract=c,
                                 lens_mm=plan.meta["camera"]["lens_mm"],
                                 lay=layout(plan.meta.get("format")))
    out = {i: dict(zip(frames, w, strict=True)) for i, w in weights.items()}
    plan.cache["label_motion"] = out
    return out


def _label_placement(plan: Plan, i: int, f: int):
    """(átlátszóság, a felirat horgonya a feliratsíkon) – mint a _label_alpha; a horgony None,
    ha a címke nincs a képen; None: a kockának nincs kamerapózosa."""
    from .. import blender_contract as c
    from ..labels import label_fade, label_scale, place_labels, title_box
    from ..photos import photo_cover

    tl, k = plan.timeline, plan.track.get(f)
    if k is None:
        return None
    lay = layout(plan.meta.get("format"))
    # mint a runtime: a saját képi sebessége szerint (label_motion), és a felirat nélküli
    # záráskor elhalványul
    calm = {j: label_scale(w[f], f, clear_frame=tl.closing_clear_frame(),
                           clear_fade=c.LABEL_CLEAR_FADE, frame_end=tl.frame_end)
            for j, w in _label_motion(plan).items()}
    placed = place_labels(
        _label_items(plan, f, LABEL_LIFT_M), cam=k.location, target=k.target,
        lens_mm=plan.meta["camera"]["lens_mm"], overlay_lens_mm=c.OVERLAY_LENS_MM,
        ref_distance=c.LABEL_REF_DISTANCE, near=c.LABEL_NEAR, fade=c.LABEL_FADE,
        size=lay.label_size, safe=lay.safe, caption_left=lay.aligns.get("caption") == "LEFT",
        caption_top=lay.caption[0][1] > 0, max_labels=c.MAX_LABELS, alpha_scale=calm)
    if i not in placed:
        return 0.0, None
    # mint a runtime (labels.label_fade): a középső prológuscím mögött halványul (#56)
    w = tl.title_weight(f)
    lb = tl.labels[i]
    return label_fade(placed[i][0], cover=photo_cover(tl, f), title_w=w, top=placed[i][1],
                      box=title_box(lay), text=lb.lines, size=lay.label_size), placed[i][1]


# TikTok: a jobb oldali gombsor és az alsó leírás alá ne kerüljön fontos elem (az 1 m-es
# feliratsíkon, a kép közepe 0,0; docs/tiktok-youtube-valtozatok.md 2.)
# fontos elem x 120–960, y 240–1260 px között (1080×1920); TikTok-k1 (2026-11-03): y 840 px alatt
# x 900 px-ig (a gombsor), és a bal szél is számít (a zóna vízszintesen szimmetrikus: 120 = 1080 −
# 960). A síkkoordináták a függőleges elrendezésből (px_to_plane, review #7).
TIKTOK_UI = {"right": px_to_plane(layout("vertical"), 960, 0)[0],
             "bottom": px_to_plane(layout("vertical"), 0, 1260)[1],
             "top": px_to_plane(layout("vertical"), 0, 240)[1],
             "low": px_to_plane(layout("vertical"), 0, 840)[1],
             "right_low": px_to_plane(layout("vertical"), 900, 0)[0]}


def _photo_size(path: Path) -> tuple[int, int] | None:
    """A JPEG (szélesség, magasság) pixelben (a SOF-blokkból, stdlib)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker, size = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return (w, h) if h else None
        i += 2 + size
    return None


def landmark_growth(plan: Plan) -> dict[int, tuple[float, float]]:
    """A fejezethez rendelt műemlékek (`landmark.chapter`) kinövése évben: azonosító → (kezdet,
    vég) a sor saját évéből és `grow_years`-éből (a renderrel közös grow_years_of). Review Google
    (TikTok-k6 #319): eddig a fix LANDMARK_BUILD_AT/LANDMARK_GROW_YEARS-ből mért."""
    from ..timeline import grow_years_of

    return {b["id"]: (b["year"] - grow_years_of(b), b["year"]) for b in plan.buildings
            if (b.get("landmark") or {}).get("chapter") is not None}


def _first_stock_year(plan: Plan, rows: list[dict]) -> float:
    """A sorok legkorábbi éve, de legalább a film kezdőéve (Fowler 5). TikTok-k4 (#299): a film
    előtt kész ház éve a kezdőév előtti (scene._pre_start_clock), a kezdőév fejezetéhez tartozik."""
    return max(min((r["year"] for r in rows), default=0.0), plan.timeline.keys[0][1])


STREET_STEP_MAX = 0.05  # egy kódlépésben (1,25 s) legfeljebb a teljes városi úthálózat ennyi része


def _extent_pixel(img, extent, x: float, y: float) -> bytes | None:
    """A `extent`-et (x0, y0, x1, y1; észak felül) lefedő dekódolt PNG pixele az (x, y) helyen
    (minden csatorna), vagy None a képen kívül (Fowler k21-1 #4)."""
    x0, y0, x1, y1 = extent
    i = int((x - x0) / (x1 - x0) * img.width)
    j = int((y1 - y) / (y1 - y0) * img.height)
    if not (0 <= i < img.width and 0 <= j < img.height):
        return None
    o = (j * img.width + i) * img.channels
    return img.data[o:o + img.channels]


POP_DECLINE_MIN = DECLINE_MIN  # ennél nagyobb népességcsökkenés alatt … (scene.decline_spans)


def _in_frame(q) -> bool:
    """A vetített pont (screen_motion.project: 0..1 képarány) a képen van-e."""
    return bool(q) and 0.0 <= q[0] <= 1.0 and 0.0 <= q[1] <= 1.0


def _footprint_centre(bl: dict) -> tuple[float, float]:
    """Az épület alaprajzának középpontja (review Fowler 8: a vetítések közös segédje)."""
    from ..geo import centroid

    return centroid([tuple(q) for q in bl["footprint"]])


# TikTok-k3 (#288, kritika-tiktok-k2 P3-1: a horogban a változás a város peremén látszott, a
# középen álló város alig változott): a visszatekerés első HOOK_S-ában eltűnő épületek közül
# legalább ennyi része a kép belső 60%-ára vetül (a változás a kép közepén is látszik)
HOOK_S = 2.0


def effect_done_frame(tl, e) -> float:
    """Az effekt látható eseményének vége (kocka; k14 Fowler #8: a kinövés-ellenőrzés és az
    „előbb az esemény” közös képlete): a műemlék kinő, a mobilgát feláll, a töltés kinő, a
    kiemelt út végigrajzolódik; a többi effektnél az effekt vége."""
    from ..embankment import DYKE_RISE_SHARE, wall_phases
    from ..monument import rise_frames

    start, end = tl.effect_frames(e)
    if e.kind == "monument":
        return rise_frames(tl, e)[1]
    if e.kind == "wall":
        return wall_phases(start, end)["up"][1]
    if e.kind == "dyke":
        return start + DYKE_RISE_SHARE * (end - start)
    return end


def _focus_targets(plan: Plan, shot: dict) -> list[dict]:
    """A fejezet kiemelt épületei (mint a focus.focus_windows): a `focus_id`, illetve a
    `focus_kind` típusú házak a célpont `focus_radius` körzetében."""
    from ..focus import FOCUS_KIND_RADIUS_M, matches_focus_kind
    from ..geo import centroid

    out = [bl for bl in plan.buildings if bl.get("id") == shot.get("focus_id")]
    if kind := shot.get("focus_kind"):
        reach = shot.get("focus_radius", FOCUS_KIND_RADIUS_M)
        out += [bl for bl in plan.buildings if matches_focus_kind(bl, kind) and math.dist(
            centroid([tuple(p) for p in bl["footprint"]]), focus_centre(shot)) <= reach]
    return out


INNER_60 = (0.2, 0.8)  # a kép belső 60%-a (képarányban): a téma és a kinövő csoport közepe itt


class ScreenBox(NamedTuple):
    """Világpontok vetülete a képen (0..1): a látszó pontok és a befoglaló doboz."""
    pts: list
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def centre(self) -> tuple[float, float]:
        return (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2

    def centred(self, inner: tuple[float, float] = INNER_60) -> bool:
        lo, hi = inner
        mx, my = self.centre
        return lo <= mx <= hi and lo <= my <= hi

    def within(self, inner: tuple[float, float] = INNER_60) -> bool:
        lo, hi = inner
        return lo <= self.x0 and self.x1 <= hi and lo <= self.y0 and self.y1 <= hi


def _screen_box(plan: Plan, key, points) -> ScreenBox | None:
    """A világpontok (x, y, z) vetülete a `key` kameraállásból és a befoglaló doboza; ha egy sem
    látszik, None (review F8: a subject_share és a check_group_centred közös vetítése)."""
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    pts = [q for p in points if (q := project(key, p, lens_mm=lens, aspect=aspect))]
    if not pts:
        return None
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    return ScreenBox(pts, min(xs), min(ys), max(xs), max(ys))
SUBJECT_SHARE = 0.5  # a cím ablakának legalább ennyi kockáján …
SUBJECT_STEP = 3


def grown_top(bl: dict, now: float) -> float:
    """Az épület legmagasabb pontja (z) a `now` évben, a renderrel közös paraméterezéssel és
    kinövéssel (grow.GrowRow.peak: a massing, a toronysisak és az eresz is; review C1, Codex
    re-review R2)."""
    from ..grow import GrowRow

    return GrowRow.from_row(bl).peak(now)


def grown_share(bl: dict, now: float) -> float:
    """Az épület kinövésének része a `now` évben (0: alap, 1: teljes magasság, GrowRow.full_top)."""
    from ..grow import GrowRow

    full = GrowRow.from_row(bl).full_top() - bl["base_z"]
    return (grown_top(bl, now) - bl["base_z"]) / full if full > 0 else 1.0


def effect_visible_frame(tl: Timeline, e) -> float:
    """Az effekt első látható kockája, ahogy a Blender kulcsolja: a kiemelt útnál a szellemterv
    beúszása (timeline.route_ghost_keys), a kereszt kinövésének kezdete (monument.rise_frames),
    a többinél az effekt kezdete (timeline.effect_frames)."""
    from ..monument import rise_frames
    from ..timeline import route_ghost_keys

    start, end = tl.effect_frames(e)
    if e.kind == "route" and e.paths:
        return route_ghost_keys(start=start, end=end, fps=tl.fps, first=tl.frame_start)[0][0]
    if e.kind == "monument":
        return rise_frames(tl, e)[0]
    return start


def _output(plan: Plan) -> dict:
    return post_output(plan.scene_dir)


def _intro(plan: Plan) -> IntroParts:
    return intro_frames(plan.timeline, _output(plan))


def video_frame_order(plan: Plan) -> list[int]:
    """A kész videó kockái timeline-kockában (scripts/compose.py sorrendjében): a nyitás
    (a mai város `intro.hold_s`-ig, majd a prológus), a film, a saját záró visszatekerés (Szfv
    k16, #547; a régi, filmkockákat visszajátszó zárás nincs benne), az epilógus
    (post.epilogue_plan)."""
    from ..post import epilogue_plan

    tl, out = plan.timeline, _output(plan)
    pro = tl.prologue_render_frames()
    epi = epilogue_plan(pro, fps=tl.fps, **out["epilogue"]) if pro and out.get("epilogue") else []
    # a cím a film első kockáján (video_time.intro_frames)
    return [*_intro(plan).order, *range(tl.frame_start, tl.frame_end + 1),
            *tl.closing_rewind_render_frames(), *epi]


# --- kritika-k8 (2026-10-29): a kritikus pontjai, amiket a korábbi ellenőrzések nem fogtak ---

TITLE_FLOW = 0.002  # a látható cím alatt (a cím végéig) ennyinél nem mozdulhat többet


def _surface(plan: Plan, frame: int) -> Surface:
    """A kocka évtizedének felszíne (terep, víz, az évtized végén álló házak teteje),
    gyorsítótárazva (`screen_motion.bucket_surface`, mint a scene.slow_fast_travels)."""
    return plan_surfaces(plan).surface(plan.timeline.year_at(frame))


def plan_surfaces(plan: Plan) -> SurfaceCache:
    """A terv felszíncache-e (#446): a load_plan a kamerapálya illesztésével közösen építi, és
    ugyanazon a geometrián több terv is megoszthatja (`plan.cache["surfaces"]`). Ha a terv
    terepe vagy házlistája már nem az, amire épült (csere, `append`, `Plan.geometry_changed()`),
    újat épít; a helyben módosított tartalmat a check_all elején a `verify()` fogja meg."""
    from ..camera_plan import ROOF_MARGIN

    got = plan.cache.get("surfaces")
    water = plan.meta["water_level"]
    rev = getattr(plan, "geometry_rev", 0)  # a tesztek névtér-álterve is
    # Szfv k16 (#547): a magas nagytotál képmozgása is mérhető (`camera.far_motion_m`; alapból 0)
    far = float(plan.meta.get("camera", {}).get("far_motion_m", 0.0))
    if got is None or not got.verifiable or getattr(got, "far_march", 0.0) != far \
            or not got.matches(plan.grid, water, plan.buildings, ROOF_MARGIN, revision=rev):
        got = plan.cache["surfaces"] = SurfaceCache(plan.grid, water, plan.buildings,
                                                    ROOF_MARGIN, revision=rev,
                                                    verifiable=True, far_march=far)
    return got


def _motion(plan: Plan, frames, bare: bool = False) -> dict[int, tuple[float, float]]:
    """Kockánként (medián, becslés) a következő kockára (`screen_motion.frame_motion`); a
    mérhetetlen kocka kimarad. A több ellenőrzés ugyanazt a kockát kéri: gyorsítótár. A `bare`
    (Szfv k13, #530) az alsó becslés (a részletszegény terep WEIGHT_BARE súllyal)."""
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    cache = plan.cache.setdefault("flow_bare" if bare else "flow", {})
    out, fr = {}, plan_frames(plan)  # #452: a kamerabázis és az év a képkocka-táblából
    for f in frames:
        if f not in cache:
            a, b = plan.track.get(f), plan.track.get(f + 1)
            if plan.timeline.crosses_cut(f, f + 1):  # a vágás (a póz ugrik) nem képmozgás
                a = None
            cache[f] = None if a is None or b is None else frame_motion(
                a, b, plan_surfaces(plan).surface(fr.year(f)), lens_mm=lens, aspect=aspect,
                ray_base=fr.ray_basis(a), project_base=fr.project_basis(b), bare=bare,
                year=fr.year(f) if bare else None)  # Szfv k14: a kocka évében álló házak
        if cache[f] is not None:
            out[f] = cache[f]
    return out


def screen_flow(plan: Plan, frames) -> dict[int, float]:
    """Kockánként a kép rácspontjainak elmozdulása a következő kockára (a mediánja, a
    képszélesség arányában). Ez a közeli tetők gyors suhanását is látja, amit a
    célponttávolsághoz mért `apparent_speed` nem (kritika-k8 P1-1)."""
    return {f: v[0] for f, v in _motion(plan, frames).items()}


# k19 (#152, konkurencia-k18 P2-2): a fejezetcím megjelenése előtti ennyi másodpercben …
EASE_WINDOW_S = ARRIVAL_WINDOW_S  # (közös a kamerapálya illesztésével, camera_plan)
# … ennyiig: alatta a kép már áll (a megállás sodródása 0,1 körül; a tools/change_density.py
# „hirtelen megállása” ≥ 5-ről 1,5 alá esés)
EASE_FLOOR = ARRIVAL_FLOW_FLOOR


def video_length_s(plan: Plan) -> float:
    """A kész videó hossza (s): a teljes kockasorrend (video_frame_order: nyitás, film, epilógus;
    Codex re-review P3) és a compose.py lezárása – záróképernyő, illetve az elsötétülés utáni
    fekete (video_time.video_tail_s; Codex re-review 2, P3)."""
    from ..video_time import video_tail_s

    return len(video_frame_order(plan)) / plan.timeline.fps + video_tail_s(_output(plan))


def video_intro_s(plan: Plan) -> float:
    """A film előtti nyitás hossza a kész videóban (s; a visszatekerés és a szünet)."""
    return len(_intro(plan).order) / plan.timeline.fps


HUD_DIGITS = 6  # az évszám és a lakosság dobozának szélessége (karakter; „27 534”)


def hud_era_texts(tl: Timeline) -> list[str]:
    """A HUD minden lehetséges korszakszövege: a korszakok rövid neve, és a megállókon
    (`places`) a korszak · városrész (mint a Timeline.era_text)."""
    from ..timeline import PLACE_SEP

    def name(e):
        return (e.label or e.name) if e else ""

    return [name(e) for e in tl.eras] + [
        PLACE_SEP.join(p for p in (name(tl.era_at(y)), place) if p)
        for y, place in tl.places.items()]


def _union(a: tuple[float, float, float, float], b: tuple[float, float, float, float]
           ) -> tuple[float, float, float, float]:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def hud_boxes(lay, tl: Timeline, frame: float | None = None, title: str = ""
              ) -> dict[str, tuple[float, float, float, float]]:
    """A HUD dobozai (1 m-es síkon) névvel: évszám, korszak, lakosság és – ha `title` meg van
    adva – a városnév; csak a meglévők. A korszakdoboz a zászlótól a `frame` kockán kiírt
    korszak(· hely) szöveg végéig tart (`frame` nélkül a leghosszabb lehetségesig), ugyanazzal a
    szélességmodellel, mint a check_place_names (k22, Google #6: eddig fix 18 karakter volt, és
    nem nőtt a „ · ÓVÁROS”-sal).

    TikTok-k1 review #3: a szövegek függőlegesen középre igazítottak (overlay.text_object
    `align_y="CENTER"`), ezért a doboz y ± méret/2 (eddig y … y + méret: fél betűmérettel
    feljebb); a korszakdoboz a zászlót a keretével együtt (FLAG_H, FLAG_EDGE), a lakosságé az
    ember-ikont (ICON_BOX) is magában foglalja; a középre igazított évszám (`aligns`) a horgony
    körül áll. 4. review (CR4-2): a felső sor (korszak, zászló, a sorában álló lakosság és ikonja)
    a runtime-mal közös emelt helyén (top_row_positions, Timeline.hud_row_lift); `frame` nélkül a
    film legnagyobb emelésével (a legrosszabb eset: a sor felfelé mozdul)."""
    from ..blender_contract import (
        ERA,
        FLAG_EDGE,
        FLAG_H,
        FLAG_W,
        ICON_BOX,
        POPULATION,
        POPULATION_ICON,
        icon_x,
        top_row_positions,
    )
    from ..labels import LABEL_EM_W

    if frame is not None:
        lift = tl.hud_row_lift(lay, frame)
    else:
        lift = 0.0 if lay.soft_bands else max(
            (tl.hud_row_lift(lay, f) for f in range(tl.frame_start, tl.frame_end + 1)),
            default=0.0)
    pos = top_row_positions(lay, lift)
    boxes = {}
    for name in ("title", "year", "era", "population"):
        if not hasattr(lay, name) or (name == "title" and not title):
            continue
        (x, y), size = getattr(lay, name)
        y = {"era": pos[ERA], "population": pos[POPULATION]}.get(name, y)
        y0, y1 = y - size / 2, y + size / 2
        if name == "title":  # balra igazítva (overlay.build_overlay_scene)
            boxes[name] = (x, y0, x + len(title) * LABEL_EM_W * size, y1)
            continue
        if name == "era":
            chars = (len(tl.era_text(frame)) if frame is not None
                     else max(map(len, hud_era_texts(tl)), default=0))
            flagged = any(e.flag for e in tl.eras)
            box = (x, y0, era_text_x(lay, flagged) + chars * LABEL_EM_W * size, y1)
            if flagged:  # a zászló a horgonytól jobbra, függőlegesen a szöveg közepén
                e = FLAG_EDGE * FLAG_H
                fy = pos["flag"]
                box = _union(box, (x - e, fy - FLAG_H / 2 - e, x + FLAG_W + e,
                                   fy + FLAG_H / 2 + e))
            boxes[name] = box
            continue
        w = size * HUD_DIGITS * LABEL_EM_W
        align = lay.aligns.get(name)
        x0 = (x - w / 2 if align == "CENTER" else
              x if (align == "LEFT" or x < 0) else x - w)
        box = (x0, y0, x0 + w, y1)
        if name == "population":  # az ember-ikon a (legszélesebb) szám előtt
            ix = icon_x("0" * (HUD_DIGITS - 4) + " 000", lay)
            iy = pos[POPULATION_ICON]
            box = _union(box, (ix + ICON_BOX[0], iy + ICON_BOX[1], ix + ICON_BOX[2],
                               iy + ICON_BOX[3]))
        boxes[name] = box
    return boxes


# a régi, privát név (a családmodulok, a tesztek és az archív eszközök hívják; k4, Fowler P2-5:
# a modulhatáron kívül a nyilvános `hud_boxes`)
_hud_boxes = hud_boxes
