"""Blender-jelenet a scene.json-ból. Alapja a Latos Charts-féle 3D timelapse (természetes
színek, pára a távolban, antikva feliratok: korszak, évszám, lakosság, fejezetcímek,
eseményeffektek: tűz, árvíz, sereg); a Civilization VI-ból átvett elemek: állványzatból
kinövő, kontyolt tetős házak, enyhe mélységélesség, kiemelt épületnél sáv és közelítő
kamera. A feliratok külön, átlátszó Overlay-jelenetben renderelődnek, hogy a
mélységélesség ne mossa el őket; a kettőt a scripts/compose.py fűzi össze.

Használat (a projekt gyökeréből):
  blender -b --python-exit-code 1 -P blender/build_scene.py -- data/budapest/scene.json \
      [--out out/budapest] [--scale 50] [--samples 32] [--frames 1,120,300] [--step 1] \
      [--frames-dir DIR] [--no-render]

--frames: csak ezeket a képkockákat rendereli (állóképek: <out>/stills/{world,overlay}/)
--step:   minden N-edik képkocka, az utolsóval együtt (gyors vázlatvideó)
Kimenet: <frames-dir>/world/NNNN.png és <frames-dir>/overlay/NNNN.png (folytonos sorszám,
alap: <out>/frames), valamint <out>/scene.blend.
"""

import argparse
import json
import math
import sys
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "blender"))

from scenekit.boundary import add_city_boundary  # noqa: E402
from scenekit.bridges import build_bridges  # noqa: E402
from scenekit.buildings import (  # noqa: E402
    animate_heritage_fade,
    build_buildings,
    burn_socket_id,
    grow_node_group,
)
from scenekit.camera import animate_night, build_camera, build_lighting  # noqa: E402
from scenekit.common import (  # noqa: E402
    add_cloud_shadow,
    animate_clouds,
    desaturate_world,
    link,
    set_haze_extent,
    set_haze_scale,
)
from scenekit.effects import (  # noqa: E402
    build_burning,
    build_effects,
    build_networks,
    flood_frames,
    own_structure_materials,
)
from scenekit.far import build_far  # noqa: E402
from scenekit.overlay import (  # noqa: E402
    LABEL_LIFT_M,
    build_labels,
    build_overlay_scene,
    build_photos,
)
from scenekit.render import WORLD_SAMPLES, configure_render, render_frames  # noqa: E402
from scenekit.terrain import (  # noqa: E402
    CITY_TREE_CLOCK_NODE,
    CURRENT_YEAR_NODE,
    ROAD_YEAR_NODE,
    add_flood_mud,
    add_marsh,
    build_terrain,
    build_water,
    city_bounds,
    city_tree_node_group,
    fading_tree_materials,
    key_pool_gate,
    load_landcover,
    marsh_lake_image,
    tree_node_group,
)

from citylapse import blender_contract as names  # noqa: E402
from citylapse.camera_plan import frame_aspect  # noqa: E402
from citylapse.flood import WATER_PLANE_DROP_M, mud_keys, peak_offset  # noqa: E402
from citylapse.focus import desaturation_keys, focus_windows, structure_desaturation_keys  # noqa: E402
from citylapse.landuse import YEAR_CODE, layer_clock  # noqa: E402
from citylapse.looks import TREE_MARGIN_M  # noqa: E402
from citylapse.marsh import (  # noqa: E402
    dry_clock_keys,
    island_keys,
    lake_keys,
    marsh_effects,
    marsh_keys,
    marsh_z_attr,
    pattern_gate,
    relief_attribute,
    scene_pool_band,
    tree_alpha_keys,
    tree_zones,
)
from citylapse.photos import missing_photos  # noqa: E402
from citylapse.terrain import HeightGrid, seat_buildings  # noqa: E402
from citylapse.timeline import Timeline  # noqa: E402
from citylapse.vegetation import city_tree_mesh  # noqa: E402
from citylapse.war import scene_burn_clock, scene_flames  # noqa: E402

RUNTIME_PY = Path(__file__).resolve().parent / "runtime.py"
EMBEDDED_SOURCES = {m: REPO / "citylapse" / f"{m}.py" for m in names.EMBEDDED_MODULES}


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="build_scene.py")
    ap.add_argument("scene", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--scale", type=int, default=100, help="felbontás százalékban (1920×1080)")
    ap.add_argument("--samples", type=int, default=WORLD_SAMPLES,
                    help="EEVEE-minták a világképhez (renderidő ↔ zaj)")
    ap.add_argument("--frames", type=str, default="", help="vesszővel elválasztott képkockák")
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--range", type=str, default="",
                    help="csak ez a szakasz, KEZDŐ:ZÁRÓ képkocka (próbarender)")
    ap.add_argument("--frames-dir", type=Path, help="a képkockák helye (alap: <out>/frames)")
    ap.add_argument("--no-render", action="store_true")
    return ap.parse_args(argv)


def reset_scene() -> bpy.types.Scene:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    return bpy.context.scene


def embed_runtime(scenes: list[bpy.types.Scene], timeline_dict: dict) -> None:
    """A runtime.py-t és a szükséges citylapse-modulokat a .blend-be ágyazza, majd
    lefuttatja; a forgatókönyv a jelenetek tulajdonságába kerül. Így a mentett fájl a projekt
    nélkül is frissíti a feliratokat (abszolút útvonal nem kerül bele)."""
    for scene in scenes:
        scene[names.TIMELINE_PROP] = json.dumps(timeline_dict, ensure_ascii=False)
    for module, path in EMBEDDED_SOURCES.items():
        bpy.data.texts.new(f"citylapse_embedded/{module}.py").from_string(path.read_text())
    text = bpy.data.texts.new("citylapse_runtime.py")
    text.from_string(RUNTIME_PY.read_text())
    text.use_module = True
    exec(compile(text.as_string(), text.name, "exec"), {"__name__": text.name})


CLOUD_MATERIALS = {"Grass", "Tree", "Trunk", "Wall", "Roof", "Water"}


def build_trees(terrain, water: float, bounds, lc, water_obj, timeline: Timeline,
                exaggeration: float = 1.0) -> None:
    """Fák két külön objektumon (a terep hálóját használják): a statikus nem függ a víztől,
    így a Geometry Nodes nem szórja újra kockánként; a vízkövető (árvíznél a fahatár a
    vízzel emelkedik) csak az árvíz kockáin látszik – a rejtett objektum nem értékelődik
    ki, ez kockánként kb. 0,5 mp renderidő (tools/profile_render.py)."""
    flood = flood_frames(timeline, range(timeline.frame_start, timeline.frame_end + 1))
    # k9 (#507): a mocsár zónájának fái külön objektumon, a mocsár erejével halványulnak
    # (marsh.tree_zone, tree_alpha_keys; a k8-as záró mocsár 471 pöttye ezek a fák voltak).
    # k10 (#514, Codex k9 P2): minden mocsár zónája, és egy felosztás (marsh.tree_zones,
    # zone_of): a zónán kívüli fák a Trees / TreesFlood, az i. zónáé a TreesMarsh_i /
    # TreesMarshFlood_i – árvízkor a mocsárzóna fái is a vízzel emelkedő változatra cserélődnek
    zones = tree_zones(timeline, water, exaggeration)
    marshes = marsh_effects(timeline)

    def trees(name: str, water_obj=None, pick=None, materials=None):
        obj = link(bpy.data.objects.new(name, terrain.data))
        obj.modifiers.new("Trees", "NODES").node_group = tree_node_group(
            water, bounds, lc, water_obj, name=name, zones=zones, pick=pick, materials=materials)
        return obj

    def zone_name(base: str, i: int) -> str:
        return base if i == 0 else f"{base}_{i}"

    fading = [fading_tree_materials(tree_alpha_keys(timeline, e, water)) for e in marshes]
    dry = [trees("Trees"), *(trees(zone_name("TreesMarsh", i), pick=i, materials=fading[i])
                             for i in range(len(zones)))]
    if not flood:
        return
    wet = [trees("TreesFlood", water_obj),
           *(trees(zone_name("TreesMarshFlood", i), water_obj, pick=i, materials=fading[i])
             for i in range(len(zones)))]
    first, last = flood[0] - 1, flood[-1] + 1
    for frame, in_flood in ((timeline.frame_start, False), (first, True), (last, False)):
        for objs, hidden in ((dry, in_flood), (wet, not in_flood)):
            for obj in objs:
                obj.hide_render = obj.hide_viewport = hidden
                obj.keyframe_insert("hide_render", frame=frame)
                obj.keyframe_insert("hide_viewport", frame=frame)


def build_city_trees(scene_dir: Path, meta: dict, grid: HeightGrid, water: float, water_obj):
    """A várossal változó fák (k20, #189, #191) a trees.json pontjain: egy pontfelhő-háló az
    álló szakaszokkal (a0, b0, a1, b1) és a tartós `id`-val (vegetation.city_tree_mesh: a
    véletlen méret és fajta a törlés után sem cserélődik; a tő a háromszögelt terep alján), rajta
    a city_tree_node_group; az órát (a réteg órája, mint az utcáké) a main kockánként kulcsolja.
    Vissza: az óra Value-csomópontja, vagy None."""
    spec = (meta.get("landcover") or {}).get("trees")
    if not spec or not (scene_dir / spec).exists():
        return None
    points = json.loads((scene_dir / spec).read_text())["points"]
    if not points:
        return None
    verts, attrs = city_tree_mesh(points, grid)
    mesh = bpy.data.meshes.new("CityTrees")
    mesh.from_pydata(verts, [], [])
    for name, values in attrs.items():
        attr = mesh.attributes.new(name, "INT" if name == "id" else "FLOAT", "POINT")
        attr.data.foreach_set("value", values)
    obj = link(bpy.data.objects.new("CityTrees", mesh))
    group = city_tree_node_group(water, water_obj)
    obj.modifiers.new("CityTrees", "NODES").node_group = group
    return group.nodes[CITY_TREE_CLOCK_NODE]


def main() -> None:
    args = parse_args()
    data = json.loads(args.scene.read_text())
    meta = data["meta"]
    if missing := missing_photos(data["timeline"].get("captions", []), args.scene.resolve().parent):
        raise SystemExit("hiányzó fotók (futtasd a prepare_scene.py-t): "
                         + ", ".join(f"{y}: {f}" for y, f in missing))
    out_dir = (args.out or REPO / "out" / meta["name"]).resolve()
    timeline = Timeline.from_dict(data["timeline"])
    water = meta["water_level"]
    k = meta.get("vertical_exaggeration", 1.0)
    grid = HeightGrid.from_dict(data["terrain"]).exaggerated(water, k)
    # lejtőn lábazattal (8. kör); a terepre ültetés lemezcache-ből (#446, citylapse.seat_cache)
    buildings = seat_buildings(data["buildings"], grid, water, k, cache=True)

    scene = reset_scene()
    scene.name = "World"
    set_haze_scale(names.haze_scale(meta.get("camera")))  # Sydney k2: a nagyváros léptéke
    set_haze_extent((grid.x0, grid.y0, grid.x0 + (grid.nx - 1) * grid.step,
                     grid.y0 + (grid.ny - 1) * grid.step))  # a terep széle ne látsszon (k10)
    lay = names.layout(meta.get("format"))  # vízszintes (YouTube) / függőleges (TikTok)
    configure_render(scene, timeline, args.scale, args.samples, lay.resolution,
                     haze_scale=names.haze_scale(meta.get("camera")))
    lc = load_landcover(meta, args.scene.resolve().parent)
    lc_code = lc.code if lc is not None else YEAR_CODE
    terrain = build_terrain(grid, water, lc)
    # vízmaszkkal a vízsík a lapos meder alá kerül (csak az árvíz emeli a part fölé)
    drop = WATER_PLANE_DROP_M if lc and lc.has_water else 0.0
    water_obj = build_water(grid, water - drop)
    build_trees(terrain, water, city_bounds(buildings, TREE_MARGIN_M), lc, water_obj, timeline,
                k)
    tree_clock = build_city_trees(args.scene.resolve().parent, meta, grid, water, water_obj)
    if names.haze_scale(meta.get("camera")) > 1.0:
        # a párás nagyvárosban a fák nem vetnek árnyékot: a 80 km-es látótávolságon a
        # szétszórt kis árnyékaik csempéi is az árnyéktárat terhelték, és a házak árnyéka
        # kockánként kimaradt (bugs/2026-11-09-arnyektar-villogas.md, CAT változat: 0 villogás)
        for obj in bpy.data.objects:
            if obj.name.startswith(("Trees", "CityTrees")):
                obj.visible_shadow = False
    # iszap az árvíz után (issue #35): a terep az árvíz csúcsszintje alatt iszapszínű marad
    if keys := mud_keys(timeline):  # a csúcs ugyanabból az árvízből, mint a kulcsok
        frames = range(round(keys[0][0]), round(keys[-1][0]) + 1)
        peak = peak_offset(timeline, frames, k, drop)
        # ugyanaz az árvíz, mint a mud_keys-é (az első); 0-s sugárral nincs határ (Codex k17 #3)
        flood = next(e for e in timeline.effects if e.kind == "flood")
        add_flood_mud(bpy.data.materials["Grass"], water - drop + peak, keys, above_z=water,
                      lc=lc, reach=(flood.x, flood.y, flood.radius) if flood.radius > 0 else None)
    # Székesfehérvár k2 (#425): a mocsár a vízszint fölött, a lecsapolással süllyedő felső éllel
    for i, e in enumerate(marsh_effects(timeline)):
        isl = e.island  # k5 (#478): a sziget körüli gyűrű
        # k7 (#491): a mocsár éle a feltöltött, simított domborzaton (a part felől terjed);
        # k10 (#514): effektenként saját attribútum (marsh.marsh_z_attr)
        terrain.data.attributes.new(marsh_z_attr(i), "FLOAT", "POINT").data.foreach_set(
            "value", relief_attribute(grid, water, e, k))
        add_marsh(bpy.data.materials["Grass"], marsh_keys(timeline, e, water, k), water_z=water,
                  lc=lc, reach=(e.x, e.y, e.radius) if e.radius > 0 else None,
                  island=(isl["x"], isl["y"], isl["radius"], island_keys(timeline, e, k))
                  if isl else None,
                  # k6 (#484): a házak körüli száraz perem órája
                  dry_keys=dry_clock_keys(timeline, lc_code) if lc and lc.marsh_dry else None,
                  pool_band=scene_pool_band(meta)[:2],  # k6 (#485)
                  relief_attr=marsh_z_attr(i),  # k7 (#491), k10 (#514)
                  lake_keys=lake_keys(timeline, e, water),  # k8 (#503)
                  # k11 (#516): csak a mocsár saját tavai (marsh.marsh_lake_cover)
                  lake_cover=marsh_lake_image(lc, e, f"MarshLakes{i}"))
    focus = focus_windows(buildings, data["timeline"].get("shots", []), timeline)
    obj = build_buildings(buildings, focus)
    animate_heritage_fade(timeline, focus)
    # 8. kör (a tulajdonos: „a frontnyíl és a tankok … feleslegessé teszi a robbanásokat és a
    # füstöt és a tüzeket”): a fronton nincs becsapódás. k19 (#159, a tulajdonos: „nekem hiányzik
    # a tűz a frontnál, jöjjön vissza, csak sűrű füst nélkül”): a nyíl mentén néhány gócban ég
    # ház, füst nélkül (citylapse.war.war_fires: ál-épületek csak a lángokhoz)
    # (a plan_check.check_front_fires ugyanezt méri: war.armies, war.war_fires)
    # Székesfehérvár k2 (#427): a szerkezetek égő darabjain (a bazilika teteje 1327-ben és
    # 1601-ben) is lángok égnek, ugyanazon a tűzórán (citylapse.structures.structure_flames)
    # k25 (#284, Fowler/Google k25 #11): a front romján a front tüze ég (26 m, füst nélkül), a ház
    # saját lángja nem – különben kétszer égne; a romlása (Grow `burnt`) a sajátja marad
    # k8 #501: a lángok listája és órája egy helyen (war.scene_flames, scene_burn_clock), a
    # plan_check címsáv- és front-tűz ellenőrzése ugyanezt méri
    flaming = scene_flames(timeline, grid, water, buildings)
    # a tűz órája egyszer: a lángok, a pusztulás és az ablakfény közös órája (ruins.burn_clock)
    frames = list(range(timeline.frame_start, timeline.last_frame + 1))
    burns = scene_burn_clock(timeline, frames, flaming)
    build_burning(flaming, timeline, burns)
    build_bridges(data.get("bridges", []), grid, water, k, timeline)
    # az évóra a film első évéhez mérve (Codex Sydney k3: float32 pontosság, buildings.py)
    epoch = float(math.floor(timeline.year_at(timeline.frame_start)))
    grow, year_id = grow_node_group(timeline.frame_end, epoch)  # Codex k19 #4: a film vége
    mod = obj.modifiers.new("Grow", "NODES")
    mod.node_group = grow
    # Blender 5.x: a modifier-bemenetek a properties.inputs alatt vannak, nem ID-property-k.
    # Hasonlóan két forrás a kamera is: kulcskockák + CAMERA_PROP (a runtime ebből méretezi
    # a feliratokat); a .blend-ben kézzel átírt kamera mellett a feliratok nem követik.
    # Az évszám itt képkockánként kulcsolt, a feliratoké a TIMELINE_PROP-ból számolódik;
    # mindkettő ugyanabból a Timeline-ból jön. Ha a .blend-ben kézzel átírod az egyiket,
    # a házak és a feliratok elcsúsznak egymástól (vállalt korlát).
    # kétszintű LOD (Sydney k2, #347): a távoli dobozok ugyanazzal a Grow csoporttal és
    # ugyanazokkal a kulcskockákkal nőnek ki
    mods = [mod]
    if (far_meta := meta.get("far")) is not None:
        far_obj = build_far(args.scene.resolve().parent / far_meta["file"],
                            roof_old=far_meta.get("roof_old"), roof_new=far_meta.get("roof_new"))
        if far_obj is not None:
            # a távoli dobozok nem vetnek árnyékot: a több millió lap árnyékcsempéi az EEVEE
            # árnyéktárát a legnagyobb (2048 MB) méretben is kimerítették, és az árnyékok
            # kockánként kimaradtak (bugs/2026-11-09-arnyektar-villogas.md, C változat: 27 → 4)
            far_obj.visible_shadow = False
            far_mod = far_obj.modifiers.new("Grow", "NODES")
            far_mod.node_group = grow
            mods.append(far_mod)
            print(f"[citylapse] FarBuildings: {far_meta['count']} doboz", flush=True)
    year_inputs = [getattr(m.properties.inputs, year_id) for m in mods]
    # a tűz órája az ablakfényhez (k14, #63; ugyanaz, mint a lángoké: ruins.burn_clock)
    for m in mods:
        burn_input = getattr(m.properties.inputs, burn_socket_id(grow))
        for frame, value in zip(frames, burns, strict=True):
            burn_input.value = value
            burn_input.keyframe_insert("value", frame=frame)
    street_year = terrain.active_material.node_tree.nodes.get(CURRENT_YEAR_NODE)
    road_year = terrain.active_material.node_tree.nodes.get(ROAD_YEAR_NODE)  # #64
    for frame in range(timeline.frame_start, timeline.last_frame + 1):  # a prológussal
        for yi in year_inputs:
            yi.value = timeline.year_at(frame) - epoch
            yi.keyframe_insert("value", frame=frame)
        if street_year is not None:  # a lakóutcák ugyanazzal az évvel jelennek meg
            street_year.outputs[0].default_value = layer_clock(timeline, frame, lc_code)
            street_year.outputs[0].keyframe_insert("default_value", frame=frame)
        if tree_clock is not None:  # a városi fák az utcák órájával (k20, #189)
            tree_clock.outputs[0].default_value = layer_clock(timeline, frame, lc_code)
            tree_clock.outputs[0].keyframe_insert("default_value", frame=frame)
        if road_year is not None:  # az útburkolat kora az évszám szerint (k14, #64)
            road_year.outputs[0].default_value = timeline.year_at(frame)
            road_year.outputs[0].keyframe_insert("default_value", frame=frame)

    # a vízszint és az oldalarány: a lassuló érkezések a mért képmozgás szerint (mint a
    # plan_check, camera_plan.plan_tracks)
    track = build_camera(meta["camera"], timeline, data["timeline"].get("shots", []), grid,
                         buildings, water=water, aspect=frame_aspect(meta.get("format")))
    for e in marsh_effects(timeline):  # k8 (#500): a visszapörgetés foltmintája fokozatosan
        key_pool_gate(bpy.data.materials["Grass"],
                      pattern_gate(timeline, e, track, scene_pool_band(meta)[:2]))
    for mat in bpy.data.materials:  # felhőárnyékok a tájon (konkurencia-kritika 4.)
        if mat.name.split(".")[0] in CLOUD_MATERIALS:
            add_cloud_shadow(mat)
    animate_clouds(timeline)
    build_lighting(scene)
    build_effects(timeline, grid, water_obj, k, plane_drop=drop, water_level=water,
                  buildings=buildings)
    build_networks(data.get("networks", []), grid, timeline,
                   data["timeline"].get("shots", []), track=track,
                   lens_mm=meta["camera"]["lens_mm"], aspect=lay.resolution[0] / lay.resolution[1])
    # a városhatár (citylapse/boundary.py; Sydney k4, Szfv k16 #553): a városon kívüli táj
    # tompítása a világ minden anyagán (a felhőárnyék után), és a sárga vonal a terepen – a
    # SceneDesat előtt, hogy a kiemelés szürkítése ezekre is hasson
    if (cb := meta.get("city_boundary")) is not None:
        got = add_city_boundary(terrain.active_material, cb, args.scene.resolve().parent, timeline)
        print(f"[citylapse] városhatár: vonal {got['line']}, tompítás {got['dim']} anyag",
              flush=True)
    # k24 (#251): a `desaturate_rest` kiemelés idején a kép többi része szürkül – a világ
    # anyagai a végén, minden alapszín-módosítás után, az Overlay-jelenet előtt
    shots = data["timeline"].get("shots", [])
    own = {name: structure_desaturation_keys(shots, timeline, i)
           for i in sorted({s["focus_effect"] for s in shots if "focus_effect" in s})
           for name in own_structure_materials(i)}
    desat = desaturate_world(desaturation_keys(shots, timeline), own)
    print(f"[citylapse] SceneDesat: {len(desat)} anyag", flush=True)
    # éjszakai tűz (issue #32): a világ minden anyaga után, hogy a párájuk is sötétüljön
    animate_night(scene, timeline)
    overlay = build_overlay_scene(scene, meta["title"], timeline.eras, lay,
                                  tagline=meta.get("prologue_tagline", ""),
                                  caption_band=meta.get("caption_band", True))
    build_labels(timeline.labels, grid, overlay.camera, overlay, LABEL_LIFT_M, lay)
    build_photos(timeline.captions, args.scene.resolve().parent, overlay.camera, overlay, lay)
    for s in (scene, overlay):  # a feliratok vetítéséhez (runtime)
        s[names.CAMERA_PROP] = scene[names.CAMERA_PROP]
        s[names.CAMERA_LENS_PROP] = meta["camera"]["lens_mm"]
    embed_runtime([scene, overlay], data["timeline"])

    out_dir.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(out_dir / "scene.blend"))
    print(f"[citylapse] mentve: {out_dir / 'scene.blend'}", flush=True)
    if args.no_render:
        return
    scenes = {"world": scene, "overlay": overlay}
    if args.frames:
        render_frames(scenes, [int(s) for s in args.frames.split(",")], out_dir / "stills",
                      name_by_frame=True)
    else:
        frames_dir = (args.frames_dir or out_dir / "frames").resolve()
        # a fő kockák után a nyitó időhámozás (prológus) kockái, folytonos sorszámmal
        # k23 (#234): 1-es lépésközzel utánuk az epilógus saját kockái
        frames = timeline.render_frames(args.step) + timeline.after_film_frames(args.step)
        if args.range:  # próbarender: csak egy rövid szakasz, folytonos sorszámmal
            first, last = (int(v) for v in args.range.split(":"))
            frames = [f for f in frames if first <= f <= last]
        render_frames(scenes, frames, frames_dir, name_by_frame=False)


if __name__ == "__main__":
    main()
