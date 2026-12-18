"""A vázlatnéző (tools/vazlat.py, #574) adatai: a kész film minden kockája a kamera szeméből, kész
számokként. A néző (tools/vazlat.html) semmit nem számol újra a tervből – a kamerát, az évet, a
feliratok áttetszőségét és a jelek szintjét kockánként innen kapja. Blender nélkül, tiszta Python.

Két időskála van: a *sor* a jelenet egy kockája (a kockaszám − 1; a film, a nyitó és a záró
visszatekerés saját kockái), a *videókocka* a kész videó kockája (`video_rows`: melyik sort
mutatja; ugyanaz a sor többször is szerepelhet, pl. a nyitó kitartásban)."""

import base64
import gzip
import hashlib
import json
import math
import random
from array import array
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import (
    blast,
    embankment,
    flood,
    looks,
    march,
    marsh,
    monument,
    photos,
    plan_check,
    post,
    rail,
    roman,
    settlers,
    siege,
    structures,
    vegetation,
    war,
)
from . import blender_contract as contract
from .bridges import deck_outline
from .far import iter_records
from .focus import desaturation_keys, structure_desaturation_keys
from .geo import densify
from .interp import smoothstep
from .labels import FACT_DROP, FACT_SCALE
from .landuse import YARD_RGB, layer_clock, layer_code_from_meta
from .png import decode_png
from .roofs import (
    GableRoof,
    HipRoof,
    building_roof,
    gable_faces,
    growth_eave,
    growth_top,
    hall_roof_faces,
)
from .style import (
    WOOD_ROOF_RGB,
    WOOD_WALL_RGB,
    building_style,
    church_towers,
    is_church,
    roof_rgb_of,
)
from .subject_frame import flame_point, house_flame_size
from .timeline import (
    Effect,
    fire_clock_span,
    grow_times,
    grow_years_for,
    night_factor,
)
from .video_time import BLACK_HOLD_S, video_title_windows
from .webview import LENS_SENSOR_MM

REWIND_HOLD_S = 2.5  # a régi záró visszatekerés kitartása (scripts/compose.py REWIND_HOLD_SECONDS)
YEAR_ORIGIN = 1500.0  # az évek ehhez képest mennek a shaderbe (a float32 a hónapokat is tartsa)
NEVER = 1e6
KIND_NAMES = {
    "fire": "Tűz", "flood": "Árvíz", "army": "Sereg", "wall": "Mobilgát", "route": "Útvonal",
    "dyke": "Töltés", "monument": "Emlékmű", "castrum": "Római tábor", "village": "Falu",
    "fleet": "Hajók", "settlers": "Telepesek", "marsh": "Mocsár", "structure": "Építmény",
}
SHAPE_NAMES = {"palisade": "Palánkvár", "basilica": "Bazilika", "arch_bridge": "Híd",
               "deck_arch": "Híd", "opera_shells": "Operaház", "landfill": "Feltöltés"}
DYKE_RGBS = {"crest": looks.DYKE_CREST_RGB, "neg": looks.DYKE_WATER_RGB,
             "pos": looks.DYKE_TOWN_RGB, "cap": looks.DYKE_TOWN_RGB}
YARD_LINEAR = tuple((c / 255) ** 2.2 for c in YARD_RGB)
GRASS_LINEAR = tuple((c / 255) ** 2.2 for c in (93, 124, 52))  # a rét színe a vázlaton
ROUTE_GROUPS = 40  # a kiemelt út ennyi darabban rajzolódik ki

# a fák (blender/scenekit/terrain.py build_trees): a véletlen nem a Blenderé, a sűrűség igen
TREE_VALUES = 10
MAX_TREES = 60_000
TREE_NEAR_M = 1500.0  # ennél közelebbi kameránál a célpont körül nincs ritkítás

# a kockatábla oszlopai (Float32, soronként egymás után)
COLUMNS = ("x", "y", "z", "tx", "ty", "tz", "ev", "tuz_ev", "reteg", "mocsar_szint", "mocsar_ero",
           "mocsar_sziget", "ejszaka", "szurke", "cim_a", "szamlalo_a", "hud_a", "ev_a", "nep_a",
           "vonal_a", "fejezet_a", "foto_a", "foto_dx", "foto_dol", "foto_nagy", "foto_forras_a",
           "mocsar_fak")
TEXTS = ("ev_szoveg", "szamlalo", "korszak", "nepesseg", "fejezet", "foto")


@dataclass
class Blocks:
    """A nagy adattömbök tartalom szerint egyszer: két változat közös rétege nem megy be kétszer."""

    data: dict[str, str] = field(default_factory=dict)

    def add(self, values, code: str | None = None) -> str:
        raw = bytes(values) if code is None else array(code, values).tobytes()
        key = hashlib.sha256(raw).hexdigest()[:16]
        if key not in self.data:
            self.data[key] = base64.b64encode(gzip.compress(raw, 6, mtime=0)).decode()
        return key


def load(scene_path: Path, assets: Path | None = None) -> plan_check.Plan:
    """A terv, ahogy a Blender is látja (plan_check.load_plan); `assets`: a jelenet melletti fájlok
    (post.json, térképrétegek, fotók) mappája, ha nem a scene.json mellett vannak."""
    if assets is None:
        return plan_check.load_plan(scene_path)
    data = json.loads(Path(scene_path).read_text())
    return plan_check.PlanContext(Path(assets) / Path(scene_path).name, data=data).plan()


def _output(plan) -> dict:
    return plan_check.core.post_output(plan.scene_dir)


# --- a kész videó ideje ---

def video_rows(plan) -> list[int]:
    """A kész videó kockái sorban, a jelenet kockaszámával, a záró feketével együtt (a hossza a
    videóé). A k16 előtti jeleneten a compose a film kockáit játssza vissza a végén."""
    order = plan_check.video_frame_order(plan)
    tl, out = plan.timeline, _output(plan)
    if not tl.closing_frames and out.get("rewind_s"):
        keys = None
        if out.get("rewind_even_years"):
            keys = json.loads((plan.scene_dir / "post.json").read_text()).get("rewind_keys")
        order = [*order, *post.rewind_frames(tl.frame_end, seconds=out["rewind_s"], fps=tl.fps,
                                             hold=REWIND_HOLD_S, keys=keys)]
    tail = round(plan_check.video_length_s(plan) * tl.fps) - len(plan_check.video_frame_order(plan))
    return [*order, *[order[-1]] * tail]


def video_light(plan, rows: list[int]) -> tuple[list[float], list[float]]:
    """(fényerő 0..1, nagyítás) videókockánként: az úszás feketéből, a záró elsötétülés, és a
    kitartott képek lassú közelítése (compose)."""
    tl, out = plan.timeline, _output(plan)
    fps, intro = tl.fps, plan_check.core._intro(plan).order
    fade = out.get("fade_out_s", 0.0) if not out.get("end_card", True) else 0.0
    content = len(rows) - (round(BLACK_HOLD_S * fps) if fade else 0)
    pro = tl.prologue_render_frames()
    epi = post.epilogue_plan(pro, fps=fps, **out["epilogue"]) if pro and out.get("epilogue") else []
    main_s = (content - len(intro) - len(epi)) / fps
    windows = post.video_hold_windows(intro, main_s, epi, fps, film_head=tl.frame_start)
    light, zoom = [], []
    for i in range(len(rows)):
        t = i / fps
        v = min(t / post.OPEN_FADE_S, 1.0) if intro else 1.0
        if fade:
            v = min(v, min(max((content / fps - t) / fade, 0.0), 1.0))
        light.append(v)
        zoom.append(post.hold_zoom(windows, t) if windows else 1.0)
    return light, zoom


def chapters(plan, rows: list[int]) -> list[dict]:
    """A videó fejezetei időrendben: {kulcs, t, veg, ev, cim, alcim, jel}; a `kulcs` a két változat
    egymáshoz igazításához, a `jel` hamis a felirat nélküli megállóknál."""
    tl, out = plan.timeline, _output(plan)
    intro = len(plan_check.core._intro(plan).order) / tl.fps
    film_end = intro + (tl.frame_end - tl.frame_start + 1) / tl.fps
    items = []
    if intro:
        items.append({"kulcs": "nyito", "t": 0.0, "ev": None, "cim": "Nyitó visszatekerés",
                      "alcim": "", "jel": True})
    items.append({"kulcs": "film", "t": intro, "ev": round(tl.keys[0][1]), "cim": "A film kezdete",
                  "alcim": "", "jel": True})
    titled = {id(cap): start for start, _end, cap in video_title_windows(tl, out)}
    for cap in tl.captions_in_range():
        start = titled.get(id(cap))
        if start is None:
            start = intro + (tl.frame_at(cap.year) - tl.frame_start) / tl.fps
        items.append({"kulcs": f"ev{cap.year:g}", "t": start, "ev": round(cap.year),
                      "cim": cap.title, "alcim": cap.subtitle or "", "jel": bool(cap.show)})
    if len(rows) / tl.fps > film_end + BLACK_HOLD_S:
        items.append({"kulcs": "zaro", "t": film_end, "ev": None, "cim": "Záró visszatekerés",
                      "alcim": "", "jel": True})
    items.sort(key=lambda c: c["t"])
    for c, nxt in zip(items, [*items[1:], {"t": len(rows) / tl.fps}], strict=True):
        c["veg"] = round(nxt["t"], 4)
        c["t"] = round(c["t"], 4)
    return items


def align(a: tuple[int, list[dict]], b: tuple[int, list[dict]], fps: int, by_chapter: bool
          ) -> tuple[list[int], list[int]]:
    """Két változat közös lejátszója: a közös idő kockáin melyik videókocka látszik az A-ban és a
    B-ben. `a`, `b`: (kockaszám, chapters). Azonos időnél a rövidebb az utolsó kockáján áll; azonos
    fejezetnél a közös fejezetek együtt kezdődnek, és a rövidebbik szakasz a végén vár."""
    (na, ca), (nb, cb) = a, b
    starts = [(0, 0)]
    if by_chapter:
        other = {c["kulcs"]: round(c["t"] * fps) for c in cb}
        for c in ca:
            pair = (round(c["t"] * fps), other.get(c["kulcs"]))
            if pair[1] is not None and pair[0] > starts[-1][0] and pair[1] > starts[-1][1]:
                starts.append(pair)
    out_a, out_b = [], []
    for (a0, b0), (a1, b1) in zip(starts, [*starts[1:], (na, nb)], strict=True):
        for k in range(max(a1 - a0, b1 - b0)):
            out_a.append(min(a0 + k, a1 - 1))
            out_b.append(min(b0 + k, b1 - 1))
    return out_a, out_b


# --- a kockatábla ---

def burn_clock(plan) -> list[float]:
    """A tűz órája soronként: a filmben soha nem fut vissza (a leégett ház leégett marad), a
    visszatekerésekben az évszám."""
    tl = plan.timeline
    flames = war.scene_flames(tl, plan.grid, plan.meta["water_level"], plan.buildings)
    frames = list(range(1, tl.frame_end + 1))
    out, best = [], -math.inf
    for f, clock in zip(frames, war.scene_burn_clock(tl, frames, flames), strict=True):
        best = max(best, clock, tl.year_at(f))
        out.append(best)
    return [*out, *(tl.year_at(f) for f in range(tl.frame_end + 1, max(plan.track) + 1))]


def _photo_state(plan, f: int, chains: set) -> tuple[int, tuple[float, ...]] | None:
    """(a fejezet sorszáma, (áttetszőség, eltolás, dőlés°, nagyítás, forrássor)) vagy None – mint a
    blender/runtime.py _update_photos-a."""
    tl, lay = plan.timeline, contract.layout(plan.meta.get("format"))
    shown = tl.caption_progress_at_frame(f)
    best = None
    for i, cap in enumerate(tl.captions):
        if not cap.photo:
            continue
        a, b = tl.caption_window(cap)
        progress = (f - a) / max(b - a, 1.0)
        mode = cap.photo.get("mode")
        if mode in ("fade", "match"):
            nxt = None
            if mode == "match" and cap.year in chains and i + 1 < len(tl.captions):
                a2, b2 = tl.caption_window(tl.captions[i + 1])
                nxt = (f - a2) / max(b2 - a2, 1.0)
            alpha = photos.fade_alpha(progress) if mode == "fade" \
                else photos.chained_match_alpha(progress, nxt)
            if alpha > 0.0:
                best = (i, (alpha, 0.0, 0.0, 1.0 + 0.04 * max(progress, 0.0), alpha))
        elif shown is not None and shown[0] is cap:
            size = plan_check.core._photo_size(plan.scene_dir / cap.photo["file"])
            if size is None:
                size = (4, 3)  # a fájl hiányzik: a helye akkor is látsszon
            border = 2 * photos.PHOTO_BORDER
            width = lay.photo_height * size[0] / size[1] + border
            dx = photos.card_exit_dx(lay.photo_anchor[0], lay.frame_half[0], width,
                                     lay.photo_height + border)
            p = photos.card_pose(shown[1], cap.photo.get("card_start", photos.CARD_DELAY),
                                 exit_dx=dx, seconds=(b - a) / tl.fps)
            if p.alpha > 0.0 or p.credit_alpha > 0.0:
                best = (i, (p.alpha, p.dx * width, p.tilt_deg, p.scale, p.credit_alpha))
    return best


def frame_table(plan, burn: list[float]) -> dict:
    """{oszlopok: soronként COLUMNS értékei, szovegek: {név: [indexek]}, szotar: [szöveg …],
    cimkek: [(sor, címke, áttetszőség, x, y) …]} – minden kocka a terv saját függvényeiből."""
    tl, meta = plan.timeline, plan.meta
    k, water = meta["vertical_exaggeration"], meta["water_level"]
    code = layer_code_from_meta(meta.get("landcover") or {})
    bogs = marsh.marsh_effects(tl)
    bog = bogs[0] if bogs else None
    keys = marsh.marsh_keys(tl, bog, water, k) if bog else []
    tops, amounts = [(f, z) for f, z, _ in keys], [(f, v) for f, _, v in keys]
    island = marsh.island_keys(tl, bog, k) if bog else []
    bog_trees = marsh.tree_alpha_keys(tl, bog, water) if bog else []
    grey = desaturation_keys(plan.shots, tl)
    chains = photos.match_chains(tl)
    words: dict[str, int] = {"": 0}
    index = {t: array("H") for t in TEXTS}
    rows, labels = array("f"), []
    captions = {id(c): i for i, c in enumerate(tl.captions)}

    def word(text) -> int:
        return words.setdefault(text or "", len(words))

    for f in range(1, max(plan.track) + 1):
        pos, key = tl.frame_position(f), plan.track[f]
        bare = tl.closing_overlay_off(f)
        st, w = tl.hud_state(f), tl.title_weight(f)
        hud = 0.0 if bare else contract.hud_alpha(w)
        title = 0.0 if bare else contract.title_alpha(w)
        cap = None if bare else tl.caption_at_frame(f)
        photo = None if bare else _photo_state(plan, f, chains)
        rows.extend((*key.location, *key.target, tl.year_at(f), burn[f - 1],
                     layer_clock(tl, pos, code),
                     marsh.keyed_value(tops, pos) if bog else 0.0,
                     marsh.keyed_value(amounts, pos) if bog else 0.0,
                     marsh.keyed_value(island, pos) if island else 0.0,
                     night_factor(tl, f), marsh.keyed_value(grey, pos) if grey else 0.0,
                     title, title * contract.counter_alpha(f, tl.frame_end, tl.title_only_opening,
                                                           tl.fps),
                     hud, hud * tl.year_alpha(f),
                     hud * tl.population_alpha(f) if st.population_visible else 0.0,
                     hud * tl.year_rule(f), cap[1] * (1.0 - w) if cap else 0.0,
                     *(photo[1] if photo else (0.0,) * 5),
                     marsh.keyed_value(bog_trees, f) if bog_trees else 1.0))
        index["ev_szoveg"].append(word(st.year))
        # a főcím számlálója kerekít, a felirat éve nem (blender/runtime.py)
        index["szamlalo"].append(word(str(round(tl.year_at(f)))))
        index["korszak"].append(word(st.era_text))
        index["nepesseg"].append(word(st.population))
        index["fejezet"].append(captions[id(cap[0])] + 1 if cap else 0)
        index["foto"].append(photo[0] + 1 if photo else 0)
        if not bare:
            for i, lb in enumerate(tl.labels):
                alpha, top = plan_check.core._label_placement(plan, i, f) or (0.0, None)
                alpha *= tl.label_weight(lb, f)
                if alpha > 0.004 and top is not None:
                    labels.append((f - 1, i, alpha, top[0], top[1]))
    return {"oszlopok": rows, "szovegek": index, "szotar": list(words), "cimkek": labels}


BLAST_VALUES = 3 + 5 * blast.PUFFS + 3 * blast.STONES  # egy robbanáskocka számai (blasts)


# --- a testek: szerkezetek, seregek, tábor, vonat ---

@dataclass
class Body:
    """Egy test a nézőben: háromszögek (csúcs, szín, talpmagasság), és soronként a szintje
    (0..255). `mode`: „no” függőlegesen nő a talpától, „meret” egészben nő a helyén."""

    tris: list  # [(rgb, z0, (a, b, c)) …]
    level: bytes
    mode: str = "no"
    pose: dict | None = None  # {tol: első sor, adat: [x, y, z, forgás, …]}; a végén az utolsó
    glow: bool = False
    grey: bytes | None = None  # soronként a saját szürkesége; None: a kép közös szürkesége


def _triangles(rgb, z0: float, verts, faces) -> list:
    return [(rgb, z0, (verts[f[0]], verts[f[i]], verts[f[i + 1]]))
            for f in faces for i in range(1, len(f) - 1)]


def _part_tris(parts, colors) -> list:
    return [t for name, verts, faces in parts for t in _triangles(colors[name], 0.0, verts, faces)]


def _box(x0, y0, z0, x1, y1, z1) -> tuple[list, list]:
    v = [(x, y, z) for z in (z0, z1) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return v, [(4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]


def _pyramid(r: float, h: float, z: float = 0.0, n: int = 6) -> tuple[list, list]:
    v = [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), z)
         for i in range(n)]
    return [*v, (0.0, 0.0, z + h)], [(i, (i + 1) % n, n) for i in range(n)]


def _levels(n: int, value) -> bytes:
    return bytes(min(max(round(255 * value(row)), 0), 255) for row in range(n))


def windows(level) -> list[list[int]]:
    """Az igaz szakaszok [első, utolsó] sorai."""
    out: list[list[int]] = []
    for i, v in enumerate(level):
        if not v:
            continue
        if out and out[-1][1] == i - 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def _own_grey(plan, e: Effect, n: int) -> bytes | None:
    """A kiemelt szerkezet (`focus_effect`, #565) saját szürkesége: a saját fejezetében színes."""
    tl = plan.timeline
    index = next((i for i, other in enumerate(tl.effects) if other is e), None)
    if index is None or not any(s.get("focus_effect") == index for s in plan.shots):
        return None
    keys = structure_desaturation_keys(plan.shots, tl, index)
    return _levels(n, lambda row: marsh.keyed_value(keys, tl.frame_position(row + 1)))


def _structure(plan, e: Effect, burn: list[float], n: int) -> tuple[list[Body], list[list[int]]]:
    tl, groups, grey = plan.timeline, {}, _own_grey(plan, e, n)
    for p in structures.pieces(e, plan.grid.sample, plan.meta["water_level"]):
        # a robbanó darab a filmben a Blender kulcsai szerint (a leomlás a filmidőben megy)
        keys = structures.later_keys_after_appear(p, tl) if p.blast is not None else []
        first = keys[0][0] if keys else math.inf
        level = _levels(n, lambda row, p=p, keys=keys, first=first: marsh.keyed_value(keys, row + 1)
                        if first <= row + 1 <= tl.frame_end else structures.grown(p, burn[row]))
        z0 = min(v[2] for v in p.verts)
        rgb = looks.STRUCTURE_RGB[p.material]
        groups.setdefault(level, []).extend(_triangles(rgb, z0, p.verts, p.faces))
    moving = [any(lv[r] != lv[r - 1] for lv in groups) if 0 < r < tl.frame_end else False
              for r in range(n)]
    return [Body(tris, level, grey=grey) for level, tris in groups.items()], windows(moving)


def _settlers(plan, e: Effect, n: int) -> tuple[list[Body], list[list[int]]]:
    tl, grid, bodies = plan.timeline, plan.grid, []
    pos = [tl.frame_position(r + 1) for r in range(n)]
    for it in e.items:
        (ax, ay), (bx, by) = it["line"][0], it["line"][-1]
        half, w, h = math.dist((ax, ay), (bx, by)) / 2, it["width"] / 2, it["height"]
        rot = math.atan2(by - ay, bx - ax)
        if it["kind"] == "tent":
            v = [(-half, -w, 0), (half, -w, 0), (half, w, 0), (-half, w, 0), (-half, 0, h),
                 (half, 0, h)]
            tris = _triangles(looks.CANVAS_RGB, 0.0, v,
                              [(0, 1, 5, 4), (2, 3, 4, 5), (1, 2, 5), (3, 0, 4)])
        else:
            tris = [*_triangles(looks.WOOD_RGB, 0.0, *_box(-half, -w, 0, half, w, h * 0.45)),
                    *_triangles(looks.CANVAS_RGB, 0.0,
                                *_box(-half * 0.8, -w, h * 0.45, half * 0.8, w, h))]
        level = _levels(n, lambda r, it=it: settlers.item_level(it, pos[r]))
        shown = [r for r, v in enumerate(level) if v]
        data = array("f")
        for r in range(shown[0], shown[-1] + 1) if shown else ():
            x, y = settlers.item_position(it, pos[r])
            data.extend((x, y, grid.sample(x, y), rot))
        if shown:
            bodies.append(Body(tris, level, pose={"tol": shown[0], "adat": data}))
    camp = _levels(n, lambda r: settlers.camp_level(e, pos[r]))
    if settlers.campfire(e):
        size = settlers.CAMPFIRE_FLAME_M
        tris = _triangles(looks.SKETCH_FLAME_RGB, 0.0, *_pyramid(size * 0.35, size))
        bodies.append(Body(tris, camp, "meret",
                           {"tol": 0, "adat": [*settlers.campfire_base(e, grid), 0.0]}, glow=True))
    return bodies, windows(camp)


def _march(plan, e: Effect, n: int) -> list[Body]:
    """A vonuló menetoszlop szakaszai, élükön a zászlóval (citylapse.march, #573)."""
    tl, grid, bodies = plan.timeline, plan.grid, []
    start, _draw, rest, end = war.column_frames(e, tl)
    for k in range(march.column_of(e).sections):
        if (first := march.section_appear_frame(e, tl, k)) is None:
            continue
        data = array("f")
        for f in range(math.ceil(start), math.ceil(rest) + 1):
            p = march.section_pose(e, tl, k, f)
            data.extend((p.x, p.y, march.section_z(grid, e, k, p), p.rot_z))
        tris = _part_tris(march.section_parts(e, march.section_kind(e, k)), march.part_rgbs(e))
        level = _levels(n, lambda r, first=first: min((r + 1 - first) / war.TANK_FADE_IN,
                                                      (end - r - 1) / war.ARROW_FADE_FRAMES, 1.0))
        bodies.append(Body(tris, level, "meret", {"tol": math.ceil(start) - 1, "adat": data}))
    return bodies


def _army(plan, e: Effect, n: int) -> tuple[list[Body], dict]:
    """A sereg testei (tankok vagy csapatok és a tábor), és a nyíl: {tol, db: [háromszögszám …],
    xy: [x, y …], z, a: [áttetszőség …]}."""
    tl, grid = plan.timeline, plan.grid
    start, _draw, rest, end = war.column_frames(e, tl)
    tanks = war.has_tanks(e)
    bodies = _march(plan, e, n) if war.army_kind(e) == "column" else []
    slots = range(war.TANK_COUNT) if tanks else siege.column_slots(e)
    for t in slots:
        first = war.tank_appear_frame(e, tl, t)
        if first is None:
            continue
        kind = None if tanks else siege.column_kind(t)
        tris = _part_tris(war.tank_parts(), looks.TANK_RGBS) if tanks \
            else _part_tris(siege.unit_parts(kind), siege.TROOP_RGBS)
        data = array("f")
        for f in range(math.ceil(start), math.ceil(rest) + 1):
            p = war.tank_pose(e, tl, t, f)
            z = war.tank_z(grid, p, e) if tanks else siege.unit_z(grid, p, e, kind)
            data.extend((p.x, p.y, z, p.rot_z))
        level = _levels(n, lambda r, first=first: min((r + 1 - first) / war.TANK_FADE_IN,
                                                      (end - r - 1) / war.ARROW_FADE_FRAMES, 1.0))
        bodies.append(Body(tris, level, "meret", {"tol": math.ceil(start) - 1, "adat": data}))
    if not tanks:
        state = siege.ground_state(tl, grid, plan.meta["water_level"],
                                   plan.meta["vertical_exaggeration"], e.year)
        sink = round(end) - 18
        for it in siege.siege_items(e, tl, state, siege.standing_houses(plan.buildings, e.year)):
            a = round(it.rise[0])
            b = max(min(round(it.rise[1]), sink), a + 1)
            if a >= sink:
                continue
            level = _levels(n, lambda r, a=a, b=b: min((r + 1 - a) / (b - a),
                                                       (round(end) - r - 1) / 18, 1.0))
            bodies.append(Body(_part_tris(siege.item_parts(it.kind, it.variant), siege.TROOP_RGBS),
                               level, "meret",
                               {"tol": 0, "adat": [it.x, it.y, siege.item_z(grid, it),
                                                   it.heading]}))
    counts, xy, alpha = array("H"), array("f"), array("f")
    for f in range(math.ceil(start), math.floor(end) + 1):
        polys = war.arrow_shape_at(e, tl, f)
        tris = [p for poly in polys for i in range(1, len(poly) - 1)
                for p in (poly[0], poly[i], poly[i + 1])]
        counts.append(len(tris))
        xy.extend(c for p in tris for c in p)
        alpha.append(min(max((end - f) / war.ARROW_FADE_FRAMES, 0.0), 1.0))
    return bodies, {"tol": math.ceil(start) - 1, "db": counts, "xy": xy, "a": alpha,
                    "z": war.arrow_z(e, grid)}


def _trains(plan, n: int) -> tuple[list[Body], list[dict]]:
    tl, grid, bodies, marks = plan.timeline, plan.grid, [], []
    lo, hi = tl.keys[0][1], tl.keys[-1][1]
    for net in plan.data.get("networks") or []:
        if net.get("kind") not in ("rail", "light_rail", None) or not lo <= net["year"] <= hi:
            continue
        line = rail.train_line(net, plan.shots)
        frames = rail.train_frames(tl, net["year"])
        length = rail.train_length(net)
        tip = rail.train_head(line, frames, frames[-1], length)
        after = min(round(tl.frame_at(net["year"] + net.get("years", 0))), tl.frame_end)
        keys = [k for f, k in plan.track.items() if f <= tl.frame_end]
        half = contract.layout(plan.meta.get("format")).frame_half
        until = rail.train_hide_frame((*tip, grid.sample(*tip)), keys, after,
                                      lens_mm=plan.meta["camera"]["lens_mm"],
                                      aspect=half[0] / half[1])
        until = max(until, frames[-1])
        level = _levels(n, lambda r, a=frames[0], b=until: float(a <= r + 1 < b))
        for c, (car, middle) in enumerate(rail.train_vehicles(rail.train_coaches(net))):
            data = array("f")
            for f in frames:
                (x, y), heading = rail.point_along(
                    list(line), rail.train_distance(line, frames, f, length) + length - middle)
                data.extend((x, y, grid.sample(x, y) + 0.9, -math.radians(heading)))
            w = rail.TRAIN_SIZE_M[0] / 2
            bodies.append(Body(_triangles(looks.SKETCH_TRAIN_RGBS[c > 0], 0.0,
                                          *_box(-w, -car / 2, 0, w, car / 2, w * 2.6)),
                               level, pose={"tol": frames[0] - 1, "adat": data}))
        marks.append({"fajta": "rail", "nev": "Vonat érkezik", "x": tip[0], "y": tip[1],
                      "z": grid.sample(*tip), "jel": "test",
                      "sav": [[frames[0] - 1, frames[-1] - 1]]})
    return bodies, marks


def mark_name(kind: str, e=None) -> str:
    """Az esemény neve a nézőben; ismeretlen fajtánál maga a fajta (sosem üres)."""
    if kind == "structure" and e is not None:
        return SHAPE_NAMES.get(e.shape, KIND_NAMES[kind])
    if kind == "army" and e is not None:
        return "Front" if war.has_tanks(e) else "Ostrom"
    return KIND_NAMES.get(kind, kind)


def generic_mark(plan, e) -> dict:
    """Általános jel (név és hely) annak az eseménynek, amelynek a vázlatban nincs saját rajza –
    új fajtánál is: néma eltűnés nincs."""
    tl = plan.timeline
    start, end = tl.effect_frames(e)
    return {"fajta": e.kind, "nev": mark_name(e.kind, e), "x": e.x, "y": e.y,
            "z": plan.grid.sample(e.x, e.y), "jel": "altalanos",
            "sav": [[max(math.ceil(start) - 1, 0), max(math.ceil(end) - 2, 0)]]}


def blasts(plan) -> list[dict]:
    """A robbanások (`params.blast`, citylapse.blast) látványa: a torony talpa és magassága, az első
    sor, a kockák száma, és kockánként BLAST_VALUES szám (a blast.state): a villanás sugara; a
    porgyűrű sugara, áttetszősége; a porpamacsok x, y, z, sugár, áttetszőség; a kövek x, y, z."""
    tl, out = plan.timeline, []
    for b in blast.scene_blasts(tl):
        x, y, z, top = structures.blast_tower(b.effect, plan.grid.sample)
        first, data = math.ceil(b.frame), array("f")
        f = first
        while (t := (f - b.frame) / tl.fps) < blast.BLAST_S:
            s = blast.state(t)
            data.extend((blast.FLASH_M * s.flash, *s.ring))
            for part in (*s.puffs, *s.stones):
                data.extend(part)
            f += 1
        out.append({"x": x, "y": y, "z": z, "magas": top - z, "tol": first - 1, "db": f - first,
                    "adat": data})
    return out


def _ramp(f: float, a: float, b: float) -> float:
    """0 → 1 lágy átmenet az [a, b] kockák közt (a Blender _eased_keys-e)."""
    return smoothstep(min(max((f - a) / max(b - a, 1e-6), 0.0), 1.0))


def _strip(plan, secs, profile, colors) -> list:
    """Egy töltés-, fal- vagy házdarab háromszögei a Blender hálójából (embankment.strip_mesh)."""
    mesh = embankment.strip_mesh(secs, profile, plan.grid.sample_bounds,
                                 scale_z=plan.meta["vertical_exaggeration"])
    low = min(v[2] for v in mesh.down)
    return [t for face, kind in zip(mesh.faces, mesh.kinds, strict=True)
            for t in _triangles(colors[kind], low, mesh.up, [face])]


def _block(plan, b) -> list:
    side, top = looks.BLOCK_COLORS[b.kind]
    profile = roman.gable_profile(b.width, b.height, b.ridge) if b.ridge \
        else embankment.wall_profile(b.height, b.width)
    return _strip(plan, embankment.sections(b.line), profile,
                  {"crest": top, "neg": side, "pos": side, "cap": side})


def _draped(plan, verts, faces) -> list:
    """Földfolt a terepen (döngölt föld); eltűnéskor a terep alá süllyed."""
    up = [(x, y, plan.grid.sample_bounds(x, y)[1] + roman.GROUND_LIFT_M) for x, y in verts]
    return _triangles(YARD_LINEAR, min(v[2] for v in up) - 4.0, up, faces)


def _route(plan, e: Effect, n: int) -> list[Body]:
    """A kiemelt út (effects.py build_route): darabonként rajzolódó sáv, a fejezet végén eltűnik.
    A halvány szellemterve (a kirajzolás előtt) itt nincs."""
    tl, sample, pieces, done = plan.timeline, plan.grid.sample, [], 0.0
    for path in e.paths:
        pts = densify([tuple(p) for p in path], looks.ROUTE_STEP_M)
        for (ax, ay), (bx, by) in zip(pts, pts[1:], strict=False):
            if not (d := math.hypot(bx - ax, by - ay)):
                continue
            half = looks.ROUTE_WIDTH_M / 2
            nx, ny = -(by - ay) / d * half, (bx - ax) / d * half
            quad = [(x, y, sample(x, y) + looks.ROUTE_LIFT_M) for x, y in (
                (ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny))]
            pieces.append((done, _triangles(contract.HIGHLIGHT_RGB, quad[0][2], quad,
                                            [(0, 1, 2, 3)])))
            done += d
    start, end = tl.effect_frames(e)
    cap = next((c for c in tl.captions if c.year == e.year), None)
    if cap is not None:
        end = min(end, tl.caption_window(cap)[1])
    end = min(round(end), tl.frame_end + 1)
    groups: dict[int, list] = {}
    for at, tris in pieces:
        groups.setdefault(int(ROUTE_GROUPS * at / done), []).extend(tris)
    bodies = []
    for k, tris in groups.items():
        show = start + looks.ROUTE_DRAW * (end - start) * k / ROUTE_GROUPS
        bodies.append(Body(tris, _levels(n, lambda r, a=show: float(a <= r + 1 < end))))
    return bodies


def _castrum(plan, e: Effect, n: int) -> list[Body]:
    tl, blocks = plan.timeline, roman.castrum([tuple(p) for p in e.paths[0]])
    gone = e.year + e.years
    level = [roman.castrum_film_standing(f, tl, gone) if f <= tl.frame_end
             else roman.castrum_prologue_level(f, tl, gone) for f in range(1, n + 1)]
    years = [tl.year_at(f) for f in range(1, n + 1)]
    order = roman.piece_order(len(blocks), "castrum")
    bodies = [Body(_block(plan, b), _levels(n, lambda r, u=u: level[r] * roman.ruin_alpha(
        years[r], u, quarry=True))) for b, u in zip(blocks, order, strict=True)]
    cx = sum(p[0] for p in e.paths[0]) / len(e.paths[0])
    cy = sum(p[1] for p in e.paths[0]) / len(e.paths[0])
    rings, spokes = 16, 48
    verts = [(cx, cy), *((cx + roman.CASTRUM_GROUND_M * 0.85 * k / rings * math.cos(t),
                          cy + roman.CASTRUM_GROUND_M * 0.85 * k / rings * math.sin(t))
                         for k in range(1, rings + 1)
                         for t in (2 * math.pi * i / spokes for i in range(spokes)))]
    faces = [(0, 1 + i, 1 + (i + 1) % spokes) for i in range(spokes)]
    faces += [(a + i, b + i, b + (i + 1) % spokes, a + (i + 1) % spokes)
              for k in range(rings - 1) for a, b in ((1 + k * spokes, 1 + (k + 1) * spokes),)
              for i in range(spokes)]
    until = roman.CASTRUM_GROUND_UNTIL
    # a folt széle a fű színébe olvad (a renderen átlátszóvá válik)
    ground = [(tuple(a + (b - a) * min(max((math.dist((cx, cy), t[0][:2]) / (
        roman.CASTRUM_GROUND_M * 0.85) - 0.55) / 0.45, 0.0), 1.0)
        for a, b in zip(rgb, GRASS_LINEAR, strict=True)), z, t)
        for rgb, z, t in _draped(plan, verts, faces)]
    return [*bodies, Body(ground,
                          _levels(n, lambda r: min((until - years[r]) / 40.0, 1.0)))]


def _village(plan, e: Effect, n: int) -> list[Body]:
    tl, sample, water = plan.timeline, plan.grid.sample, plan.meta["water_level"]
    decline, span = e.year + e.years, roman.VILLAGE_END - e.year - e.years
    years, bodies = [tl.year_at(f) for f in range(1, n + 1)], []
    for h in roman.village_houses(e, tl, sample, water):
        ruin = roman.village_ruin_window(h.u, decline)
        f0 = tl.frame_at(decline + span * (1.0 - h.u) * 0.8)
        f1 = tl.frame_at(decline + span * ((1.0 - h.u) * 0.8 + 0.2))

        def value(r, h=h, ruin=ruin, f0=f0, f1=f1) -> float:
            if r < tl.frame_end:
                v = _ramp(r + 1, *h.rise) * (1 - (1 - roman.RUIN_LEVEL) * _ramp(r + 1, f0, f1))
            else:
                v = roman.village_level(years[r], h.u, e.year, decline)
            return v * roman.ruin_alpha(years[r], h.u, window=ruin)
        bodies.append(Body(_block(plan, h.block), _levels(n, value)))
    for lane in roman.village_lanes_of(e, sample, water):
        verts, faces, _edge = roman.lane_ribbon(lane)
        bodies.append(Body(_draped(plan, verts, faces), _levels(n, lambda r: min(
            (years[r] - e.year) / 5 + 1, (roman.VILLAGE_END - years[r]) / 40, 1.0))))
    return bodies


def _dyke(plan, e: Effect, n: int) -> list[Body]:
    """A töltés (`dyke`) darabonként nő ki, a mobilgát (`wall`) vonalán kibontják (effects.py)."""
    tl = plan.timeline
    wall = next((w for w in tl.effects if w.kind == "wall" and w.paths), None)
    pieces = embankment.dyke_pieces(e.paths[0])
    start, end = tl.effect_frames(e)
    end = start + embankment.DYKE_RISE_SHARE * (end - start)
    dig = embankment.dug_pieces(pieces, wall.paths[0]) if wall else []
    phase = embankment.wall_phases(*tl.effect_frames(wall))["dig"] if wall else None
    profile = embankment.trapezoid(embankment.DYKE_HEIGHT_M, embankment.DYKE_BASE_M,
                                   embankment.DYKE_CREST_M)
    bodies = []
    for k, piece in enumerate(pieces):
        a, b = embankment.staged(k, len(pieces), start, end)
        cut = embankment.staged(dig.index(k), len(dig), *phase) if k in dig else None

        def value(r, a=a, b=b, cut=cut) -> float:
            if r >= tl.frame_end and tl.year_at(r + 1) < e.year:
                return 0.0
            f = min(r + 1, tl.frame_end)
            return _ramp(f, a, b) * (1 - _ramp(f, *cut) if cut else 1.0)
        bodies.append(Body(_strip(plan, piece, profile, DYKE_RGBS), _levels(n, value)))
    return bodies


def _mobile_wall(plan, e: Effect, n: int) -> list[Body]:
    tl = plan.timeline
    dyke = next((d for d in tl.effects if d.kind == "dyke" and d.paths), None)
    line = (embankment.wall_spine(dyke.paths[0], e.paths[0]) if dyke else []) or e.paths[0]
    phases, secs = embankment.wall_phases(*tl.effect_frames(e)), embankment.sections(line)
    d0, d1 = phases["dig"]
    kinds = ("crest", "neg", "pos", "cap")

    def beam(r) -> float:
        if r >= tl.frame_end and tl.year_at(r + 1) < e.year:
            return 0.0
        return _ramp(min(r + 1, tl.frame_end), d1, d1 + 0.1 * (d1 - d0))
    bodies = [Body(_strip(plan, secs, embankment.wall_profile(
        embankment.BEAM_HEIGHT_M, embankment.BEAM_WIDTH_M), dict.fromkeys(
            kinds, DYKE_RGBS["crest"])), _levels(n, beam))]
    count = max(1, round(rail.line_length(line) / embankment.DYKE_PIECE_M))
    pieces = embankment.split_sections(secs, count)
    for k, piece in enumerate(pieces):
        a, b = embankment.staged(k, len(pieces), *phases["up"])
        bodies.append(Body(
            _strip(plan, piece, embankment.wall_profile(*looks.MOBILE_WALL_M),
                   dict.fromkeys(kinds, looks.MOBILE_WALL_RGB)),
            _levels(n, lambda r, a=a, b=b: _ramp(r + 1, a, b) * (1 - _ramp(r + 1, *phases["down"]))
                    if r < tl.frame_end else 0.0)))
    return bodies


def _monument(plan, e: Effect, n: int) -> list[Body]:
    tl, tris = plan.timeline, []
    for kind, polys in monument.plague_cross():
        rgb = tuple((c / 255) ** 2.2 for c in monument.COLORS[kind])
        for poly in polys:
            verts = [tuple(v * monument.MONUMENT_SCALE for v in p) for p in poly]
            tris += _triangles(rgb, 0.0, verts, [tuple(range(len(verts)))])
    start, grown = monument.rise_frames(tl, e)
    level = _levels(n, lambda r: min(max((r + 1 - start) / max(grown - start, 1), 0.0), 1.0)
                    if r < tl.frame_end else monument.rise_level(tl, e, r + 1))
    return [Body(tris, level, pose={"tol": 0, "adat": [e.x, e.y, plan.grid.sample(e.x, e.y), 0.0]})]


def _flood(plan, n: int) -> Body:
    """Az emelkedő vízsík: a szintje a Blenderé (citylapse.flood), az áttetszősége ki-be."""
    tl, g, k = plan.timeline, plan.grid, plan.meta["vertical_exaggeration"]
    spec = plan.meta.get("landcover") or {}
    drop = flood.WATER_PLANE_DROP_M if spec.get("water") else 0.0
    z0, pose, level = plan.meta["water_level"] - drop, array("f"), bytearray(n)
    for f in range(1, n + 1):
        offset = flood.water_offset(tl, f, k, drop) if f <= tl.frame_end else 0.0
        pose.extend((0.0, 0.0, z0 + offset, 0.0))
        level[f - 1] = 255 if offset > drop * 0.5 + 0.01 else 0
    x1, y1 = g.x0 + (g.nx - 1) * g.step, g.y0 + (g.ny - 1) * g.step
    quad = [(g.x0, g.y0, 0.0), (x1, g.y0, 0.0), (x1, y1, 0.0), (g.x0, y1, 0.0)]
    return Body(_triangles(looks.WATER_RGB, 0.0, quad, [(0, 1, 2, 3)]), bytes(level),
                pose={"tol": 0, "adat": pose})


def _own_bodies(plan, e: Effect, n: int) -> list[Body] | None:
    """A római tábor, falu, töltés, mobilgát, emlékmű, árvíz testei; None: nincs saját rajza."""
    if e.kind in ("castrum", "dyke", "wall", "route") and not e.paths:
        return None
    if e.kind == "flood":
        return [_flood(plan, n)]
    build = {"castrum": _castrum, "village": _village, "dyke": _dyke, "wall": _mobile_wall,
             "route": _route,
             "monument": _monument}.get(e.kind)
    return build(plan, e, n) if build else None


def _prism(ring, z0: float, z1: float) -> tuple[list, list]:
    n = len(ring)
    verts = [(x, y, z) for z in (z0, z1) for x, y in ring]
    return verts, [tuple(range(n, 2 * n)), *((i, (i + 1) % n, n + (i + 1) % n, n + i)
                                             for i in range(n))]


def bridges(plan, n: int) -> list[Body]:
    """A hidak (blender/scenekit/bridges.py): kőpálya pillérekkel a víz fölött, az évük kockájától;
    a nyitó visszatekerésben az évük előtt eltűnnek."""
    tl, grid, water = plan.timeline, plan.grid, plan.meta["water_level"]
    out = []
    for b in plan.data.get("bridges") or []:
        pts = [tuple(p) for p in b["points"]]
        top = max(grid.sample(*pts[0]), grid.sample(*pts[-1]),
                  water + looks.BRIDGE_CLEARANCE_M * plan.meta["vertical_exaggeration"])
        low = top - looks.BRIDGE_DECK_M
        # a pálya lapjai a középvonal mentén (a hajlított pálya sokszöge nem konvex)
        outline = deck_outline(pts, b["width"])
        m = len(outline) // 2
        tris = []
        for i in range(m - 1):
            quad = [outline[i], outline[i + 1], outline[-i - 2], outline[-i - 1]]
            tris += _triangles(looks.BRIDGE_RGB, low, *_prism(quad, low, top))
        for (ax, ay), (bx, by) in zip(pts, pts[1:], strict=False):
            if not (length := math.dist((ax, ay), (bx, by))):
                continue
            ux, uy, hw = (bx - ax) / length, (by - ay) / length, b["width"] * 0.6
            for k in range(1, int(length // looks.BRIDGE_PIER_M) + 1):
                cx, cy = ax + ux * k * looks.BRIDGE_PIER_M, ay + uy * k * looks.BRIDGE_PIER_M
                if grid.sample(cx, cy) < water:
                    ring = [(cx - uy * s * hw + ux * t * 3, cy + ux * s * hw + uy * t * 3)
                            for s, t in ((1, -1), (-1, -1), (-1, 1), (1, 1))]
                    tris += _triangles(looks.BRIDGE_RGB, water - 3.0,
                                       *_prism(ring, water - 3.0, low))
        first, gone = 0, None
        if b["year"] > tl.keys[0][1]:
            first, gone = round(tl.frame_at(b["year"])) - 1, tl.prologue_gone_frame(b["year"])
        last = n if gone is None else gone - 1
        out.append(Body(tris, bytes(255 if first <= r < last else 0 for r in range(n))))
    return out


def smoke(plan) -> list[tuple[float, ...]]:
    """A füstölő házak: (x, y, z, méret, fázis 0..1, gyulladás éve, kialvás éve) – a házak
    SMOKE_SHARE része, mint a renderen (hogy melyik, az ott a Blender véletlene)."""
    out = []
    for b in war.scene_flames(plan.timeline, plan.grid, plan.meta["water_level"], plan.buildings):
        dice = random.Random(b.get("id", 0))
        if "burn_from" in b and dice.random() <= b.get("smoke_share", looks.SMOKE_SHARE):
            out.append((*flame_point(b), house_flame_size(b), dice.random(), b["burn_from"],
                        b["gone_from"]))
    return out


# --- a fák ---

def _near_cells(plan, at, px: float) -> set[tuple[int, int]]:
    """A felszínborítás pixelei, amelyeket a film közelről mutat (ott a fák nem ritkulnak)."""
    cells: set[tuple[int, int]] = set()
    seen = set()
    for key in plan.track.values():
        away = math.dist(key.location, key.target)
        if away > TREE_NEAR_M:
            continue
        ci, cj = at(key.target[0], key.target[1])
        r = int(away * 1.2 / px) + 1
        if (ci, cj, r) in seen:
            continue
        seen.add((ci, cj, r))
        cells.update((i, j) for j in range(cj - r, cj + r + 1) for i in range(ci - r, ci + r + 1))
    return cells


def _forest(plan, room: int) -> list[tuple[float, ...]]:
    """Az erdő fái a felszínborítás alfájából (build_trees szabályai), legfeljebb `room` darab: a
    közelről mutatott részeken teljes sűrűséggel, máshol ritkítva."""
    spec, meta = plan.meta.get("landcover") or {}, plan.meta
    img = _image(plan, spec, "file")
    if img is None or img.channels < 4 or room <= 0:
        return []
    w, h, (x0, y0, x1, y1) = img.width, img.height, spec["extent"]
    px, py = (x1 - x0) / w, (y1 - y0) / h

    def at(x: float, y: float) -> tuple[int, int]:
        return int((x - x0) / px), int((y1 - y) / py)

    def red(name):
        layer = _image(plan, spec, name)
        return layer.data[0::4] if layer else None

    wet = [layer for layer in (red("water"), red("streams")) if layer]
    streets = _image(plan, spec, "streets")
    roads = streets.data[3::4] if streets else bytes(w * h)
    points = [p for b in plan.buildings for p in b["footprint"]]
    i0, j0 = at(min(p[0] for p in points) - looks.TREE_MARGIN_M,
                max(p[1] for p in points) + looks.TREE_MARGIN_M)
    i1, j1 = at(max(p[0] for p in points) + looks.TREE_MARGIN_M,
                min(p[1] for p in points) - looks.TREE_MARGIN_M)
    near = _near_cells(plan, at, px)
    per_cell = vegetation.TREE_DENSITY_MAX_PER_M2 * px * py / 255
    cells = []
    for j in range(max(j0, 0), min(j1 + 1, h)):
        row = img.data[4 * j * w + 3:4 * (j + 1) * w:4]
        cells += [(i, j, row[i] * per_cell, (i, j) in near)
                  for i in range(max(i0, 0), min(i1 + 1, w)) if row[i] and not roads[j * w + i]]
    full = sum(c[2] for c in cells if c[3])
    rest = sum(c[2] for c in cells if not c[3])
    keep_near = min(1.0, 0.8 * room / full) if full else 1.0
    keep_far = min(1.0, max(0.95 * room - full * keep_near, 0.0) / rest) if rest else 1.0
    water, grid = meta["water_level"], plan.grid
    bogs = marsh.marsh_effects(plan.timeline)
    zones = marsh.tree_zones(plan.timeline, water, meta["vertical_exaggeration"])[:1]
    relief = replace(grid, z=marsh.relief_attribute(
        grid, water, bogs[0], meta["vertical_exaggeration"])) if bogs else None
    dice, out = random.Random(574), []

    def by_water(x: float, y: float) -> bool:
        for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            i, j = at(x + dx * looks.TREE_SHORE_M, y + dy * looks.TREE_SHORE_M)
            if 0 <= i < w and 0 <= j < h and any(m[j * w + i] >= 13 for m in wet):
                return True
        return False

    for i, j, mean, close in cells:
        mean *= keep_near if close else keep_far
        for _ in range(int(mean) + (dice.random() < mean % 1.0)):
            x, y = x0 + (i + dice.random()) * px, y1 - (j + dice.random()) * py
            size, leafy = dice.uniform(0.6, 1.4), dice.random() < looks.BROADLEAF_SHARE
            z = grid.sample(x, y)
            if z <= water + looks.TREE_LINE_M or by_water(x, y):
                continue
            zone = bool(zones) and marsh.zone_of(
                zones, x, y, {zones[0][4]: relief.sample(x, y)}) is not None
            out.append((x, y, z, size, float(leafy), float(zone), -NEVER, NEVER, -1.0, -1.0))
    return out[:room]


def trees(plan) -> array:
    """A fák, fánként TREE_VALUES szám: x, y, z, méret, lombos-e, a mocsár zónájában áll-e, és két
    [tól, ig] szakasz a térképrétegek óráján (`reteg`), amikor látszik."""
    spec = plan.meta.get("landcover") or {}
    path, city = plan.scene_dir / (spec.get("trees") or "-"), []
    if path.exists():
        for x, y, *times in json.loads(path.read_text())["points"]:
            dice = random.Random(f"{x}:{y}")
            z = plan.grid.sample_bounds(x, y)[0] - 0.3
            if z > plan.meta["water_level"]:
                city.append((x, y, z, dice.uniform(0.6, 1.4),
                             float(dice.random() < looks.CITY_BROADLEAF_SHARE), 0.0, *times))
    return array("f", (v for tree in [*city[:MAX_TREES], *_forest(plan, MAX_TREES - len(city))]
                       for v in tree))


def scene_objects(plan, burn: list[float]) -> tuple[list[Body], list[dict], list[dict], list]:
    """(testek, nyilak, jelek, lángok): minden effekt legalább egy jelet kap. A láng: (x, y, z,
    méret, gyulladás éve, kialvás éve)."""
    tl, grid, n = plan.timeline, plan.grid, max(plan.track)
    flames = [(*flame_point(b), house_flame_size(b), b["burn_from"], b["gone_from"])
              for b in war.scene_flames(tl, grid, plan.meta["water_level"], plan.buildings)
              if "burn_from" in b]
    bodies, arrows, marks = [], [], []
    for e in tl.effects:
        mark = generic_mark(plan, e)
        if e.kind == "structure":
            own, shown = _structure(plan, e, burn, n)
        elif e.kind == "settlers" and e.items:
            own, shown = _settlers(plan, e, n)
        elif war.is_front(tl, e):
            own, arrow = _army(plan, e, n)
            arrows.append(arrow)
            shown = mark["sav"]
        elif e.kind == "marsh":
            own, shown = [], mark["sav"]
            mark["nev"] = "Mocsár lecsapolása"
            mark["jel"] = "test"
        elif e.kind == "fire":
            start, end, y0, y1 = fire_clock_span(tl, e)
            own, shown = [], [[math.ceil(start) - 1, math.ceil(end) - 2]]
            if any(y0 - 1 <= fl[4] <= y1 + 1 for fl in flames):
                mark["jel"] = "test"
        else:
            own, shown = _own_bodies(plan, e, n) or [], mark["sav"]
        if own:
            mark["jel"] = "test"
        mark["sav"] = shown or mark["sav"]
        bodies += own
        marks.append(mark)
    marks += [{"fajta": "blast", "nev": "Robbanás", "x": b["x"], "y": b["y"], "z": b["z"],
               "jel": "test", "sav": [[b["tol"], b["tol"] + b["db"] - 1]]} for b in blasts(plan)]
    trains, train_marks = _trains(plan, n)
    return [*bodies, *trains], arrows, [*marks, *train_marks], flames


# --- a házak ---

PART_WALL, PART_ROOF, PART_SPIRE = 0, 1, 2
HOUSE_VALUES = 16
LANDMARK_WALL_RGB = (0.93, 0.76, 0.40)  # a kiemelt épületek a vázlatban mind meleg sárgák


def _pack(rgb) -> int:
    r, g, b = (min(max(round(c * 255), 0), 255) for c in rgb)
    return r * 65536 + g * 256 + b


def _house_faces(b: dict) -> tuple[list, list]:
    """(falgyűrűk: [(gyűrű, alja, teteje)], lapok: [(rész, pontok)]) egy ültetett scene.json-sorra;
    a tető a Blenderével közös (citylapse.roofs), a templom tornyai a style.church_towers-ből."""
    ring = [tuple(p) for p in b["footprint"]]
    eave, roof = building_roof(b)
    rings, faces = [(ring, b["base_z"], eave)], []
    if isinstance(roof, GableRoof):
        tops, walls = gable_faces(ring, eave, roof)
        faces += [(PART_ROOF, p) for p in tops] + [(PART_WALL, p) for p in walls]
    elif isinstance(roof, HipRoof):
        top = [(x, y, roof.ridge_z) for x, y in roof.ridge]
        low = [(x, y, eave) for x, y in ring]
        for i in range(len(ring)):
            k = (i + 1) % len(ring)
            faces.append((PART_ROOF, [low[i], low[k], top[k], top[i]]))
        faces.append((PART_ROOF, top))
    else:
        faces.append((PART_ROOF, [(x, y, eave) for x, y in ring]))
    faces += [(PART_ROOF if kind == "roof" else PART_WALL, list(pts))
              for pts, kind in hall_roof_faces(b)]
    if is_church(b.get("kind", ""), b.get("name")):
        for t in church_towers(b):
            rings.append((list(t.base), b["base_z"], t.top_z))
            cx = sum(p[0] for p in t.base) / len(t.base)
            cy = sum(p[1] for p in t.base) / len(t.base)
            for p, q in zip(t.base, [*t.base[1:], t.base[0]], strict=True):
                faces.append((PART_SPIRE, [(*p, t.top_z), (*q, t.top_z), (cx, cy, t.spire_z)]))
    return rings, faces


def house_values(b: dict) -> list[float]:
    """A ház HOUSE_VALUES száma a shadernek: a kinövés bemenetei (timeline.building_z) és a színek;
    az évek YEAR_ORIGIN-hoz képest, a hiányzó év NEVER."""
    t = grow_times(b)
    roof, wall, _ = building_style(b["id"], b["year"], b.get("kind", ""))
    lm = b.get("landmark")
    church = is_church(b.get("kind", ""), b.get("name"))
    eave, base, top = growth_eave(b), b["base_z"], growth_top(b)
    flags = (1 if t["wall"] else 0) + (2 if lm else 0) + (4 if lm or church else 0) \
        + (8 if "burn_from" in b else 0)

    def year(value) -> float:
        return value - YEAR_ORIGIN if value is not None and math.isfinite(value) else NEVER

    spire = (lm or {}).get("spire_rgb") or (0.33, 0.36, 0.36)
    grow = t["grow"] or grow_years_for(b["year"])
    return [base, top - base, top if eave is None else eave, flags,
            year(t["year"]), year(t["gone"]), year(t["rebuild"]), grow,
            t["regrow"] or grow, t["sink"] or grow, year(b["wood_until"])
            if "wood_until" in b else -NEVER, 0.0,
            _pack((lm or {}).get("roof") or roof_rgb_of(b) or roof),
            _pack(LANDMARK_WALL_RGB if church or lm else wall), _pack(spire), 0.0]


def houses(plan) -> dict[str, array]:
    """A házak tömörítve: `ertek` (HOUSE_VALUES/ház), `kozep` (x, y), `gyuru` (házanként hány
    falgyűrű), `gyuru_db`, `gyuru_z` (alja, teteje a talphoz), `pont` (2 cm-es egységben a
    középhez), `lap` (házanként hány lap), `lap_db`, `lap_resz`, `lap_pont` (x, y, z)."""
    out = {"ertek": array("f"), "kozep": array("f"), "gyuru": array("H"), "gyuru_db": array("H"),
           "gyuru_z": array("f"), "pont": array("h"), "lap": array("H"), "lap_db": array("H"),
           "lap_resz": array("B"), "lap_pont": array("h")}
    far = []
    spec = plan.meta.get("far")
    if spec and (body := plan.scene_dir / spec["file"]).exists():
        for i, (x, y, z, half, height, year) in enumerate(iter_records(body.read_bytes())):
            far.append({"id": f"far{i}", "year": year, "height": height, "base_z": z, "kind": "far",
                        "footprint": [(x - half, y - half), (x + half, y - half),
                                      (x + half, y + half), (x - half, y + half)]})

    def unit(v: float) -> int:
        return min(max(round(v * 50), -32767), 32767)

    for b in [*plan.buildings, *far]:
        is_far = b["kind"] == "far"
        ring = b["footprint"]
        cx = (min(p[0] for p in ring) + max(p[0] for p in ring)) / 2
        cy = (min(p[1] for p in ring) + max(p[1] for p in ring)) / 2
        base = b["base_z"]
        if is_far:
            top = base + b["height"]
            rings, faces = [(ring, base, top)], [(PART_ROOF, [(*p, top) for p in ring])]
            roof, wall, _ = building_style(b["id"], b["year"], "")
            grow = grow_years_for(b["year"])
            out["ertek"].extend((base, b["height"], top, 1, b["year"] - YEAR_ORIGIN, NEVER, NEVER,
                                 grow, grow, grow, -NEVER, 0.0, _pack(roof), _pack(wall), 0.0, 0.0))
        else:
            rings, faces = _house_faces(b)
            out["ertek"].extend(house_values(b))
        out["kozep"].extend((cx, cy))
        out["gyuru"].append(len(rings))
        for r, low, high in rings:
            out["gyuru_db"].append(len(r))
            out["gyuru_z"].extend((low - base, high - base))
            out["pont"].extend(v for p in r for v in (unit(p[0] - cx), unit(p[1] - cy)))
        out["lap"].append(len(faces))
        for part, pts in faces:
            out["lap_db"].append(len(pts))
            out["lap_resz"].append(part)
            out["lap_pont"].extend(v for p in pts for v in (unit(p[0] - cx), unit(p[1] - cy),
                                                            unit(p[2] - base)))
    return out


# --- a terep és a térképrétegek ---

PAVED_RED = 160  # a kövezett telek (160, 154, 142) a földudvar (166, 154, 116) mellett
RAIL_MAX = 120  # a sínek sötét pixelei az útrétegben (landuse.ROAD_STYLE rail: 96, 90, 84)


def _image(plan, spec: dict, name: str):
    """A réteg képe, vagy None, ha a jelenetben nincs (a néző akkor nélküle rajzol)."""
    file = spec.get(name)
    path = plan.scene_dir / file if file else None
    return decode_png(path.read_bytes()) if path and path.exists() else None


def _interleave(w: int, h: int, *channels) -> bytearray:
    out = bytearray(4 * w * h)
    for i, ch in enumerate(channels):
        if ch is not None:
            if len(ch) != w * h:
                raise ValueError("a térképrétegek mérete eltér")
            out[i::4] = ch
    return out


def _rail_mask(roads) -> bytes:
    return roads.data[0::4].translate(bytes(255 if 0 < v < RAIL_MAX else 0 for v in range(256)))


def map_layers(plan, blocks: Blocks) -> dict:
    """A térképrétegek textúrái: `szin` (felszínszín), `ut` (utak: fedés, kód, sín, víz), `to`
    (mesterséges tavak: fedés, kód), `varos` (belvárosi utcák: fedés, kód, sín), `udvar` (fedés,
    kód, finom kód, kövezet)."""
    spec, out = plan.meta.get("landcover") or {}, {}

    def put(name, w, h, data):
        out[name] = {"w": w, "h": h, "adat": blocks.add(data)}

    if (img := _image(plan, spec, "file")) is not None:
        put("szin", img.width, img.height, img.data)
        n = img.width * img.height
        cover, roads = _image(plan, spec, "streets_cover"), _image(plan, spec, "streets")
        water, streams = _image(plan, spec, "water"), _image(plan, spec, "streams")
        wet = bytes(n) if water is None else water.data[0::4]
        if streams is not None:
            wet = bytes(map(max, wet, streams.data[0::4]))
        if roads is not None:
            src = cover or roads
            put("ut", img.width, img.height, _interleave(
                img.width, img.height, src.data[0::4] if cover else src.data[3::4],
                src.data[3::4], _rail_mask(roads), wet))
        else:
            put("ut", img.width, img.height,
                _interleave(img.width, img.height, None, None, None, wet))
        if (dated := _image(plan, spec, "dated_water")) is not None:
            put("to", dated.width, dated.height,
                _interleave(dated.width, dated.height, dated.data[0::4], dated.data[3::4]))
    if (roads := _image(plan, spec, "city_streets")) is not None:
        cover = _image(plan, spec, "city_streets_cover")
        src = cover or roads
        put("varos", roads.width, roads.height, _interleave(
            roads.width, roads.height, src.data[0::4] if cover else src.data[3::4], src.data[3::4],
            _rail_mask(roads)))
    if (yards := _image(plan, spec, "ground")) is not None:
        fine = _image(plan, spec, "ground_fine")
        paved = yards.data[0::4].translate(bytes(255 if v == PAVED_RED else 0 for v in range(256)))
        drawn = yards.data[3::4].translate(bytes([0] + [255] * 255))
        put("udvar", yards.width, yards.height, _interleave(
            yards.width, yards.height, fine.data[1::4] if fine else drawn,
            fine.data[2::4] if fine else yards.data[3::4], fine.data[0::4] if fine else None,
            paved))
    return out


def terrain(plan, blocks: Blocks) -> dict:
    """A domborzat: magasságok (a túlzással, 2 cm-es lépésben), a mocsár domborzata, a rétegek és a
    városhatár éve cellánként."""
    g, meta = plan.grid, plan.meta
    low = min(g.z)
    step = max((max(g.z) - low) / 65000, 0.02)

    def heights(z) -> str:
        return blocks.add((min(max(round((v - low) / step), 0), 65535) for v in z), "H")

    out = {"x0": g.x0, "y0": g.y0, "step": g.step, "nx": g.nx, "ny": g.ny, "alap": low,
           "lepes": step, "z": heights(g.z), "viz": meta["water_level"],
           "retegek": map_layers(plan, blocks)}
    spec = meta.get("landcover") or {}
    code = layer_code_from_meta(spec)
    out["kod"] = [code.base, code.step, code.offset, code.fade, spec.get("ground_fade", code.fade)]
    out["kiterjedes"] = spec.get("extent")
    out["belso"] = spec.get("ground_extent") or spec.get("extent")
    out["ut_tavol"] = meta.get("street_far") or [NEVER, 2 * NEVER, 1.0]
    if bogs := marsh.marsh_effects(plan.timeline):
        e = bogs[0]
        relief = marsh.relief_attribute(g, meta["water_level"], e, meta["vertical_exaggeration"])
        isl = e.island
        out["mocsar"] = {
            "z": heights(relief), "foltok": marsh.scene_pool_band(meta)[:2],
            "hely": [e.x, e.y, e.radius], "perem": marsh.MARSH_REACH_EDGE_M,
            "sziget": [isl["x"], isl["y"], isl["radius"], marsh.ISLAND_EDGE_M]
            if isinstance(isl, dict) else ([*isl[:3], marsh.ISLAND_EDGE_M] if isl else None)}
    if (edge := meta.get("city_boundary")) and (plan.scene_dir / edge["file"]).exists():
        from .boundary import decode_field

        w, h, cells = decode_field((plan.scene_dir / edge["file"]).read_bytes(),
                                   edge["base_year"], edge["year_span"])
        out["hatar"] = {"w": w, "h": h, "kiterjedes": edge["extent"],
                        "mezo": blocks.add((v for c in cells for v in (c[0] - YEAR_ORIGIN, c[1])),
                                           "f"),
                        "sik": edge["flat_gradient"], "puha": max(edge["dim_soft_m"], 1.0),
                        "kozel": edge.get("dim_near_m") or edge["near_m"],
                        "tol": [edge["from_year"] - YEAR_ORIGIN, max(edge["fade_years"], 1e-3)],
                        "tompit": [edge["dim"], edge["dim_darken"], edge["dim_grey"]]}
    return out


# --- összerakás ---

def _body_json(bodies: list[Body], blocks: Blocks) -> list[dict]:
    out = []
    for b in bodies:
        pos, col = array("f"), array("f")
        for rgb, z0, tri in b.tris:
            for v in tri:
                pos.extend((*v, z0))
                col.extend(rgb)
        pose = b.pose and {"tol": b.pose["tol"], "adat": blocks.add(b.pose["adat"], "f")}
        out.append({"pont": blocks.add(pos, "f"), "szin": blocks.add(col, "f"),
                    "szint": blocks.add(b.level), "mod": b.mode, "poz": pose, "izzik": b.glow,
                    "szurke": blocks.add(b.grey) if b.grey is not None else None})
    return out


def version_json(plan, label: str, blocks: Blocks) -> dict:
    """Egy változat teljes leírása a nézőnek (a nagy tömbök a `blocks`-ban)."""
    tl, lay = plan.timeline, contract.layout(plan.meta.get("format"))
    rows = video_rows(plan)
    light, zoom = video_light(plan, rows)
    burn = burn_clock(plan)
    table = frame_table(plan, burn)
    bodies, arrows, marks, flames = scene_objects(plan, burn)
    bodies += bridges(plan, max(plan.track))
    wide, high = lay.resolution
    lens = plan.meta["camera"]["lens_mm"]
    haze = contract.haze_scale(plan.meta["camera"])
    captions = []
    for c in tl.captions:
        photo = None
        if c.photo:
            path = plan.scene_dir / c.photo["file"]
            photo = {"mod": c.photo.get("mode", "card"), "forras": c.photo.get("credit", ""),
                     "cimke": c.photo.get("label") or contract.PHOTO_TODAY,
                     "kep": blocks.add(path.read_bytes()) if path.exists() else None,
                     "meret": plan_check.core._photo_size(path) or [4, 3]}
        captions.append({"cim": c.title, "alcim": c.subtitle or "", "foto": photo})
    return {
        "cimke": label, "nev": plan.meta["title"], "fps": tl.fps, "kockak": len(rows),
        "sorok": blocks.add((f - 1 for f in rows), "H"), "feny": blocks.add(light, "f"),
        "nagyitas": blocks.add(zoom, "f"), "film_vege": tl.frame_end,
        "fejezetek": chapters(plan, rows), "feliratok": captions,
        "tabla": blocks.add(table["oszlopok"], "f"), "oszlopok": list(COLUMNS),
        "szovegek": {k: blocks.add(v, "H") for k, v in table["szovegek"].items()},
        "szotar": table["szotar"],
        "cimkek": [{"szoveg": lb.text, "teny": lb.fact, "x": lb.x, "y": lb.y,
                    "z": plan.grid.sample(lb.x, lb.y) + lb.base_m} for lb in tl.labels],
        "cimke_sorok": blocks.add((v for row in table["cimkek"] for v in row), "f"),
        "kamera": {"fov": math.degrees(2 * math.atan(
            LENS_SENSOR_MM / 2 / lens * (high / wide if wide >= high else 1.0))),
                   "arany": wide / high},
        "elrendezes": {k: getattr(lay, k, None) for k in (
            "frame_half", "era", "year", "population", "caption", "subtitle", "caption_band",
            "hud_band", "label_size", "photo_anchor", "photo_height", "credit", "prologue_title",
            "prologue_year", "aligns")} | {
                "szegely": photos.PHOTO_BORDER, "teny": [FACT_SCALE, FACT_DROP]},
        "terep": terrain(plan, blocks),
        "hazak": {k: blocks.add(v) if v.typecode == "B" else blocks.add(v, v.typecode)
                  for k, v in houses(plan).items()},
        "testek": _body_json(bodies, blocks),
        "nyilak": [{**a, "db": blocks.add(a["db"], "H"), "xy": blocks.add(a["xy"], "f"),
                    "a": blocks.add(a["a"], "f")} for a in arrows],
        "langok": blocks.add((v for x, y, z, size, a, b in flames
                              for v in (x, y, z, size, a - YEAR_ORIGIN, b - YEAR_ORIGIN)), "f"),
        "fust": blocks.add((v for *head, a, b in smoke(plan)
                            for v in (*head, a - YEAR_ORIGIN, b - YEAR_ORIGIN)), "f"),
        "fak": {"adat": blocks.add(trees(plan), "f"), "db_ertek": TREE_VALUES,
                "uszas": vegetation.TREE_FADE_S},
        "robbanasok": [{**b, "adat": blocks.add(b["adat"], "f")} for b in blasts(plan)],
        "robbanas": {"porok": blast.PUFFS, "kovek": blast.STONES, "ko_m": blast.STONE_M,
                     "db_ertek": BLAST_VALUES},
        "jelek": marks, "ev_alap": YEAR_ORIGIN, "ev_vonal": contract.year_rule_box(lay),
        "para": [contract.HAZE_START_M * haze, contract.HAZE_END_M * haze, contract.HAZE_MAX],
        "fa": [_pack(WOOD_WALL_RGB), _pack(WOOD_ROOF_RGB)],
    }


def _looks() -> dict:
    """A néző árnyalóinak színei és méretei (tools/vazlat.html): a Blenderével közös számok."""
    return {"por": looks.BLAST_DUST_RGB, "ko": looks.BLAST_STONE_RGB,
            "villanas": looks.SKETCH_FLASH_RGB, "gyuru_cso": looks.BLAST_RING_TUBE,
            "gyuru_lapossag": looks.BLAST_RING_FLAT,
            "porges": [blast.stone_spin(k) for k in range(blast.STONES)],
            "viz": looks.WATER_RGB, "nad": marsh.MARSH_REED_RGB, "toka": marsh.MARSH_POOL_RGB,
            "fust": {"szin": looks.SMOKE_RGB, "alfa": looks.SMOKE_ALPHA,
                     "ciklus": looks.SMOKE_CYCLE_FRAMES, "emelkedes": looks.SMOKE_RISE_M,
                     "sodrodas": looks.SMOKE_DRIFT_M}}


def page_data(plans: list, labels: list[str], title: str) -> tuple[dict, dict[str, str]]:
    """(az oldal adata, a nagy tömbök) egy vagy két változatra; kettőnél a közös lejátszó két
    igazításával."""
    blocks = Blocks()
    versions = [version_json(p, label, blocks) for p, label in zip(plans, labels, strict=True)]
    data = {"cim": title, "valtozatok": versions, "fps": versions[0]["fps"],
            "latvany": _looks()}
    if len(versions) == 2:
        a, b = ((v["kockak"], v["fejezetek"]) for v in versions)
        if versions[0]["fps"] != versions[1]["fps"]:
            raise ValueError("a két változat kockasebessége eltér")
        data["igazitas"] = {
            name: [blocks.add(col, "H") for col in align(a, b, data["fps"], by)]
            for name, by in (("ido", False), ("fejezet", True))}
    return data, blocks.data
