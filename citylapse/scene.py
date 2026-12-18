"""A letöltött nyers adatból motorfüggetlen jelenetleírás (scene.json) készül.

A scene.json szerkezetét egyedül a `build_document` állítja elő; a Blender-réteg és egy
esetleges webes renderer csak olvassa.
"""

import csv
import itertools
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

from . import far, metro, vegetation
from .bridges import water_bridges
from .camera_plan import (
    ARRIVAL_FLOW_TARGET,
    FLOW_STEP,
    MAX_MOTION_EST,
    ROOF_MARGIN,
    arrival_before,
    arrival_flow_drops,
    fast_flow,
    fast_motion,
    fast_travel_legs,
    fast_travel_spans,
    flow_limit_at,
    frame_aspect,
    has_measured,
    is_street_shot,
    measured_scale,
    motion_seconds,
    motion_spec_at,
    plan_track,
    prologue_dive_span,
    prologue_fit_keys,
    travel_pads,
    travel_spans,
)
from .config import ConfigError, check_depicted_spec, film_subtitles, with_resolved_keys
from .flood import flood_level_curves, plane_drop
from .focus import focus_centre, matches_focus_kind
from .geo import (
    LocalProjection,
    SegmentIndex,
    centroid,
    dedupe_parallel,
    densify,
    distance_to_ring,
    expand_bbox,
    lonlat_to_tile,
    main_network,
    route_to,
    terrarium_elevation,
    track_path,
)
from .hashing import unit_hash  # noqa: F401 (a régi hívók: scene.unit_hash)
from .landuse import (
    DATED_WATER_CHECK_M,
    DATED_WATER_CHECK_MIN_M2,
    DATED_WATER_CHECK_SHARE,
    GROUND_FADE_S,
    HOUSELESS_LEAD_MAX_S,
    STREET_HOUSE_M,
    STREET_HOUSE_SHARE,
    STREET_TOWN_M,
    STREET_TOWN_SHARE,
    YARD_RGB,
    YEAR_CODE,
    AncientRoad,
    BuiltCells,
    LayerCode,
    RailLines,
    Road,
    StreetLead,
    WaterArea,
    areas_and_roads_from_overpass,
    clock_code,
    clock_step,
    drop_houseless_streets,
    empty_streets,
    is_dated_water,
    pad_street_colors,
    render_ground,
    render_ground_layers,
    render_landcover,
    render_streams,
    render_street_cover,
    render_streets,
    render_water,
    road_base_year,
    soften_ground_edges,
    square_rings_from_overpass,
    straight_share,
    stream_lines_from_overpass,
    street_lead,
    street_piece_clocks,
    street_years,
    thin_trees,
    water_areas_from_overpass,
)
from .osm import Building, buildings_from_overpass, signed_area
from .parcels import subdivide
from .photos import MIN_PHOTO_GAP_S, card_start_frame, crowded_photos
from .png import Image
from .rail import TRAIN_LEAD_S
from .raster import Raster
from .roofs import apply_hall_roofs, apply_roof_forms
from .ruins import (
    RUIN_FIRE,
    fire_out_years,
    mark_flood_rewood,
    mark_rewood,
    ruin_schedule,
    tile_swap_frames,
    wood_until,
)
from .scale import ScaleRules, apply_scale_floors, apply_visible_floors
from .screen_motion import FlowMeter, SurfaceCache, frame_motion
from .style import TOWER_COUNTS, is_church
from .terrain import HeightGrid, fill_areas, ground_filter, seat_buildings
from .timeline import (
    ABANDON_YEARS,
    GROW_YEARS,
    LANDMARK_BUILD_AT,
    LANDMARK_GROW_YEARS,
    PROLOGUE_COUNT_SHARE,
    RISE_GUARD_YEARS,
    RISE_MAX_S,
    Timeline,
    grow_start_year,
    grow_years_for,
    grow_years_of,
    prologue_curve,
    rises,
)
from .wet_ground import WetGround, half_pixel
from .years import ProxyYearModel, cluster_noise

TILE_PX = 256
Elevation = Callable[[float, float], float]  # (lat, lon) → méter


def tiles_for_bbox(*, south: float, west: float, north: float, east: float,
                   zoom: int) -> set[tuple[int, int]]:
    """A bbox mintavételezéséhez kellő csempék, egy pixeles peremmel: a bilineáris
    mintavétel a szomszédos pixelt is olvassa, ami csempehatáron a szomszéd csempe."""
    x0, y0 = lonlat_to_tile(west, north, zoom)
    x1, y1 = lonlat_to_tile(east, south, zoom)
    tx0, ty0 = math.floor((x0 * TILE_PX - 1) / TILE_PX), math.floor((y0 * TILE_PX - 1) / TILE_PX)
    tx1, ty1 = math.floor((x1 * TILE_PX + 1) / TILE_PX), math.floor((y1 * TILE_PX + 1) / TILE_PX)
    return {(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)}


@dataclass(frozen=True)
class TileMosaic:
    """Terrarium-csempék együttese; tetszőleges pont magassága bilineárisan."""

    zoom: int
    tiles: dict[tuple[int, int], Image]

    def _pixel_elev(self, px: int, py: int) -> float:
        tile = self.tiles[(px // TILE_PX, py // TILE_PX)]
        return terrarium_elevation(*tile.pixel(px % TILE_PX, py % TILE_PX))

    def elevation(self, lat: float, lon: float) -> float:
        tx, ty = lonlat_to_tile(lon, lat, self.zoom)
        # pixelközéppontokhoz igazítva
        fx, fy = tx * TILE_PX - 0.5, ty * TILE_PX - 0.5
        ix, iy = math.floor(fx), math.floor(fy)
        ax, ay = fx - ix, fy - iy
        e00, e10 = self._pixel_elev(ix, iy), self._pixel_elev(ix + 1, iy)
        e01, e11 = self._pixel_elev(ix, iy + 1), self._pixel_elev(ix + 1, iy + 1)
        return (e00 * (1 - ax) + e10 * ax) * (1 - ay) + (e01 * (1 - ax) + e11 * ax) * ay


def build_grid(bbox: dict, step: float, proj: LocalProjection,
               elevation: Elevation) -> HeightGrid:
    """Szabályos rács a bbox-on belül, a délnyugati saroktól `step` méterenként."""
    x0, y0 = proj.to_xy(bbox["south"], bbox["west"])
    x1, y1 = proj.to_xy(bbox["north"], bbox["east"])
    nx, ny = int((x1 - x0) // step) + 1, int((y1 - y0) // step) + 1
    return HeightGrid.from_sampler(lambda x, y: elevation(*proj.to_latlon(x, y)),
                                   x0=x0, y0=y0, step=step, nx=nx, ny=ny)


class _NameIndex:
    """Épület keresése OSM-név szerint; hiányzó vagy többértelmű névre figyelmeztetés
    (az OSM-et bárki szerkesztheti, ettől ne álljon le a folyamat)."""

    def __init__(self, buildings: list[Building]):
        self.counts = Counter(b.name for b in buildings if b.name)
        self.by_name = {b.name: b for b in buildings if b.name}
        self.by_id = {b.osm_id: b for b in buildings}

    def find_id(self, osm_id: int, warnings: list[str]) -> Building | None:
        """Név nélküli épület (pl. a Művésztelep háza) az OSM-azonosítója szerint."""
        if (b := self.by_id.get(osm_id)) is None:
            warnings.append(f"nincs ilyen azonosítójú épület az OSM-adatban: {osm_id}")
        return b

    def find(self, name: str, warnings: list[str]) -> Building | None:
        if self.counts[name] != 1:
            problem = "nincs ilyen" if self.counts[name] == 0 else "több ilyen"
            warnings.append(f"{problem} nevű épület az OSM-adatban: {name} (kimarad)")
            return None
        return self.by_name[name]


def _building(spec: dict, index: _NameIndex, warnings: list[str]) -> Building | None:
    """Az `osm_id`/`osm_name` szerinti épület (hiányzóra figyelmeztetés és None)."""
    if "osm_id" in spec:
        return index.find_id(spec["osm_id"], warnings)
    return index.find(spec["osm_name"], warnings)


def _locate(spec: dict, index: _NameIndex, proj: LocalProjection,
            warnings: list[str]) -> tuple[float, float] | None:
    """Hely: `osm_name`/`osm_id` (az épület súlypontja) vagy lat/lon; hiányzóra None."""
    if "osm_id" in spec or "osm_name" in spec:
        b = _building(spec, index, warnings)
        return None if b is None else centroid(b.footprint)
    return proj.to_xy(spec["lat"], spec["lon"])


def resolve_places(spec: dict | None, captions: list[dict], proj: LocalProjection
                   ) -> list[dict]:
    """`hud_places` → fejezetévenként a városrész neve és helyi középpontja (x, y). A
    felvételre (`year`) szóló megadás erősebb az évtartománynál (`from`–`to`). Fejezet nélküli
    megállóév nem lehet (config.validate_places; a változat a kihagyott fejezetekét elhagyja)."""
    if not spec:
        return []
    out = []
    for c in sorted(captions, key=lambda c: c["year"]):
        y = c["year"]
        stop = next((s for s in spec["stops"] if s.get("year") == y), None) or next(
            (s for s in spec["stops"] if "from" in s and s["from"] <= y <= s["to"]), None)
        if stop is None:
            continue
        where = spec["names"][stop["place"]]
        x, yy = proj.to_xy(where["lat"], where["lon"])
        out.append({"year": y, "place": stop["place"], "x": round(x, 1), "y": round(yy, 1)})
    return out


def structure_index(effects: list[dict], shape: str) -> int:
    """Az adott alakú szerkezet sorszáma az effektek közt (Szfv k17, #565: `shot.structure`,
    `label.structure`; hogy pontosan egy van, azt a config._check_structure_ref nézi)."""
    return next(i for i, e in enumerate(effects)
                if e["kind"] == "structure" and e.get("shape") == shape)


def resolve_labels(specs: list[dict], buildings: list[Building], proj: LocalProjection,
                   effects: list[dict] = ()) -> tuple[list[dict], list[str], dict[int, int]]:
    """Helyszínfeliratok helyi koordinátára. Hiányzó vagy többértelmű név esetén a felirat
    kimarad, és figyelmeztetés jön. A harmadik elem: az épülethez kötött címkék (a címke
    indexe → az épület OSM-azonosítója), a roof_label_bases ezekből teszi a tűt a tetőre és a
    megjelenést a kinövés végére."""
    index = _NameIndex(buildings)
    labels, warnings, anchors = [], [], {}
    for spec in specs:
        own = {}
        if "structure" in spec:
            own["focus_effect"] = structure_index(effects, spec["structure"])
            e = effects[own["focus_effect"]]
            xy = (e["x"], e["y"])
        elif "osm_id" in spec or "osm_name" in spec:
            if (b := _building(spec, index, warnings)) is None:
                continue
            xy = centroid(b.footprint)
            anchors[len(labels)] = b.osm_id
        else:
            xy = proj.to_xy(spec["lat"], spec["lon"])
        labels.append({"text": spec["text"], "x": round(xy[0], 1), "y": round(xy[1], 1),
                       "from_year": spec.get("from_year"), **own,
                       **{k: spec[k] for k in ("to_year", "near", "chapters", "anchor", "fact",
                                               "prologue_s", "base_m", "lift_m") if k in spec}})
    return labels, warnings, anchors


def structure_label_bases(labels: list[dict], timeline, ground, water: float) -> None:
    """Szfv k17 (#565): a szerkezethez kötött címke (`focus_effect`) tűje a szerkezet fejezetkori
    legmagasabb pontján (a tornya csúcsán) áll, és a címke a szerkezet elkészültekor jelenik meg –
    mint az épületek címkéje (roof_label_bases)."""
    from .structures import HIDDEN_LEVEL, grown, pieces

    for lb in labels:
        if (i := lb.get("focus_effect")) is None or "base_m" in lb:
            continue
        e = timeline.effects[i]
        year = max([*(lb.get("chapters") or ()), e.year + e.years])
        peaks = []
        for p in pieces(e, ground, water):
            if (level := grown(p, year)) < HIDDEN_LEVEL:
                continue  # még fel sem épült, vagy már leomlott: a tű nem állhat rajta
            x, y, z = max(p.verts, key=lambda v: v[2])
            low = min(v[2] for v in p.verts)
            peaks.append((low + (z - low) * level, x, y))
        top, x, y = max(peaks, default=(ground(e.x, e.y), e.x, e.y))
        lb.update(x=round(x, 1), y=round(y, 1), base_m=round(top - ground(x, y), 2),
                  from_year=max(lb.get("from_year") or e.year, e.year + e.years))


def roof_label_bases(labels: list[dict], anchors: dict[int, int], seated: list[dict],
                     ground) -> None:
    """Az épülethez kötött címke (`anchors`: index → épület) a kész épületsorokból
    (`seated`: minden évszám- és kinövés-igazítás után, a terepre ültetve, ahogy a Blender
    építi): a tű az épület tetejéből indul (k20, #162; `base_m` = a gerinc a címke helyén mért
    talaj fölött, style.massing – templomnál a hajó gerince), ha a konfig mást nem ad; és a
    címke a kinövés végén jelenik meg (k20, #166; a tulajdonos: „a táblák lehet jobb lenne, ha
    csak a végén jelennének meg, mert most menetközben megjelenve is fura”). `ground(x, y)`: a
    (túlhangsúlyozott) terep magassága, mint a Blender címkéjénél."""
    from .style import massing

    by_id = {r["id"]: r for r in seated}
    for i, osm_id in anchors.items():
        if (r := by_id.get(osm_id)) is None:
            continue
        lb = labels[i]
        if lb.get("from_year") is not None:
            lb["from_year"] = max(lb["from_year"], round(r["year"], 2))
        if "base_m" not in lb:
            roof = r["base_z"] + massing(r)[0]
            lb["base_m"] = round(roof - ground(lb["x"], lb["y"]), 2)


def anchor_village_labels(labels: list[dict], timeline, grid: HeightGrid, exaggeration: float,
                          water_level: float) -> None:
    """Az `anchor: "village"` címkék a falu (a fejezetükkel egyező évű village effekt) tornyára
    (k24, #245, a tulajdonos: „csak kinövés után jelenjen meg a táblája, és az épület mögött
    legyen, mint a többi templomnál”): a tű a torony sisakjának csúcsából indul (a Blenderrel
    azonos ültetés: a nagyított terep legmagasabb pontja a torony alatt + a gerinc ×
    `exaggeration`), és a címke a templom (hajó és torony) kinövésének végén jelenik meg
    (`from_year`; a Timeline a fejezetablakban is nézi). `timeline`: a kész idővonal
    (citylapse.timeline.Timeline), `grid`: a nagyított terep. A torony csúcsa és a templom
    elkészülése: roman.belfry_top (a plan_check is ebből; Fowler k24 #6)."""
    from .roman import belfry_top, village_label

    villages = [e for e in timeline.effects if e.kind == "village"]
    for lb in labels:
        if (e := next((e for e in villages if village_label(lb, e)), None)) is None:
            continue
        x, y, top, done = belfry_top(e, timeline, grid, water_level, exaggeration)
        lb.update(x=round(x, 1), y=round(y, 1), base_m=round(top - grid.sample(x, y), 2),
                  from_year=math.ceil(timeline.year_at(done) * 100) / 100)


def resolve_effects(specs: list[dict], buildings: list[Building],
                    proj: LocalProjection) -> tuple[list[dict], list[str]]:
    """Eseményeffektek (tűz, árvíz, sereg) helyi koordinátára; a sereg `from` pontja is."""
    index = _NameIndex(buildings)
    out, warnings = [], []
    for spec in specs:
        if (xy := _locate(spec, index, proj, warnings)) is None:
            continue
        eff = {k: spec[k] for k in ("kind", "year", "years", "radius", "rise", "label", "road",
                                    "until_road", "level")
               if k in spec}
        eff.update(x=round(xy[0], 1), y=round(xy[1], 1))
        if "from" in spec:  # Sydney k2 (#351): a híd déli vége egy épület (pilon) is lehet
            if (fxy := _locate(spec["from"], index, proj, warnings)) is None:
                continue
            fx, fy = fxy
            eff.update(from_x=round(fx, 1), from_y=round(fy, 1))
        for key in ("shape", "params"):  # Sydney k2 (#351): citylapse.structures
            if key in spec:
                eff[key] = spec[key]
        if rings := (spec.get("params") or {}).get("lake_rings"):  # Szfv k12 (#529)
            eff["params"] = {**spec["params"], "lake_rings": [
                [*(round(v, 1) for v in proj.to_xy(r["lat"], r["lon"])), float(r["radius"]),
                 bool(r["member"])] for r in rings]}
        if "line" in spec:  # 7. kör: a gát és a mobilgát nyomvonala (a part vonala); k5–k6
            # (#477, #486): a telepesek saját útja is (settlers.settler_lines)
            eff["paths"] = [[[round(v, 1) for v in proj.to_xy(p["lat"], p["lon"])]
                             for p in spec["line"]]]
        if "legs" in spec:  # Sydney k2 (#349): a flotta szakaszai és tábora (citylapse.fleet)
            eff["legs"] = [{k: leg[k] for k in ("upto", "year", "sail_s", "lead_s", "jump")
                            if k in leg} for leg in spec["legs"]]
        for key in ("camp_year", "hut_years"):  # Sydney k3 (#353): a kunyhók évei
            if key in spec:
                eff[key] = spec[key]
        if "camp" in spec:
            eff["camp"] = [[round(v, 1) for v in proj.to_xy(p["lat"], p["lon"])]
                           for p in spec["camp"]]
        if "anchorage" in spec:  # Sydney k3 P2-1: a flotta horgonyzóhelyei
            eff["anchorage"] = [[round(v, 1) for v in proj.to_xy(p["lat"], p["lon"])]
                                for p in spec["anchorage"]]
        if "island" in spec:  # k5 (#478): a mocsár gyűrűje a sziget körül (citylapse.marsh)
            isl = spec["island"]
            ix, iy = proj.to_xy(isl["lat"], isl["lon"])
            eff["island"] = {"x": round(ix, 1), "y": round(iy, 1),
                             **{k: isl[k] for k in ("radius", "level", "until", "years")}}
        out.append(eff)
    return out, warnings


# push: rázoomolás a megállás alatt; drift: körpálya fokban a megállás alatt (k14, #54);
# focus_kind/focus_radius: ilyen típusú házak izzanak; desaturate_rest: közben a kép többi része
# szürkül (k24, #251; citylapse.focus.desaturation_keys)
# hold_tail_s: a cím vége után még ennyit áll a kamera (TikTok-k3, #295; alapból
# camera_plan.HOLD_TAIL_S, negatív: a cím kiúszása alatt indul); focus_until: a kiemelés és a
# szürkítés eddig az évig tart (focus.focus_window; TikTok-k7 3. review, GR3-1)
SHOT_FIELDS = ("heading", "pitch", "distance", "lift", "push", "drift", "focus_kind",
               "focus_radius", "grow_here", "desaturate_rest", "subject", "hold_tail_s",
               "focus_until", "move_after_title", "drift_split", "split_push")
# a `camera.wide` mezői a scene.json-ban: a felvétel mezői és a zárókép tartása (k5 #482,
# camera_plan.close_hold; Fowler k5 P3-9: konstans, nem ad hoc `or`)
WIDE_SHOT_FIELDS = (*SHOT_FIELDS, "close_hold_s")
OVERVIEW_DRIFT_DEG = 4.0  # az egymást követő áttekintő képek ennyivel elfordulnak (sodródás)


def resolve_shots(captions: list[dict], overview: dict | None, buildings: list[Building],
                  proj: LocalProjection, effects: list[dict] = ()) -> tuple[list[dict], list[str]]:
    """Kamerabeállítás minden fejezethez: a sajátja (`shot`: hely + irány/dőlés/távolság),
    vagy ha nincs, az áttekintő kép (`camera.overview`). A hiányzó mezők az áttekintőből
    jönnek. Áttekintő nélkül a beállítás nélküli fejezet kimarad (a régi pálya marad)."""
    index = _NameIndex(buildings)
    shots, warnings, drift = [], [], 0
    for cap in captions:
        own = cap.get("shot")
        # saját beállítás nélküli fejezetnél a kamera marad (nincs újrakeretezés), ha az
        # áttekintő `per_caption: false` (CityEons: kevés, tág „felvonás”)
        spec = own or (overview if overview and overview.get("per_caption", True) else None)
        if spec is None:
            continue
        focus = {}
        if "structure" in spec:  # Szfv k17 (#565): a kiemelt szerkezet
            focus = {"focus_effect": structure_index(effects, spec["structure"])}
        if focus and "lat" not in spec:
            e = effects[focus["focus_effect"]]
            xy = (e["x"], e["y"])
        elif (xy := _locate(spec, index, proj, warnings)) is None:
            continue
        shot = {k: v for k, v in (overview or {}).items() if k in SHOT_FIELDS}
        shot.update({k: v for k, v in spec.items() if k in SHOT_FIELDS})
        if own is None:  # áttekintő: minden újabbnál kicsit elfordul, hogy a kép éljen
            shot["heading"] = shot.get("heading", 20.0) + drift * OVERVIEW_DRIFT_DEG
            drift += 1
        if own is not None and "from" in own:  # illesztett fotó: a fotós nézőpontja
            fx, fy = proj.to_xy(own["from"]["lat"], own["from"]["lon"])
            shot.update(from_x=round(fx, 1), from_y=round(fy, 1), eye=own.get("eye", 1.7))
        if own is not None and "focus" in own:  # a kinövő csoport közepe, ha nem a célpont (9. kör)
            fx, fy = proj.to_xy(own["focus"]["lat"], own["focus"]["lon"])
            shot.update(focus_x=round(fx, 1), focus_y=round(fy, 1))
        if own is not None and "hold_until" in own:  # csak a saját felvételé, nem öröklődik
            shot["hold_until"] = own["hold_until"]
        if own is not None and "path" in own:  # k29 (#344): megállás nélküli pálya
            shot["path"] = _resolve_path(own["path"], buildings, proj)
            # a felvétel póza a fejezet évének csomópontja (config._check_path: köztük van);
            # előtte a pálya korábbról is indulhat (k29: a beérkező út vége lassan közelít, és
            # a cím megjelenésekor a kamera már a felvétel pózánál áll, plan_check „kamera a
            # címeknél”; a kiemelés köre is innen mér)
            knots = shot["path"]["knots"]
            first = next(k for k in knots if k["year"] == cap["year"])  # config._check_path
            xy = (first["x"], first["y"])
            shot.update({k: first[k] for k in ("heading", "pitch", "distance")},
                        lift=first.get("lift", 15.0))  # Codex k29-2: a path_track alapértéke
        if own is not None and "osm_name" in own:  # a fejezetnél ez az épület izzik fel
            shot["focus_id"] = index.find(own["osm_name"], []).osm_id
        elif own is not None and "osm_id" in own:
            shot["focus_id"] = own["osm_id"]
        shots.append({"year": cap["year"], "x": round(xy[0], 1), "y": round(xy[1], 1),
                      "overview": own is None, **shot, **focus})
    return shots, warnings


def _resolve_path(path: dict, buildings: list[Building], proj: LocalProjection) -> dict:
    """A `shot.path` (config._check_path) helyi méterben: a csomópontok célpontja x/y, a nézési
    ablakok épülete (osm_id) az alaprajza közepén, a magasságával (camera.path_track)."""
    by_id = {b.osm_id: b for b in buildings}
    knots = []
    for k in path["knots"]:
        x, y = proj.to_xy(k["lat"], k["lon"])
        knots.append({"year": k["year"], "x": round(x, 1), "y": round(y, 1),
                      **{f: k[f] for f in ("heading", "pitch", "distance", "lift") if f in k}})
    looks = []
    for lk in path.get("looks", []):
        if (b := by_id.get(lk["osm_id"])) is None:
            raise ValueError(f"shot.path.looks: nincs ilyen épület: {lk['osm_id']}")
        cx, cy = centroid(b.footprint)
        looks.append({"osm_id": b.osm_id, "x": round(cx, 1), "y": round(cy, 1),
                      "height": b.height, "from": lk["from"], "until": lk["until"]})
    return {"knots": knots, "looks": looks}


BY_YEAR_FIELDS = ("heading", "pitch", "distance")
LANDMARK_FIELDS = ("tower_m", "wall", "roof", "spire", "chapter", "trim", "bay_m", "spire_rgb",
                   "grow_years", "grow_from", "towers")
# a fotókártya a kinövés vége után ennyivel indul (kritika-k5 P1-1). #561: 0,2 volt, a plan_check
# „előbb az esemény, aztán a fotó” MIN_RISE_TO_PHOTO_S-a (1,5 s) viszont ennél többet kér – a
# műemlék-fejezet kártyáját az ütemező így mindig a mérce alá tette (tests/test_photos.py)
CARD_AFTER_BUILD_S = 1.7
SPIRES = ("onion", "onion2", "pyramid", "none", "onion_spike", "onion_double", "bell_pyramid",
          "tent")


# a fejezetben csoportosan kinövő házak: a megállított idő (DWELL_YEARS 0,5) elején kezdődnek,
# a telek (plot_year) se essen a megállás elé (8. kör: 0,08-nál a csoport felének udvara a
# fejezet előtti gyors szakaszra, egy kockára esett)
GROUP_BUILD_FROM, GROUP_BUILD_SPAN, GROUP_GROW_YEARS = 0.18, 0.20, 0.12


def grow_in_chapter(rows: list[dict], shots: list[dict]) -> None:
    """`grow_here` felvételnél a kiemelt (`focus_kind`) épületek a fejezet megállított ideje
    alatt, egymás után nőnek ki a kamera előtt (5. kör, a tulajdonos: „mire ide ért a
    kamera, a lakótelepek már kinőttek”) – a célponthoz (vagy a `focus` ponthoz) közelebbiek
    előbb."""
    for s in shots:
        if not s.get("grow_here") or not (kind := s.get("focus_kind")):
            continue
        reach = s.get("focus_radius", 300.0)
        centre = focus_centre(s)

        def dist(row: dict, target=centre) -> float:
            return math.dist(centroid([tuple(p) for p in row["footprint"]]), target)
        group = sorted((r for r in rows if matches_focus_kind(r, kind) and dist(r) <= reach),
                       key=dist)
        for rank, row in enumerate(group):
            row["year"] = s["year"] + GROUP_BUILD_FROM + GROUP_BUILD_SPAN * rank / len(group)
            row["grow_years"] = GROUP_GROW_YEARS


# k18 (#127, kritika-k17 P3-6: a HÉV-képen az ártéren 4–5 elszigetelt, apró házcsoport állt 1900
# előtt): a becsült évű, magányos ház (ISOLATED_R_M-en belül ISOLATED_MIN-nél kevesebb, legfeljebb
# 5 évvel később épült szomszéddal) legkorábban a konfig `isolated_from` évében jelenik meg
ISOLATED_R_M, ISOLATED_MIN = 150.0, 6
ISOLATED_YEAR_TOL = 5.0  # a szomszéd legfeljebb ennyivel később épülhet, hogy számítson
ISOLATED_SPREAD_YEARS = 10.0  # a magányos házak a `since` után ennyi év alatt, szórva jelennek meg


def defer_isolated(rows: list[dict], since: float) -> int:
    """A magányos, `since` előtti becsült házak évét `since`-re (+ a régi évük szerinti
    szórással, ISOLATED_SPREAD_YEARS-en belül) tolja; visszaadja az érintett házak számát."""
    cell = ISOLATED_R_M
    pts = [(centroid([tuple(p) for p in r["footprint"]]), r) for r in rows]
    grid: dict[tuple[int, int], list] = {}
    for (x, y), r in pts:
        grid.setdefault((int(x // cell), int(y // cell)), []).append((x, y, r["year"]))
    moved = []
    for (x, y), r in pts:
        if r["year_source"] != "proxy" or r["year"] >= since:
            continue
        near = sum(1 for gx in (-1, 0, 1) for gy in (-1, 0, 1)
                   for x2, y2, year2 in grid.get((int(x // cell) + gx, int(y // cell) + gy), ())
                   if year2 <= r["year"] + ISOLATED_YEAR_TOL
                   and 0 < math.dist((x, y), (x2, y2)) < cell)
        if near < ISOLATED_MIN:
            moved.append(r)
    lo = min((r["year"] for r in moved), default=since)
    for r in moved:  # a régi év sorrendje megmarad
        r["year"] = since + ISOLATED_SPREAD_YEARS * (r["year"] - lo) / max(since - lo, 1.0)
    return len(moved)


PANEL_GROW_YEARS = 1.0  # a panelház ennyi év alatt nő ki, a becsült évétől (#106)


def panel_growth(rows: list[dict], last_year: float = math.inf) -> None:
    """A panelház (style.is_panel) a becsült évétől PANEL_GROW_YEARS alatt nő ki (k17, #106, a
    tulajdonos: „3:22-nél megjelennek már lakótelepek, hogy 3:27-nél bejelentsük” – kinövési idő
    nélkül az alapértelmezett 12 évvel 1958-ban kezdtek nőni). A fejezethez kötött
    (grow_in_chapter, `grow_years`) panelház marad."""
    from .style import is_panel

    for row in rows:  # csak a becsült évű (Codex k17 #4: a forrásolt évet nem toljuk)
        if ("grow_years" not in row and row.get("year_source", "proxy") == "proxy"
                and is_panel(row.get("kind", ""), row["year"])):
            done = min(row["year"] + PANEL_GROW_YEARS, last_year)  # a film végén túl nem
            row["grow_years"] = max(done - row["year"], 0.01)
            row["year"] = done


def cap_rise(rows: list[dict], tl: Timeline, clock: "Clock | None" = None) -> None:
    """A ház kinövése (`grow_years`), újjáépülése (`regrow_years`) és az elhagyott ház süllyedése
    (`sink_years`) legfeljebb RISE_MAX_S filmmásodperc (2026-11-02, a tulajdonos a végleges
    filmről: a templomszakaszon, ahol egy év 1–3 s, a 12 éves kinövés 10–30 s-ig mutatta a félig
    kész házat). A gyors szakaszon a rövidebb idő marad; a műemlék (timeline.rises) a fejezethez
    kötött idejével nő ki. Minden évszám-igazítás (ábrázolt év, fejezet, kezdő állomány,
    pusztulás) után fut. `clock` (TikTok-k4, #299; alapból a film órája): a kezdő állomány órája
    (stock_clock) – negatív `settle_from_s`-nél a film előtt nőni kezdett ház ideje a film
    elejének ütemével visszafelé is számít, nem a kezdőévnél vágódik el."""
    window = RISE_MAX_S * tl.fps
    year_of, frame_of = clock or _film_clock(tl)

    def before(end: float, years: float) -> float:
        # lefelé kerekít (Sydney k3): a vágás évugrása után a fejezet kockájáig szinte áll az év
        # (JUMP_EPS 31 kocka alatt), ott 0,0001 év 3 kocka – a felfelé kerekítés 1,25 s-ra
        # nyújtotta a kinövést
        return max(math.floor(min(years, end - year_of(frame_of(end) - window)) * 1e4) / 1e4,
                   RISE_GUARD_YEARS)
    for row in rows:
        if rises(row):
            continue
        row["grow_years"] = before(row["year"], grow_years_of(row))
        if (rebuild := row.get("rebuild")) is not None:
            row["regrow_years"] = before(rebuild, grow_years_for(rebuild))
        if row.get("abandoned") and (gone := row.get("gone_from")) is not None:
            after = tl.year_at(tl.frame_at(gone) + window) - gone
            row["sink_years"] = max(round(min(ABANDON_YEARS, after), 4), RISE_GUARD_YEARS)


SETTLE_EXTRA_YEARS = 3.0  # a kezdő állományhoz számít az utána ennyi évig épülő (becsült) ház is
# a kezdő állomány: a fejezet elejétől ennyi után kezd, ennyi idő alatt nő ki, házanként ennyi
# idő alatt (9. kör) – a házanként idő a cap_rise határa is (Fowler/Google k23 #17)
SETTLE_FROM_S, SETTLE_S, SETTLE_GROW_S = 0.5, 20.0, RISE_MAX_S


def settles_initial_stock(cfg: dict) -> bool:
    """A kezdő állomány a film elején nő-e ki (settle_initial_stock): ha az idővonal a házak
    évtartománya előtt kezdődik (`auto_keys.start_year`, 7. kör), vagy ha a változat kéri
    (`auto_keys.settle_stock`; TikTok-k1, 2026-11-03: az 1690-től induló rövid változatban az
    1524 betelepülő ház különben a film első kockáján már állt, és az utcái egy kódlépésben
    jelentek meg – plan_check „az utak folyamatosan épülnek ki”)."""
    ak = cfg["timeline"].get("auto_keys", {})
    return bool(ak.get("start_year") or ak.get("settle_stock"))


SCREEN_WEIGHT_FLOOR = 3.0  # minden ház ennyi (az átlagos képi súly arányában) időt kap pluszban
# (k16, #88: 0,5-nél az 1690-es képen kívüli házak a végére torlódtak – 1710–1719 között 2 s alatt
# a kezdő állomány 26,6%-a nőtt ki; 3,0-nál legfeljebb 13,9%)


def screen_weight(camera: dict, tl: Timeline, shots: list[dict], grid: HeightGrid,
                  year: int) -> Callable[[dict], float] | None:
    """A ház (és udvara) képterülete az `year` fejezet kamerájából: a betelepülés így a képen
    egyenletes ütemű (9. kör: a front a kép előterén áthaladva fél másodperc alatt a kép
    negyedét borította be). Felvétel nélkül None (marad a világbeli terület)."""
    from .blender_contract import layout
    from .camera import CameraKey
    from .camera_plan import arrival, camera_poses
    from .screen_motion import project

    pose = dict(camera_poses(camera, tl, shots, grid)).get(arrival(tl, year))
    if pose is None:
        return None
    key = CameraKey(0, *pose)
    w, h = layout(camera.get("format")).resolution
    lens = camera["lens_mm"]

    def raw(r: dict) -> float:
        xs, ys = [p[0] for p in r["footprint"]], [p[1] for p in r["footprint"]]
        q = [project(key, (x, y, r["base_z"]), lens_mm=lens, aspect=w / h)
             for x in (min(xs) - YARD_M, max(xs) + YARD_M)
             for y in (min(ys) - YARD_M, max(ys) + YARD_M)]
        if any(v is None for v in q):
            return 0.0
        cx = [min(max(a, 0.0), 1.0) for a, _ in q]
        cy = [min(max(b, 0.0), 1.0) for _, b in q]
        return (max(cx) - min(cx)) * (max(cy) - min(cy))
    cache: dict[int, float] = {}  # a sor objektuma szerint (nem minden sornak van `id`-je)

    def weight(r: dict) -> float:
        if id(r) not in cache:
            cache[id(r)] = raw(r)
        return cache[id(r)]
    return weight


def population_peak_end(population: list[tuple[float, float]], *, after: float) -> float | None:
    """Az `after` év utáni első népességcsökkenés előtti adat éve (a csúcs vége), vagy None, ha a
    népesség onnan nem csökken (k15, #76)."""
    pts = sorted(population)
    for (y0, p0), (_y1, p1) in zip(pts, pts[1:], strict=False):
        if y0 >= after and p1 < p0:
            return y0
    return None


def yard_area(footprint) -> float:
    """A ház és az udvara területe: az alaprajz befoglaló téglalapja körben YARD_M-rel bővítve
    (a kezdő állomány ütemezésének súlya, settle_initial_stock; és a plan_check „a betelepülés
    lépcső nélkül indul” udvar-területe, settle_onset_steps – Fowler TikTok-k5 P2-3)."""
    xs, ys = [p[0] for p in footprint], [p[1] for p in footprint]
    return (max(xs) - min(xs) + 2 * YARD_M) * (max(ys) - min(ys) + 2 * YARD_M)


# a betelepülés sorrendjének zajfoltjai (m), ha a konfig `proxy_years.cluster_m`-je hiányzik (#341)
SETTLE_NOISE_SCALE_M = 220.0


def settle_initial_stock(rows: list[dict], first_year: int, core_xy: tuple[float, float],
                         tl: Timeline, weight: Callable[[dict], float] | None = None,
                         until_year: float | None = None,
                         from_s: float | None = None, noise_m: float = 0.0,
                         noise_scale: float = SETTLE_NOISE_SCALE_M) -> list[dict]:
    """A házak évtartományának első évén álló (a becslésből kezdő) állomány az első fejezettől
    SETTLE_S másodperc alatt, a magtól kifelé haladva nő ki: 1690-ben a betelepülők házai a
    szemünk előtt épülnek. A 8. körben ez a megállított idő 0,2 évére esett, és a 2046 ház
    1,5 s alatt bukkant fel (9. kör, a tulajdonos: „1690-ben megjelenik egy csomó dolog
    egyszerre”); most másodpercben ütemezve, a lassuló idővonal évére visszaszámolva, a magtól
    kifelé, a házak és udvaraik területével arányos ütemben – így a képen egyszerre megjelenő
    terület is egyenletes (plan_check.check_appearing_area; `weight`: a ház súlya, pl. a
    képterülete a fejezet kamerájából, alapból a ház és az udvar területe; a képen kívüli házak
    is kapnak időt, SCREEN_WEIGHT_FLOOR). A valódi (OSM-, forrás-) évű házak is ide tartoznak,
    ha az első évek egyikében épülnek (különben a fejezet előtt ugranak be); a
    fejezethez kötött műemlékek nem. `until_year` (k15, #76): a kinövés legkésőbb eddig az évig
    tart (a népesség csökkenése alatt ne nőjön a város). `from_s` (TikTok-k2, #266,
    `auto_keys.settle_from_s`): a kinövés ennyivel a fejezet eleje után indul (alapból
    SETTLE_FROM_S); negatív értéknél a film előtt (TikTok-k3, #286): az első házak a film első
    kockáján – a visszatekerés végén és a szünetben – már kinőve állnak. `noise_m` (k28, #337,
    a tulajdonos: „túl szabályos koncentrikus körben”; `proxy_years.settle_noise_m`): a sorrend
    kulcsa a magtól mért távolság plusz legfeljebb ennyi méter térben korrelált zaj
    (years.cluster_noise, `noise_scale` méteres foltokkal: tömbök, utcasorok együtt), és negyed
    ekkora házankénti; 0-nál a régi, szigorúan magtól kifelé haladó sorrend.

    #341 (k28 review P3-8, P3-9): a zajmező szándékosan ugyanaz a só nélküli rács, mint a
    becsült évé (years.ProxyYearModel, ha a `proxy_years.cluster_m` meg van adva): ugyanazok a
    tömbök települnek be együtt, amelyeket a becslés is egy korúnak vesz; `cluster_m` nélkül a
    becslés zaj nélküli, a betelepülés a SETTLE_NOISE_SCALE_M-es mezőt használja. A házankénti
    rész kulcsa a kerekített centroid, nem az OSM-azonosító: az azonosítóra váltás a
    próbarenderen ellenőrzött sorrendet átrendezné, haszon nélkül (mindkettő determinisztikus)."""
    def area(r: dict) -> float:
        return yard_area(r["footprint"])

    def order(r: dict) -> float:
        c = centroid([tuple(p) for p in r["footprint"]])
        key = math.dist(c, core_xy)
        if noise_m:
            own = unit_hash("settle-order", f"{c[0]:.2f},{c[1]:.2f}") * 2 - 1
            key += noise_m * (cluster_noise(c[0], c[1], scale=noise_scale) + 0.25 * own)
        return key
    group = sorted((r for r in rows if r["year"] <= first_year + SETTLE_EXTRA_YEARS
                    and not (r.get("landmark") or {}).get("chapter")), key=order)
    if not group:
        return group
    start = tl.frame_at(first_year) + (SETTLE_FROM_S if from_s is None else from_s) * tl.fps
    span, grow = SETTLE_S, SETTLE_GROW_S
    if until_year is not None:  # kemény határidő: ha kell, korábban indul (Codex k15 #5) …
        deadline = tl.frame_at(until_year)
        # a film első kockájánál korábban csak a kért (negatív `from_s`) kezdés indulhat (#286)
        start = max(min(start, deadline - 2 * SETTLE_GROW_S * tl.fps),
                    min(start, tl.frame_start))
        span = min(span, max((deadline - start) / tl.fps, 0.0))
        grow = min(grow, span / 2)  # … és rövidebben nő ki (Codex k15, 2. kör #2)
    weights = [(weight or area)(r) for r in group]
    if weight is not None:  # a képen kívüli házak is haladjanak (különben a végére torlódnak)
        mean = sum(weights) / len(weights)
        weights = [w + SCREEN_WEIGHT_FLOOR * mean for w in weights]
    total = sum(weights) or 1.0
    done_area = 0.0
    year_of = stock_clock(tl, from_s).year_of
    for row, w in zip(group, weights, strict=True):
        u = done_area / total  # a terület egyenletes üteme
        done_area += w
        done = start + (grow + (span - grow) * u) * tl.fps
        year = year_of(done)
        row["year"] = year
        row["grow_years"] = max(year - year_of(done - grow * tl.fps), 0.01)
        # az udvar a házzal együtt (a 4 éves előzetes telek a kezdő év előtti gyors szakaszra, egy
        # kockára esett – plan_check.check_appearing_area, 9. kör)
        row["plot_with_house"] = True
    return group


PRE_START_SLOPE_S = 0.5  # a film előtti évek a film első ennyi s-ának ütemével (#299)


class Clock(NamedTuple):
    """Kocka ↔ év pár (Fowler 2–4, Google 11): a `cap_rise` és a `settle_initial_stock` ugyanazt
    kapja – a film idővonala (`Timeline.year_at` / `frame_at`), vagy a film előtti résszel
    kiterjesztett (_pre_start_clock)."""
    year_of: Callable[[float], float]
    frame_of: Callable[[float], float]


def _film_clock(tl: Timeline) -> Clock:
    return Clock(tl.year_at, tl.frame_at)


def _pre_start_clock(tl: Timeline) -> Clock:
    """A film előtti résszel kiterjesztett óra (negatív `settle_from_s`, TikTok-k3, #286): a film
    első kockája előtt az idő a film első PRE_START_SLOPE_S-ának ütemével visszafelé is halad (a
    `Timeline.year_at` ott a kezdőévre áll), a kezdőévtől azonos a film órájával. TikTok-k4 (#299,
    kritika-tiktok-k3 P3-4): a film előtt nőni kezdett ház különben a kezdőévben indult (a
    grow_years a film előtti részből nulla), és a film első 0,5 s-ában az összes félkész ház
    egyszerre nőtt ki. Ha a film eleje áll (az ütem nem pozitív), nincs mivel visszafelé
    számolni: ValueError (Fowler 1, Google 10)."""
    first, year0 = tl.frame_start, tl.year_at(tl.frame_start)
    rate = (tl.year_at(first + PRE_START_SLOPE_S * tl.fps) - year0) / (PRE_START_SLOPE_S * tl.fps)
    if not rate > 0:
        raise ValueError(f"auto_keys.settle_from_s < 0: a film első {PRE_START_SLOPE_S:g} s-ában "
                         f"nem halad az idő (ütem {rate:g} év/kocka), a film előtti betelepülés "
                         f"nem ütemezhető")

    def year_of(frame: float) -> float:
        return tl.year_at(frame) if frame >= first else year0 - (first - frame) * rate

    def frame_of(year: float) -> float:
        return tl.frame_at(year) if year >= year0 else first - (year0 - year) / rate
    return Clock(year_of, frame_of)


def stock_clock(tl: Timeline, from_s: float | None) -> Clock:
    """A kezdő állomány órája: negatív `settle_from_s`-nél a film előtti résszel kiterjesztett
    (_pre_start_clock), különben a film órája – egy helyen dől el (Fowler 4)."""
    return _pre_start_clock(tl) if (from_s or 0.0) < 0 else _film_clock(tl)


LOST_SOURCE = "bontott"  # a lebontott ház (lost_buildings) évének forrása: térképi becslés


def lost_buildings(path: Path, proj, grid: HeightGrid, year_range: tuple[float, float]
                   ) -> list[dict]:
    """#415 (`lost_buildings`, Székesfehérvár k2): a mára lebontott házak (a lakótelepek helyén)
    dobozként egy CSV-ből (id, lat, lon, along_deg, width_m, depth_m, height_m, year, gone_from;
    pl. tools/szfv_lost_quarters.py). A ház a `year`-ben kész, a `gone_from`-tól romfal és
    lángok nélkül elsüllyed (`abandoned`, mint az elvándorlás), és nem épül újra. Az év a
    becslő láncon (proxy, not_before, fogyás) kívül marad (LOST_SOURCE)."""
    lo, hi = year_range
    out = []
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            x, y = proj.to_xy(float(r["lat"]), float(r["lon"]))
            a = math.radians(float(r["along_deg"]))
            ux, uy = math.cos(a), math.sin(a)
            w, d = float(r["width_m"]) / 2, float(r["depth_m"]) / 2
            ring = [(x + sx * w * ux - sy * d * uy, y + sx * w * uy + sy * d * ux)
                    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            raw_year, raw_gone = float(r["year"]), float(r["gone_from"])
            if raw_gone <= raw_year:  # review P3: a hibaüzenet a CSV évét mutatja
                raise ConfigError(f"lost_buildings {r['id']}: gone_from ({raw_gone:g}) ≤ year "
                                  f"({raw_year:g})")
            # review P3: a gone_from is a film évtartományán belül (a szélére szorítva a ház a
            # film első vagy utolsó kockáján tűnne el), a year a szélére szorítva
            if not lo < raw_gone <= hi:
                raise ConfigError(f"lost_buildings {r['id']}: a gone_from ({raw_gone:g}) a "
                                  f"year_range-en ({lo:g}–{hi:g}) kívül")
            year, gone = min(max(raw_year, lo), hi), raw_gone
            out.append({"id": int(r["id"]),
                        "footprint": [[round(px, 2), round(py, 2)] for px, py in ring],
                        "height": float(r["height_m"]), "base_z": round(grid.min_under(ring), 2),
                        "year": year, "year_source": LOST_SOURCE, "name": None, "kind": "house",
                        "gone_from": gone, "abandoned": True})
    return out


def emigrate(group: list[dict], spec: dict) -> None:
    """Elvándorlás: a kezdő állomány (`settle_initial_stock` csoportja) `share` része a
    `from`–`until` évek közt elnéptelenedik (lángok nélkül alapfalakra omlik), és a `rebuild` évei
    közt újraépül, a szokásos kinövési idővel (9. kör, a tulajdonos: a lakosság 1690 után fogy –
    „nem magyaráznám és nem is nagyon jelölném, esetleg pár ház mínusz”). Determinisztikus, a
    ház azonosítója szerint."""
    lo, hi = spec["from"], spec["until"]
    r0, r1 = spec["rebuild"]
    for row in group:
        u = unit_hash("emigration", row["id"])
        if u >= spec["share"]:
            continue
        k = u / spec["share"]  # 0..1 a kiválasztottak közt
        # a ház előbb elkészül, csak utána néptelenedik el (review k9 #7)
        row["gone_from"] = round(max(lo + (hi - lo) * k, row["year"] + 0.01), 2)
        row["rebuild"] = round(r0 + (r1 - r0) * k, 2)
        row["abandoned"] = True  # romfal nélkül süllyed el (timeline._ruin_floor, k21)


def schedule_photo_cards(captions: list[dict], landmarks: list[dict], tl: Timeline) -> None:
    """A műemlék-fejezet fotókártyája csak a kinövés után induljon (kritika-k5 P1-1: a kártya
    megelőzte a templomot): a `photo.card_start` a fejezetidő aránya, a kinövés vége +
    CARD_AFTER_BUILD_S. (A capt-ok itt másolatok, az eredeti config érintetlen.) Szfv k16 (#548):
    a kinövés vége a műemlék saját `grow_years`-éből (attach_landmarks), nem a LANDMARK_BUILD_AT
    alapértékből – a hosszabb kinövésnél a kártya különben a templom előtt úszott be."""
    chapters = {s["chapter"]: s.get("grow_years", LANDMARK_BUILD_AT) for s in landmarks
                if "chapter" in s}
    caps = {c.year: c for c in tl.captions}
    for c in captions:
        if c["year"] not in chapters or not c.get("photo") or c["year"] not in caps:
            continue
        start, end = tl.caption_window(caps[c["year"]])
        done = tl.frame_at(c["year"] + chapters[c["year"]]) + CARD_AFTER_BUILD_S * tl.fps
        share = (done - start) / max(end - start, 1.0)
        c["photo"] = {**c["photo"], "card_start": round(min(max(share, 0.0), 0.8), 3)}


MAX_CAPTION_CPS = 15.0  # arXiv-k5 L1: 20 karakter/s-nél a néző az idő ~60%-át a szövegen tölti


def slow_reading(tl: Timeline, cps: float = MAX_CAPTION_CPS) -> list[str]:
    """Figyelmeztetés a túl sűrű fejezetcímre: cím + alcím karakterei a fejezet idejéhez."""
    out = []
    for c in tl.captions:
        a, b = tl.text_window(c)  # k28 review P2-1: csúszó sávnál a szöveg rövidebb ideig áll
        chars, secs = len(c.title) + len(c.subtitle or ""), max(b - a, 1) / tl.fps
        if c.show and chars / secs > cps:
            out.append(f"a {c.year}-es fejezetcím {chars / secs:.1f} karakter/s "
                       f"(legfeljebb {cps:.0f}): rövidebb alcím vagy hosszabb dwell_seconds kell")
    return out


def _card_start_s(cap, tl: Timeline) -> float:
    return card_start_frame(cap, tl) / tl.fps


def attach_landmarks(rows: list[dict], specs: list[dict]) -> None:
    """Műemlékek fotók és felmérések alapján (docs/muemlek-referenciak.md): az OSM-azonosító
    szerinti épület valódi toronymagasságot, fal- és tetőszínt, sisaktípust kap az
    eljárásos templom helyett. Ismeretlen azonosító vagy mező: hiba (elírás ne vesszen el)."""
    by_id = {r["id"]: r for r in rows}
    for spec in specs:
        if (row := by_id.get(spec["osm_id"])) is None:
            raise ValueError(f"landmarks: nincs ilyen épület: {spec['osm_id']}")
        fields = {k: v for k, v in spec.items() if not k.startswith("_") and k != "osm_id"}
        if bad := set(fields) - set(LANDMARK_FIELDS):
            raise ValueError(f"landmarks {spec['osm_id']}: ismeretlen mező {sorted(bad)}")
        if fields.get("spire", "onion") not in SPIRES:
            raise ValueError(f"landmarks {spec['osm_id']}: spire ∈ {SPIRES}")
        if fields.get("towers", 1) not in TOWER_COUNTS or isinstance(fields.get("towers"), bool):
            raise ValueError(f"landmarks {spec['osm_id']}: towers ∈ {TOWER_COUNTS} (#428)")
        row["landmark"] = fields
        if (ch := fields.get("chapter")) is not None:  # 5. kör: a kamera előtt nő ki
            # k18 (#115): `grow_years` esetén a fejezet évétől ennyi év alatt, folyó időben (a
            # megállított fejezet 0,2 éve nélkül), különben a megállás alatt
            grow = fields.get("grow_years")
            row["year"] = ch + (grow if grow is not None else LANDMARK_BUILD_AT)
            row["grow_years"] = grow if grow is not None else LANDMARK_GROW_YEARS
        elif (grow := fields.get("grow_years")) is not None:  # k29 (#344): fejezet nélkül is
            row["grow_years"] = grow
            if (start := fields.get("grow_from")) is not None:  # k29: a pálya menetrendje szerint
                row["year"] = start + grow


def intro_tagline(cfg: dict) -> str | None:
    """A konfig `output.intro.tagline`-ja (TikTok-k2, #266); a hiányzó vagy `null` `output` és
    `intro` is None (review F17: a `null` intró eddig AttributeError-ral elszállt)."""
    return ((cfg.get("output") or {}).get("intro") or {}).get("tagline")


def film_caption(cap: dict, subtitles: bool) -> dict:
    """A fejezet a scene.json-ba (a `shot` nélkül). `subtitles: false` mellett az alcím üres (9.
    kör, a tulajdonos: „csak 1 sornyi title legyen”), kivéve a `show_subtitle` fejezetet (k14,
    #66, a pestiskereszt: „ez picit kevés, kik, miért”)."""
    out = {k: v for k, v in cap.items() if k != "shot"}
    if not subtitles and not cap.get("show_subtitle"):
        out["subtitle"] = ""
    return out


def override_key(spec: dict) -> int | str:
    """A `year_overrides` elemének kulcsa: az `osm_id`, ha van (k14, #54: a név szerinti
    „Református templom” két épületre is illett), különben az `osm_name`."""
    return spec["osm_id"] if "osm_id" in spec else spec["osm_name"]


def apply_depicted_years(rows: list[dict], specs: list[dict]) -> None:
    """A `depicted_years`: az épület ábrázolt éve `shift` évvel eltolva (legfeljebb
    MAX_DEPICTED_SHIFT; évszám a képen nem látszik), és a kinövés ideje (`grow_years`). k14,
    #54 (a tulajdonos döntése): a templomok a tág nézetben egymás után nőjenek ki, ne egyszerre.
    Ismeretlen azonosító vagy mező: hiba (elírás ne vesszen el)."""
    by_id = {r["id"]: r for r in rows}
    for spec in specs:
        if (row := by_id.get(spec["osm_id"])) is None:
            raise ValueError(f"depicted_years: nincs ilyen épület: {spec['osm_id']}")
        # a betöltés is ellenőrzi (#342); itt a közvetlen hívóknak
        fields = check_depicted_spec(spec)
        row["year"] += fields.get("shift", 0.0)
        if "grow_years" in fields:
            row["grow_years"] = fields["grow_years"]


def adjust_shots(shots: list[dict], adjust: dict) -> None:
    """Változatonkénti kameraigazítás (pl. TikTok, 9:16): a légi felvételek dőlése
    `pitch` fokkal meredekebb, távolsága `distance`-szoros; az utcaszintű nézőpont marad.
    `by_year`: évenként abszolút heading/pitch/distance (a célpont marad). A megállás nélküli
    pálya (`path`, k29 #344) csomópontjai abszolút értékek: az ilyen felvétel nem változik."""
    for s in shots:
        if is_street_shot(s) or "path" in s:  # Fowler k19-2: a predikátum egy helyen
            continue
        s["pitch"] = s.get("pitch", 35.0) + adjust.get("pitch", 0.0)
        s["distance"] = round(s.get("distance", 1500.0) * adjust.get("distance", 1.0), 1)
        # évenkénti felülírás (abszolút értékek): a gyorsabb vágású változatban a nagy
        # fordulás nem fér bele a fejezetek közti időbe (MAX_TURN_DEG_S), a kamera késne
        override = adjust.get("by_year", {}).get(str(s["year"]), {})
        if bad := set(override) - set(BY_YEAR_FIELDS):
            raise ValueError(f"shot_adjust.by_year {s['year']}: nem engedett mező {sorted(bad)}")
        s.update(override)


FIT_FACTOR = 2.4  # az áttekintő távolsága a beépített terület 90%-os sugarának ennyiszerese
FIT_RANGE = (0.55, 1.3)  # a konfigurált áttekintő távolság ennyiszerese között marad


def fit_overview_distances(shots: list[dict], rows: list[dict], *, base_distance: float) -> None:
    """Hátráló kamera (a Paris-timelapse mintájára): az áttekintő felvételek távolsága a
    város addigi kiterjedéséhez igazodik (a felvétel évéig felépült házak 90%-a a
    célponttól ennyi méteren belül), így a kis város közelről, a nagy messzebbről
    tölti ki a képet. A fejezetek saját felvételei nem változnak."""
    centres = [(centroid([tuple(p) for p in r["footprint"]]), r["year"]) for r in rows]
    lo, hi = (base_distance * f for f in FIT_RANGE)
    for shot in shots:
        if not shot.get("overview"):
            continue
        dists = sorted(math.dist(c, (shot["x"], shot["y"])) for c, y in centres
                       if y <= shot["year"])
        r90 = dists[min(len(dists) - 1, int(0.9 * len(dists)))] if dists else 0.0
        shot["distance"] = round(min(max(FIT_FACTOR * r90, lo), hi), 1)  # üres táj: közel


def resolve_highlights(specs: list[dict], buildings: list[Building],
                       rows: list[dict]) -> tuple[list[dict], list[str]]:
    """Kiemelt épületek: hely a súlypontból, évszám (ha nincs megadva) az épület
    végleges évszámából, hogy a kiemelés pont az elkészüléskor csúcsosodjon."""
    index = _NameIndex(buildings)
    year_by_id = {r["id"]: r["year"] for r in rows}
    out, warnings = [], []
    for spec in specs:
        if (b := index.find(spec["osm_name"], warnings)) is None:
            continue
        x, y = centroid(b.footprint)
        out.append({"year": spec.get("year", year_by_id[b.osm_id]), "title": spec["title"],
                    "subtitle": spec["subtitle"], "x": round(x, 1), "y": round(y, 1),
                    **({"hold": spec["hold"]} if "hold" in spec else {})})
    return out, warnings


def urban_heights(buildings: list[Building], *, radius: float, full_at: int,
                  max_factor: float) -> list[float]:
    """Magasság épületenként: a címkézetlen (alapértelmezett magasságú) ház a sűrű
    tömbben emeletesebb, 1-től `max_factor`-ig a `radius` méteren belüli szomszédok
    számával (`full_at` szomszédnál teljes): Latos belvárosai 3–4 szintesek."""
    centres = [centroid(b.footprint) for b in buildings]
    cells: dict[tuple[int, int], list[int]] = {}
    for i, (x, y) in enumerate(centres):
        cells.setdefault((int(x // radius), int(y // radius)), []).append(i)
    out = []
    for i, b in enumerate(buildings):
        if b.height_tagged:
            out.append(b.height)
            continue
        x, y = centres[i]
        cx, cy = int(x // radius), int(y // radius)
        n = sum(1 for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                for j in cells.get((cx + dx, cy + dy), ())
                if j != i and math.dist(centres[j], (x, y)) <= radius)
        out.append(b.height * (1 + (max_factor - 1) * min(n / full_at, 1.0)))
    return out


@dataclass(frozen=True)
class RoadPull:
    """Utak menti növekedés (Strano et al. 2012, SLEUTH): a főút közelében álló ház
    „közelebb van” a maghoz, így korábban épül; a város csápokban nyúlik az országutak
    mentén, nem gyűrűkben. Szorzó a magtól mért távolságra: 1 − pull·e^(−d/reach)."""

    index: SegmentIndex
    pull: float
    reach: float

    def factor(self, pt: tuple[float, float]) -> float:
        d = self.index.distance(pt, reach=3 * self.reach)
        return 1.0 if d is None else 1.0 - self.pull * math.exp(-d / self.reach)


SPLIT_KINDS = frozenset({"yes", "house", "residential", "apartments", "terrace"})
MAX_PARTS = 64  # legfeljebb ennyi házra bomlik egy tömb (a maradék vágatlan marad)


def split_blocks(buildings: list[Building], *, min_area: float, max_area: float,
                 min_width: float) -> list[Building]:
    """Telekosztás (citylapse.parcels): a `min_area`-nál nagyobb, névtelen lakóépület-
    lábnyomok (egy egész háztömb egy sokszögben) keskeny házakra bomlanak; a darabok
    saját azonosítót kapnak (így saját tetőszínt, magasságot, évszám-szórást)."""
    out = []
    next_id = max((b.osm_id for b in buildings), default=0) + 1  # ütközésmentes új azonosítók
    for b in buildings:
        if b.name or b.kind not in SPLIT_KINDS or abs(signed_area(b.footprint)) <= min_area:
            out.append(b)
            continue
        parts = subdivide(b.footprint, max_area=max_area, min_width=min_width, seed=b.osm_id,
                          max_parts=MAX_PARTS)
        if len(parts) == 1:
            out.append(b)
            continue
        for p in parts:
            out.append(replace(b, osm_id=next_id, footprint=p))
            next_id += 1
    return out


SOURCED_YEARS = frozenset({"osm", "forrás"})  # a többi (proxy, elődépület) becslés


def _population_in_range(population: list[tuple[float, float]], lo: float,
                         hi: float) -> list[tuple[float, float]]:
    """A népességsor a jelenet évtartományára vágva; a tartományon túli adatból az
    `hi`-beli érték interpolálva (a jövőbeli csúcs ne torzítsa a normálást)."""
    inside = [(y, p) for y, p in population if lo <= y <= hi]
    after = [(y, p) for y, p in population if y > hi]
    if after and (inside or any(y <= lo for y, _ in population)):
        y0, p0 = inside[-1] if inside else max(yp for yp in population if yp[0] <= lo)
        y1, p1 = after[0]
        inside.append((float(hi), p0 + (p1 - p0) * (hi - y0) / (y1 - y0)))
    return inside


def note_year_floor(r: dict, floor: float) -> None:
    """k9 (Codex k8 P2, settlers.py:285): a ház helyi évkorlátja (`year_floor`: legkorábban ekkor
    épülhet – történeti zóna, feltöltés, szerkezet alaprajza) a sorban marad, hogy a későbbi
    lépés (settlers.settle_homes) ne hozza elé; több korlátnál a legkésőbbi."""
    r["year_floor"] = round(max(r.get("year_floor", -math.inf), float(floor)), 3)


def apply_not_before(rows: list[dict], zones: list[tuple]) -> None:
    """Történeti városrészek (6. kör, a tulajdonos: „az 1800-as években a későbbi 11-es
    úton kívül javarészt szántóföldek voltak”; docs/kutatas-k6.md): a becsült évű ház, amely
    egy (középpont, sugár, év[, "until" | beállítások]) zónába esik, legkorábban abban az évben
    épül; az `until` zónában (pl. Izbég ófalu, 1690-től falu) legkésőbb akkor. A beállítások
    (`most_from`, `share`; 9. kör, docs/kutatas-k9-11es-ut.md: a hegyekben 1979-ben belterület,
    utána a nagy parcellázás): a zóna házainak `share` része legkorábban `most_from`-ban. A
    forrásolt és OSM-évű házak nem változnak."""
    for r in rows:
        if r["year_source"] != "proxy" or not zones:
            continue
        c = centroid([tuple(p) for p in r["footprint"]])
        inside = [z for z in zones if math.dist(c, z[0]) <= z[1]]
        lower = [z for z in inside if len(z) < 4 or z[3] != "until"]
        floors = [z[2] for z in lower]
        for z in lower:
            opts = z[3] if len(z) > 3 else {}
            if opts.get("most_from") and unit_hash("zone", r["id"]) < opts.get("share", 1.0):
                # 1979-től egy évtized alatt (review k9: ne mind 1979–1985-re essen)
                floors.append(opts["most_from"] + 10 * unit_hash("zone-year", r["id"]))
        floor = max(floors, default=None)
        if floor is not None:
            note_year_floor(r, floor)
        if floor is not None and r["year"] < floor:
            spread = max((z[3].get("spread", 0.0) for z in lower if len(z) > 3
                          and isinstance(z[3], dict)), default=0.0)
            if spread > 0:  # folytonos szórás (Sydney: az egész évre kerekítés kockánként
                # 400–500 udvart villantott fel, plan_check „udvar-villanás”)
                r["year"] = round(floor + spread * unit_hash("zone-spread", r["id"]), 3)
            else:
                r["year"] = round(floor) + (r["id"] % 7)  # ne egyszerre nőjön ki az egész zóna
        ceiling = min((z[2] for z in inside if len(z) == 4 and z[3] == "until"), default=None)
        if ceiling is not None and r["year"] > ceiling:
            r["year"] = ceiling - (r["id"] % 60)  # a falu évszázadok alatt épül


def pace_years(rows: list[dict], *, population: list[tuple[float, float]], beta: float,
               year_range: tuple[int, int], keep_kinds: frozenset[str] = frozenset()) -> None:
    """A becsült évű házak éveinek újraosztása a népességgörbe szerint (Burghardt et
    al. 2024: a beépített terület a népesség hatványával nő): a becslés csak a sorrendet
    adja, a kész alapterület aránya t-ben (P(t)/P_max)^beta. A népesség futó maximumát
    használja (a csökkenés nem bont le házat); az első népességadat előtt a
    `year_range` elejétől lineáris. A `keep_kinds` típusok (pl. lakótelep) kimaradnak."""
    lo, hi = year_range
    # csak a tisztán becsült évek: az elődépület éve az OSM-évnél korábbi kell maradjon
    est = sorted((r for r in rows if r["year_source"] == "proxy"
                  and r["kind"] not in keep_kinds), key=lambda r: (r["year"], r["id"]))
    if not est or not population:
        return
    curve = _population_in_range(sorted(population), lo, hi)
    peak = max((p for _, p in curve), default=0.0)
    if peak <= 0:
        return
    # a tartomány elején már meglévő népesség (és házállomány) a kiindulópont
    running = max((p for y, p in curve if y <= lo), default=0.0)
    knots = [(float(lo), (running / peak) ** beta)]
    for year, pop in curve:
        running = max(running, pop)
        if year > knots[-1][0]:
            knots.append((float(year), (running / peak) ** beta))
    if len(knots) < 2:  # egyetlen adat sincs a tartomány belsejében
        knots.append((float(hi), knots[0][1]))
    areas = [abs(signed_area([tuple(p) for p in r["footprint"]])) for r in est]
    total, done = sum(areas) or 1.0, 0.0
    for r, area in zip(est, areas, strict=True):
        done += area
        share = done / total
        if share <= knots[0][1]:  # a kezdeti állomány része
            r["year"] = lo
            continue
        (ta, fa), (tb, fb) = next(((a, b) for a, b in zip(knots, knots[1:], strict=False)
                                   if b[1] >= share - 1e-12), (knots[-2], knots[-1]))
        t = tb if fb <= fa else ta + (share - fa) / (fb - fa) * (tb - ta)
        r["year"] = min(max(round(t), lo), hi)


# a népesség ennyi csökkenése két adat között már „fogyás” (a plan_check „a város a lakossággal nő”
# ellenőrzése is ezt a küszöböt és a decline_spans-t használja)
DECLINE_MIN = 0.15
# ennél hosszabb közű adatpár csökkenése nem fogyás, hanem ritka adat (#410 review P1:
# Székesfehérvár 1050 → 1379, 3690 → 3000 – két becslés 330 év távolságban; a „fogyás” 330 évre
# megállította volna a várost)
DECLINE_MAX_YEARS = 150.0
# a visszatöltés legalább a fogyás hosszának ennyi része (#410 review P1: a török kor 118 éve a
# következő adatig, 9 évbe sűrűsödött volna)
RECOVERY_MIN_SHARE = 0.5


def decline_spans(population: list[tuple[float, float]], *, min_drop: float = DECLINE_MIN,
                  max_years: float = DECLINE_MAX_YEARS,
                  year_range: tuple[float, float] | None = None
                  ) -> list[tuple[float, float, float]]:
    """A fogyó szakaszok (tól, ig, a visszatöltés vége): két szomszédos népességadat között
    legalább `min_drop` csökkenés, legfeljebb `max_years` távolságban; az egymást követők egy
    szakasszá olvadnak (Székesfehérvár: 1570–1608–1688). A visszatöltés vége a fogyás utáni első
    adat éve, de legalább a fogyás hosszának RECOVERY_MIN_SHARE-ével az `ig` után; a
    `year_range`-en kívüli adat kimarad, a visszatöltés vége legfeljebb a tartomány vége."""
    pts = sorted((y, p) for y, p in population
                 if year_range is None or year_range[0] <= y <= year_range[1])
    spans: list[list[float]] = []
    for (y0, p0), (y1, p1) in zip(pts, pts[1:], strict=False):
        if p0 > 0 and (p0 - p1) / p0 >= min_drop and y1 - y0 <= max_years:
            if spans and spans[-1][1] == y0:
                spans[-1][1] = y1
            else:
                spans.append([y0, y1])
    years = [y for y, _ in pts]
    out = []
    for a, b in spans:
        end = max(next((y for y in years if y > b), b), b + RECOVERY_MIN_SHARE * (b - a))
        if year_range is not None:
            end = min(end, year_range[1])
        out.append((a, b, end))
    return out


def hold_declines(rows: list[dict], *, population: list[tuple[float, float]],
                  year_range: tuple[float, float],
                  keep_kinds: frozenset[str] = frozenset()) -> int:
    """A fogyás alatt nem épül ház (`proxy_years.decline_hold`, #410; a plan_check „a város a
    lakossággal nő”): a becsült évű ház, amelynek éve egy fogyó szakaszba (tól, ig] esik
    (decline_spans), a visszatöltés éveibe (ig, vége] kerül, a sorrendjét megtartva, legfeljebb
    a `year_range` végére. A városfüggetlen változata annak, amit a Szentendre-konfig a kezdő
    állománnyal ért el (population_peak_end). A forrásolt év és a `keep_kinds` (pl. lakótelep)
    nem változik. A hívó utána újra alkalmazza a not_before/not_after zónákat. Visszaadja az
    áthelyezett házak számát."""
    moved = 0
    for a, b, end in decline_spans(population, year_range=year_range):
        span, room = b - a, max(end - b, 1.0)
        for r in rows:
            if (r["year_source"] == "proxy" and r["kind"] not in keep_kinds
                    and a < r["year"] <= b):
                share = (r["year"] - a) / span
                r["year"] = round(min(b + room * (0.05 + 0.95 * share), year_range[1]), 3)
                moved += 1
    return moved


def _proxy_year(b: Building, proxy: ProxyYearModel, core_xy: tuple[float, float],
                type_ranges: dict[str, tuple[int, int]], roads: "RoadPull | None" = None,
                ) -> float:
    c = centroid(b.footprint)
    distance = math.dist(c, core_xy)
    if roads is not None:
        distance *= roads.factor(c)
    year = proxy.year(distance, osm_id=b.osm_id, xy=c)
    if b.kind in type_ranges:
        # k19 (a tulajdonos: a Püspökmajor mellett „egy teljes másik lakótelep látható már”): a
        # tartomány alá eső év szórva kerül a tartományba – eddig az elejére szorult (240 lakóház
        # 1970-ben, egyszerre)
        t_lo, t_hi = type_ranges[b.kind]
        if year < t_lo:
            year = t_lo + (t_hi - t_lo) * unit_hash("type-year", b.osm_id)
        year = min(year, t_hi)
    return year


@dataclass(frozen=True)
class Phase:
    """Egy lakótelep építési üteme: évtartomány és a házak részaránya (Fowler k19 #13)."""
    start: float
    end: float
    share: float



@dataclass(frozen=True)
class EraLayer:
    """A szőlőhegyek rétege (k20, #191): az eras.png bájtjai és a jelenet meta.landcover.eras
    mezője (`file`, `extent`, `until`, `fade`; Fowler k20-3 #10: egy mező a két összetartozó
    helyett)."""

    png: bytes
    meta: dict


@dataclass(frozen=True)
class Estate:
    """Lakótelep-zóna (`proxy_years.estates`): középpont (helyi m), sugár és forrásolt ütemek.
    A zónák nem fedhetik egymást (config._check_proxy_years)."""
    centre: tuple[float, float]
    radius: float
    phases: tuple[Phase, ...]

    def phase_for(self, key) -> Phase:
        """A ház (`key`: az azonosítója) üteme: hash szerint, a részarányok arányában."""
        pick = unit_hash("estate", key) * sum(ph.share for ph in self.phases)
        ends = list(itertools.accumulate(ph.share for ph in self.phases))
        return self.phases[next((k for k, e in enumerate(ends) if pick <= e), len(ends) - 1)]


ESTATE_SOURCE = "ütem"  # a lakótelep forrásolt ütemébe sorolt ház évének forrása (Fowler k19 #13)


def apply_estates(rows: list[dict], estates: list[Estate], *, kinds: frozenset[str]) -> None:
    """Lakótelepek forrásolt ütemei (k19; docs/kutatas-k6.md 2.): a zónába eső, becsült évű,
    `kinds` fajtájú ház a zóna egyik ütemében épül (Estate.phase_for), az ütemen belül
    egyenletesen szórva; a kinövés ideje is az ütemen belül (`grow_years`, a panel_growth így nem
    tolja tovább), az év forrása ESTATE_SOURCE."""
    for r in rows:
        if r["year_source"] != "proxy" or r.get("kind") not in kinds:
            continue
        c = centroid([tuple(p) for p in r["footprint"]])
        zone = next((z for z in estates if math.dist(c, z.centre) <= z.radius), None)
        if zone is None:
            continue
        ph = zone.phase_for(r["id"])
        # a kinövés (PANEL_GROW_YEARS, rövidebb ütemnél az ütem hossza) is az ütemen belül
        # (Codex k19 #1: a panel_growth utána még egy évet adott hozzá)
        grow = min(PANEL_GROW_YEARS, ph.end - ph.start)
        r["year"] = ph.start + grow + (ph.end - ph.start - grow) * unit_hash("estate-year", r["id"])
        r["grow_years"] = max(grow, 0.01)
        r["year_source"] = ESTATE_SOURCE


def assemble_buildings(*, buildings: list[Building], grid: HeightGrid, proxy: ProxyYearModel,
                       core_xy: tuple[float, float], year_range: tuple[int, int],
                       overrides: dict[int | str, float] | None = None,
                       type_ranges: dict[str, tuple[int, int]] | None = None,
                       predecessors: bool = False,
                       main_roads: list[list[tuple[float, float]]] = (),
                       road_pull: float = 0.0, road_reach_m: float = 60.0) -> list[dict]:
    """Az évszám az elkészülés éve, a `year_range`-be szorítva: így az utolsó kulcsévre
    minden épület kész (a növekedés előtte zajlik, lásd `timeline.growth_factor`).
    Elsőbbség: forrásból (OSM-név szerinti felülírás, pl. Wikipédia) → OSM `start_date` →
    becslés a távolságból, amelyet az épülettípus évtartománya (pl. társasház: lakótelepek
    kora) leszűkít. `predecessors` esetén az OSM-évnél korábbi becslés nyer
    („elődépület”: a mai, későbbi ház helyén már korábban is állt egy, pl. a pesti
    belváros bérházai előtt); a név szerinti forrás ilyenkor is elsőbb."""
    lo, hi = year_range
    overrides, type_ranges = overrides or {}, type_ranges or {}
    roads = (RoadPull(SegmentIndex(main_roads, cell=road_reach_m), road_pull, road_reach_m)
             if main_roads and road_pull > 0 else None)
    out = []
    for b in buildings:
        if (key := b.osm_id if b.osm_id in overrides else b.name) in overrides:
            year, source = overrides[key], "forrás"
        elif b.start_year is not None:
            year, source = b.start_year, "osm"
        else:
            year, source = _proxy_year(b, proxy, core_xy, type_ranges, roads), "proxy"
        if predecessors and source == "osm":
            if (guess := _proxy_year(b, proxy, core_xy, type_ranges, roads)) < year:
                year, source = guess, "elődépület"
        out.append({
            "id": b.osm_id,
            "footprint": [[round(x, 2), round(y, 2)] for x, y in b.footprint],
            "height": round(b.height, 2),
            "base_z": round(grid.min_under(b.footprint), 2),
            "year": min(max(year, lo), hi),
            "year_source": source,
            "name": b.name,
            "kind": b.kind,
        })
    return out


# az út a környékén (ennyi méteren belül) épülő házaival jelenik meg; az üres-utca mérés is ezt
# használja (Fowler k15 #2: egy helyen, landuse.STREET_HOUSE_M)
STREET_RADIUS_M = STREET_HOUSE_M
ROAD_YEARS = {"minor": 1960, "major": 1700, "track": 1690, "rail": 1888,
              "light_rail": 1900}  # alapévek (a konfig road_years felülírja)
# ezek nem a házakhoz, hanem az alapévhez kötve
FIXED_ROAD_KINDS = frozenset({"track", "rail", "light_rail"})
WHOLE_ROAD_KINDS = frozenset({"rail", "light_rail"})  # filmidő-kódnál egyben (a HÉV-effekt)


def _road_years(cfg: dict, roads, buildings: list[dict],
                ancient: AncientRoad | None = None,
                far_points: list[tuple[tuple[float, float], float]] = ()) -> list[float]:
    """Az utak (és hidak) megjelenésének éve: a környező házakból, az osztály alapévéből
    és a név szerinti felülírásokból (citylapse.landuse.street_years). `ancient`: az ősi út
    szabálya (ancient_rule; None: a konfigból). `far_points`: a kétszintű LOD távoli dobozai
    (hely, év; far.year_points), hogy a távoli utak is a házaikkal jelenjenek meg (#347)."""
    ancient = ancient_rule(cfg) if ancient is None else ancient
    # az út a legkorábbi közeli telek előtt jelenik meg: út → telek → ház (issue #35,
    # konkurencia-k12; előtte az út az elkészüléskor, a kinövő ház után jött)
    points = [(centroid([tuple(p) for p in b["footprint"]]), plot_year(b) - STREET_LEAD_YEARS)
              for b in buildings]
    points += [(xy, year - STREET_LEAD_YEARS) for xy, year in far_points]
    defaults, rails = {**ROAD_YEARS, **cfg.get("road_years", {})}, rail_rule(cfg)
    return street_years(roads, points, radius=STREET_RADIUS_M,
                        defaults=defaults,
                        fixed=FIXED_ROAD_KINDS,
                        overrides={o["name"]: o["year"] for o in cfg.get("road_overrides", [])},
                        pinned=[_pinned_year(r, ancient, rails, defaults) for r in roads])


def _pinned_year(r: Road, ancient: AncientRoad, rails: RailLines,
                 defaults: dict[str, float]) -> float | None:
    """Az út rögzített éve: az ősi út, különben a vasútvonal (rail_lines) éve, vagy None."""
    if (old := ancient.year_of(r)) is not None:
        return old
    return rails.year_of(r, defaults)


def rail_rule(cfg: dict) -> RailLines:
    """Sydney k3 (#353): a konfig `rail_lines` vasútvonalai helyi méterben (landuse.RailLines;
    üres, ha nincs)."""
    if not cfg.get("rail_lines"):
        return RailLines()
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    # Szfv k16 (#544): a kiemelt hálózat (`timeline.networks`) állomása körül `yard_m`-en belül
    # a vágányok a hálózat évében (a szerelvény a már kirajzolt sínen fut be az állomásra)
    yards = [(*proj.to_xy(n["terminus"]["lat"], n["terminus"]["lon"]), float(n["yard_m"]),
              float(n["year"])) for n in cfg.get("timeline", {}).get("networks", [])
             if "yard_m" in n and "terminus" in n]
    return RailLines.from_spec(cfg["rail_lines"], proj.to_xy, yards)


def ancient_rule(cfg: dict) -> AncientRoad:
    """k21 (konkurencia-k21 P2-1): az ősi út (a konfig `ancient_road`) szabálya helyi méterben
    (landuse.AncientRoad; üres, ha nincs). Az ősi darab éve elsőbb a név szerinti felülírásnál
    (a Kossuth Lajos utca 1700-a a falvakban marad), és az egész út egyszerre, ház nélkül is áll:
    a római limes-út a réten táj, nem üres utca. k22 (Fowler k21 #3): a build_landcover egyszer
    számolja, és a négy fogyasztónak (town_roads, _road_years, _road_clocks, fixed_roads) adja."""
    if not cfg.get("ancient_road"):
        return AncientRoad()
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    return AncientRoad.from_spec(cfg.get("ancient_road"), proj.to_xy)


def town_roads(cfg: dict, roads: list[Road], buildings: list[dict],
               proj: LocalProjection, ancient: AncientRoad | None = None) -> list[Road]:
    """k19 (#151, konkurencia-k18 P1-1): a terep útrétegeibe (streets.png, city_streets.png) és
    a hidakhoz kerülő utak. A város bbox-án + GROUND_MARGIN_M-en (a városi rácson) kívül a lakóutca
    csak akkor marad, ha ORPHAN_STREET_M-en belül a jelenetben ház áll (landuse.
    drop_houseless_streets); a sziget és Pomáz így szántó, rét és erdő a fő utakkal. A
    bbox-határ magában nem elég: a 2. lépcsőben (szomszéd települések) a bbox-on kívül is lesz
    ház, és az épületek közelsége a bbox szélén átnyúló utcát is jól kezeli; a név szerint
    felülírt út (road_overrides) és az ősi út (`ancient`, None: a konfigból) mindig marad."""
    ancient = ancient_rule(cfg) if ancient is None else ancient
    gb = expand_bbox(cfg["bbox"], GROUND_MARGIN_M)
    gx0, gy0 = proj.to_xy(gb["south"], gb["west"])
    gx1, gy1 = proj.to_xy(gb["north"], gb["east"])
    return drop_houseless_streets(
        roads, [centroid([tuple(p) for p in b["footprint"]]) for b in buildings],
        (gx0, gy0, gx1, gy1), keep_names={o["name"] for o in cfg.get("road_overrides", [])},
        keep_road=ancient.contains)


def build_bridges(cfg: dict, buildings: list[dict], grid: HeightGrid,
                  roads: list[Road],
                  far_points: list[tuple[tuple[float, float], float]] = ()) -> list[dict]:
    """A víz fölötti hidak a saját évükkel (a road_overrides itt is érvényes, pl. a
    Lánchíd 1849). `roads`: a town_roads már szűrt útjai (Fowler #17: a build_landcover
    LandcoverLayers.town_roads-a; Fowler k19-2 #14: kötelező, a szűrés itt nem fut újra)."""
    bridges = water_bridges(roads, _road_years(cfg, roads, buildings, far_points=far_points),
                            grid.sample,
                            cfg["terrain"]["water_level"])
    named = {o["name"] for o in cfg.get("road_overrides", [])}
    floor = cfg.get("bridge_min_year")  # név szerinti év nélkül ennél korábban nincs híd
    for b in bridges:
        if floor is not None and b["name"] not in named:
            b["year"] = max(b["year"], floor)
    return bridges


# a házak körül csak szórt kerti fák (a k20 óta a vegetation-ban, a fákkal együtt)
CITY_TREE_RADIUS_M, CITY_TREE_DENSITY = vegetation.CITY_TREE_RADIUS_M, vegetation.CITY_TREE_DENSITY


class LandcoverLayers(NamedTuple):
    """A terep textúrái (PNG-bájtok) és közös kiterjedésük helyi méterben."""

    base: bytes  # felszínborítás (RGB) és fasűrűség (alfa)
    streets: bytes  # utak, alfa = a megjelenés kódolt éve
    water: bytes  # vízmaszk
    ground: bytes  # udvarok és terek, alfa = a megjelenés kódolt éve (városi rács)
    city_streets: bytes  # az utak finomabban a városi rácson (ott ez látszik, nem a streets)
    extent: list[float]  # [x0, y0, x1, y1]
    ground_extent: list[float]  # a városi rács: a város bbox-a + GROUND_MARGIN_M
    streams: bytes = b""  # patakmaszk (Bükkös, Dera: a tulajdonos, 4. kör)
    code: LayerCode = YEAR_CODE  # az alfakód: évszám, vagy (k14, #55) filmidő (landuse)
    core: list[float] | None = None  # a mag helye (m): az útburkolat kora ettől (#64)
    # a legrosszabb pillanat [rész, filmidő]: a városi utcák mekkora része áll üresen (#72)
    empty_streets: list[float] | None = None
    # Fowler #17 (k19 review): a town_roads szűrte utak; a build_bridges ezt kapja, így a
    # házközelségi szűrés (centroidok, rács) a jelenetenként egyszer fut
    town_roads: tuple[Road, ...] = ()
    # k20 (#189, #191): a várossal változó fák (vegetation.tree_points) és a szőlőhegyek rétege
    # (RGB a szín, alfa a telepítés kódolt ideje; a városi rácson) a `vegetation` konfiggal
    trees: list | None = None
    eras: "EraLayer | None" = None
    # k20 (#187): mennyivel látszik az utca a háza előtt (Fowler k21-1 #5: nevesített mezőkkel;
    # a scene.json-ba dictként kerül)
    street_lead: StreetLead | None = None
    # k24 (#253): az udvarok és terek finom kódja (R; landuse.LayerCode.encode_fine) és beúszása
    # (landuse.GROUND_FADE_S) – csak filmidő-kódnál
    ground_fine: bytes = b""
    ground_fade: float | None = None
    # k9 (#505): a lefedettség lépcsőfüggvénye texelenként (landuse.cover_steps_layer: R = a
    # mosóablak legkorábbi kódja, G = addig a lefedettség, B = a legkésőbbi kód, A = a texel
    # kódjáig) – a terep-shader ebből vágja a szegélyt az évkód texelhatára helyett
    ground_steps: bytes = b""
    # k10 (#513): az útrétegek élsimított lefedettsége (landuse.render_street_cover: R = a
    # lefedettség, A = a kód a vonalnál szélesebben) – csak filmidő-kódnál
    streets_cover: bytes = b""
    city_streets_cover: bytes = b""
    # Sydney k3: a városonként felülírt udvarszín (a konfig `ground_colors.yard`-ja; a meta-ba
    # csak felülírásnál kerül) és a távoli dobozok beépült celláinak összesítése
    yard_rgb: tuple[int, int, int] | None = None
    far_yards: dict | None = None
    # k6 (#484): a mocsár száraz pereme (marsh_dry.png; a talajréteg kódolásával, a házak körül
    # marsh.MARSH_DRY_M-rel, R = 255) – csak `marsh` effekttel és filmidő-kóddal
    marsh_dry: bytes = b""
    # k9 (#509): a mesterséges tavak (a konfig `dated_water`-e; dated_water_layer): R = a
    # vízfedés (mint a water.png), alfa = az építési év kódja; a vízmaszkban nincsenek benne
    dated_water: bytes = b""
    # … és a vízmaszkban maradt egyenes partú tavak [x, y, egyenes arány] (plan_check)
    straight_water: list | None = None


GROUND_MARGIN_M = 300.0  # a talajréteg ennyivel nagyobb a város bbox-ánál
CITY_PX_SCALE = 2  # a városi rétegek (udvarok, utak) ennyiszer szélesebbek pixelben; a kisebb
# területen így ~1 m/pixel, különben a keskeny utak és az udvarok széle lépcsős
PLOT_LEAD_YEARS = 4  # a telek ennyi évvel az építkezés kezdete előtt látszik (inspirációs videók)
STREET_LEAD_YEARS = 3  # az utca ennyivel a legkorábbi közeli telek előtt (issue #35)
# k14 (#55): filmidőben – a darab a közeli telek előtt ennyivel, a ház nélküli darab a házas
# darabtól az út hosszában ekkora sebességgel nő ki, ilyen hosszú darabokban
# k20 (#187): az utca a telkével együtt (0,8 s-mal előtte: a telekkel együtt 2,3 s-mal a ház előtt)
STREET_LEAD_S, STREET_GROW_M_S, STREET_PIECE_M = 0.0, 30.0, 25.0
STREET_REACH_M = 75.0  # … de a házas darabtól legfeljebb ennyire (helyi állókép, 1690)
# … a ház nélküli út (földút, főút, erdei út) a magtól kifelé futó hullámban: az osztály
# alapévétől ennyi filmidő alatt ér ennyi méterre, és tovább ugyanígy (k14: a 1690-es földutak
# 1530 km-e, a főutak 1700-ban, a ház nélküli mellékutak 1960-ban egy kockán ugrottak be)
# k19 (a ház nélküli lakóutcák szűrése után, #151, kisebb a teljes úthálózat, és az 1760-as
# földutak egy kódlépésben 5%-nál nagyobb részt adtak – plan_check „az utak folyamatosan épülnek
# ki”): 15 → 20 s; k20 (az 1966–1969 évek a közös lakótelep-kép után gyorsabban telnek, két
# útosztály hulláma egy kódlépésre esett: 4:22-kor 5,05%): 20 → 25 s; k21: a hullám útonként
# ±ROAD_JITTER_S/2 determinisztikus eltolást kap (az út egyben marad) – a hullám hosszának hangolása
# csak máshová tolta az egybeesést (30 s-nál 2:46-kor a teljes útréteg 6%-a)
ROAD_WAVE_S, ROAD_WAVE_M, ROAD_JITTER_S = 25.0, 5000.0, 3.0
ROAD_WAVE_END_S = 2.0  # a leghosszabb hullám ennyivel a film vége előtt ér a szélre (Sydney k3)
STREET_SPREAD_S = 2.5
# … kivéve a lakótelepi tömbházakat: ott a föld az építkezéssel együtt jelenik meg (9. kör, a
# tulajdonos: „a lakótelepeknek már ott van a hely kidöngölve földből, és oda épülnek”)
NO_PLOT_LEAD_KINDS = frozenset({"apartments"})
YARD_M = 10.0  # a házak körüli udvar szélessége
SQUARE_RADIUS_M = 80.0  # a tér a környező legkorábbi házzal együtt jelenik meg
SQUARE_DEFAULT_YEAR = 1700.0  # ha nincs ház a tér közelében


def plot_year(b: dict) -> float:
    """A telek (udvar) megjelenésének éve: a kinövés kezdete előtt PLOT_LEAD_YEARS-szel, a ház
    saját (rövidebb) kinövési idejéhez arányosan. 8. kör (check_render: villanás 1676-nál): a
    csoportosan, a fejezetben kinövő házak (`grow_years`) udvara a rögzített 12 + 4 évvel egy
    kockán, 14 évvel a házak előtt bukkant fel."""
    start = grow_start_year(b)
    if b.get("kind") in NO_PLOT_LEAD_KINDS or b.get("plot_with_house"):
        return start
    return start - PLOT_LEAD_YEARS * (b["year"] - start) / GROW_YEARS


# a telek legfeljebb ennyi filmidővel előzi meg a ház kinövését (#86: 1,5 s; k20, #187,
# kritika-k20 P3-10: a telek-körvonal és az utca a házzal együtt, legfeljebb 0,5 s-mal előtte)
PLOT_LEAD_MAX_S = HOUSELESS_LEAD_MAX_S


# k24 (#253, kritika-k23 P2-1: az udvarfolt kb. 0,9 s-mal a házak után jelent meg): az udvar
# legalább ennyivel a ház kinövése előtt kezd beúszni, így a ház első kockáján már több mint félig
# látszik (GROUND_FADE_S beúszás, a finom kód legfeljebb lépés/FINE_STEPS ≈ 5 ms késése mellett)
YARD_READY_S = 0.6 * GROUND_FADE_S


def yard_clock(b: dict, clock) -> float:
    """Az udvar (a talajréteg telke) megjelenésének filmideje: plot_clock, de legalább
    YARD_READY_S-mal a ház kinövése előtt (k24, #253) – így legfeljebb PLOT_LEAD_MAX_S-mal előtte,
    és a ház első kockáján az udvar már több mint félig látszik. Az utcák és a fák a plot_clock
    szerint mennek."""
    return min(plot_clock(b, clock), clock(grow_start_year(b)) - YARD_READY_S)


def plot_clock(b: dict, clock) -> float:
    """A telek (udvar) megjelenésének filmideje: plot_year szerint, de legfeljebb
    PLOT_LEAD_MAX_S-mal a ház kinövése előtt (k16, #86, kritika-k15 P2-3: a lassú korszakban a
    4 éves előfutás sok másodperc volt – üres udvarfoltok és ház nélküli utcacsonkok a
    HÉV-állomás körül). Az utcák órája is ebből indul (_road_clocks). A terep rétege ezt nem
    korábbra kerekítve kódolja (LayerCode.encode_after), így a látható előfutás sem több."""
    return max(clock(plot_year(b)), clock(grow_start_year(b)) - PLOT_LEAD_MAX_S)


def fixed_roads(cfg: dict, ancient: AncientRoad) -> Callable[[Road], bool]:
    """Az egész út egyszerre jelenik meg (név szerinti felülírás, vasút, ősi út; _road_clocks) –
    az üres-utca mérés ezeket nem nézi (szándékosak; Fowler k15 #3: egy szabály egy helyen; k22:
    a névhalmaz és az ősi út szabálya egyszer számolva). Az útdarab (street_piece_clocks) a
    `whole` jelzőjével: az ősi út doboza szélén túli darab is az egész úttal jön (#417, #419)."""
    named = {o["name"] for o in cfg.get("road_overrides", [])}
    return lambda road: (road.whole or road.name in named or road.kind in WHOLE_ROAD_KINDS
                         or ancient.contains(road))


def road_jitter(road: Road) -> float:
    """Az út hullámának determinisztikus eltolása (−0,5..0,5; ×ROAD_JITTER_S). k22 (Google k21
    #4): a kulcs a név és a két végpont (méterre, rendezve) – az egy csomópontból induló, azonos
    osztályú utak eddig ugyanazt kapták, a megfordított út mást."""
    ends = sorted((round(p[0]), round(p[1])) for p in (road.points[0], road.points[-1]))
    return unit_hash("úthullám", f"{road.kind}:{road.name or ''}:{ends}") - 0.5


def _road_clocks(cfg: dict, roads: list[Road], buildings: list[dict], clock,
                 ancient: AncientRoad | None = None, track_lead_s: float = 0.0,
                 far_points: list[tuple[tuple[float, float], float]] = (),
                 film_s: float | None = None) -> tuple[list[Road], list[float]]:
    """Az utak darabjai és megjelenésük filmideje (k14, #55): a darab a közeli telek előtt
    STREET_LEAD_S-sel, a ház nélküli darab a házas darabtól hosszában nő ki
    (landuse.street_piece_clocks); a név szerinti felülírás és a vasút az egész útra érvényes,
    a ház nélküli út (a földút is) az osztály alapévétől a magtól kifelé futó hullámban. A kiemelt
    hálózat (`timeline.networks`, a HÉV) osztályú és évű vasútja `track_lead_s`-sel korábban:
    a szerelvény rail.TRAIN_LEAD_S-mal az átadás előtt indul (k22, Codex k21 #1). `film_s`: a
    film hossza; a ház nélküli hullám ez előtt ér véget (Sydney k3; None: nincs korlát)."""
    ancient = ancient_rule(cfg) if ancient is None else ancient
    is_fixed = fixed_roads(cfg, ancient)
    nets = {(n["kind"], float(n["year"])) for n in cfg.get("timeline", {}).get("networks", [])}
    defaults = {**ROAD_YEARS, **cfg.get("road_years", {})}
    overrides = {o["name"]: o["year"] for o in cfg.get("road_overrides", [])}
    core = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"]).to_xy(
        cfg["core"]["lat"], cfg["core"]["lon"])
    # k21: a házhoz kötött utca házanként 0–STREET_SPREAD_S-mal a ház után (a ház elé soha): a
    # környék azonos évre becsült házai egyszerre nőttek ki, és az utcáik egy kódlépésben az utak
    # 5%-át adták (plan_check „az utak folyamatosan épülnek ki”, 4:26)
    houses = [(centroid([tuple(p) for p in b["footprint"]]),
               plot_clock(b, clock) - STREET_LEAD_S + STREET_SPREAD_S * unit_hash("utca", b["id"]))
              for b in buildings]
    # kétszintű LOD (#347): a távoli dobozok utcái is a házukkal (a doboznak nincs telke: az
    # évéből, ugyanazzal az előnnyel és szórással)
    houses += [(xy, clock(year) - STREET_LEAD_S + STREET_SPREAD_S * unit_hash("utca-far", i))
               for i, (xy, year) in enumerate(far_points)]

    rails = rail_rule(cfg)

    def whole(r: Road) -> float:
        if (old := ancient.year_of(r)) is not None:
            return clock(old)
        if r.name in overrides:
            return clock(overrides[r.name])
        if (line := rails.year_of(r, defaults)) is not None:  # Sydney k3 (#353): rail_lines
            # Szfv k16 (#544): a kiemelt hálózat évével egyező vonal is előbb (a sín a
            # szerelvény indulására kész)
            return clock(line) - (track_lead_s if (r.kind, float(line)) in nets else 0.0)
        base = road_base_year(r, defaults)
        return clock(base) - (track_lead_s if (r.kind, float(base)) in nets else 0.0)
    fixed = [whole(r) if is_fixed(r) else None for r in roads]

    # Sydney k3 (#353, plan_check „az utak folyamatosan épülnek ki”, 5:17,5): a 60 km-es
    # téglalap szélén a ház nélküli út hulláma a film vége után járt – a 255-ös kód (317,5 s) az
    # utak 4,7%-át egyszerre, az epilógusban rajzolta ki. Ha egy osztály hulláma a film végén
    # (`film_s` − ROAD_WAVE_END_S) túlnyúlik, az osztály hulláma arányosan összenyomódik, hogy a
    # leghosszabb is előtte érjen a szélre (a sorrend és a folytonosság marad). A hullámon belül
    # maradó város (Szentendre) egy futással, változatlanul kész.
    peak: dict[float, float] = {}
    squeeze: dict[float, float] = {}

    def wave(road: Road, xy: tuple[float, float]) -> float:
        base = clock(road_base_year(road, defaults))
        t = ROAD_WAVE_S * math.dist(xy, core) / ROAD_WAVE_M + ROAD_JITTER_S * road_jitter(road)
        peak[base] = max(peak.get(base, -math.inf), t)
        return base + t * squeeze.get(base, 1.0)

    def run():
        return street_piece_clocks(roads, houses, radius=STREET_RADIUS_M, speed=STREET_GROW_M_S,
                                   piece_m=STREET_PIECE_M, fixed=fixed, default=wave,
                                   reach=STREET_REACH_M, share=STREET_HOUSE_SHARE,
                                   outer=STREET_TOWN_M, outer_share=STREET_TOWN_SHARE)
    out = run()
    if film_s is not None:
        end = film_s - ROAD_WAVE_END_S
        squeeze.update({base: (end - base) / t for base, t in peak.items()
                        if base + t > end and end > base and t > 0})
        if squeeze:
            out = run()
    return out


def caption_band_off(cfg: dict) -> bool:
    """Sydney k3 P2-7 (kritika-sydney-k3: a cím mögötti sötét sáv a víz és a rét fölött a teljes
    képszélességben látszik): a konfig `output.caption_band`-je false – a fejezetcím sáv nélkül,
    csak a betűk körvonalával (overlay.outlined_text). Alapból a sáv marad (Szentendre)."""
    return (cfg.get("output") or {}).get("caption_band", True) is False


def ground_colors(cfg: dict) -> dict[str, tuple[int, int, int]]:
    """A konfig `ground_colors`-a (Sydney k3): kulcs (landuse.GROUND_COLOR_KEYS) → RGB; a `_`
    kezdetű kulcs megjegyzés. Üres: a közös színek (AREA_STYLE, BASE_STYLE, YARD_RGB)."""
    return {k: tuple(v) for k, v in (cfg.get("ground_colors") or {}).items()
            if not k.startswith("_")}


def far_yard_cells(cfg: dict, body: bytes, extent: tuple[float, float, float, float],
                   size: int, yard_time: Callable[[float], float]) -> BuiltCells | None:
    """A távoli dobozok udvara (Sydney k3, `far_buildings.yards`): a talajréteg (`extent`,
    `size` pixel széles, mint a landuse._ground_raster) `yard_cell_m`-es cellái (far.CellGrid,
    a plan_check.built_contrast is ezen mér), mindegyik a benne álló legkorábbi doboz
    `yard_time(év)` idejével. A közeli zónák (`far_buildings.near`) celláit kihagyja (Sydney k3
    P1-3: ott a ház udvara a házzal jön, far.drop_near_cells). None, ha ki van kapcsolva."""
    fb = cfg.get("far_buildings") or {}
    if not fb.get("yards") or not body:
        return None
    x0, y0, x1, y1 = extent
    height = max(1, round(size * (y1 - y0) / (x1 - x0)))
    px = far.cell_px(fb.get("yard_cell_m", far.DEFAULT_YARD_CELL_M), extent, size)
    years = far.built_cells(body, extent, size, height, px)
    if fb.get("near") and "center" in cfg:
        proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
        far.drop_near_cells(years, far.CellGrid(extent, size, height, px),
                            far.near_zones(fb["near"], proj))
    memo: dict[float, float] = {}
    times = {}
    for cell, year in years.items():
        if (t := memo.get(year)) is None:
            t = memo[year] = yard_time(year)
        times[cell] = t
    return BuiltCells(px, times)


def build_landcover(cfg: dict, land_osm: dict, buildings: list[dict],
                    size: int = 2048, timeline: Timeline | None = None,
                    terrain: HeightGrid | None = None, water=None,
                    far_points: list[tuple[tuple[float, float], float]] = (),
                    far_body: bytes = b"") -> LandcoverLayers:
    """Felszínborítási textúra, az utak és a beépített talaj (udvarok, terek) korszakhű
    rétege és a vízmaszk a terep teljes területére. Az utak és udvarok évét a
    `buildings` (scene.json-sorok) évszámai, a konfig `road_years` és `road_overrides`
    mezői adják. A konfig `vegetation` kulcsával (k20, #189, #191) és a (nem nagyított)
    `terrain` rácssal a város fái és a szőlőhegyek is (build_vegetation). `water`: a kész
    vízmaszk (water_mask, ugyanekkora `size`-zal), különben itt renderelődik. A `far_body` (a
    far.bin rekordjai) a `far_buildings.yards` kapcsolóval a talajréteg beépült celláit adja
    (far_yard_cells); a konfig `ground_colors`-a a talajszíneket írja felül (Sydney k3)."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    colors = ground_colors(cfg)
    yard_rgb = colors.get("yard", YARD_RGB)
    x0, y0, x1, y1 = landcover_extent(cfg, proj)
    areas, roads = areas_and_roads_from_overpass(land_osm, proj)
    ancient = ancient_rule(cfg)  # k22 (Fowler k21 #3): egyszer, a fogyasztók ezt kapják
    is_fixed = fixed_roads(cfg, ancient)
    # k19 (#151): ház nélkül nincs lakóutca
    roads = town_roads(cfg, roads, buildings, proj, ancient)
    kept = tuple(roads)  # a darabolás előtt (a hidakhoz: Fowler #17)
    extent = (x0, y0, x1, y1)
    squares = square_rings_from_overpass(land_osm, proj)
    base = render_landcover(areas, extent=extent, size=size, colors=colors)
    wild = _blank_like(base)  # a ritkítás előtti fasűrűség (a fák alapállapota, k20)
    wild.data[:] = base.data
    thin_trees(base, [[tuple(p) for p in b["footprint"]] for b in buildings],
               radius=CITY_TREE_RADIUS_M, density=CITY_TREE_DENSITY)
    thin_trees(base, squares, radius=1.0, density=0)  # kövezett téren nincs fa
    if timeline is not None:  # k14 (#55): filmidő-kód, darabonként kinövő utak
        def clock(year: float) -> float:
            return timeline.film_seconds(year)
        step = clock_step(timeline.film_length())
        # TikTok-k2 (#276): a változat kérésére a beúszás a teljes kódlépés (nem lüktet)
        layer_code = clock_code(step, step if cfg["terrain"].get("clock_fade_full") else None)
        # k22 (Codex k21 #1): a HÉV sínje a szerelvény indulására teljesen látszik (a kód felfelé
        # kerekítése és a beúszás is előtte)
        roads, road_years = _road_clocks(cfg, roads, buildings, clock, ancient,
                                         track_lead_s=TRAIN_LEAD_S + layer_code.step
                                         + layer_code.fade, far_points=far_points,
                                         film_s=timeline.film_length())
        # a ház kinövésének kezdete, nem a telek (Codex k15 #2: a telek évekkel előbb)
        starts = [(centroid([tuple(p) for p in b["footprint"]]), clock(grow_start_year(b)))
                  for b in buildings]
        # Sydney k3 (#353, „telek és utca a házzal együtt”: a Parramatta-zóna szélén az utca
        # 209,8 s-mal a háza előtt): a távoli doboz is ház – kinövés nélkül, az évében áll
        # (blender scenekit.far: grow 0) –, az utcája nem fut elő a mellette álló dobozokhoz
        # képest. Távoli dobozok nélkül (Szentendre) változatlan.
        starts += [(xy, clock(year)) for xy, year in far_points]
        empty = empty_streets(roads, road_years, starts, film_s=timeline.film_length(),
                              skip=is_fixed)
        # k20 (#187): felfelé kerekítve – a kerekítés (±lépés/2 ≈ 0,7 s) ne hozza a telket és
        # az utcát a ház elé
        when, encode = clock, layer_code.encode_after
        lead = street_lead(roads, road_years, starts,
                           shown=lambda t: layer_code.decode(encode(t)),
                           skip=is_fixed)
    else:
        road_years, empty, lead = _road_years(cfg, roads, buildings, ancient,
                                                   far_points), None, None
        layer_code = YEAR_CODE
        when, encode = (lambda y: y), layer_code.encode
    streets = render_streets(roads, road_years, extent=extent, size=size, encode=encode)
    streets_cover = city_cover = b""
    if timeline is not None:  # k10 (#513): élsimított útszegély (terrain.year_layer street_cover)
        pad_street_colors(streets)
        streets_cover = render_street_cover(roads, road_years, extent=extent, size=size,
                                            encode=encode).to_png()
    streets_png = streets.to_png()
    if water is None:
        water = water_mask(cfg, land_osm, size)
    # a telek (udvar) néhány évvel a ház előtt jelenik meg: az új negyed tervezettnek látszik
    houses = [([tuple(p) for p in b["footprint"]],
               plot_clock(b, when) if timeline is not None else when(plot_year(b)))
              for b in buildings]
    # k24 (#253): a talajréteg udvara a ház első kockáján már látszik (yard_clock), finom kóddal
    yards = ([([tuple(p) for p in b["footprint"]], yard_clock(b, when)) for b in buildings]
             if timeline is not None else houses)
    centres = [(centroid([tuple(p) for p in b["footprint"]]), b["year"]) for b in buildings]

    def square_year(ring) -> float:
        """A tér széle körüli SQUARE_RADIUS_M sávban (vagy a téren) álló legkorábbi ház."""
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        lo_x, hi_x = min(xs) - SQUARE_RADIUS_M, max(xs) + SQUARE_RADIUS_M
        lo_y, hi_y = min(ys) - SQUARE_RADIUS_M, max(ys) + SQUARE_RADIUS_M
        return when(min((y for (px, py), y in centres if lo_x <= px <= hi_x
                         and lo_y <= py <= hi_y
                         and distance_to_ring((px, py), ring) <= SQUARE_RADIUS_M),
                        default=SQUARE_DEFAULT_YEAR))
    gb = expand_bbox(cfg["bbox"], GROUND_MARGIN_M)
    gx0, gy0 = proj.to_xy(gb["south"], gb["west"])
    gx1, gy1 = proj.to_xy(gb["north"], gb["east"])
    ground_extent = (max(gx0, x0), max(gy0, y0), min(gx1, x1), min(gy1, y1))  # a terepen belül
    cells = far_yard_cells(cfg, far_body, ground_extent, size * CITY_PX_SCALE,
                           _far_yard_time(when, timeline is not None))
    ground_kw = {"extent": ground_extent, "size": size * CITY_PX_SCALE, "yard_m": YARD_M,
                 "square_year": square_year, "yard_rgb": yard_rgb, "cells": cells}
    fine_png, ground_fade, dry_png, steps_png = b"", None, b"", b""
    if timeline is not None:  # k24 (#253): az alfakód lefelé, a finom kód felfelé kerekítve
        ground, fine = render_ground_layers(yards, squares, code=layer_code, **ground_kw)
        steps = Raster(fine.width, fine.height, fine.x0, fine.y0, fine.x1, fine.y1)
        # k7 (#495): sima udvarszegély (terrain `cover`); k9 (#505): a lépcsős lefedettség
        soften_ground_edges(ground, fine, steps)
        ground_png, fine_png, steps_png = ground.to_png(), fine.to_png(), steps.to_png()
        ground_fade = GROUND_FADE_S
        if any(e.kind == "marsh" for e in timeline.effects):
            dry_png = marsh_dry_layer(yards, cells, code=layer_code, extent=ground_extent,
                                      size=size * CITY_PX_SCALE).to_png()
    else:
        ground_png = render_ground(yards, squares, encode=encode, **ground_kw).to_png()
    city = render_streets(roads, road_years, extent=ground_extent, size=size * CITY_PX_SCALE,
                          encode=encode)
    if timeline is not None:  # k10 (#513)
        city_cover = render_street_cover(roads, road_years, extent=ground_extent,
                                         size=size * CITY_PX_SCALE, encode=encode).to_png()
    dated_png, straight = b"", None
    if (rule := cfg.get("dated_water")) is not None:  # k9 (#509)
        dated_png = dated_water_layer(land_osm, proj, rule, extent=extent, size=size,
                                      aa=cfg["terrain"].get("water_aa", 0),
                                      code=encode_after_year(layer_code, when, rule["year"]))
        straight = straight_water(water_areas_from_overpass(land_osm, proj, rule), rule)
    lines = stream_lines_from_overpass(land_osm, proj)
    streams = render_streams(lines, extent=extent, size=size)
    trees = eras = None
    if cfg.get("vegetation") is not None:
        trees, eras = build_vegetation(
            cfg, base, wild, water=water, streams=streams, city_streets=city,
            houses=[(ring, t, b.get("kind", "yes"), b["year"])
                    for (ring, t), b in zip(houses, buildings, strict=True)],
            squares=[(r, square_year(r)) for r in squares], stream_lines=lines,
            ground_extent=ground_extent, core=proj.to_xy(cfg["core"]["lat"], cfg["core"]["lon"]),
            timeline=timeline, terrain=terrain, code=layer_code)
    return LandcoverLayers(
        base=base.to_png(), streets=streets_png, water=water.to_png(), ground=ground_png,
        city_streets=(pad_street_colors(city) or city).to_png() if timeline is not None
        else city.to_png(), extent=_rounded(extent, 1),
        streets_cover=streets_cover, city_streets_cover=city_cover,
        ground_extent=_rounded(ground_extent, 1), streams=streams.to_png(), code=layer_code,
        core=_rounded(proj.to_xy(cfg["core"]["lat"], cfg["core"]["lon"]), 1),
        empty_streets=_rounded(empty, 3) if empty else None, town_roads=kept,
        trees=trees, eras=eras, street_lead=lead.rounded(3) if lead else None,
        ground_fine=fine_png, ground_fade=ground_fade, ground_steps=steps_png,
        marsh_dry=dry_png, dated_water=dated_png, straight_water=straight,
        yard_rgb=yard_rgb if "yard" in colors else None,
        far_yards=_far_yards_meta(cells, ground_extent, size * CITY_PX_SCALE))


def encode_after_year(code: LayerCode, when: Callable[[float], float], year: float) -> int:
    """Az `year` évben épülő réteg alfakódja (a réteg órájában: `when`): a legkisebb kód, amely
    nem korábbi (LayerCode.encode_after) – a tó nem jelenik meg az építése előtt."""
    return code.encode_after(when(year))


def dated_water_layer(land_osm: dict, proj: LocalProjection, rule: dict, *,
                      extent: tuple[float, float, float, float], size: int, aa: int, code: int
                      ) -> bytes:
    """k9 (#509, kritika-szekesfehervar-k8 P3-1: 1314-ben téglalap alakú halastavak): a konfig
    `dated_water` szabálya szerinti mesterséges tavak (landuse.is_dated_water) a vízmaszkkal
    azonos rácson és élsimítással; R (és G, B) = a vízfedés, alfa = `code` (az építési év kódja)
    minden pixelen, ahol van víz, és a 8-szomszédjukon (k10: a Linear szűrés lábnyoma). A terep
    shadere (terrain.dated_water_layer) a víz színével, az
    évkód szerint rajzolja; kivájt meder és gát nincs (a water.png-ben nincsenek)."""
    raster = render_water(water_areas_from_overpass(land_osm, proj, rule, want_dated=True),
                          extent=extent, size=size, aa=aa)
    data, w, h = raster.data, raster.width, raster.height
    # k10 (#511, Codex k9 P2, terrain.py:485): a kód a szűrési lábnyomon is (a vízfedés
    # 8-szomszédja):
    # a lineárisan mintázott R a part melletti üres texelre is átér, és ott a Closest kód 0 volt –
    # a 0-s kód a legkorábbi idő, így a tó halvány körvonala az építése előtt is látszott
    wet = [j * w + i for j in range(h) for i in range(w) if data[(j * w + i) * 4]]
    for p in wet:
        j, i = divmod(p, w)
        for y in (j - 1, j, j + 1):
            if 0 <= y < h:
                for x in (i - 1, i, i + 1):
                    if 0 <= x < w:
                        data[(y * w + x) * 4 + 3] = code
    return raster.to_png()


def straight_water(areas: list, rule: dict) -> list[list[float]]:
    """k9 (#509): a vízmaszkban maradt (a szabály által be nem sorolt), egyenes partú tavak
    [x, y, egyenes arány] a plan_check rögzített mértékével (landuse.DATED_WATER_CHECK_M,
    _SHARE, _MIN_M2; a szabály alakjától független, a csúcsszám a szabályé). A
    plan_check („nincs egyenes partú tó 1800 előtt”) ezeket méri."""
    shape = {"straight_m": DATED_WATER_CHECK_M, "straight_share": DATED_WATER_CHECK_SHARE,
             "max_vertices": rule.get("max_vertices", 5)}
    return [[*_rounded(centroid(a.outer), 1),
             round(straight_share(a.outer, DATED_WATER_CHECK_M), 3)]
            for a in areas if is_dated_water({}, a.outer, shape)
            and abs(signed_area(a.outer)) >= DATED_WATER_CHECK_MIN_M2]


def marsh_dry_layer(yards: list[tuple[list, float]], cells: BuiltCells | None, *,
                    code: LayerCode, extent: tuple[float, float, float, float], size: int
                    ) -> Raster:
    """k6 (#484, kritika-szekesfehervar-k5 P1-1: a mocsár és a sziget gyűrűje az álló házak alá is
    vizet tett): a házak (és a távoli dobozok cellái) körül marsh.MARSH_DRY_M széles száraz perem,
    a ház udvarának idejével (yard_clock: a ház első kockája előtt), a talajréteg kódolásával (az
    alfa lefelé kerekítve: a perem nem később jön, mint a ház), R = 255 a lefedettség. A terep
    shadere (terrain.add_marsh) ott a mocsarat kivágja; a plan_check („a házak nem állnak a
    vízben”) ugyanezt a képet olvassa. A terek nem kapnak peremet (nem házak)."""
    from .marsh import MARSH_DRY_M

    dry, _fine = render_ground_layers(yards, [], extent=extent, size=size, yard_m=MARSH_DRY_M,
                                      square_year=lambda _r: 0.0, code=code,
                                      yard_rgb=(255, 255, 255), cells=cells)
    return dry


def _far_yard_time(when: Callable[[float], float], clock: bool) -> Callable[[float], float]:
    """A távoli doboz udvarának megjelenése (a talajréteg kódjában) az évéből, ahogy a közeli
    háznál: filmidő-kódnál (idővonallal) a yard_clock, évkódnál a plot_year szerint
    (build_landcover; Fowler/Google P2-6)."""
    if clock:
        return lambda year: yard_clock({"year": year}, when)
    return lambda year: when(plot_year({"year": year}))


def _far_yards_meta(cells: BuiltCells | None, extent: tuple[float, float, float, float],
                    size: int) -> dict | None:
    """A távoli udvarok összesítése a scene.json meta.landcover-jébe (a cellák száma, a cella
    pixelben és méterben; a plan_check.built_grid a `cell_px`-et olvassa); None udvar nélkül."""
    if not cells:
        return None
    return {"cells": len(cells.times), "cell_px": cells.px,
            "cell_m": round(cells.px * (extent[2] - extent[0]) / size, 1)}


def _rounded(values, digits: int) -> list[float]:
    """A számok `digits` tizedesre kerekítve, listában (a scene.json-ba)."""
    return [round(v, digits) for v in values]


ERAS_PX_DIVISOR = 4  # a szőlőhegy-réteg a városi rácson ennyiszer ritkább (a parcellához elég)
STREAM_GROVE_PX = 2.0  # a patakmenti liget sávja a felszínborítás rácsán legalább ennyi pixel


def _circle(center, radius: float, steps: int = 16) -> list[tuple[float, float]]:
    cx, cy = center
    return [(cx + radius * math.cos(2 * math.pi * k / steps),
             cy + radius * math.sin(2 * math.pi * k / steps)) for k in range(steps)]


def _lookup(raster, channel: int) -> Callable[[float, float], int]:
    """(x, y) → a raszter pixelének csatornája (a rácson kívül 0)."""
    def get(x: float, y: float) -> int:
        if not (raster.x0 <= x < raster.x1 and raster.y0 <= y < raster.y1):
            return 0
        px, py = raster.to_pixel(x, y)
        return raster.data[(py * raster.width + px) * 4 + channel]
    return get


def _blank_like(r: Raster) -> Raster:
    """Üres raszter ugyanazon a rácson."""
    return Raster(r.width, r.height, r.x0, r.y0, r.x1, r.y1)


STREAM_WET_MIN = 12  # a patakmaszk (streams.png) ennél nagyobb értéke vizes: ott nincs fa


@dataclass(frozen=True)
class VegetationInputs:
    """A növényzet segédfüggvényeinek (_vine_layer, _tree_context, _changing_area) közös
    bemenete (Fowler k21-1 #11: a 10–13 pozicionális, típus nélküli paraméter helyett).
    `houses`: (gyűrű, a telek órája, típus, év); `squares`: (gyűrű, óra)."""

    houses: list[tuple[list[tuple[float, float]], float, str, float]]
    squares: list[tuple[list[tuple[float, float]], float]]
    ground_extent: tuple[float, float, float, float]  # a városi rács
    clock: "vegetation.ClockTable"
    code: LayerCode
    timeline: Timeline | None
    terrain: HeightGrid | None


def build_vegetation(cfg: dict, base, wild: Raster, *, water, streams, city_streets, houses,
                     squares, stream_lines, ground_extent, core, timeline, terrain, code
                     ) -> tuple[list, EraLayer | None]:
    """A várossal változó fák (vegetation.tree_points) és a szőlőhegyek rétege (k20, #189,
    #191). A változó területen (a telkek, terek, a falu és a tábor környéke, a szőlőhegyek) a
    felszínborítás (`base`) fasűrűsége 0 lesz: ott a fák egyenként, a trees.json-ból nőnek.
    `houses`: (gyűrű, a telek órája, típus, év); `squares`: (gyűrű, óra); `wild`: a ritkítás
    előtti felszínborítás. Vissza: (fák, a szőlőhegy-réteg vagy None).
    A három lépés (Fowler k20-3 #9): _vine_layer, _tree_context, _changing_area."""
    spec = vegetation.Vegetation.from_config(cfg["vegetation"])
    clock = vegetation.ClockTable(timeline)
    wild_at = _lookup(wild, 3)
    water_r, stream_r = _lookup(water, 0), _lookup(streams, 0)

    def wet(x: float, y: float) -> bool:
        return water_r(x, y) > 0 or stream_r(x, y) > STREAM_WET_MIN

    inp = VegetationInputs(houses=houses, squares=squares, ground_extent=tuple(ground_extent),
                           clock=clock, code=code, timeline=timeline, terrain=terrain)
    eras = vine_code = None
    if spec.vineyards is not None and terrain is not None:
        eras, vine_code = _vine_layer(spec.vineyards, base, inp, core=core, excluded=lambda x, y: (
            wild_at(x, y) >= vegetation.FOREST_DENSITY or wet(x, y)))
    ctx, sites = _tree_context(cfg, spec, base, inp, wild_at=wild_at, stream_lines=stream_lines,
                               city_streets=city_streets, vine_code=vine_code)
    dyn = _changing_area(base, inp, sites=sites, vine_code=vine_code)
    dyn_at = _lookup(dyn, 3)
    return (vegetation.tree_points(ctx, ground_extent,
                                   lambda x, y: dyn_at(x, y) > 0 and not wet(x, y)), eras)


def _vine_layer(v: "vegetation.Vineyards", base: Raster, inp: VegetationInputs, *,
                core: tuple[float, float], excluded: Callable[[float, float], bool]
                ) -> tuple[EraLayer, Callable[[float, float], int]]:
    """A szőlőhegy-réteg (vegetation.render_vineyards) a városi rácson ERAS_PX_DIVISOR-szor
    ritkábban; a filoxéra előtt beépülő telek (CITY_TREE_RADIUS_M körrel) és az `excluded`
    (erdő, víz) nem szőlő. Vissza: a réteg és az alfakódja (x, y) → kód (0: nincs szőlő)."""
    size = max(1, base.width * CITY_PX_SCALE // ERAS_PX_DIVISOR)
    ground_extent, clock = inp.ground_extent, inp.clock
    gx0, gy0, gx1, gy1 = ground_extent
    early = Raster(size, max(1, round(size * (gy1 - gy0) / (gx1 - gx0))), gx0, gy0, gx1, gy1)
    for ring, _t, _kind, year in inp.houses:
        if year < v.end:
            early.fill_polygon(ring, (0, 0, 0, 255))
            early.draw_line([*ring, ring[0]], 2 * CITY_TREE_RADIUS_M, (0, 0, 0, 255))
    built = _lookup(early, 3)
    raster = vegetation.render_vineyards(
        v, inp.terrain, core, ground_extent, size,
        excluded=lambda x, y: excluded(x, y) or built(x, y) > 0, clock=clock,
        encode=inp.code.encode)
    until = clock(v.end)
    meta = {"file": "eras.png", "extent": [round(c, 1) for c in ground_extent],
            "until": round(until, 3), "fade": round(clock(v.end + v.fade_years) - until, 3)}
    return EraLayer(raster.to_png(), meta), _lookup(raster, 3)


def _tree_context(cfg: dict, spec: "vegetation.Vegetation", base: Raster, inp: VegetationInputs,
                  *, wild_at: Callable[[float, float], int], stream_lines: list,
                  city_streets: Raster, vine_code: Callable[[float, float], int] | None
                  ) -> tuple["vegetation.TreeContext", list["vegetation.Site"]]:
    """A fák szakaszaihoz kellő környezet (vegetation.TreeContext): a foglalók (telek, tér, a
    falu és a tábor), a patakmenti liget sávja, az utak és a szőlő órája. Vissza: a környezet és
    a foglalók (a változó területhez)."""
    grove = _blank_like(base)
    for line in stream_lines:
        grove.draw_line(line, max(2 * spec.stream_grove_m, STREAM_GROVE_PX * grove.m_per_px),
                        (0, 0, 0, 255))
    near_stream = _lookup(grove, 3)
    road_code = _lookup(city_streets, 3)

    code, timeline, terrain = inp.code, inp.timeline, inp.terrain

    def since(lookup) -> Callable[[float, float], float | None]:
        def at(x: float, y: float) -> float | None:
            c = lookup(x, y) if lookup is not None else 0
            return code.decode(c) if c else None
        return at

    sites = [vegetation.house_site(ring, t, kind, year, spec)
             for ring, t, kind, year in inp.houses]
    sites += [vegetation.square_site(ring, t) for ring, t in inp.squares]
    if timeline is not None and terrain is not None:
        water_level = cfg["terrain"]["water_level"]
        grid = terrain.exaggerated(water_level, cfg["terrain"].get("vertical_exaggeration", 1.0))
        sites += vegetation.prehistory_sites(timeline, grid.sample, water_level)
    ctx = vegetation.TreeContext(spec, vegetation.SiteIndex(sites), inp.clock, wild_at,
                                 lambda x, y: near_stream(x, y) > 0, since(road_code),
                                 since(vine_code), grid=terrain)
    return ctx, sites


def _changing_area(base: Raster, inp: VegetationInputs, *, sites: list["vegetation.Site"],
                   vine_code: Callable[[float, float], int] | None) -> Raster:
    """A változó terület a felszínborítás rácsán (alfa > 0): a telkek CITY_TREE_RADIUS_M-es
    köre, a terek, a falu és a tábor körei és a szőlő – csak a városi rácson (`ground_extent`)
    belül (a jelölt fák is onnan jönnek); azon kívül az alfa 0. Ott a statikus erdőnek (`base`
    alfája) nincs fája: azt itt 0-ra állítja. A pixelciklus csak a városi rács pixelein fut
    (Fowler k20-3 #9; korábban a teljes felszínborításon); az ablakon kívüli jelöléseket
    soronként szeleteléssel törli (Fowler k21-1 #11: ott a kitöltés 255-öt hagyott)."""
    dyn = _blank_like(base)
    mark = (0, 0, 0, 255)
    for ring, *_ in inp.houses:
        dyn.fill_polygon(ring, mark)
        dyn.draw_line([*ring, ring[0]], 2 * CITY_TREE_RADIUS_M, mark)
    for ring, _t in inp.squares:
        dyn.fill_polygon(ring, mark)
    for s in sites:
        if s.center is not None:
            dyn.fill_polygon(_circle(s.center, s.radius), mark)
    gx0, gy0, gx1, gy1 = inp.ground_extent
    m, w = base.m_per_px, base.width
    # a városi rács pixelei, egy pixel szegéllyel (a rácson belüli pont a szegélypixelre is
    # eshet: ott, a rácson kívüli pixelközépnél, a fa nem változik)
    px0 = max(0, math.floor((gx0 - base.x0) / m) - 1)
    px1 = min(w, math.ceil((gx1 - base.x0) / m) + 1)
    py0 = max(0, math.floor((base.y1 - gy1) / m) - 1)
    py1 = min(base.height, math.ceil((base.y1 - gy0) / m) + 1)
    row = 4 * w
    for py in range(base.height):  # az ablakon kívül nincs változó terület
        a = py * row
        if py0 <= py < py1:
            dyn.data[a + 3:a + 4 * px0:4] = bytes(px0)
            dyn.data[a + 4 * px1 + 3:a + row:4] = bytes(w - px1)
        else:
            dyn.data[a + 3:a + row:4] = bytes(w)
    for py in range(py0, py1):
        y = base.y1 - (py + 0.5) * m
        for px in range(px0, px1):
            x = base.x0 + (px + 0.5) * m
            k = (py * w + px) * 4 + 3
            if not (gx0 <= x < gx1 and gy0 <= y < gy1):
                dyn.data[k] = 0  # a fák csak a városi rácson változnak
                continue
            if vine_code is not None and vine_code(x, y):
                dyn.data[k] = 255
            if dyn.data[k]:
                base.data[k] = 0
    return dyn


NETWORK_KINDS = frozenset({"rail", "light_rail", "major"})
NETWORK_MIN_LINE_M = 200.0  # a kiemelésben ennél rövidebb vágánydarab (kitérő) nem kell


def network_lines(cfg: dict, land_osm: dict, warnings: list[str] | None = None) -> list[dict]:
    """A konfig `timeline.networks` kiemelései (pl. a HÉV 1888-ban) a vonalaikkal, egy
    pályává egyszerűsítve: a párhuzamos vágányok és kitérők nélkül (geo.dedupe_parallel),
    csak a fővonallal összefüggő részek (geo.main_network). A `tracks` a festett vágányok (az
    útréteg a nem mellékvágányokat rajzolja; Codex k25 C2: a „HÉV a sínen” ezekhez mér). Ha a
    pálya a vágányokon nem ér a végállomásig, a `warnings`-ba ír (Fowler/Google k25 #4)."""
    specs = cfg["timeline"].get("networks", [])
    if not specs:
        return []
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    roads = areas_and_roads_from_overpass(land_osm, proj)[1]
    out = []
    for s in specs:
        track_roads = [r for r in roads if r.kind == s["kind"] and not r.service]
        seed = proj.to_xy(s["terminus"]["lat"], s["terminus"]["lon"]) if "terminus" in s else None
        lines = main_network(dedupe_parallel([r.points for r in track_roads],
                                             min_length=NETWORK_MIN_LINE_M), seed=seed)
        tracks = [r.points for r in track_roads]
        net = {"kind": s["kind"], "year": s["year"], "years": s["years"],
               "lines": [[[round(x, 1), round(y, 1)] for x, y in line] for line in lines],
               "tracks": [[[round(x, 1), round(y, 1)] for x, y in t] for t in tracks]}
        if s.get("station") is False:  # Szfv k16 (#544): a valódi állomásépület az adatban van
            net["station"] = False
        if "coaches" in s:  # Szfv k16 (#544): a fővonali vonat kocsiszáma
            net["coaches"] = s["coaches"]
        if (t := s.get("terminus")) is not None:  # a valódi végállomás (4. kör): a fővonal
            # vége a kitérők miatt (min_length) ennél kb. 300 m-rel délebbre maradt
            tx, ty = proj.to_xy(t["lat"], t["lon"])
            net["terminus"] = [round(tx, 1), round(ty, 1)]
            if lines:  # k25 (#281, a tulajdonos: „a hév nem a sínen érkezik”): a fővonal végétől
                # a végállomásig a rövid vágánydarabokon át (eddig 575 m-es egyenes, a sín
                # mellett 2–17 m-rel); a végállomás a vágány végpontja
                end = route_to(net["lines"], (tx, ty))[-1]
                if len(path := track_path(tracks, end, (tx, ty))) > 1:
                    net["lines"].append([[round(x, 1), round(y, 1)] for x, y in path])
                    net["terminus"] = net["lines"][-1][-1]
                elif math.dist(end, (tx, ty)) > 1.0 and warnings is not None:
                    warnings.append(f"{s['kind']} {s['year']}: a pálya a vágányokon nem ér a "
                                    f"végállomásig ({math.dist(end, (tx, ty)):.0f} m egyenes; "
                                    f"geo.track_path tűrése)")
        out.append(net)
    return out


def anchor_station_labels(labels: list[dict], networks: list[dict], shots: list[dict]) -> None:
    """Az `anchor: "station"` címkék a végállomás-épületre (citylapse.rail.station_label_anchor;
    issue #23: a HÉV-címke tűje a földbe állt). A fejezete (`chapters`) évével egyező hálózat
    állomására, különben az elsőére."""
    from .rail import station_label_anchor

    for lb in labels:
        if lb.get("anchor") != "station" or not networks:
            continue
        years = set(lb.get("chapters") or [])
        built = [n for n in networks if n.get("station", True)]  # #544: épület nélküli hálózat
        if not built:
            continue
        net = next((n for n in built if n["year"] in years), built[0])
        x, y, base = station_label_anchor(net, shots)
        lb.update(x=round(x, 1), y=round(y, 1), base_m=round(base, 2))


def clip_route_at(lines: list, other: list) -> list:
    """A kiemelt út (`lines`) az első vonal elejétől a másik úttal (`other`) való legközelebbi
    találkozásig, 5 m-es lépésekben (issue #15: 1978-ban az elkerülő út a Szentlászlói útig
    készült el; a teljes 11-es a kép tetején a fejezetcímen futott át). Másik út nélkül
    változatlan."""
    pts = [tuple(p) for line in other for p in densify([tuple(q) for q in line], 5.0)]
    if not lines or not pts:
        return lines
    line = densify([tuple(p) for p in lines[0]], 5.0)
    k = min(range(len(line)), key=lambda i: min(math.dist(line[i], q) for q in pts))
    if k < 1:  # a találkozás a vonal elején: nincs kiemelhető szakasz (review k12)
        return []
    return [[[round(x, 1), round(y, 1)] for x, y in line[:k + 1]]]


def road_lines(cfg: dict, land_osm: dict, keep: Callable[[Road], bool]
               ) -> list[list[list[float]]]:
    """A `keep` szerinti utak összefűzött vonalai helyi méterben, a déli végtől (chain_ways): a
    név szerinti kiemeléshez (route effekt: a 11-es út, a régi országút; `lambda r: r.name ==
    név`) és az ősi úthoz (`ancient_rule(cfg).contains`; a render előtti ellenőrzés és a
    telepesek ebből). k22 (Fowler k21 #3): a named_road_lines és az ancient_road_lines helyett."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    ways = [list(r.points) for r in areas_and_roads_from_overpass(land_osm, proj)[1] if keep(r)]
    return [[[round(x, 1), round(y, 1)] for x, y in line] for line in chain_ways(ways)]


def chain_ways(ways: list[list[tuple[float, float]]],
               reach: float = 25.0) -> list[list[tuple[float, float]]]:
    """Az OSM-darabok összefűzése folytonos vonalakká, a déli végtől indulva (a kiemelés
    így egy irányban rajzolódik ki, nem ugrál a darabok között – Codex k5). Az össze nem
    érő részek külön vonalak maradnak, a déli végük szerint sorban."""
    rest = [list(w) for w in ways if len(w) >= 2]
    out = []
    while rest:
        first = min(rest, key=lambda w: min(w[0][1], w[-1][1]))
        rest.remove(first)
        line = first if first[0][1] <= first[-1][1] else first[::-1]
        while True:
            nxt = min(rest, key=lambda w: min(math.dist(w[0], line[-1]),
                                              math.dist(w[-1], line[-1])), default=None)
            if nxt is None or min(math.dist(nxt[0], line[-1]),
                                  math.dist(nxt[-1], line[-1])) > reach:
                break
            rest.remove(nxt)
            line += nxt[1:] if math.dist(nxt[0], line[-1]) <= math.dist(nxt[-1], line[-1]) \
                else nxt[::-1][1:]
        out.append(line)
    return out


def main_road_lines(cfg: dict, land_osm: dict) -> list[list[tuple[float, float]]]:
    """A fő utak (primary–tertiary) vonalai helyi méterben (az utak menti növekedéshez)."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    return [r.points for r in areas_and_roads_from_overpass(land_osm, proj)[1]
            if r.kind == "major"]


def water_areas(cfg: dict, land_osm: dict) -> list[WaterArea]:
    """A vízfelületek a konfiguráció helyi koordinátáiban (lásd build_document)."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    return water_areas_from_overpass(land_osm, proj)


def dated_water_areas(cfg: dict, land_osm: dict) -> list[WaterArea]:
    """k9 (#509): a konfig `dated_water` szabálya szerinti mesterséges tavak (üres, ha nincs)."""
    if (rule := cfg.get("dated_water")) is None:
        return []
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    return water_areas_from_overpass(land_osm, proj, rule, want_dated=True)


FLOATING_KINDS = frozenset({"ship", "houseboat", "boat"})
PIER_MIN_HEIGHT_M = 15.0  # a vízben álló, ennél magasabb épület hídpillér/torony, marad


def _afloat(b: Building, water: list[WaterArea]) -> bool:
    """Hajó, úszómű: a `ship` és rokon típusok, illetve a vízfelületen álló alacsony épület
    (a Latos-videóban nincs ilyen; a régi korokban zavaró lenne)."""
    if b.kind in FLOATING_KINDS:
        return True
    return b.height < PIER_MIN_HEIGHT_M and any(w.contains(centroid(b.footprint))
                                                for w in water)



SLOW_PASSES = 4  # ennyi kör: lassítás → új pálya → újramérés
# k20: ha a cím előtti lassuló érkezés a pálya illesztése (camera_plan.plan_tracks) után is
# hirtelen fékez (a mért esés ARRIVAL_FLOW_TARGET fölött: az út túl rövid a lassuláshoz), az
# odavezető út ennyiszer hosszabb lesz (`camera.slow`)
SLOW_ARRIVAL_STEP = 1.15
FLOW_TARGET_SHARE = 0.95  # a mért arányú gyors úton a képtérbeli határ ennyiszereséig (tartalék)
SLOW_TOLERANCE = 1.02  # ennyivel a cél fölött még nem lassít tovább (a kör konvergáljon)
# a becsült képmozgás (YAVG, másodperces átlag) célja az utakon; a render előtti ellenőrzés
# határa 8,5 (plan_check.MAX_MOTION_EST), a kész fájlé 10. k20 (kritika-k20 P2-3, #180: a kész
# filmen 13 s volt 8 fölött, a becslés a lakótelepek közti fordulásoknál alulmért): 8,0 → 7,0;
# a `camera.motion_limits` szakaszának saját célja lehet (`target`, a templomszakaszon a
# tulajdonos kérte gyors mozgás), különben a határával arányos
SLOW_TARGET = 7.0


def travel_target(camera: dict, tl: Timeline, depart: int, arrive: int,
                  fast: bool = False) -> float:
    """Az út képmozgás-célja: a legszigorúbb a plan_check másodpercein (camera_plan.
    motion_seconds), szakaszonként a `camera.motion_limits` `target`-je, vagy SLOW_TARGET a
    határ arányában; a gyors úton (`fast`, camera_plan.fast_travel_spans) a
    `camera.fast_motion` `target`-je (Sydney k2, #350)."""
    if fast and (spec := fast_motion(camera)) is not None:
        return float(spec["target"])
    def at(f: int) -> float:
        spec = motion_spec_at(camera, tl.year_at(f))
        if spec is None:
            return SLOW_TARGET
        return float(spec.get("target", SLOW_TARGET * spec["limit"] / MAX_MOTION_EST))
    return min(at(f) for f in motion_seconds(tl, depart, arrive))


def _with_pads(cfg: dict, camera: dict, shots: list[dict], grid: HeightGrid) -> dict:
    """A konfiguráció az utakhoz nyújtott idővonallal (`auto_keys._pad`)."""
    probe = Timeline.from_dict({**cfg["timeline"], "labels": [], "highlights": [],
                                "effects": []})
    pads = travel_pads(camera, probe, shots, grid)
    ak = {k: v for k, v in cfg["timeline"]["auto_keys"].items() if k != "_pad"}
    if pads:
        ak["_pad"] = {str(y): f for y, f in pads.items()}
    return with_resolved_keys({**cfg, "timeline": {**cfg["timeline"], "auto_keys": ak}})


def peak_flow(track: dict, depart: int, arrive: int, surface_at, limit_at, *, lens_mm: float,
              aspect: float, step: int = 2) -> float:
    """Az út legnagyobb képtérbeli elmozdulása (a rácspontok mediánja, `frame_motion` első
    értéke) a határhoz (`limit_at(f)`, camera_plan.flow_limit_at) mérve: 1 fölött túl gyors."""
    worst = 0.0
    for f in range(depart, arrive, step):
        a, b = track.get(f), track.get(f + 1)
        m = None if a is None or b is None else frame_motion(
            a, b, surface_at(f), lens_mm=lens_mm, aspect=aspect)
        if m:
            worst = max(worst, m[0] / limit_at(f))
    return worst


def peak_motion(track: dict, depart: int, arrive: int, surface_at, *, lens_mm: float,
                aspect: float, fps: int, step: int = 2) -> float:
    """Az út legnagyobb másodperces becsült képmozgása (`screen_motion.frame_motion`), csak
    teljes ablakokból, a mérhetetlen kockák nélkül (mint a plan_check `per_second`-je; review
    k9: a csonka farokablak egy kiugró kockából csúcsot csinált)."""
    est: list[float | None] = []
    for f in range(depart, arrive, step):
        a, b = track.get(f), track.get(f + 1)
        m = None if a is None or b is None else frame_motion(
            a, b, surface_at(f), lens_mm=lens_mm, aspect=aspect)
        est.append(m[1] if m else None)
    win = max(fps // step, 1)
    peaks = []
    for i in range(max(len(est) - win + 1, 1)):
        vals = [v for v in est[i:i + win] if v is not None]
        if vals:
            peaks.append(sum(vals) / len(vals))
    return max(peaks, default=0.0)


def slow_fast_travels(camera: dict, cfg: dict, shots: list[dict], grid: HeightGrid,
                      buildings: list[dict], water: float) -> tuple[dict, dict, list[str]]:
    """A fejezetek közti utak lassítása, amíg a kész videó képmozgásának becslése
    (`screen_motion`) a SLOW_TARGET alatt marad: a 8. körös próbakörön a sűrű beépítés fölötti
    négy átrepülés 11–14 volt (határ 10), a látszó sebesség korlátja (travel_frames) ezt nem
    látta. A lassítás a `camera.slow`-ba kerül (fejezetév → szorzó), így a Blender és a
    render előtti ellenőrzés ugyanazt a pályát számolja; az idővonal ott nyúlik. Ha
    SLOW_PASSES kör után is van gyors út, figyelmeztetés (harmadik visszatérési érték)."""
    from .blender_contract import layout

    w, h = layout(camera.get("format")).resolution
    lens = camera["lens_mm"]
    # #446: a felszínek csak a geometriától függenek – a lassító körök pályái is ezt használják
    surfaces = SurfaceCache(grid, water, buildings, ROOF_MARGIN)
    meter = FlowMeter(surfaces, lens_mm=lens, aspect=w / h)
    slow: dict[str, float] = dict(camera.get("slow", {}))
    fast: dict[int, tuple[float, float]] = {}  # fejezetév → (becslés, cél)
    braking: dict[int, float] = {}  # fejezetév → a cím előtti legnagyobb esés
    for _ in range(SLOW_PASSES):
        cam = {**camera, **({"slow": slow} if slow else {})}
        padded = _with_pads(cfg, cam, shots, grid)
        tl = Timeline.from_dict({**padded["timeline"], "labels": [], "highlights": [],
                                 "effects": []})
        track = {k.frame: k for k in plan_track(cam, tl, shots, grid, buildings, water=water,
                                                aspect=w / h, surfaces=surfaces)}

        def surface_at(f, tl=tl):
            return meter.surface(tl.year_at(f))
        changed, fast, braking = False, {}, {}
        spans = travel_spans(cam, tl, shots, grid)
        quick = set(fast_travel_spans(cam, tl, shots, grid))  # Sydney k2 (#350)
        for year, depart, arrive, base in spans:
            peak = peak_motion(track, depart, arrive, surface_at, lens_mm=lens, aspect=w / h,
                               fps=tl.fps)
            target = travel_target(camera, tl, depart, arrive,  # k20: szakaszonként
                                   fast=(depart, arrive) in quick)
            ratio = peak / target
            if (depart, arrive) in quick:
                # Sydney k2: a kritikus-render mért aránya; a képtérbeli határt (a plan_check
                # check_screen_flow-ja) minden gyors úton tartja (Codex/Fowler k2)
                scale, k = measured_scale(camera, year), fast_flow(camera)

                def flow_at(f, tl=tl, cam=cam, k=k):
                    return k * flow_limit_at(cam, tl.year_at(f))
                flow = peak_flow(track, depart, arrive, surface_at, flow_at, lens_mm=lens,
                                 aspect=w / h, step=FLOW_STEP)
                ratio = max(ratio * scale, flow / FLOW_TARGET_SHARE)
            if ratio > SLOW_TOLERANCE:
                fast[year] = (peak, target, ratio)
                now = max(slow.get(str(year), 1.0), (arrive - depart) / max(base, 1))
                slow[str(year)] = round(now * ratio, 3)
                changed = True

        def flow(a, b, f, tl=tl):
            return meter.flow(a, b, tl.year_at(f))
        for start, worst in arrival_flow_drops(tl, shots, track, flow).items():
            owner = arrival_before(start, [a for _y, _d, a, _b in spans], tl.fps)
            into = next((sp for sp in spans if sp[2] == owner), None)
            if worst > ARRIVAL_FLOW_TARGET and into is not None:
                year, depart, arrive, base = into
                braking[year] = max(braking.get(year, 0.0), worst)
                now = max(slow.get(str(year), 1.0), (arrive - depart) / max(base, 1))
                slow[str(year)] = round(now * SLOW_ARRIVAL_STEP, 3)
                changed = True
        if not changed:
            return cam, padded, []
    cam = {**camera, **({"slow": slow} if slow else {})}
    return cam, _with_pads(cfg, cam, shots, grid), [
        *(f"a {y}-es fejezet utáni út {SLOW_PASSES} lassítás után is gyors lehet (becslés "
          f"{p:.1f}, cél {t:.1f}; a mért aránnyal és a képtérbeli határral együtt "
          f"{r:.2f}× a cél)" for y, (p, t, r) in sorted(fast.items())),
        *(f"a {y}-es fejezet utáni út {SLOW_PASSES} lassítás után is hirtelen fékezhet a cím "
          f"előtt (esés {d:.1f}, cél {ARRIVAL_FLOW_TARGET})" for y, d in sorted(braking.items()))]


def schedule_ruins(rows: list[dict], timeline: Timeline, water_level: float, *,
                   exaggeration: float = 1.0, plane_drop: float = 0.0) -> dict:
    """A tűz és az árvíz ütemezése (ruins.ruin_schedule, RuinTimes-szal): a templomok és a
    forrásolt évszámú épületek túlélik (a források nem írnak a pusztulásukról). Fowler k19 #7: a
    build_document és a tools/fire_after_check közös belépője. A szintgörbés árvízhez (#248) a
    terep túlzása és a vízsík süllyesztése is kell (flood.reach_intensity)."""
    candidates = [{**r, "protected": r["year_source"] in SOURCED_YEARS
                   or is_church(r["kind"], r["name"])} for r in rows]
    return ruin_schedule(candidates, timeline.effects, water_level,
                         window=timeline.effect_window_years, detailed=True,
                         exaggeration=exaggeration, plane_drop=plane_drop)


def landcover_extent(cfg: dict, proj: LocalProjection) -> tuple[float, float, float, float]:
    """A felszínborítási rétegek (és a vízmaszk) területe helyi méterben: a bbox a terep
    margójával (build_landcover, water_mask)."""
    bb = expand_bbox(cfg["bbox"], cfg["terrain"].get("margin_m", 0))
    x0, y0 = proj.to_xy(bb["south"], bb["west"])
    x1, y1 = proj.to_xy(bb["north"], bb["east"])
    return (x0, y0, x1, y1)


def water_mask(cfg: dict, land_osm: dict, size: int = 2048):
    """A vízmaszk raszter (water.png) a felszínborítás nélkül is (#248: az árvíz szintgörbéje a
    pusztulás ütemezése előtt kell, a build_landcover pedig a kész házakból dolgozik). A
    prepare egyszer rendereli, és mindkettőnek ezt adja (Fowler/Google k24 #10)."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    # k9 (#509): a `dated_water` mesterséges tavai nélkül (dated_water_layer)
    return render_water(water_areas_from_overpass(land_osm, proj, cfg.get("dated_water"))
                        + landfill_water(cfg, proj),
                        extent=landcover_extent(cfg, proj), size=size,
                        aa=cfg["terrain"].get("water_aa", 0))


def landfill_water(cfg: dict, proj: LocalProjection) -> list[WaterArea]:
    """A feltöltött területek (`structure` / `landfill`, Sydney k2, kritika-sydney-k2 P1-5) a
    vízmaszkban: a terep ott meder, a szárazföldet a feltöltés évében kinövő tábla adja
    (citylapse.structures.landfill)."""
    return [WaterArea([proj.to_xy(p["lat"], p["lon"]) for p in spec["line"]])
            for spec in cfg["timeline"].get("effects", [])
            if spec.get("kind") == "structure" and spec.get("shape") == "landfill"]


LANDFILL_CELL_M = 50.0  # a feltöltés táblájának rácsa (a mai szárazföld a körvonalon belül)


def _ring_box(ring) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def landfill_cells(ring: list[tuple[float, float]], water: list[WaterArea],
                   cell: float = LANDFILL_CELL_M) -> list[list[float]]:
    """A körvonalon belüli mai szárazföld téglalapokban (soronként összevont cellafutamok): a
    feltöltés táblája csak ezt fedi, a kifutók közti, ma is vizes rész víz marad (Codex k2 #2)."""
    area = WaterArea(ring)
    bx0, by0, bx1, by1 = _ring_box(ring)
    near = [w for w in water if (b := _ring_box(w.outer))[0] <= bx1 and b[2] >= bx0
            and b[1] <= by1 and b[3] >= by0]
    out = []
    y = by0
    while y < by1:
        run = None
        x = bx0
        while x < bx1 + cell:
            c = (x + cell / 2, y + cell / 2)
            land = (x < bx1 and area.contains(c) and not any(w.contains(c) for w in near))
            if land and run is None:
                run = x
            elif not land and run is not None:
                out.append([round(run, 1), round(y, 1), round(x, 1), round(y + cell, 1)])
                run = None
            x += cell
        y += cell
    return out


def landfill_floor(year_of, effects: list[dict]):
    """A távoli dobozok évbecslője a feltöltés végével alulról korlátozva (Codex k2 #1: a far.bin
    dobozai a feltöltés előtt a víz fölött álltak)."""
    from .structures import landfill_rings

    fills = [(WaterArea(r), _ring_box(r), done) for r, done in landfill_rings(effects)]
    if not fills:
        return year_of

    def bounded(x, y, key):
        year = year_of(x, y, key)
        for area, (x0, y0, x1, y1), done in fills:
            if x0 <= x <= x1 and y0 <= y <= y1 and area.contains((x, y)):
                year = max(year, done)
        return year
    return bounded


def apply_landfill_years(rows: list[dict], effects: list[dict]) -> int:
    """A feltöltött területen álló ház legkorábban a feltöltés végén épül (különben a víz fölött
    lebegne); a forrásolt évű házat is (a feltöltés a forrásolt évnél biztosan korábbi).
    Visszaadja az áthelyezett házak számát."""
    from .structures import landfill_rings

    moved = 0
    for ring, done in landfill_rings(effects):
        area = WaterArea(ring)
        for r in rows:
            if ((r["year"] < done or r.get("year_source") == "proxy")
                    and area.contains(centroid(r["footprint"]))):
                note_year_floor(r, done)  # k9: a később korábbra hozható becsült évű is
                if r["year"] < done:
                    r["year"] = round(done, 2)
                    moved += 1
    return moved


WATER_CELL_M = 250.0  # a vízfelületek keresőrácsa (_boxes_by_cell)


def _boxes_by_cell(areas: list[WaterArea]) -> dict[tuple[float, float], list]:
    """(befoglaló doboz, vízfelület) párok rácscellánként: egy pont vizsgálata csak a közeli
    vizeket nézi (#574: a teljes lista pontonként a jelenet idejének a fele volt)."""
    cells: dict[tuple[float, float], list] = {}
    for a in areas:
        box = _ring_box(a.outer)
        i0, j0, i1, j1 = (int(v // WATER_CELL_M) for v in box)
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                cells.setdefault((float(i), float(j)), []).append((box, a))
    return cells


def wet_ground_of(cfg: dict, grid_x: HeightGrid, effects: list[dict],
                  water_png: bytes | None, areas: list[WaterArea] = (),
                  dated: list[WaterArea] = ()) -> WetGround | None:
    """Szfv k16 (#554): a vizes talaj szabálya (citylapse.wet_ground) a jelenet összeállításakor:
    a túlzott terep, a `marsh` effektek, a vízmaszk (water_png, a landcover_extent területén) és
    a vízfelületek sokszögei (`areas`; a raszter pixelénél pontosabb part), és a konfig
    `dated_water` szabályának mesterséges tavai (`dated`, az évüktől víz: a helyükön álló ház a tó
    ásásakor víz alá kerülne, ezért kimarad).
    None a konfig `dry_buildings: true` kapcsolója nélkül (Sydney: a kikötő mólóin és a feltöltött
    parton 186 ház áll a mai vízmaszkon, a kimenete nem változhat), és ha nincs se mocsár, se
    vízmaszk."""
    from .flood import wet_lookup
    from .png import decode_png

    if not cfg.get("dry_buildings", False):
        return None

    k, water = cfg["terrain"].get("vertical_exaggeration", 1.0), cfg["terrain"]["water_level"]
    tl = Timeline.from_dict({**cfg["timeline"], "labels": [], "highlights": [],
                             "effects": effects})
    marshes = [e for e in tl.effects if e.kind == "marsh"]
    mask = edge = None
    if water_png is not None:
        img = decode_png(water_png)
        red, w, h = img.data[0::img.channels], img.width, img.height
        extent = landcover_extent(cfg, LocalProjection(cfg["center"]["lat"],
                                                       cfg["center"]["lon"]))
        mask = wet_lookup(lambda i, j: red[(h - 1 - j) * w + i] / 255.0, (w, h), extent,
                          any(v > 127 for v in red))
        # k16 P2: a dated_water.png a vízmaszkkal azonos rácson rajzolódik (dated_water_layer):
        # a tóperem ráhagyása ennek a fél pixele tengelyenként
        edge = half_pixel(extent, w, h)
    boxes, lakes = _boxes_by_cell(areas), _boxes_by_cell(dated)

    def inside(cells: dict, x: float, y: float) -> bool:
        return any(x0 <= x <= x1 and y0 <= y <= y1 and a.contains((x, y))
                   for (x0, y0, x1, y1), a in cells.get((x // WATER_CELL_M, y // WATER_CELL_M), ()))

    def wet(x: float, y: float) -> bool:
        return (mask is not None and mask(x, y)) or inside(boxes, x, y)
    if not marshes and mask is None and not boxes and not lakes:
        return None
    rule = cfg.get("dated_water") or {}
    return WetGround(grid_x, water, k, marshes, wet,
                     (lambda x, y: inside(lakes, x, y)) if lakes and "year" in rule else None,
                     float(rule["year"]) if lakes and "year" in rule else None, edge)


# Szfv k16 (#554): a kiszáradás után ennyi évvel kezd kinőni a ház (a scene.json kerekített
# terepén a mért kiszáradás a lassan száradó szigetgyűrűn legfeljebb 1 évvel későbbre esett)
WET_MARGIN_YEARS = 2.0


def apply_wet_years(rows: list[dict], ground: WetGround | None,
                    year_range: tuple[float, float]) -> tuple[int, int, list]:
    """Szfv k16 (#554, rendező: „épületek vannak a vízben vagy mocsárban, nem jó”): a becsült évű
    ház legkorábban akkor kezd kinőni, amikor az alaprajza (a közepe és a csúcsai) már nincs a
    mocsárban (wet_ground.WetGround.dry_year: a lecsapolás állása szerint); a vízmaszkon vagy a
    vízszint alatt álló ház kimarad, és az is, amelyik a kiszáradás után a film végén túl épülne.
    A forrásolt évű ház marad (a visszaadott listában: ezt a konfig évével kell rendezni).
    Visszaadja: (áthelyezett, kihagyott, a vizes talajon álló forrásolt évű házak azonosítói)."""
    if ground is None:
        return 0, 0, []
    from .wet_ground import footprint_points

    moved, keep, sourced = 0, [], []
    for r in rows:
        pts = footprint_points(r["footprint"])
        start = grow_start_year(r)
        dry = ground.dry_year(pts, start)
        if dry is not None and dry <= start:
            keep.append(r)
            continue
        if dry is not None:  # a terep kerekítése és a későbbi lépések (cap_rise) tartaléka
            dry += WET_MARGIN_YEARS
        if r.get("year_source") in SOURCED_YEARS:
            sourced.append(r["id"])
            keep.append(r)
            continue
        if dry is None:
            continue
        year = dry + (r.get("grow_years") or grow_years_for(dry))
        year = dry + (r.get("grow_years") or grow_years_for(year))
        if year > year_range[1] or ("gone_from" in r and r["gone_from"] <= year):
            continue
        r["year"] = round(year, 2)
        note_year_floor(r, r["year"])
        moved += 1
        keep.append(r)
    dropped = len(rows) - len(keep)
    rows[:] = keep
    return moved, dropped, sourced


def apply_structure_clear(rows: list[dict], effects: list[dict],
                          year_range: tuple[float, float] = (-math.inf, math.inf)) -> int:
    """Székesfehérvár k2 (#427): a szerkezet alaprajzán (structures.outline) álló becsült évű ház
    legkorábban a `params.clear_until` évében épül (a bazilika hajói helyén nem nő középkori ház;
    a romjai köveiből épül a barokk város). A forrásolt és OSM-évű ház (pl. a Püspöki palota)
    marad. Az új év a `year_range`-en belül (review P3: a clear_until + id % 7 a film vége után
    is lehetett). Visszaadja az áthelyezett házak számát."""
    from .geo import point_in_ring
    from .structures import outline

    moved = 0
    for e in effects:
        until = (e.get("params") or {}).get("clear_until")
        if e.get("kind") != "structure" or until is None or len(ring := outline(e)) < 3:
            continue
        for r in rows:
            if r["year_source"] != "proxy":
                continue
            pts = [tuple(p) for p in r["footprint"]]
            if any(point_in_ring(p, ring) for p in [centroid(pts), *pts]):
                note_year_floor(r, until)  # k9: a később korábbra hozott is tartsa
                if r["year"] >= until:
                    continue
                year = until + (r["id"] % 7)  # ne egy évben nőjenek ki
                r["year"] = round(min(max(year, year_range[0]), year_range[1]), 3)
                moved += 1
    return moved


RUIN_FIELDS = ("burn_from", "gone_from", "rebuild", "ruin_cause")
# Az épület-azonosítók tere (a scene.json `buildings` és a Blender lángjai; egy helyen leírva,
# Fowler/Google k3 P3-4):
# - pozitív: OSM-azonosító (way), és a telekosztás darabjai (split_blocks: a legnagyobb OSM-
#   azonosító fölött, egyesével);
# - kis negatív (-1 … -(effektek × FRONT_FIRE_FOCI × FRONT_FIRE_HOUSES)): a front tüzeinek
#   ál-épületei (war.front_fire_id; csak lángok, nem sorok);
# - -9 000 000 … -9 999 999: a lebontott házak (lost_buildings; a CSV-t író
#   tools/szfv_lost_quarters.py: -(9 000 000 + negyed × 100 000 + sorszám));
# - a lebontott ház azonosítója − LOST_PREDECESSOR_OFFSET (-19 000 000 … -19 999 999): a
#   tűzvészben leégő lebontott ház elődje (split_burnt_lost);
# - -50 000 000 alatt: a szerkezetek lángjai (structures.STRUCTURE_FLAME_ID).
LOST_PREDECESSOR_OFFSET = 10_000_000
# az előd forrása (nem LOST_SOURCE: nem bontásnak, hanem a tűzvész házának számít; Fowler/Google
# k3 P2-2), a jelölője az utód azonosítójával, és az utód kettéválás előtti éve (és ha volt,
# kinövési ideje) – ebből áll vissza újraszámoláskor (restore_lost_split; Codex k3 P1, P2-1)
LOST_PREDECESSOR_SOURCE = "bontott-előd"
PREDECESSOR_OF = "predecessor_of"
LOST_YEAR = "lost_year"
LOST_GROW_YEARS = "lost_grow_years"


def restore_lost_split(rows: list[dict]) -> int:
    """A tűzvész kettéválasztásának visszavonása (helyben): az elődök (PREDECESSOR_OF) kikerülnek,
    a lebontott ház visszakapja a kettéválás előtti évét (LOST_YEAR) és kinövési idejét. Egy
    meglévő scene.json újraszámolása (tools/fire_after_check) a pusztulás ütemezése előtt ezzel
    indul; a split_burnt_lost is ezzel kezd, így idempotens. Visszaadja a visszaállított házak
    számát."""
    rows[:] = [r for r in rows if r.get(PREDECESSOR_OF) is None]
    n = 0
    for r in rows:
        if LOST_YEAR not in r:
            continue
        r["year"] = r.pop(LOST_YEAR)
        if LOST_GROW_YEARS in r:
            r["grow_years"] = r.pop(LOST_GROW_YEARS)
        else:
            r.pop("grow_years", None)
        n += 1
    return n


def burnt_lost_predecessors(rows: list[dict], ruins: dict) -> list[dict]:
    """A tűzvészben leégő lebontott házak (lost_buildings, LOST_SOURCE) elődjei – lekérdezés, a
    sorokat nem írja (a kettéválasztás a split_burnt_lost). Egy sorban csak egy pusztulás fér el
    (`gone_from`), ezért a lebontott ház, amely a tűz előtt állt és a bontása előtt újraépülne,
    kettéválik: az előd (azonosító: a házé − LOST_PREDECESSOR_OFFSET, a ház kettéválás előtti
    évével, forrás: LOST_PREDECESSOR_SOURCE, PREDECESSOR_OF: a ház azonosítója) a tűz órája
    szerint leég, és romfal nélkül elsüllyed (`abandoned`, újjáépülés nélkül). Árvizet nem érint.
    A már kettévált sorokon is helyes (a meglévő elődöket és a házak módosított évét figyelmen
    kívül hagyja)."""
    taken = {r["id"] for r in rows if r.get(PREDECESSOR_OF) is None}
    out = []
    for row in rows:
        if row.get("year_source") != LOST_SOURCE:
            continue
        if (r := ruins.get(row["id"])) is None or r.burn_from is None:
            continue
        year = row.get(LOST_YEAR, row["year"])
        if not year < r.burn_from < r.rebuild < row["gone_from"]:
            continue  # a tűz előtt még nem állt, vagy a bontásig nem épülne újra
        pid = row["id"] - LOST_PREDECESSOR_OFFSET
        if pid in taken:
            raise ValueError(f"burnt_lost_predecessors: a(z) {row['id']} elődjének azonosítója "
                             f"({pid}) foglalt")
        taken.add(pid)
        pred = {k: v for k, v in row.items()
                if k not in ("grow_years", "rebuild", LOST_YEAR, LOST_GROW_YEARS)}
        pred.update(id=pid, year=year, year_source=LOST_PREDECESSOR_SOURCE,
                    burn_from=round(r.burn_from, 2), gone_from=round(r.gone, 2),
                    ruin_cause=RUIN_FIRE, abandoned=True)
        pred[PREDECESSOR_OF] = row["id"]
        out.append(pred)
    return out


def split_burnt_lost(rows: list[dict], ruins: dict) -> int:
    """A tűzvészben leégő lebontott házak kettéválasztása (helyben; Székesfehérvár k3, #438):
    előbb visszavonja a korábbit (restore_lost_split), majd az elődöket (burnt_lost_predecessors)
    a sorokhoz fűzi, a lebontott ház pedig a tűz utáni újjáépülés évében (`rebuild`) készül el, és
    a saját `gone_from`-jával tűnik el; a kettéválás előtti évét LOST_YEAR őrzi. Az utód csak az
    előd leégése után kezd nőni (a kerekített évekből, ahogy a scene.json-ba kerülnek). Visszaadja
    az elődök számát."""
    restore_lost_split(rows)
    preds = burnt_lost_predecessors(rows, ruins)
    by_id = {r["id"]: r for r in rows}
    for pred in preds:
        row = by_id[pred[PREDECESSOR_OF]]
        rebuild = round(ruins[row["id"]].rebuild, 2)
        row[LOST_YEAR] = row["year"]
        if "grow_years" in row:
            row[LOST_GROW_YEARS] = row["grow_years"]
        row["year"] = rebuild
        row["grow_years"] = round(min(grow_years_for(rebuild), rebuild - pred["gone_from"]), 4)
    rows.extend(preds)
    return len(preds)


def apply_ruins(rows: list[dict], ruins: dict) -> None:
    """A pusztulás sorokra írása (helyben, két – az árvíz eltűnése négy – tizedesre, ahogy a
    scene.json-ba kerül): eltűnés (`gone_from`), újjáépülés (`rebuild`), tűznél gyulladás
    (`burn_from`). A régi ütemezésben leégett, az újban nem érintett sor (egy meglévő scene.json
    újraszámolásakor) tűzmezői törlődnek. Fowler k19 #7: a build_document és a
    tools/fire_after_check közös lépése. A lebontott ház (lost_buildings, LOST_SOURCE) kimarad:
    a saját `gone_from`-jával tűnik el, nem ég le és nem épül újra (Székesfehérvár k2 review P2) –
    kivéve a tűzvészt: annak lebontott házai kettéválnak (split_burnt_lost, k3 #438; az előd
    pusztulási mezőit az írja, itt kimarad)."""
    split_burnt_lost(rows, ruins)
    for row in rows:
        if row.get("year_source") == LOST_SOURCE or row.get(PREDECESSOR_OF) is not None:
            continue
        if (r := ruins.get(row["id"])) is not None:
            # #248: az árvíz háza négy tizedesre – az árvíz alatt az idő lassú, 0,01 év kb. 5
            # kocka, a két tizedes 72 házat döntött össze egy kockán (a 3256.-on)
            gone = round(r.gone, 2 if r.cause == RUIN_FIRE else 4)
            row["gone_from"], row["rebuild"] = gone, round(r.rebuild, 2)
            row["ruin_cause"] = r.cause  # Fowler k24 #11: a plan_check ebből tudja
            row.pop("abandoned", None)  # tűz vagy árvíz: romfal marad (k21)
            if r.burn_from is not None:
                row["burn_from"] = round(r.burn_from, 2)
            else:
                row.pop("burn_from", None)
        elif "burn_from" in row:
            for k in RUIN_FIELDS:
                row.pop(k, None)


def apply_front_ruins(rows: list[dict], timeline: Timeline) -> int:
    """A front tüzeinél lerombolt házak (k25, #284, war.front_ruins) pusztulási mezői a sorokra
    (helyben); a tűzvész, az árvíz és az elhagyás pusztulását nem írja felül. Az apply_wood után
    fut: a ház a tűzvészt túlélte, a cserépre váltása a túlélőké (ruins.fire_ruined); az
    újjáépülés idejét a cap_rise korlátozza, mint a többiét; a lebontott ház (LOST_SOURCE) a
    saját eltűnésével marad (Székesfehérvár k2 review P2). Visszaadja a lerombolt házak
    számát."""
    from .war import armies, front_ruins

    by_id = {r["id"]: r for r in rows}
    ruined = []
    for i, e in armies(timeline):
        for house, fields in front_ruins(i, e, timeline, rows).items():
            if (by_id[house].get("year_source") == LOST_SOURCE
                    or by_id[house].get(PREDECESSOR_OF) is not None):
                continue  # a lebontott ház és a tűzvészben leégő előde a saját pusztulásával
            by_id[house].update(fields)
            by_id[house].pop("abandoned", None)
            ruined.append(by_id[house])
    cap_rise(ruined, timeline)  # az újjáépülés is legfeljebb RISE_MAX_S (regrow_years)
    return len(ruined)


def apply_wood(rows: list[dict], timeline: Timeline) -> None:
    """A fa → cserép váltás sorokra írása (k18, #114; k19, #147): `wood_until` (év, két
    tizedesre) a tűzvész előtti házakra, és a túlélőkre `wood_until_frame` (a váltás kockája,
    Codex k19 #4: a filmben ez dönt, nem az év). A pusztulás (apply_ruins) után fut."""
    if (fire := next((e for e in timeline.effects if e.kind == "fire"), None)) is not None:
        mark_rewood(rows, fire)  # k23 (#231): a tűz előtt újjáépülő elhagyott ház fából
    swaps = tile_swap_frames(rows, timeline)
    mark_flood_rewood(rows, timeline, swaps)  # k30: az árvíz romja a váltása előtt fából
    woods = wood_until(rows, timeline, swaps)
    for row in rows:
        row.pop("wood_until", None)
        row.pop("wood_until_frame", None)
        if (until := woods.get(row["id"])) is not None:
            row["wood_until"] = round(until, 2)
        if (frame := swaps.get(row["id"])) is not None:
            row["wood_until_frame"] = round(frame, 2)


def _prologue_curve(cfg: dict, rows: list[dict], effects: list[dict]):
    """A visszatekerés görbéje az elemek éveiből (issue #26: a házak elkészülése és újjáépülése,
    az effektek), vagy None, ha nincs prológus (Fowler/Google k25 #6: a build_document két helyen
    számolja – a front romjai után újra)."""
    if not cfg["timeline"].get("prologue_seconds"):
        return None
    keys = cfg["timeline"]["keys"]
    # `timeline.prologue_count_share` (Székesfehérvár k2, #420/#423): az elemek szerinti rész;
    # kisebb értéken az évek szerinti rész nő, a ritka középkor is időt kap
    share = cfg["timeline"].get("prologue_count_share", PROLOGUE_COUNT_SHARE)
    return prologue_curve(
        [r["year"] for r in rows] + [r["rebuild"] for r in rows if "rebuild" in r]
        + [e["year"] for e in effects], first=float(keys[0][1]), last=float(keys[-1][1]),
        count_share=share)


def make_proxy(cfg: dict, proj: LocalProjection) -> "ProxyYearModel | metro.MetroYearModel":
    """A becsült évek modellje: a nagyvárosban (`proxy_years.metro`, Sydney k2 #348) több
    városmagból, térképi korlátokból és GHSL-korszakokból; különben a magtól mért távolságból."""
    py = cfg["proxy_years"]
    if (mcfg := py.get("metro")) is not None:
        tb = expand_bbox(cfg["bbox"], cfg["terrain"].get("margin_m", 0))
        x0, y0 = proj.to_xy(tb["south"], tb["west"])
        x1, y1 = proj.to_xy(tb["north"], tb["east"])
        # #410: a becsült év alsó határa a város első éve (Sydney 1788, Székesfehérvár 972)
        return metro.from_config({"year_min": cfg["year_range"][0], **mcfg}, proj,
                                 (x0, y0, x1, y1))
    return ProxyYearModel(stops=[tuple(s) for s in py["stops"]], jitter=py["jitter"],
                          cluster_m=py.get("cluster_m"),
                          cluster_weight=py.get("cluster_weight", 0.8))


# --- a prepare lépéseinek fájlbemenetei (#450, Codex P1): az olvasók és a cache kulcsa ugyanezeket
# a feloldó függvényeket használja, így nincs útvonal-találgatás

def lost_buildings_path(lost: dict) -> Path:
    """A `lost_buildings.file` (a munkakönyvtárhoz képest)."""
    return Path(lost["file"])


def far_csv_path(fb: dict, root: Path = Path(".")) -> Path:
    """A `far_buildings.file` (a távoli dobozok CSV-je)."""
    return root / fb["file"]


def near_file_path(cfg: dict) -> Path | None:
    """A `far_buildings.near_file` (a közeli zónák Overture-körvonalai), ha meg van adva."""
    near = cfg.get("far_buildings", {}).get("near_file")
    return Path(near) if near else None


def proxy_input_paths(cfg: dict, root: Path = Path(".")) -> dict[str, Path]:
    """A becsült évek modelljének (make_proxy) fájljai: a `proxy_years.metro` táblái."""
    if (mcfg := cfg.get("proxy_years", {}).get("metro")) is None:
        return {}
    return {f"metro.{k}": p for k, p in metro.input_paths(mcfg, root).items()}


def scene_input_paths(cfg: dict) -> dict[str, Path]:
    """Az assemble_document által olvasott fájlok: a proxy táblái és a lebontott házak."""
    out = proxy_input_paths(cfg)
    if (lost := cfg.get("lost_buildings")) is not None:
        out["lost_buildings"] = lost_buildings_path(lost)
    return out


def far_input_paths(cfg: dict, root: Path = Path(".")) -> dict[str, Path]:
    """A far_layer által olvasott fájlok: a távoli dobozok CSV-je és a proxy táblái."""
    if (fb := cfg.get("far_buildings")) is None:
        return {}
    return {"far_buildings.file": far_csv_path(fb, root), **proxy_input_paths(cfg, root)}


def far_layer(cfg: dict, doc: dict, root: Path = Path(".")) -> tuple[bytes, dict] | None:
    """A kétszintű LOD távoli szintje (`far_buildings`, citylapse/far.py; Sydney k2 #347): a
    közeli zónákon kívüli épületek dobozai a nagyított terepre ültetve, a becsült évvel."""
    if (fb := cfg.get("far_buildings")) is None:
        return None
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    k, water = cfg["terrain"].get("vertical_exaggeration", 1.0), cfg["terrain"]["water_level"]
    grid = HeightGrid.from_dict(doc["terrain"])
    proxy = make_proxy(cfg, proj)
    if isinstance(proxy, metro.MetroYearModel):
        year_of = proxy.year_at
    else:
        core = proj.to_xy(cfg["core"]["lat"], cfg["core"]["lon"])
        year_of = lambda x, y, key: proxy.year(math.dist((x, y), core), osm_id=key,  # noqa: E731
                                               xy=(x, y))
    year_of = landfill_floor(year_of, doc["timeline"].get("effects", []))  # Codex k2 #1
    x0, y0 = proj.to_xy(cfg["bbox"]["south"], cfg["bbox"]["west"])
    x1, y1 = proj.to_xy(cfg["bbox"]["north"], cfg["bbox"]["east"])
    return far.far_boxes(far.read_far_csv(far_csv_path(fb, root)), proj=proj,
                         grid=grid.exaggerated(water, k), year_of=year_of,
                         bounds=(x0, y0, x1, y1), near=far.near_zones(fb.get("near", []), proj),
                         year_range=tuple(cfg["year_range"]),
                         rules=ScaleRules.from_dict(cfg["proxy_years"].get("scale_floors")))


def build_document(cfg: dict, osm_data: dict, elevation: Elevation,
                   water: list[WaterArea] = (),
                   main_roads: list[list[tuple[float, float]]] = (),
                   water_png: bytes | None = None) -> tuple[dict, list[str]]:
    """Konfiguráció + nyers OSM + domborzat → a teljes scene.json és a figyelmeztetések.
    A hajók és a `water` vízfelületein álló alacsony „épületek” kimaradnak (_afloat). A
    `water_png` (water_mask, PNG-ként) a vízmaszk: az árvíz szintgörbéje ebből és a terepből
    (#248)."""
    buildings, grid = base_geometry(cfg, osm_data, elevation, water)
    return assemble_document(cfg, buildings, grid, water=water, main_roads=main_roads,
                             water_png=water_png)


# a base_geometry konfigkulcsai: a prepare ezekkel kulcsolja a nyers geometria cache-ét (#450), és
# csak ezeket adja át – ami mást olvasna, KeyError-ral bukik, nem marad csendben elavult
# k9 (#509): a `dated_water` a terep kitöltése miatt (base_geometry `dated`)
GEOMETRY_CFG_KEYS = ("center", "far_buildings", "parcels", "urban_height", "bbox", "terrain",
                     "dated_water")


def base_geometry(cfg: dict, osm_data: dict, elevation: Elevation,
                  water: list[WaterArea] = (), dated: list[WaterArea] = ()
                  ) -> tuple[list[Building], HeightGrid]:
    """A nyers geometria (#450): az OSM-házak (a vízen állók, a távoli zóna és a telekosztás,
    városi magasság után) és a terep rácsa (talajszűréssel). Csak a GEOMETRY_CFG_KEYS kulcsait
    olvassa; a prepare_scene ezt a lépést lemezcache-ből is veheti (citylapse.prepare_cache). k9
    (#509): a `dated` mesterséges tavak helyén a terep a környezetéből simított (fill_areas)."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    buildings = [b for b in buildings_from_overpass(osm_data, proj)
                 if not _afloat(b, water)]
    # kétszintű LOD (#347): részletes ház csak a közeli zónákban; a `supplement` (#410,
    # Székesfehérvár) távoli dobozai csak pótolják az OSM-ből hiányzó házakat, a részletes OSM-ház
    # mindenütt marad
    if (fb := cfg.get("far_buildings")) is not None and not fb.get("supplement", False):
        zones = far.near_zones(fb.get("near", []), proj)
        buildings = [b for b in buildings if far.in_near(zones, *centroid(b.footprint))]
    if (pc := cfg.get("parcels")) is not None:
        buildings = split_blocks(buildings, min_area=pc["min_area"], max_area=pc["max_area"],
                                 min_width=pc["min_width"])
    if (uh := cfg.get("urban_height")) is not None:
        heights = urban_heights(buildings, radius=uh["radius"], full_at=uh["full_at"],
                                max_factor=uh["max_factor"])
        buildings = [replace(b, height=h) for b, h in zip(buildings, heights, strict=True)]
    grid = build_grid(expand_bbox(cfg["bbox"], cfg["terrain"].get("margin_m", 0)),
                      cfg["terrain"]["step_m"], proj, elevation)
    if (gf := cfg["terrain"].get("ground_filter_m")) is not None:  # felszínmodell → talaj
        grid = ground_filter(grid, gf, cfg["terrain"]["water_level"])
    if dated:  # k9 (#509): a mesterséges tavak gátjai nem rajzolnak körvonalat (fill_areas)
        grid, _n = fill_areas(grid, [a.outer for a in dated])
    return buildings, grid


def assemble_document(cfg: dict, buildings: list[Building], grid: HeightGrid,
                      water: list[WaterArea] = (),
                      main_roads: list[list[tuple[float, float]]] = (),
                      water_png: bytes | None = None,
                      dated_water: list[WaterArea] = ()) -> tuple[dict, list[str]]:
    """A történeti épületmodell, a kamera és az idővonal a kész nyers geometriából (#450): a
    build_document második fele. Egy egység, mert nem bontható: a kamera lassító körei
    (slow_fast_travels) az idővonalat nyújtják, és ezen az idővonalon ütemeződik a házak
    kinövése, a pusztulás és a kezdő állomány; a fejezetek felvételei (grow_in_chapter,
    screen_weight) a házak évét is mozgatják."""
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    water_areas = list(water)  # #554 (a `water` neve lent a vízszint)
    py = cfg["proxy_years"]
    rows = assemble_buildings(
        buildings=buildings,
        grid=grid,
        proxy=make_proxy(cfg, proj),
        core_xy=proj.to_xy(cfg["core"]["lat"], cfg["core"]["lon"]),
        year_range=tuple(cfg["year_range"]),
        overrides={override_key(o): o["year"] for o in cfg.get("year_overrides", [])},
        type_ranges={k: tuple(v) for k, v in py.get("by_type", {}).items()},
        predecessors=py.get("predecessors", False),
        main_roads=main_roads, road_pull=py.get("road_pull", 0.0),
        road_reach_m=py.get("road_reach_m", 60.0),
    )
    zones = [(proj.to_xy(z["lat"], z["lon"]), z["radius_m"], z["year"],
              {k: z[k] for k in ("most_from", "share", "spread") if k in z})
             for z in py.get("not_before", [])]
    zones += [(proj.to_xy(z["lat"], z["lon"]), z["radius_m"], z["year"], "until")
              for z in py.get("not_after", [])]
    apply_not_before(rows, zones)  # a sorrendet is ez adja a népesség szerinti újraosztásnak
    # k24 (#247): a modern léptékű tömb (nagy iskola, középület, bolt, udvaros tömb) nem áll a
    # régi korszakban; a műemlék kivétel, a forrásolt évű ház amúgy sem változik
    landmark_ids = frozenset(spec["osm_id"] for spec in cfg.get("landmarks", []))
    scale_rules = ScaleRules.from_dict(py.get("scale_floors"))
    apply_scale_floors(rows, landmark_ids, scale_rules)
    if (pace := py.get("pace")) is not None:
        pace_years(rows, population=[tuple(p) for p in cfg["timeline"].get("population", [])],
                   beta=pace.get("beta", 1.0), year_range=tuple(cfg["year_range"]),
                   keep_kinds=frozenset(py.get("by_type", {})))
        apply_not_before(rows, zones)
        apply_scale_floors(rows, landmark_ids, scale_rules)
    if py.get("decline_hold", False):  # #410: fogyás alatt nem épül ház
        hold_declines(rows, population=[tuple(p) for p in cfg["timeline"].get("population", [])],
                      year_range=tuple(cfg["year_range"]),
                      keep_kinds=frozenset(py.get("by_type", {})))
        apply_not_before(rows, zones)  # review P2: a not_after zóna a tolás után is tartson
    apply_estates(rows, [Estate(proj.to_xy(z["lat"], z["lon"]), z["radius_m"],
                                tuple(Phase(*ph) for ph in z["phases"]))
                         for z in py.get("estates", [])],
                  kinds=frozenset(py.get("by_type", {})))
    if (lost := cfg.get("lost_buildings")) is not None:  # #415: a lebontott városrészek
        rows += lost_buildings(lost_buildings_path(lost), proj, grid, tuple(cfg["year_range"]))
    effects, fx_warnings = resolve_effects(cfg["timeline"].get("effects", []), buildings, proj)
    labels, warnings, anchors = resolve_labels(cfg["timeline"].get("labels", []), buildings,
                                               proj, effects)
    highlights, hl_warnings = resolve_highlights(cfg["timeline"].get("highlights", []),
                                                 buildings, rows)
    # Sydney k2 (#351): a szerkezet helyén álló dobozépület (operaház, pilonok) kimarad
    replaced = {i for spec in cfg["timeline"].get("effects", []) for i in spec.get("replaces", [])}
    rows[:] = [r for r in rows if r["id"] not in replaced]
    for e in effects:  # kritika-sydney-k2 P1-5: a tábla a körvonalon belüli mai szárazföld
        if e.get("kind") == "structure" and e.get("shape") == "landfill" and e.get("paths"):
            e["params"] = {**e.get("params", {}),
                           "cells": landfill_cells([tuple(p) for p in e["paths"][0]], water)}
    if moved := apply_landfill_years(rows, effects):  # kritika-sydney-k2 P1-5
        warnings.append(f"a feltöltött területen {moved} ház éve a feltöltés végére került")
    # #427: a bazilika helyén
    if moved := apply_structure_clear(rows, effects, tuple(cfg["year_range"])):
        warnings.append(f"a szerkezetek alaprajzán {moved} becsült évű ház a clear_until utánra "
                        "került")
    # k8 (#502): a nagy csarnokok tetőfajtája a konfig forrásolt, korszakfüggő szabályaiból
    apply_hall_roofs(rows, cfg.get("hall_roofs", []))
    # a nagyítás, a vízszint és a nagyított terep egyszer (Fowler/Google k24 #10: három helyen
    # három névpárral számolódott)
    k, water = cfg["terrain"].get("vertical_exaggeration", 1.0), cfg["terrain"]["water_level"]
    gx = grid.exaggerated(water, k)
    # Szfv k16 (#554): nincs ház az évének vizén vagy mocsarán (a pusztulás és a kinövés
    # ütemezése előtt, mint a feltöltés és a szerkezet alaprajza)
    moved, dropped, sourced = apply_wet_years(
        rows, wet_ground_of(cfg, gx, effects, water_png, water_areas, dated_water),
        tuple(cfg["year_range"]))
    if moved or dropped:
        warnings.append(f"vizes talaj (#554): {moved} becsült évű ház a kiszáradás utánra került, "
                        f"{dropped} kimaradt (vízen áll)")
    if sourced:
        warnings.append(f"vizes talaj (#554): {len(sourced)} forrásolt évű ház áll az évében vízen "
                        f"vagy mocsáron (pl. {sourced[:5]}) – a forrás évét ellenőrizd "
                        "(tools/wet_buildings.py)")
    shots, shot_warnings = resolve_shots(cfg["timeline"].get("captions", []),
                                         cfg["camera"].get("overview"), buildings, proj, effects)
    if (ov := cfg["camera"].get("overview")) and ov.get("fit_city"):
        fit_overview_distances(shots, rows, base_distance=ov.get("distance", 1700.0))
    adjust_shots(shots, cfg.get("shot_adjust", {}))
    camera = dict(cfg["camera"], format=cfg.get("format", "horizontal"))  # a mozgáskorlátokhoz
    if wide := camera.get("wide"):  # az egész várost mutató nyitó- és zárókép (6. kör)
        wx, wy = proj.to_xy(wide["lat"], wide["lon"])
        camera["wide"] = {"x": round(wx, 1), "y": round(wy, 1),
                          **{k: v for k, v in wide.items() if k in WIDE_SHOT_FIELDS}}
    # 8. kör: a kamera a cím végéig áll, és lassan utazik – ahol a fejezetek közt ehhez nincs
    # elég idő, az idővonal ott nyúlik (camera_plan.travel_pads); a sűrűn beépült rész fölött
    # a képmozgás becslése szerint lassabban (slow_fast_travels)
    if "auto_keys" in cfg["timeline"]:
        seated = seat_buildings(rows, gx, water, k, cache=True)  # #446: lemezcache
        camera, cfg, slow_warnings = slow_fast_travels(camera, cfg, shots, gx, seated, water)
        warnings += slow_warnings
        if fast_motion(camera) is not None:  # Sydney k2 (#350): a gyors utak kockái a
            # render előtti és a kész fájl ellenőrzésének (plan_check, check_render)
            tl_fast = Timeline.from_dict({**cfg["timeline"], "labels": [], "highlights": [],
                                          "effects": []})
            legs = fast_travel_legs(camera, tl_fast, shots, gx)
            camera["fast_spans"] = [[d, a] for _y, d, a in legs]
            camera["fast_span_years"] = [y for y, _d, _a in legs]  # tools/motion_scale_fit.py
            camera["fast_scales"] = [measured_scale(camera, y) for y, _d, _a in legs]
            if fast_motion(camera).get("measured"):  # Fowler k2 #8: a mérés elavulhat
                warnings += [f"a {y:g}-es gyors útnak nincs mért aránya (fast_motion.measured): "
                             f"új kritikus-render és tools/motion_scale_fit.py"
                             for y, _d, _a in legs if not has_measured(camera, y)]
    # #248: az árvíz vízszintjének üteme a faragott terep magasságeloszlásából (a vízmaszkkal),
    # a pusztulás ütemezése előtt – a ház akkor dől össze, amikor ez a víz eléri
    for i, curve in flood_level_curves(effects, gx, water, k, water_png,
                                       landcover_extent(cfg, proj)).items():
        effects[i]["level_curve"] = curve
    drop = plane_drop(water_png)
    fx_timeline = Timeline.from_dict({**cfg["timeline"], "labels": [], "highlights": [],
                                      "effects": effects})
    if (since := cfg.get("isolated_from")) is not None:  # k18, #127 (a pusztulás előtt)
        defer_isolated(rows, since)
    ruins = schedule_ruins(rows, fx_timeline, water, exaggeration=k, plane_drop=drop)
    attach_landmarks(rows, cfg.get("landmarks", []))
    apply_depicted_years(rows, cfg.get("depicted_years", []))
    grow_in_chapter(rows, shots)
    panel_growth(rows, cfg["year_range"][1])  # a panelház nem nő a lakótelep-fejezet előtt (#106)
    stock: list[dict] = []
    if settles_initial_stock(cfg):  # korábban kezdődő idővonal, vagy a változat kéri
        stock = settle_initial_stock(rows, cfg["year_range"][0],
                                     proj.to_xy(cfg["core"]["lat"], cfg["core"]["lon"]),
                                     fx_timeline, screen_weight(camera, fx_timeline, shots, gx,
                                                                cfg["year_range"][0]),
                                     until_year=population_peak_end(
                                         cfg["timeline"].get("population", []),
                                         after=cfg["year_range"][0]),
                                     from_s=cfg["timeline"].get("auto_keys", {}).get(
                                         "settle_from_s"),
                                     noise_m=cfg["proxy_years"].get("settle_noise_m", 0.0),
                                     noise_scale=cfg["proxy_years"].get("cluster_m",
                                                                        SETTLE_NOISE_SCALE_M))
    if (emig := cfg["timeline"].get("emigration")) is not None:  # a tűz és az árvíz felülírja
        if not stock:
            warnings.append("timeline.emigration: nincs kezdő állomány (auto_keys.start_year "
                            "és settle_stock nélkül) – az elvándorlás hatástalan")
        emigrate(stock, emig)
    apply_ruins(rows, ruins)  # leégett / összedőlt házak: (égnek,) eltűnnek, majd újraépülnek
    # TikTok-k4 (#299): a film előtt indult betelepülés ideje visszafelé is a film ütemével
    clock = stock_clock(fx_timeline, cfg["timeline"].get("auto_keys", {}).get("settle_from_s"))
    cap_rise(rows, fx_timeline, clock)  # 2026-11-02: nincs félig a földben ülő ház
    # Codex k25 C1: a modern léptékű tömb kinövése is a határév után kezdődik (nem csak a kész éve)
    apply_visible_floors(rows, landmark_ids, lambda moved: cap_rise(moved, fx_timeline, clock),
                         scale_rules)
    for idx, (out_year, smoke) in fire_out_years(fx_timeline, ruins).items():  # #126
        effects[idx] = {**effects[idx], "out_year": round(out_year, 4),
                        "smoke_year": round(smoke, 4)}
    # k18, #114: a tűzvész előtt minden ház fa. k20 (#184): a cserépre váltás a hajnal vége után
    # indul, ezért az utolsó láng évével (`out_year`) bíró effektekkel – a fx_timeline még nélküle
    apply_wood(rows, Timeline.from_dict({**cfg["timeline"], "labels": [], "highlights": [],
                                         "effects": effects}))
    # k20 (#162, #166): a tű a tetőből, a címke a kinövés végén – minden évszám-igazítás után
    # (ábrázolt évek, kinövés a fejezetben, kezdő állomány: Codex/Fowler k20, Codex k20-2 #5),
    # a Blenderével azonos ültetésből
    anchored = set(anchors.values())
    roof_label_bases(labels, anchors, seat_buildings([r for r in rows if r["id"] in anchored],
                                                     gx, water, k, cache=True), gx.sample)
    timeline = {**cfg["timeline"], "labels": labels, "highlights": highlights,
                "effects": effects, "shots": shots,
                # 9. kör (a tulajdonos: „csak 1 sornyi title legyen … a kevesebb több”):
                # `subtitles: false` mellett a filmben nincs alcím (a konfigban forrásként marad)
                "captions": [film_caption(c, film_subtitles(cfg))
                             for c in cfg["timeline"].get("captions", [])],
                # k21 (P3-3): a megállók városrésze a HUD-on (a konfig önálló `hud_places`-e)
                "places": resolve_places(cfg.get("hud_places"),
                                         cfg["timeline"].get("captions", []), proj)}
    if (curve := _prologue_curve(cfg, rows, effects)) is not None:
        timeline["prologue_curve"] = curve
    schedule_photo_cards(timeline["captions"], cfg.get("landmarks", []), fx_timeline)
    final = Timeline.from_dict(timeline)  # itt bukjon el, ne Blenderben
    _ = final.hook_params  # TikTok-k6 review (Codex P3): az elérhetetlen horog-cél itt hiba
    # k24 (#245): a falu templomcímkéje a toronyra, a templom kinövése utánra (a kész idővonal
    # fejezetablakaival és a Blender nagyított terepével); a címke `from_year`-e változik, ezért
    # utána a kész idővonal újra (Google k24 #20)
    anchor_village_labels(labels, final, gx, k, water)
    structure_label_bases(labels, final, gx.sample, water)  # Szfv k17 (#565)
    final = Timeline.from_dict(timeline)
    # k25 (#284): a front tüzeinél néhány ház leég, és a front után újjáépül (war.front_ruins) – a
    # kész idővonallal, mint a Blender és a plan_check war_fires-a; a visszatekerés görbéje az
    # újjáépülés éveivel újra
    if apply_front_ruins(rows, final) and (curve := _prologue_curve(cfg, rows, effects)):
        timeline["prologue_curve"] = curve
        final = Timeline.from_dict(timeline)
    # Sydney k3: a prológus lebukása a kész idővonalon (Codex k3b: a visszatekerés görbéje,
    # `prologue_curve`, a `prologue_wide_until` kockáját is mozgatja)
    if camera.get("prologue_fit") and camera.get("wide") and final.prologue_frames:
        # #420/#423: a lebukás a visszatekert év álló házaira (camera_plan.prologue_fit_keys),
        # a kész idővonallal és a plan_check ültetésével
        seated = seat_buildings(rows, gx, water, k, cache=True)
        camera["prologue_fit_keys"] = prologue_fit_keys(
            camera, final, shots, gx,
            [(*centroid([tuple(q) for q in b["footprint"]]), b["base_z"] + b["height"] / 2, b)
             for b in seated],
            aspect=frame_aspect(cfg.get("format")))
    if fast_motion(camera) is not None and (pro := prologue_dive_span(camera, final, shots, gx)):
        camera["prologue_fast"] = list(pro)
    if final.cuts:  # 2026-11-09: a vágások a kész idővonalból, kockában (tools/cloud_render.py)
        timeline["cuts"] = [{"frame": c.frame, **dict(zip(("fade_out", "black", "fade_in"),
                                                          c.fade_frames(final.fps), strict=True))}
                            for c in final.cuts]
    # rövid (TikTok) filmen a fotók arányosan sűrűbben is jöhetnek
    photo_warnings = slow_reading(final) + crowded_photos(sorted(
        (c.year, _card_start_s(c, final)) for c in final.captions if c.photo and c.show),
        min_gap=min(MIN_PHOTO_GAP_S, final.keys[-1][0] / final.fps / 4))
    # #545: a tetőforma (roofs.roof_form) a végleges évvel, csak a `roof_forms` kapcsolóval
    apply_roof_forms(rows, {b.osm_id: b.roof_shape for b in buildings if b.roof_shape},
                     cfg.get("roof_forms"))
    osm_years = sum(1 for b in rows if b["year_source"] in SOURCED_YEARS)
    doc = {
        "meta": {"name": cfg["name"], "title": cfg["title"], "center": cfg["center"],
                 "scale_rules": scale_rules.to_dict(),
                 "format": cfg.get("format", "horizontal"),
                 "camera": camera, "water_level": cfg["terrain"]["water_level"],
                 "vertical_exaggeration": cfg["terrain"].get("vertical_exaggeration", 1.0),
                 # TikTok-k2 (#266): a horogsor a középső városnév fölött (csak ha a konfig kéri)
                 **({"prologue_tagline": tagline} if (tagline := intro_tagline(cfg)) else {}),
                 # Sydney k3 P2-7: a fejezetcím mögötti sötét sáv kikapcsolható (`output.
                 # caption_band`: false); csak kikapcsolásnál kerül a meta-ba
                 **({"caption_band": False} if caption_band_off(cfg) else {}),
                 # Szfv k12 (#528a): a távoli utak halványítása (csak beállítva kerül a meta-ba)
                 **({"street_far": [sf["near_m"], sf["far_m"], sf["keep"]]}
                    if (sf := cfg["terrain"].get("street_far")) else {})},
        "timeline": timeline,
        "terrain": grid.to_dict(),
        "buildings": rows,
        "stats": {"buildings": len(rows), "osm_years": osm_years,
                  "proxy_years": len(rows) - osm_years},
    }
    return doc, [*warnings, *hl_warnings, *fx_warnings, *shot_warnings, *photo_warnings]
