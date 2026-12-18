"""Városfüggetlen fejezetkép-optimalizáló (#448): képcél → ajánlott póz, két lépcsőben.

A kézi pózkeresés (tools/szfv_shot_search.py, szfv_meadow_probe.py) minden pózra teljes
kamerapályát és plan_check-et futtatott, és a rétarányt a hibaüzenetből regexszel fejtette vissza;
a Székesfehérvár k3 1543-as képe három kereséssel kb. 1,5 óra ügynökidő volt. Ez a motor:

1. **Képcél** (`plan_check.shot_goals`, config._check_shot_goals): a fejezet éve, a téma (az év
   eseménye – `{"event": "army"|"fire"|"flood"}` –, egy épület – `{"landmark": osm_id}` – vagy egy
   pont – `{"lat", "lon", "radius"}`), a rétarány-határ (`meadow_max`), a mocsár legkisebb része
   a látható terepen (`marsh_min`, k4 #459; a plan_check „a mocsár a fejezetképen” is
   ellenőrzi), a címkék helye a képen (`labels`: [{text, box}]) és
   a keresési korlátok (`search`). A tárgy súlypontja a kép középső 40%-ában (k5 #475), a
   nyílfej a belső 80%-ban és távol a HUD-tól (#462, #467; citylapse.subject_frame) – minden
   képcél feltétele.
   A teljes lépcső és az írás kapuja (`full`, `verify`, `write_check`) a képcélt a konfig
   `plan_check.shot_goals`-ába teszi (`with_goal`), így a plan_check ugyanazt a célt ellenőrzi.
2. **Olcsó állóképszűrés** (`Engine.quick`): a cím közepének kockáján a beállás álló pózával
   (camera.shot_pose) mér, pálya nélkül: a téma pontjai a kép belsejében, a nyílfej mérete, a nap
   iránya (ellenfény), a takarás (sugár a témapontig), a címkék a dobozukban, és – csak ha ezek
   rendben – a rétarány (plan_check.meadow_share). Pózonként néhány ms–tized s.
3. **Teljes ellenőrzés** (`Engine.full`): csak a döntősökre a teljes kamerapálya (plan_tracks, a
   prológus lebukásával) és a képhez kötött plan_check-ellenőrzések; a mért számok a
   plan_check.measure-ből (stabil azonosítók), nem a hibaszövegből.

A jelöltek eredménye pózonként egy JSONL-cache-be kerül (a kulcs: a scene.json, a képcél, az
ellenőrzések és a motor verziója), így a megszakított keresés folytatható. A párhuzamosság
korlátozott ProcessPool, workerenként egyszer betöltött geometriával (Engine).

Korlát: a pálya a scene.json idővonalán (kulcsok, fejezetablakok) fut, a kinövések filmidőhöz kötött
része a pózzal nem mozog; a végső szám a prepare_scene + plan_check-é. A mérőszám kijátszható
(Codex: egy közeli házcsoport kevés rétet mutat, mégis rosszul meséli a fejezetet), ezért a
döntősök teljes ellenőrzése és a vizuális átnézés kötelező; a konfigba csak `--write`-tal kerül.
"""

import copy
import hashlib
import itertools
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .subject_frame import SUBJECT_EVENTS

ENGINE_VERSION = 9  # 9: k8 #501 – a tűz–cím mérés a lángok óráján és burkán;
# 4: #462/#467 – a tárgy súlypontja, a nyílfej a belső részen, távol a HUD-tól;
# 5: a HUD-távolság a vetített fej és a doboz pontos távolsága, a `marsh_min` (Codex k4);
# 6: a tárgy súlypontja a középső 40%-ban (k5 #475, subject_frame.SUBJECT_BOX); 7: a telepesek és
# a nyitókép visszatekerésének ellenőrzései (k6, Fowler k5 P2-4); 8: a téma nem ér a címsávba
# (k7 #494)
# a képhez kötött plan_check-ellenőrzések (a tools/szfv_shot_search.py listája, #415)
SHOT_CHECKS = ("üres rét", "címkék megjelenése", "a tűz terjed", "a téma nincs takarásban",
               "a cím témája látszik", "a feliratban megnevezett hely látszik",
               "a fejezet témája a képen nő", "események a képen", "címke a téma előtt",
               "címkék helye és szövege", "a kinövő téma a képen", "tűz közepe a csúcs után",
               "a téma egészben a képen", "a kinövő házak a képen",
               "a kinövő csoport a kép belsejében", "a téma mérete",
               "a kiemelt épületek telefonon is nagyok",
               "a fejezetcímke nem ül a fejezet épületein", "a fotó nem takarja a témát",
               "a templom a képen nő ki", "ellenfény", "egyszerre megjelenő terület",
               "címke olvasási ideje", "a téma a kép belső részén",
               "a téma nem ér a címsávba",  # k7 (#494)
               # k6 (Fowler k5 P2-4): a 972-es ajánlott póz ezen bukott a teljes plan_checkben
               "a telepesek az ősi úton")
# k6 (Fowler k5 P2-4): az első fejezet póza a visszatekerés végpontja is – a pályája ott fordul; a
# 972-es ajánlott pózok ezeken buktak a teljes plan_checkben (4:16–4:17, a visszatekerés vége)
# a plan_check csak vágásos filmen regisztrálja őket (registry: `timeline.cuts`)
CUT_SHOT_CHECKS = frozenset({"a fejezet témája a képen nő", "álló téma a közeli képen",
                             "a közeli kép évüteme", "érkezés a témára", "a téma egészben a képen",
                             "a flotta a képen horgonyoz"})
OPENING_CHECKS = ("hirtelen irányváltás", "kamera mozgása", "megfordulás menet közben")
FRONT_CHECKS = ("frontnyíl", "a front tüze", "a front romjai", "a nyíl nem takarja a lángokat",
                "a frontnyíl távol a HUD-tól")
MARSH_CHECK = "a mocsár a fejezetképen"  # a `marsh_min` képcél plan_check-ellenőrzése (#459)
SUBJECT_KINDS = ("event", "landmark", "point")
EVENT_KINDS = SUBJECT_EVENTS  # a képcél eseménytémái (config._check_shot_goals)
DEFAULT_SEARCH = {"distance": [800, 1600], "distance_step": 100, "pitch": [50, 70],
                  "pitch_step": 5, "heading": [0, 345], "heading_step": 15, "offset_m": 300,
                  "offset_step_m": 150, "finalists": 6, "refine": 8, "borderline": 2,
                  "margin": 0.05, "max_occluded": 0.25, "meadow_slack": 0.05}
SEARCH_KEYS = frozenset(DEFAULT_SEARCH)
GOAL_KEYS = frozenset({"year", "subject", "meadow_max", "marsh_min", "labels", "search", "checks"})
# a határeset (Codex #448 P2-6): a quick csak ezeken a sávokon belül utasította el – az álló kép
# és a teljes pálya kamerája eltér, ezért ezek közül a legjobb `borderline` darab teljes mérést kap
BORDER_SUN_DEG = 10.0
BORDER_HEAD = 1.25
BORDER_MEADOW = 0.05
BORDER_INSIDE = 0.8
BORDER_BOX = 0.05  # #462: a súlypont / a nyílfej ennyivel (tengelyenként) a belső rész szélén túl
OCCLUSION_M = 20.0  # a téma pontja takart, ha a sugár ennyivel előtte felszínt ér
LABEL_BOX = (0.05, 0.05, 0.95, 0.95)


# --- a képcél ---

@dataclass(frozen=True)
class Goal:
    """Egy fejezet képcélja (a modul leírása, 1. pont); `spec` a konfig eredeti eleme."""

    year: float
    subject: dict
    meadow_max: float
    labels: tuple = ()
    marsh_min: float = 0.0  # k4 (#459): a látható terep legalább ekkora része mocsár (0: nincs)
    search: dict = field(default_factory=dict)
    checks: tuple = ()
    spec: dict = field(default_factory=dict, compare=False)

    @classmethod
    def from_spec(cls, spec: dict, cfg: dict | None = None) -> "Goal":
        """A konfig eleméből (a config._check_shot_goals már ellenőrizte); a `meadow_max`
        alapja a fejezet `plan_check.meadow_accepted` határa, különben config.MAX_MEADOW."""
        from .config import MAX_MEADOW, pc_entries
        from .shot_checks import is_chapter_year

        limit = next((e["max"] for e in pc_entries(cfg or {}, "meadow_accepted")
                      if is_chapter_year(e["year"], [spec["year"]])), MAX_MEADOW)
        return cls(year=spec["year"], subject=dict(spec["subject"]),
                   meadow_max=spec.get("meadow_max", limit),
                   marsh_min=spec.get("marsh_min", 0.0),
                   labels=tuple((lb["text"], tuple(lb.get("box", LABEL_BOX)))
                                for lb in spec.get("labels", [])),
                   search={**DEFAULT_SEARCH, **spec.get("search", {})},
                   checks=tuple(spec.get("checks", [])), spec=spec)

    def digest(self) -> str:
        return hashlib.sha1(json.dumps(
            {"year": self.year, "subject": self.subject, "meadow_max": self.meadow_max,
             "labels": self.labels, "search": self.search, "checks": self.checks,
             "marsh_min": self.marsh_min},
            sort_keys=True, default=list).encode()).hexdigest()[:12]


def goals_from_config(cfg: dict) -> list[Goal]:
    """A konfig `plan_check.shot_goals` képcéljai."""
    return [Goal.from_spec(s, cfg) for s in (cfg.get("plan_check") or {}).get("shot_goals", [])]


@dataclass(frozen=True)
class Pose:
    """A felvétel célpontja (a jelenet méterei), távolsága, dőlése és iránya."""

    x: float
    y: float
    distance: float
    pitch: float
    heading: float

    def key(self) -> str:
        return (f"{self.x:.1f},{self.y:.1f},{self.distance:g},{self.pitch:g},"
                f"{self.heading % 360:g}")

    @classmethod
    def from_key(cls, text: str) -> "Pose":
        return cls(*(float(v) for v in text.split(",")))

    def shot(self) -> dict:
        return {"x": round(self.x, 1), "y": round(self.y, 1), "distance": self.distance,
                "pitch": self.pitch, "heading": self.heading % 360}


def _frange(lo: float, hi: float, step: float) -> list[float]:
    n = max(int(math.floor((hi - lo) / step + 1e-9)), 0)
    return [round(lo + i * step, 6) for i in range(n + 1)]


def grid_poses(goal: Goal, centre: tuple[float, float]) -> list[Pose]:
    """A durva rács a keresési korlátokból (távolság × dőlés × irány × eltolás x, y)."""
    s = goal.search
    off = _frange(-s["offset_m"], s["offset_m"], s["offset_step_m"]) if s["offset_m"] else [0.0]
    return [Pose(centre[0] + ox, centre[1] + oy, d, p, h % 360)
            for d, p, h, ox, oy in itertools.product(
                _frange(*s["distance"], s["distance_step"]), _frange(*s["pitch"], s["pitch_step"]),
                _frange(*s["heading"], s["heading_step"]), off, off)]


def refine_poses(goal: Goal, best: Pose) -> list[Pose]:
    """Helyi finomítás egy jó póz körül: minden tengelyen a fél lépés (a korlátokon belül)."""
    s = goal.search
    out = []
    for dd, dp, dh, dx, dy in itertools.product(
            (-0.5, 0, 0.5), (-0.5, 0, 0.5), (-0.5, 0, 0.5), (-0.5, 0, 0.5), (-0.5, 0, 0.5)):
        d = best.distance + dd * s["distance_step"]
        p = best.pitch + dp * s["pitch_step"]
        if not (s["distance"][0] <= d <= s["distance"][1] and s["pitch"][0] <= p <= s["pitch"][1]):
            continue
        out.append(Pose(round(best.x + dx * s["offset_step_m"]),
                        round(best.y + dy * s["offset_step_m"]), d, p,
                        (best.heading + dh * s["heading_step"]) % 360))
    return out


# --- a mérőmotor (workerenként egyszer) ---

class Engine:
    """A jelenet egyszer betöltve (terep, ültetett házak, felszíncache, konfig)."""

    def __init__(self, config: Path, scene_dir: Path | None = None):
        from .camera_plan import ROOF_MARGIN
        from .config import load_config
        from .geo import LocalProjection
        from .plan_check import HeightGrid, Plan, seat_buildings
        from .screen_motion import SurfaceCache
        from .timeline import Timeline

        self.config = Path(config)
        self.cfg = load_config(self.config)
        self.scene_dir = Path(scene_dir or Path("data") / self.cfg["name"])
        self.scene_bytes = (self.scene_dir / "scene.json").read_bytes()
        self.doc = json.loads(self.scene_bytes)
        meta = self.doc["meta"]
        self.water, kx = meta["water_level"], meta.get("vertical_exaggeration", 1.0)
        self.grid = HeightGrid.from_dict(self.doc["terrain"]).exaggerated(self.water, kx)
        self.buildings = seat_buildings(self.doc["buildings"], self.grid, self.water, kx,
                                        cache=True)
        self.surfaces = SurfaceCache(self.grid, self.water, self.buildings, ROOF_MARGIN,
                                     verifiable=True)
        self.timeline = Timeline.from_dict(self.doc["timeline"])
        self.proj = LocalProjection(meta["center"]["lat"], meta["center"]["lon"])
        self._plan_cls = Plan
        self._subjects: dict = {}

    def scene_digest(self) -> str:
        return hashlib.sha1(self.scene_bytes).hexdigest()[:12]

    # -- a fejezet --
    def chapter(self, goal: Goal):
        """(felirat, a cím közepének kockája, a scene.json felvétele)."""
        from .shot_checks import is_chapter_year

        tl = self.timeline
        cap = next((c for c in tl.captions if is_chapter_year(c.year, [goal.year])), None)
        shot = next((s for s in self.doc["timeline"]["shots"]
                     if is_chapter_year(s["year"], [goal.year])), None)
        if cap is None or shot is None:
            raise ValueError(f"a {goal.year:g}-es fejezetnek nincs felirata vagy felvétele a "
                             "scene.json-ban")
        a, b = tl.caption_window(cap)
        return cap, round((a + b) / 2), shot

    def manual_pose(self, goal: Goal) -> Pose:
        """A scene.json mostani (kézi) póza."""
        s = self.chapter(goal)[2]
        return Pose(s["x"], s["y"], s["distance"], s["pitch"], s["heading"] % 360)

    def subject(self, goal: Goal) -> dict:
        """A téma: `points` (a képen tartandó 3D pontok), `head` (a nyílfej, ha van), `centre`,
        `effect` (az effekt sorszáma, ha van)."""
        if (got := self._subjects.get(goal.digest())) is not None:
            return got
        from .subject_frame import event_subject

        g, subj, out = self.grid.sample, goal.subject, {"head": None, "effect": None}
        if "event" in subj:
            hits = [(i, e) for i, e in enumerate(self.timeline.effects)
                    if e.kind == subj["event"] and abs(e.year - subj.get("year", goal.year)) < 0.5]
            if len(hits) != 1:
                raise ValueError(f"a {goal.year:g}-es {subj['event']} effektből {len(hits)} van")
            i, e = hits[0]
            out["effect"] = i
            # #462: a plan_check „a téma a kép belső részén” tárgya (a front nyila és tüzei, a
            # leégő házak, az árvíz köre) – az állókép ugyanazt méri, mint a plan_check
            got = event_subject(i, e, self.timeline, self.grid, self.buildings)
            pts, out["head"] = got["points"], got["head"]
        elif "landmark" in subj:
            b = next((b for b in self.buildings if b["id"] == subj["landmark"]), None)
            if b is None:
                raise ValueError(f"nincs {subj['landmark']} azonosítójú épület")
            pts = [(x, y, z) for x, y in b["footprint"]
                   for z in (b["base_z"], b["base_z"] + b["height"])]
        else:
            cx, cy = self.proj.to_xy(subj["lat"], subj["lon"])
            r = subj.get("radius", 0.0)
            ring = [(cx + r * math.cos(a), cy + r * math.sin(a))
                    for a in (k * math.pi / 2 for k in range(4))] if r else []
            pts = [(x, y, g(x, y)) for x, y in [(cx, cy), *ring]]
        out["points"] = pts
        out["centre"] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        self._subjects[goal.digest()] = out
        return out

    def label_points(self, goal: Goal) -> list[tuple[str, tuple, tuple]]:
        out = []
        for text, box in goal.labels:
            lb = next((lb for lb in self.timeline.labels if lb.text == text), None)
            if lb is None:
                raise ValueError(f"nincs „{text}” címke a scene.json-ban")
            out.append((text, (lb.x, lb.y, self.grid.sample(lb.x, lb.y)), box))
        return out

    # -- 1. lépcső --
    def static_plan(self, goal: Goal, pose: Pose):
        """Terv, amelynek a cím közepének kockáján a beállás álló póza a kamera."""
        from .camera import CameraKey, Shot, shot_pose

        _cap, f, shot = self.chapter(goal)
        loc, tgt = shot_pose(Shot(pose.x, pose.y, pose.heading, pose.pitch, pose.distance,
                                  shot.get("lift", 15.0)), self.grid.sample(pose.x, pose.y))
        key = CameraKey(f, loc, tgt)
        plan = self._plan_cls(self.doc, self.timeline, self.grid, self.buildings,
                              self.doc["timeline"]["shots"], {f: key}, self.scene_dir)
        plan.cache["surfaces"] = self.surfaces
        return plan, f, key

    def quick(self, goal: Goal, pose: Pose) -> dict:
        """Az olcsó állóképszűrés mérései és a döntés (`ok`, `why`), lépcsőnként: a téma képi
        helye (`_frame_checks`), a takarás, a mocsár (`marsh_min`) és a rétarány – a drágább
        mérés csak az előbbieken átjutott pózra."""
        from .plan_check import meadow_share

        s = goal.search
        plan, f, key = self.static_plan(goal, pose)
        subj = self.subject(goal)
        out, why, hard = self._frame_checks(goal, plan, f, key, subj)
        if not hard:
            out["occluded"] = self._occluded(f, key, subj)
            if out["occluded"] > s["max_occluded"]:
                why.append("takarás")
                hard = True
        if not hard and goal.marsh_min:
            out["marsh"] = self.marsh_share(plan, f)
            if out["marsh"] < goal.marsh_min:
                why.append("kevés mocsár")
                hard |= out["marsh"] < goal.marsh_min - BORDER_MEADOW
        if not hard:
            out["meadow"] = meadow_share(plan, f)
            if out["meadow"] > goal.meadow_max + s["meadow_slack"]:
                why.append("rét")
                hard |= out["meadow"] > goal.meadow_max + s["meadow_slack"] + BORDER_MEADOW
        cx, cy = subj["centre"]
        out["off_centre"] = math.hypot(pose.x - cx, pose.y - cy)
        out["ok"], out["why"] = not why, why
        # elutasítva, de csak a határsávokon belül: teljes mérést kaphat (search, `borderline`)
        out["borderline"] = bool(why) and not hard
        return out

    def _frame_checks(self, goal: Goal, plan, f: int, key, subj: dict
                      ) -> tuple[dict, list[str], bool]:
        """A téma képi helyének mérései az állóképen: (mérések, okok, kemény-e az elutasítás).
        A téma a kép belsejében, a nap iránya, a címkék a dobozukban, és a tárgy súlypontja, a
        nyílfej mérete, helye és HUD-távolsága (`_head_checks`)."""
        from .plan_check import MIN_SUN_ANGLE_DEG, backlight_angle, plan_aspect
        from .screen_motion import project
        from .subject_frame import SUBJECT_BOX, inside_box, screen_centroid

        m = goal.search["margin"]
        lens, aspect = plan.meta["camera"]["lens_mm"], plan_aspect(plan)
        qs = [project(key, p, lens_mm=lens, aspect=aspect) for p in subj["points"]]
        inside = sum(1 for q in qs if q and m <= q[0] <= 1 - m and m <= q[1] <= 1 - m) / len(qs)
        sun = backlight_angle(key.location, key.target)  # None: függőleges nézet, nincs ellenfény
        c = screen_centroid(qs)
        out = {"inside": inside, "sun_angle": None if sun is None else sun[1],
               "centroid": None if c is None else [round(c[0], 3), round(c[1], 3)]}
        labels_ok = True
        for _text, p, (x0, y0, x1, y1) in self.label_points(goal):
            q = project(key, p, lens_mm=lens, aspect=aspect)
            labels_ok &= bool(q and x0 <= q[0] <= x1 and y0 <= q[1] <= y1)
        out["labels_ok"] = labels_ok
        why, hard = [], False
        if inside < 1.0:
            why.append("téma a képen kívül")
            hard |= inside < BORDER_INSIDE
        if out["sun_angle"] is not None and out["sun_angle"] < MIN_SUN_ANGLE_DEG:
            why.append("ellenfény")
            hard |= out["sun_angle"] < MIN_SUN_ANGLE_DEG - BORDER_SUN_DEG
        if not labels_ok:
            why.append("címke a dobozon kívül")
            hard = True
        # #462: a plan_check „a téma a kép belső részén” állóképes változata
        if not inside_box(c, SUBJECT_BOX):
            why.append("a tárgy a kép szélén")
            hard |= not inside_box(c, SUBJECT_BOX + 2 * BORDER_BOX)
        if subj["head"]:
            h_out, h_why, h_hard = self._head_checks(plan, f, key, subj["head"])
            out.update(h_out)
            why += h_why
            hard |= h_hard
        return out, why, hard

    def _head_checks(self, plan, f: int, key, head: list) -> tuple[dict, list[str], bool]:
        """A kész nyílfej az állóképen (a haladó fejet csak a teljes pálya méri): a mérete
        (`head_area`), a csúcsai a belső részen (#462) és a HUD-távolsága (#467, a plan_check
        „a frontnyíl távol a HUD-tól” mérésével, subject_frame.head_hud_gap). A fej egyszer
        vetítve; a kamera mögötti csúcs kemény elutasítás."""
        from .blender_contract import layout
        from .plan_check import MAX_HEAD_AREA, hud_boxes, plan_aspect
        from .screen_motion import project
        from .subject_frame import HEAD_BOX, HEAD_HUD_MARGIN, head_hud_gap, inside_box

        lens, aspect = plan.meta["camera"]["lens_mm"], plan_aspect(plan)
        hq = [project(key, p, lens_mm=lens, aspect=aspect) for p in head]
        if not all(hq):
            return {"head_area": 1.0}, ["nagy nyílfej", "a nyílfej a kép szélén"], True
        (ax, ay), (bx, by), (cx, cy) = hq
        out = {"head_area": abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2}
        why, hard = [], False
        if out["head_area"] > MAX_HEAD_AREA:
            why.append("nagy nyílfej")
            hard |= out["head_area"] > MAX_HEAD_AREA * BORDER_HEAD
        if not all(inside_box(q, HEAD_BOX) for q in hq):
            why.append("a nyílfej a kép szélén")
            hard |= not all(inside_box(q, HEAD_BOX + 2 * BORDER_BOX) for q in hq)
        lay = layout(plan.meta.get("format"))
        gap, _name = head_hud_gap(hq, hud_boxes(lay, self.timeline, f, plan.meta.get("title", "")),
                                  lay.frame_half)
        out["head_hud"] = round(gap, 4)
        if gap < HEAD_HUD_MARGIN:
            why.append("a nyílfej a HUD-nál")
            hard |= gap < HEAD_HUD_MARGIN / 2
        return out, why, hard

    def _occluded(self, f: int, key, subj: dict) -> float:
        """A téma pontjainak takart része (sugár a kamerától a pontig, a felszínen)."""
        from .screen_motion import hit

        surf = self.surfaces.surface(self.timeline.year_at(f))
        occluded = 0
        for p in subj["points"]:
            d = [p[i] - key.location[i] for i in range(3)]
            n = math.sqrt(sum(v * v for v in d))
            got = hit(key.location, [v / n for v in d], surf.floor, surf.top, max_t=n + 50)
            occluded += bool(got and math.dist(got, key.location) < n - OCCLUSION_M)
        return occluded / len(subj["points"])

    def marsh_share(self, plan, f: int) -> float:
        """#459: a látható terep mocsáraránya a kockán (a plan_check „a mocsár a fejezetképen”
        mérése, plan_check.marsh_screen_share; a legnagyobb mocsár-effekt szerint)."""
        from .marsh import marsh_effects
        from .plan_check import marsh_screen_share

        return max((marsh_screen_share(plan, e, f) for e in marsh_effects(self.timeline)),
                   default=0.0)

    # -- 2. lépcső --
    def checks_for(self, goal: Goal) -> list[str]:
        extra = list(FRONT_CHECKS) if goal.subject.get("event") == "army" else []
        marsh = [MARSH_CHECK] if goal.marsh_min else []
        first = min((c.year for c in self.timeline.captions), default=None)
        opening = list(OPENING_CHECKS) if first is not None and goal.year == first else []
        names = [*SHOT_CHECKS, *extra, *marsh, *opening, *goal.checks]
        if not self.timeline.cuts:  # Szfv k16 (#542): a közeli kép mérései csak vágással
            names = [n for n in names if n not in CUT_SHOT_CHECKS]
        return list(dict.fromkeys(names))

    def track_plan(self, year: float, pose: Pose | None = None, *,
                   timeline_patch: dict | None = None):
        """A terv teljes kamerapályával: a `year` fejezet felvétele a `pose`-zal (None: a
        scene.json-é), a prológus lebukása újraszámolva, a `timeline_patch` (pl. más `labels`)
        az idővonalra fésülve – a tools/szfv_shot_search.py régi Searcher.run-ja."""
        from .camera_plan import prologue_dive_span
        from .plan_check import frame_aspect, plan_tracks
        from .shot_checks import is_chapter_year
        from .timeline import Timeline

        d = dict(self.doc)
        d["meta"] = copy.deepcopy(self.doc["meta"])
        d["timeline"] = copy.deepcopy(self.doc["timeline"])
        cam = d["meta"]["camera"]
        for s in d["timeline"]["shots"]:
            if pose is not None and is_chapter_year(s["year"], [year]):
                s.update(pose.shot())
        d["timeline"].update(timeline_patch or {})
        tl = Timeline.from_dict(d["timeline"])
        if "prologue_fast" in cam:
            if pro := prologue_dive_span(cam, tl, d["timeline"]["shots"], self.grid):
                cam["prologue_fast"] = list(pro)
            else:
                cam.pop("prologue_fast")
        raw, keys = plan_tracks(cam, tl, d["timeline"]["shots"], self.grid, self.buildings,
                                water=self.water, aspect=frame_aspect(d["meta"].get("format")),
                                surfaces=self.surfaces)
        plan = self._plan_cls(d, tl, self.grid, self.buildings, d["timeline"]["shots"],
                              {k.frame: k for k in keys}, self.scene_dir)
        plan.cache["raw_track"] = {k.frame: k for k in raw}
        plan.cache["surfaces"] = self.surfaces
        return plan

    def run_checks(self, year: float, pose: Pose | None, only: list[str] | None, *,
                   cfg: dict | None = None, timeline_patch: dict | None = None) -> dict:
        """A plan_check nyers eredménye ({ellenőrzés: üzenetek}) a pózzal (a `cfg` alapból a
        konfig, változatlanul – a tools/szfv_shot_search.py régi Searcher.run-ja)."""
        from .plan_check import check_all

        cfg = self.cfg if cfg is None else cfg
        plan = self.track_plan(year, pose, timeline_patch=timeline_patch)
        return check_all(plan, audio=cfg.get("audio"), language=cfg.get("language", "hu"),
                         max_film_s=cfg.get("output", {}).get("max_film_s"), cfg=cfg, only=only)

    def verify(self, goal: Goal, pose: Pose, cfg: dict) -> dict:
        """A teljes render előtti ellenőrzés (hang nélkül) pontosan a megadott konfiggal – az írás
        kapuja (write_check): {"messages": a nem üres hibalisták, "meadow": a fejezet rétaránya}."""
        from .plan_check.measure import collect
        from .shot_checks import is_chapter_year

        with collect() as m:
            res = self.run_checks(goal.year, pose, None, cfg=with_goal(cfg, goal))
        meadow = next((r["share"] for r in m.of("meadow")
                       if is_chapter_year(r["year"], [goal.year])), None)
        return {"messages": {k: v for k, v in res.items() if v}, "meadow": meadow,
                "marsh": _marsh_of(m, goal)}

    def full(self, goal: Goal, pose: Pose, *, every: bool = False,
             timeline_patch: dict | None = None) -> dict:
        """A teljes pálya és a képhez kötött plan_check-ellenőrzések a pózzal (`every`: mind a
        render előtti ellenőrzés, hang nélkül – a döntős igazolása); a fejezet rétaránya és a
        többi mért szám a plan_check.measure-ből."""
        from .config import MAX_MEADOW
        from .plan_check.measure import collect
        from .shot_checks import is_chapter_year

        # a fejezet rétkivétele helyett a képcél határa (különben a jobb póz „elavult kivétel”);
        # a képcél a konfigban (a `marsh_min`-t a plan_check is ellenőrzi, Codex k4)
        cfg = with_goal(self.cfg, goal)
        pcfg = cfg.setdefault("plan_check", {})
        pcfg["meadow_accepted"] = [e for e in pcfg.get("meadow_accepted", [])
                                   if not is_chapter_year(e["year"], [goal.year])]
        with collect() as m:
            res = self.run_checks(goal.year, pose, None if every else self.checks_for(goal),
                                  cfg=cfg, timeline_patch=timeline_patch)
        meadow = next((r["share"] for r in m.of("meadow")
                       if is_chapter_year(r["year"], [goal.year])), None)
        fails = {k: len(v) for k, v in res.items() if v}
        if meadow is not None and meadow > MAX_MEADOW and fails.get("üres rét"):
            fails["üres rét"] -= 1  # a fejezet saját rét-üzenete: a képcél határa dönt
            if not fails["üres rét"]:
                del fails["üres rét"]
        effect = self.subject(goal)["effect"]
        head = [r["area"] for r in m.of("front_arrow_head") if r["effect"] == effect]
        fires = [r["inside"] for r in m.of("front_fire_in_frame") if r["effect"] == effect]
        sun = [r["angle"] for r in m.of("backlight") if is_chapter_year(r["year"], [goal.year])]
        # `failed`: a hibás ellenőrzések száma (egy sok üzenetet adó ellenőrzés egynek számít, mint
        # a régi kereső rangsorában – Codex #448 P2-7); `failures`: ellenőrzésenként az üzenetek
        return {"failures": fails, "failed": len(fails),
                "messages": {k: v[:2] for k, v in res.items() if v},
                "meadow": meadow, "meadow_ok": meadow is not None and
                meadow <= goal.meadow_max + 1e-9,
                "head_area": max(head) if head else None,
                "fires_inside": (sum(fires), len(fires)) if fires else None,
                "sun_angle": sun[0] if sun else None, "marsh": _marsh_of(m, goal)}


def with_goal(cfg: dict, goal: Goal) -> dict:
    """A konfig másolata, amelynek `plan_check.shot_goals`-ában a fejezet képcélja `goal` (a
    `--goal` fájlból jövő képcél is): a plan_check így a képcél feltételeit (`marsh_min`) a
    teljes pályán is ellenőrzi (Codex k4: a quick után elveszett)."""
    from .shot_checks import is_chapter_year

    out = copy.deepcopy(cfg)
    pcfg = out.setdefault("plan_check", {})
    goals = [g for g in pcfg.get("shot_goals", []) if not is_chapter_year(g["year"], [goal.year])]
    pcfg["shot_goals"] = [*goals, {k: v for k, v in goal.spec.items() if k in GOAL_KEYS}
                          if goal.spec else {"year": goal.year, "subject": goal.subject,
                                             **({"marsh_min": goal.marsh_min}
                                                if goal.marsh_min else {})}]
    return out


def _marsh_of(m, goal: Goal) -> float | None:
    """A képcél fejezetének mért mocsáraránya (plan_check.measure `marsh_view`)."""
    from .shot_checks import is_chapter_year

    return next((r["share"] for r in m.of("marsh_view")
                 if is_chapter_year(r["year"], [goal.year])), None)


def full_score(r: dict) -> tuple:
    """A teljes ellenőrzés rangsora: kevesebb hibás ellenőrzés, azon belül kevesebb hibaüzenet
    (mint a write_check-ben; k5 #475: egy másik fejezet ugyanazon ellenőrzésen bukó üzenete
    mellett a jelölt eddig nem lehetett jobb a mostaninál), a rét a határon belül, kisebb rét."""
    return (r["failed"], sum(r["failures"].values()), not r["meadow_ok"],
            r["meadow"] if r["meadow"] is not None else 1.0)


def quick_score(r: dict) -> tuple:
    return (r.get("meadow", 1.0), r["off_centre"])


def legacy_rank(res: dict[str, list[str]], year: str) -> tuple[int, int, list[str]]:
    """A tools/szfv_shot_search.py #448 előtti pontozása, változatlanul (a burkoló ezzel
    rangsorol; Codex #448 P2-7): (a hibák száma – a fejezet saját rétüzenete nélkül, a többi
    rétüzenet egyenként, a többi ellenőrzés egyszer –, a fejezet rétaránya %-ban vagy 0, a hibák).
    A `year` a parancssor szövege (az üzenet „, 1543)” végére illesztve)."""
    import re

    r = {k: v for k, v in res.items() if v}
    mine = [m for m in r.get("üres rét", []) if f", {year})" in m]
    meadow = [int(re.search(r"(\d+)%", m).group(1)) for m in mine]
    other = [f"{k}: {m[:90]}" for k, v in r.items()
             for m in (v if k == "üres rét" else v[:1]) if m not in mine]
    return len(other), meadow[0] if meadow else 0, other


# --- a jelöltcache ---

class CandidateCache:
    """Pózonkénti eredmények egy JSONL-fájlban (`{"stage", "pose", "result"}` soronként); a fájl
    neve a kulcsot hordozza, így a változott jelenet vagy cél új fájlt kap (folytatható keresés)."""

    def __init__(self, path: Path | None):
        self.path = path
        self.rows: dict[tuple[int, str], dict] = {}
        if path is not None and path.exists():
            text = path.read_text()
            if text and not text.endswith("\n"):  # a sortörés nélküli utolsó sor (Codex P3)
                head, last = text[:text.rfind("\n") + 1], text[text.rfind("\n") + 1:]
                try:  # érvényes rekord: marad, sortöréssel; csonka: levágva, hogy a folytatás
                    json.loads(last)  # ne ehhez tapadjon
                    text = text + "\n"
                except ValueError:
                    text = head
                path.write_text(text)
            for line in text.splitlines():
                try:
                    row = json.loads(line)
                    self.rows[(row["stage"], row["pose"])] = row["result"]
                except (ValueError, KeyError):
                    continue  # a félbeszakadt utolsó sor

    def get(self, stage: int, pose: Pose) -> dict | None:
        return self.rows.get((stage, pose.key()))

    def put(self, stage: int, pose: Pose, result: dict) -> None:
        self.rows[(stage, pose.key())] = result
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as fh:
                fh.write(json.dumps({"stage": stage, "pose": pose.key(), "result": result},
                                    ensure_ascii=False) + "\n")


def config_digest(cfg: dict) -> str:
    """A teljes (feloldott) konfig kivonata: a teljes lépcső a check_all-nak adja, bármely
    határa vagy kivétele az eredményt változtathatja (Codex #448 P2-4)."""
    return hashlib.sha1(json.dumps(cfg, sort_keys=True, ensure_ascii=False,
                                   default=str).encode()).hexdigest()[:12]


def code_digest() -> str:
    """A mérő kód (a citylapse csomag minden .py-ja) kivonata: az ellenőrzések implementációs
    verziója – bármely ellenőrzés vagy a pálya kódjának változása új cache-t kap."""
    root = Path(__file__).resolve().parent
    h = hashlib.sha1()
    for p in sorted(root.rglob("*.py")):
        h.update(p.relative_to(root).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def cache_path(root: Path, engine: Engine, goal: Goal) -> Path:
    """A jelöltcache fájlja: a kulcs a scene.json, a képcél, a konfig, a mérő kód és a motor
    verziója (bármelyik változása cache-miss)."""
    name = (f"{engine.cfg['name']}-{goal.year:g}-{engine.scene_digest()}-{goal.digest()}-"
            f"{config_digest(engine.cfg)}-{code_digest()}")
    return root / f"{name}-v{ENGINE_VERSION}.jsonl"


# --- a párhuzamos futtatás ---

_ENGINE: Engine | None = None


def _init(config: str, scene_dir: str | None) -> None:
    global _ENGINE
    _ENGINE = Engine(Path(config), Path(scene_dir) if scene_dir else None)


def _run(job: tuple) -> tuple:
    stage, spec, keys = job
    goal = Goal.from_spec(spec, _ENGINE.cfg)
    out = []
    for k in keys:
        pose = Pose.from_key(k)
        out.append((k, _ENGINE.quick(goal, pose) if stage == 1 else _ENGINE.full(goal, pose)))
    return stage, out


@dataclass
class Report:
    goal: Goal
    manual: Pose
    manual_quick: dict
    manual_full: dict | None
    finalists: list[tuple[Pose, dict, dict]]  # (póz, 1. lépcső, 2. lépcső), rangsorban
    stats: dict

    @property
    def best(self) -> tuple[Pose, dict, dict] | None:
        return self.finalists[0] if self.finalists else None


def search(engine: Engine, goal: Goal, *, workers: int = 1, cache: CandidateCache | None = None,
           batch: int = 64, log=print) -> Report:
    """A két lépcsős keresés (a modul leírása): durva rács → olcsó szűrés → finomítás a legjobbak
    körül → a döntősök (és a mostani kézi póz) teljes ellenőrzése."""
    import time
    from concurrent.futures import ProcessPoolExecutor

    cache = cache or CandidateCache(None)
    stats = {"quick": 0, "quick_cached": 0, "full": 0, "full_cached": 0}
    t0 = time.monotonic()
    pool = (ProcessPoolExecutor(max_workers=workers, initializer=_init,
                                initargs=(str(engine.config), str(engine.scene_dir)))
            if workers > 1 else None)

    def run(stage: int, poses: list[Pose]) -> dict[str, dict]:
        todo, got = [], {}
        for p in dict.fromkeys(poses):
            if (r := cache.get(stage, p)) is not None:
                got[p.key()] = r
                stats["quick_cached" if stage == 1 else "full_cached"] += 1
            else:
                todo.append(p.key())
        size = batch if stage == 1 else 1
        jobs = [(stage, goal.spec, todo[i:i + size]) for i in range(0, len(todo), size)]
        if pool is None:
            results = [(stage, [(k, engine.quick(goal, Pose.from_key(k)) if stage == 1
                                 else engine.full(goal, Pose.from_key(k))) for k in keys])
                       for _s, _spec, keys in jobs]
        else:
            results = pool.map(_run, jobs)
        for _s, rows in results:
            for k, r in rows:
                cache.put(stage, Pose.from_key(k), r)
                got[k] = r
                stats["quick" if stage == 1 else "full"] += 1
        return got

    try:
        manual = engine.manual_pose(goal)
        centre = engine.subject(goal)["centre"]
        coarse = grid_poses(goal, centre)
        q = run(1, [manual, *coarse])
        log(f"1. lépcső: {len(coarse)} póz, átjutott "
            f"{sum(r['ok'] for r in q.values())} ({time.monotonic() - t0:.0f} s)")
        ranked = sorted((k for k, r in q.items() if r["ok"]), key=lambda k: quick_score(q[k]))
        seeds = ranked[:goal.search["refine"]]
        fine = [p for k in seeds for p in refine_poses(goal, Pose.from_key(k))]
        q.update(run(1, fine))
        ranked = sorted((k for k, r in q.items() if r["ok"]), key=lambda k: quick_score(q[k]))
        log(f"finomítás: {len(set(fine))} póz, átjutott összesen {len(ranked)} "
            f"({time.monotonic() - t0:.0f} s)")
        finals = _diverse([Pose.from_key(k) for k in ranked], goal.search["finalists"])
        # a határeset is teljes mérést kap: az álló kép és a pálya kamerája eltér (Codex P2-6)
        border = sorted((k for k, r in q.items() if r.get("borderline")),
                        key=lambda k: (len(q[k]["why"]), quick_score(q[k])))
        extra = [p for p in _diverse([Pose.from_key(k) for k in border],
                                     goal.search["borderline"]) if p not in finals]
        finals += extra
        full = run(2, [manual, *finals])
        log(f"2. lépcső: {len(finals)} döntős ({len(extra)} határeset) + a kézi póz "
            f"({time.monotonic() - t0:.0f} s)")
    finally:
        if pool is not None:
            pool.shutdown()
    rows = sorted(((p, q[p.key()], full[p.key()]) for p in finals),
                  key=lambda t: (full_score(t[2]), quick_score(t[1])))
    stats["seconds"] = round(time.monotonic() - t0, 1)
    return Report(goal, manual, q[manual.key()], full.get(manual.key()), rows, stats)


def _diverse(poses: list[Pose], n: int) -> list[Pose]:
    """Az első `n` póz, a már választottakhoz túl közelieket (60 m, 100 m táv, 5° dőlés,
    15° irány) átugorva – a döntősök ne egy pont változatai legyenek."""
    out: list[Pose] = []
    for p in poses:
        if len(out) == n:
            break
        if any(math.hypot(p.x - o.x, p.y - o.y) < 60 and abs(p.distance - o.distance) < 100
               and abs(p.pitch - o.pitch) < 5
               and abs((p.heading - o.heading + 180) % 360 - 180) < 15 for o in out):
            continue
        out.append(p)
    return out


def latlon(engine: Engine, pose: Pose) -> tuple[float, float]:
    lat, lon = engine.proj.to_latlon(pose.x, pose.y)
    return round(lat, 5), round(lon, 5)


def rounded_pose(engine: Engine, pose: Pose) -> Pose:
    """A póz úgy, ahogy a konfigba kerül (lat/lon 5 tizedesre) és a prepare visszaolvassa."""
    lat, lon = latlon(engine, pose)
    x, y = engine.proj.to_xy(lat, lon)
    return Pose(round(x, 1), round(y, 1), pose.distance, pose.pitch, pose.heading % 360)


# A plan_check-üzenetek mért részei (a hibaazonosításból kiesnek; Codex #448 javítás-review 2.):
# csak ezek normalizálódnak, az azonosító számok (tűzgóc- és fejezetindex, év, ház-id) maradnak.
_MEASURED = (
    # a _clock/_vclock ideje és kockája („0:43.5 (kocka 1044, 1543)”, „videó 0:49.5”): az év marad
    (r"\d+:\d+(?:\.\d+)? \(kocka -?\d+, (-?\d+)\)", r"<idő> (\1)"),
    (r"videó \d+:\d+(?:\.\d+)?", "videó <idő>"),
    (r"\d+:\d+(?:\.\d+)?–\d+:\d+(?:\.\d+)?", "<idő>–<idő>"),
    # mértékegységes érték (%, °, °/s, 1/s, 1/s³, m, km, s, ház/s, év/s, px)
    (r"-?\d+(?:[.,]\d+)?\s?(?=%|°|1/s|m\b|km\b|s\b|ház/s|év/s|px\b)", "#"),
    # tizedes tört (mért érték vagy határ; az azonosító egész)
    (r"-?\d+[.,]\d+", "#"),
)


def failure_ids(messages: dict[str, list[str]]) -> Counter:
    """A hibák azonossága (Codex #448 javítás-review): ellenőrzés + az üzenet a mért részei
    (idő, kocka, mértékegységes és tizedes érték, _MEASURED) nélkül, darabszámmal. Az azonosító
    számok – tűzgóc- és fejezetindex, év, ház-id – maradnak, így két különböző tűzgóc vagy fejezet
    hibája nem esik egybe, és az eltűnő és az új hiba nem ejti ki egymást."""
    import re

    pats = [(re.compile(a), b) for a, b in _MEASURED]

    def norm(m: str) -> str:
        for rx, to in pats:
            m = rx.sub(to, m)
        return m
    return Counter(k + ": " + norm(m) for k, v in messages.items() for m in v)


def final_config(cfg: dict, year: float, meadow: float | None) -> tuple[dict, bool]:
    """(a konfig úgy, ahogy a --write után áll, elhagyja-e a fejezet `meadow_accepted` kivételét):
    ha a póz rétaránya MAX_MEADOW alatti, a fejezet kivétele elavult – az írás törli (Codex #448
    javítás-review P2)."""
    from .config import MAX_MEADOW
    from .shot_checks import is_chapter_year

    acc = list((cfg.get("plan_check") or {}).get("meadow_accepted") or [])
    drop = (meadow is not None and meadow <= MAX_MEADOW
            and any(is_chapter_year(e["year"], [year]) for e in acc))
    if not drop:
        return cfg, False
    out = copy.deepcopy(cfg)
    out["plan_check"]["meadow_accepted"] = [e for e in acc
                                            if not is_chapter_year(e["year"], [year])]
    return out, True


def write_check(engine: Engine, goal: Goal, manual: Pose, pose: Pose) -> dict:
    """Írható-e a póz (Codex #448 P2-5 és a javítás-review): a konfigba kerülő, kerekített póz a
    teljes render előtti ellenőrzéssel (hang nélkül), pontosan a kiírandó konfiggal (a fejezet
    elavult `meadow_accepted`-je nélkül, ha a rét MAX_MEADOW alá kerül) nem hozhat új hibát –
    egyetlen új hibaazonosítót sem (failure_ids) – a mostani pózhoz és konfighoz képest, és
    jobb is legyen (kevesebb hiba, majd kisebb rét)."""
    rp = rounded_pose(engine, pose)
    man = engine.verify(goal, manual, engine.cfg)
    probe = engine.verify(goal, rp, engine.cfg)
    cfg, drop = final_config(engine.cfg, goal.year, probe["meadow"])
    cand = engine.verify(goal, rp, cfg) if drop else probe
    new = failure_ids(cand["messages"]) - failure_ids(man["messages"])
    ids_c, ids_m = failure_ids(cand["messages"]), failure_ids(man["messages"])
    better = ((sum(ids_c.values()), cand["meadow"] if cand["meadow"] is not None else 1.0)
              < (sum(ids_m.values()), man["meadow"] if man["meadow"] is not None else 1.0))
    why = ([f"új hiba: {'; '.join(sorted(new))[:300]}"] if new else []) + (
        [] if better else ["nem jobb a mostaninál"])
    return {"ok": not why, "why": why, "pose": rp, "candidate": cand, "manual": man,
            "drop_meadow_accepted": drop}


def write_pose(config: Path, year: float, pose: Pose, engine: Engine, *,
               drop_meadow_accepted: bool = False) -> None:
    """A póz a konfig fejezetének `shot`-jába (lat, lon, distance, pitch, heading); a
    `drop_meadow_accepted` a fejezet elavult `plan_check.meadow_accepted` kivételét is törli (a
    write_check ezzel a végleges konfiggal ellenőrzött). Csak akkor ír, ha a fájl a
    json.dumps(indent=2)-vel bájtra visszaállítható (különben a formázás csendben megváltozna)
    – ilyenkor ValueError, és a hívó kiírja a beillesztendő részt."""
    from .shot_checks import is_chapter_year

    text = config.read_text()
    raw = json.loads(text)
    if json.dumps(raw, ensure_ascii=False, indent=2) + "\n" != text:
        raise ValueError(f"{config}: a formázás nem állítható vissza (json.dumps indent=2)")
    cap = next((c for c in raw["timeline"]["captions"] if is_chapter_year(c["year"], [year])),
               None)
    if cap is None:
        raise ValueError(f"{config}: nincs {year:g}-es fejezet (változat-konfig?)")
    lat, lon = latlon(engine, pose)
    cap["shot"] = {**cap.get("shot", {}), "lat": lat, "lon": lon, "distance": pose.distance,
                   "heading": pose.heading % 360, "pitch": pose.pitch}
    if drop_meadow_accepted:
        pcfg = raw.get("plan_check") or {}
        kept = [e for e in pcfg.get("meadow_accepted", [])
                if not is_chapter_year(e["year"], [year])]
        if kept:
            pcfg["meadow_accepted"] = kept
        else:
            pcfg.pop("meadow_accepted", None)
    config.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
