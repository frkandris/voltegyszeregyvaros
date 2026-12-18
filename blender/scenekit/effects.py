"""Eseményeffektek: égő házak lánggal és lágy füsttel, sereg, árvíz."""


import math

import bpy

from citylapse import blender_contract as names
from citylapse import fleet, structures
from citylapse.blast import scene_blasts
from citylapse.camera import CameraKey
from citylapse.embankment import (
    BEAM_HEIGHT_M,
    BEAM_WIDTH_M,
    DYKE_BASE_M,
    DYKE_CREST_M,
    DYKE_HEIGHT_M,
    DYKE_PIECE_M,
    DYKE_RISE_SHARE,
    dug_pieces,
    dyke_pieces,
    sections,
    smooth01,
    split_sections,
    staged,
    strip_mesh,
    trapezoid,
    wall_phases,
    wall_profile,
    wall_spine,
)
from citylapse.flood import flood_frames, plane_alpha, plane_hidden, water_offset
from citylapse.focus import ring_keys
from citylapse.geo import centroid, densify, point_along
from citylapse.landuse import YARD_RGB
from citylapse.looks import (
    BLOCK_COLORS,
    DYKE_CREST_RGB,
    DYKE_TOWN_RGB,
    DYKE_WATER_RGB,
    MOBILE_WALL_M,
    MOBILE_WALL_RGB,
    ROUTE_DRAW,
    ROUTE_LIFT_M,
    ROUTE_STEP_M,
    ROUTE_WIDTH_M,
    SMOKE_ALPHA,
    SMOKE_CYCLE_FRAMES,
    SMOKE_DRIFT_M,
    SMOKE_RGB,
    SMOKE_RISE_M,
    SMOKE_SHARE,
    STONE_TOP_RGB,
    STRUCTURE_RGB,
    TANK_RGBS,
    TILE_RGB,
)
from citylapse.monument import COLORS as MONUMENT_COLORS
from citylapse.monument import MONUMENT_SCALE, plague_cross, rise_keys
from citylapse.rail import (
    STATION_ROOF_SHARE,
    STATION_SIZE_M,
    line_length,
    station_pose,
    train_coaches,
    train_distance,
    train_frames,
    train_hide_frame,
    train_length,
    train_line,
    train_vehicles,
)
from citylapse.roman import (
    CASTRUM_GROUND_M,
    CASTRUM_GROUND_UNTIL,
    GROUND_FADE_YEARS,
    GROUND_LIFT_M,
    RUIN_LEVEL,
    SETTLEMENT_END,
    VILLAGE_END,
    VILLAGE_LANE_LIFT_M,
    VILLAGE_LANE_RGB,
    VILLAGE_YARD_RGB,
    VILLAGE_YARD_SOFT_M,
    YARD_PATCH_M,
    Block,
    blob,
    castrum,
    castrum_decay_frames,
    castrum_ground_since,
    castrum_prologue_level,
    castrum_prologue_roof,
    gable_profile,
    ground_level,
    ground_prologue_alpha,
    lane_ribbon,
    piece_order,
    roof_share,
    ruin_alpha,
    ruin_fade_window,
    ruin_prologue_alpha,
    village_houses,
    village_lanes_of,
    village_level,
    village_roof,
    village_ruin_window,
    village_yard_alpha,
    village_yard_window,
    yard_lifts,
)
from citylapse.settlers import (
    CAMPFIRE_FLAME_M,
    CAMPFIRE_PUFFS,
    camp_level,
    campfire,
    campfire_base,
    campfire_frames,
    campfire_phase,
    flame_flicker,
    shape_keys,
    smoke_puffs,
)
from citylapse.siege import troops_of
from citylapse.style import srgb_to_linear
from citylapse.subject_frame import FLAME_DEPTH, FLAME_WIDTH, flame_point, house_flame_size
from citylapse.terrain import HeightGrid
from citylapse.timeline import (  # FLAME_TAIL, SMOKE_TAIL: a hajnal is ebből (Codex k16 #1)
    FLAME_TAIL,
    SMOKE_TAIL,
    Effect,
    Timeline,
    route_ghost_keys,
)
from citylapse.war import (
    ARROW_DRAW,
    ARROW_FADE_FRAMES,
    ARROW_RGB,
    ARROW_SEGMENTS,
    TANK_COUNT,
    TANK_FADE_IN,
    TANK_PARTS,
    arrow_shape,
    arrow_window,
    arrow_z,
    column_frames,
    has_tanks,
    is_front,
    tank_appear_frame,
    tank_parts,
    tank_pose,
    tank_z,
)

from .blast import build_blast
from .common import (
    ARMY_RGB,
    FLAME_RGB,
    NodeBuilder,
    link,
    make_linear,
    material,
    new_socket,
)
from .models import model_part
from .overlay import LABEL_LIFT_M, LABEL_SIZE_M, outlined_text
from .troops import build_troops


def primitive(op, parent, mat, **kwargs) -> bpy.types.Object:
    op(**kwargs)
    obj = bpy.context.active_object
    obj.data.materials.append(mat)
    obj.parent = parent
    return obj


def effect_root(i: int, e: Effect, grid: HeightGrid) -> bpy.types.Object:
    root = link(bpy.data.objects.new(names.effect(i), None))
    root.location = (e.x, e.y, grid.sample(e.x, e.y))
    return root


MOVES_KEY = "citylapse_moves"  # objektum-tulajdonság: a sereg gyökere (mozog)
# k14 (#53, a tulajdonos: „a füst sokat eltakar, lehetne kevésbé markáns”): 7 / 0,3 / 0,42 volt
SMOKE_PER_HOUSE = 5  # ennyi füstpamacs száll egy füstölő ház fölött
FLAME_TONGUES = 3  # lángnyelv (kúp) házanként, eltolva és külön lobogva
FLAME_GLOW = 2.6  # a lángok emissziója: izzik, a pára és a DoF mellett is kiválik


def soft_smoke_material() -> bpy.types.Material:
    """Lágy szélű, áttetsző füst (Latos): a pamacs széle felé elfogy (Layer Weight
    „Facing”), így nem kemény gömb, hanem felhőszerű folt."""
    if (mat := bpy.data.materials.get("SoftSmoke")) is not None:
        return mat
    mat = material("SoftSmoke", SMOKE_RGB, roughness=1.0)
    mat.surface_render_method = "DITHERED"  # a BLENDED-et a DoF-elmosás rosszul kezeli
    nt = mat.node_tree
    nb = NodeBuilder(nt)
    facing = nt.nodes.new("ShaderNodeLayerWeight")
    facing.inputs["Blend"].default_value = 0.5
    core = nb.math("POWER", nb.math("SUBTRACT", 1.0, facing.outputs["Facing"]), 2.0)
    nb.set(nt.nodes["Principled BSDF"].inputs["Alpha"], nb.math("MULTIPLY", core, SMOKE_ALPHA))
    return mat


def build_burning(buildings: list[dict], timeline: Timeline,
                  clock: list[float]) -> bpy.types.Object | None:
    """Égő házak (Latos, „The Siege of Buda”): minden kigyulladó ház fölött izzó, lobogó
    lánggömb a gyulladástól az eltűnéséig, és fölötte felszálló, széllel sodródó, oszló
    füstpamacsok. Pontfelhő a házak tetején (burn_from, gone, size attribútummal) és egy
    Geometry Nodes-csoport; az égés évét a „Year” bemenet adja (képkockánként kulcsolva),
    a lobogást és a füst emelkedését a jelenet órája."""
    burning = [b for b in buildings if "burn_from" in b]
    if not burning:
        return None
    pts, burn_from, gone, size, share, tongues = [], [], [], [], [], []
    for b in burning:
        # a talppont és a méret közös a plan_checkkel (subject_frame, k7 #494)
        pts.append(flame_point(b))
        burn_from.append(float(b["burn_from"]))
        gone.append(float(b["gone_from"]))
        # a front tüze (citylapse.war.war_fires) nagyobb, hogy messziről is látsszon, és füst
        # nélkül ég (k19, #159: smoke_share 0); a házak lángja a méretükhöz igazodik
        size.append(house_flame_size(b))
        share.append(b.get("smoke_share", SMOKE_SHARE))
        # a front tüze gócenként több lángnyelvvel ég (k19-2, #159: apró sárga folt volt)
        tongues.append(float(b.get("tongues", FLAME_TONGUES)))
    mesh = bpy.data.meshes.new("BurningHouses")
    mesh.from_pydata(pts, [], [])
    seed = [float(b["id"] % 1_000_003) for b in burning]  # stabil házazonosító a véletlenhez
    for name, values in (("burn_from", burn_from), ("gone", gone), ("size", size),
                         ("seed", seed), ("smoke_share", share), ("tongues", tongues)):
        mesh.attributes.new(name, "FLOAT", "POINT").data.foreach_set("value", values)
    obj = link(bpy.data.objects.new("BurningHouses", mesh))
    group, year_id = burning_node_group()
    mod = obj.modifiers.new("Burning", "NODES")
    mod.node_group = group
    year_input = getattr(mod.properties.inputs, year_id)
    # k14 (#59): a tűz órája a kockákkal halad, nem az álló évszámmal (citylapse.ruins.burn_clock)
    frames = range(timeline.frame_start, timeline.last_frame + 1)  # `clock` ezekre (build_scene)
    for frame, value in zip(frames, clock, strict=True):
        year_input.value = value
        year_input.keyframe_insert("value", frame=frame)
    return obj


def burning_node_group():
    g = bpy.data.node_groups.new("Burning", "GeometryNodeTree")
    new_socket(g, "Geometry", "INPUT", "NodeSocketGeometry")
    year_sock = new_socket(g, "Year", "INPUT", "NodeSocketFloat")
    new_socket(g, "Geometry", "OUTPUT", "NodeSocketGeometry")
    nb = NodeBuilder(g)
    gin, gout = nb.new("NodeGroupInput"), nb.new("NodeGroupOutput")
    year = gin.outputs["Year"]
    burn_from, gone, size = nb.attr("burn_from"), nb.attr("gone"), nb.attr("size")
    span = nb.math("MAXIMUM", nb.math("SUBTRACT", gone, burn_from), 1e-4)
    elapsed = nb.math("DIVIDE", nb.math("SUBTRACT", year, burn_from), span)  # 0..1 az égés
    # gyors felfutás (kritika-ej3 P1-1: 0,15-tel a láng ~4 s-mal a hang és a cím után ért
    # csúcsra, mert a dwell alatt kevés év telik)
    # a láng a ház összedőlése után még a romon ég, lassan hal el (5. kör, a tulajdonos:
    # „egy pillanat alatt lett vége a tűznek”)
    flame = nb.math("MINIMUM", nb.math("DIVIDE", elapsed, 0.03, clamp=True),
                    nb.math("DIVIDE", nb.math("SUBTRACT", 1.0 + FLAME_TAIL, elapsed),
                            FLAME_TAIL, clamp=True))
    smoke = nb.math("MINIMUM", nb.math("DIVIDE", elapsed, 0.05, clamp=True),
                    nb.math("DIVIDE", nb.math("SUBTRACT", 1.0 + SMOKE_TAIL, elapsed),
                            SMOKE_TAIL, clamp=True))
    frame = nb.new("GeometryNodeInputSceneTime").outputs["Frame"]
    # a véletlen a ház stabil `seed`-jéből: a pontok sorszáma változik, ahogy házak
    # kigyulladnak és kialszanak, és attól a lángok ugrálnának
    seed = nb.attr("seed")
    rnd = nb.new("FunctionNodeRandomValue", Min=0.0, Max=6.283, ID=seed)
    phase = rnd.outputs["Value"] if "Value" in rnd.outputs else rnd.outputs[1]
    # lángok: házanként néhány izzó lángnyelv (kúp), külön fázisban lobog és nyúlik
    flames_pts = nb.new("GeometryNodeDeleteGeometry", Geometry=gin.outputs["Geometry"],
                        Selection=nb.compare("LESS_THAN", flame, 0.01))
    flames_pts.domain = "POINT"
    # a nyelvek száma pontonként (`tongues`: a házaké FLAME_TONGUES, a front tüzéé több)
    tongues = nb.new("GeometryNodeDuplicateElements", Geometry=flames_pts.outputs["Geometry"],
                     Amount=nb.attr("tongues"))
    tongues.domain = "POINT"
    t = tongues.outputs["Duplicate Index"]
    tphase = nb.math("ADD", phase, nb.math("MULTIPLY", t, 2.1))
    flicker = nb.math("ADD", 0.75, nb.math("MULTIPLY", 0.35, nb.math(
        "SINE", nb.math("ADD", nb.math("MULTIPLY", frame, 0.9), tphase), 0.0)))
    spread = nb.math("MULTIPLY", size, 0.35)
    toff = nb.new("ShaderNodeCombineXYZ",
                  X=nb.math("MULTIPLY", spread, nb.math("COSINE", tphase, 0.0)),
                  Y=nb.math("MULTIPLY", spread, nb.math("SINE", tphase, 0.0)))
    placed = nb.new("GeometryNodeSetPosition", Geometry=tongues.outputs["Geometry"],
                    Offset=toff.outputs[0])
    cone = nb.new("GeometryNodeMeshCone", Vertices=7, **{"Radius Top": 0.0,
                                                          "Radius Bottom": 1.0, "Depth": 2.0})
    lit = nb.new("GeometryNodeSetMaterial", Geometry=cone.outputs["Mesh"],
                 Material=bpy.data.materials.get("Flame") or material(
                     "Flame", FLAME_RGB, emission=FLAME_RGB, strength=FLAME_GLOW))
    width = nb.math("MULTIPLY", nb.math("MULTIPLY", size, flame), FLAME_WIDTH)
    fvec = nb.new("ShaderNodeCombineXYZ", X=width, Y=width,
                  Z=nb.math("MULTIPLY", nb.math("MULTIPLY", width, FLAME_DEPTH), flicker))
    flames = nb.new("GeometryNodeInstanceOnPoints", Points=placed.outputs["Geometry"],
                    Instance=lit.outputs["Geometry"], Scale=fvec.outputs[0])

    # füst: házanként SMOKE_PER_HOUSE pamacs, eltolt fázissal emelkedik, tágul, sodródik
    pick = nb.new("FunctionNodeRandomValue", Min=0.0, Max=1.0, Seed=7, ID=seed)
    picked = pick.outputs["Value"] if "Value" in pick.outputs else pick.outputs[1]
    no_smoke = nb.new("FunctionNodeBooleanMath")
    no_smoke.operation = "OR"
    nb.set(no_smoke.inputs[0], nb.compare("LESS_THAN", smoke, 0.01))
    nb.set(no_smoke.inputs[1], nb.compare("GREATER_THAN", picked, nb.attr("smoke_share")))
    smoke_src = nb.new("GeometryNodeDeleteGeometry", Geometry=gin.outputs["Geometry"],
                       Selection=no_smoke.outputs[0])
    smoke_src.domain = "POINT"
    dup = nb.new("GeometryNodeDuplicateElements", Geometry=smoke_src.outputs["Geometry"],
                 Amount=SMOKE_PER_HOUSE)
    dup.domain = "POINT"
    k = nb.math("DIVIDE", dup.outputs["Duplicate Index"], float(SMOKE_PER_HOUSE))
    u = nb.math("FRACT", nb.math("ADD", nb.math("ADD", k, nb.math("DIVIDE", phase, 6.283)),
                                 nb.math("DIVIDE", frame, float(SMOKE_CYCLE_FRAMES))), 0.0)
    offset = nb.new("ShaderNodeCombineXYZ", X=nb.math("MULTIPLY", u, SMOKE_DRIFT_M),
                    Y=nb.math("MULTIPLY", u, SMOKE_DRIFT_M * 0.4),
                    Z=nb.math("MULTIPLY", u, SMOKE_RISE_M))
    moved = nb.new("GeometryNodeSetPosition", Geometry=dup.outputs["Geometry"],
                   Offset=offset.outputs[0])
    fade = nb.math("SUBTRACT", 1.0, nb.math("DIVIDE", nb.math("SUBTRACT", u, 0.65), 0.35,
                                            clamp=True))
    sscale = nb.math("MULTIPLY", nb.math("MULTIPLY", size, nb.math(
        "ADD", 0.7, nb.math("MULTIPLY", u, 3.4))), nb.math("MULTIPLY", fade, smoke))
    puff = nb.new("GeometryNodeMeshIcoSphere", Radius=1.0, Subdivisions=2)
    soft = nb.new("GeometryNodeSetMaterial", Geometry=puff.outputs["Mesh"],
                  Material=soft_smoke_material())
    puffs = nb.new("GeometryNodeInstanceOnPoints", Points=moved.outputs["Geometry"],
                   Instance=soft.outputs["Geometry"], Scale=sscale)

    join = nb.new("GeometryNodeJoinGeometry")
    nb.set(join.inputs[0], puffs.outputs["Instances"])
    nb.set(join.inputs[0], flames.outputs["Instances"])
    nb.set(gout.inputs["Geometry"], join.outputs[0])
    return g, year_sock.identifier


def build_army(i: int, e: Effect, grid: HeightGrid) -> bpy.types.Object:
    """Menetelő egységjelek (sötétvörös tömbök zászlóval) alakzatban."""
    root = effect_root(i, e, grid)
    body = bpy.data.materials.get("Army") or material("Army", ARMY_RGB, roughness=0.6)
    for row in range(3):
        for col in range(4):
            x, y = (col - 1.5) * 18, (row - 1) * 14
            primitive(bpy.ops.mesh.primitive_cube_add, root, body, size=1,
                       location=(x, y, 3), scale=(10, 6, 6))
            primitive(bpy.ops.mesh.primitive_cylinder_add, root, body, vertices=4,
                       radius=0.6, depth=14, location=(x + 4, y, 10))
    return root


ARMY_LABEL_AT = 0.35  # a sereg felirata a nyíl hosszának ennyiedénél


def build_effects(timeline: Timeline, grid: HeightGrid, water: bpy.types.Object,
                  exaggeration: float, plane_drop: float = 0.0,
                  water_level: float = 0.0, buildings: list[dict] | None = None) -> None:
    """Az effektek képkockánként kulcsolva: tűz és sereg az erősségükkel méreteződik (a
    sereg közben a kiindulópontból a helyszínre vonul); árvíznél a vízszint emelkedik."""
    frames = range(timeline.frame_start, timeline.frame_end + 1)
    roots = []
    for i, e in enumerate(timeline.effects):
        # a nyíllal együtt a menetelő egységjelek érthetetlenek voltak (a tulajdonos, 4. kör:
        # „nem értettük, mi jön a nyíl alatt”): nyíllal csak a nyíl és a felirata marad
        if e.kind == "army" and e.from_x is None:
            army = build_army(i, e, grid)
            army[MOVES_KEY] = True  # ez vonul a kiindulópontból a helyszínre
            roots.append((e, army))
        if e.label:
            mat = bpy.data.materials.get("EffectLabel") or material(
                "EffectLabel", (1, 1, 1), emission=(1, 1, 1), haze=False)
            # a seregé a nyíl hátsó harmadánál: a célpontnál a templomfeliratokkal ütközött
            lx, ly = (e.x, e.y) if e.from_x is None else (
                e.from_x + ARMY_LABEL_AT * (e.x - e.from_x),
                e.from_y + ARMY_LABEL_AT * (e.y - e.from_y))
            txt = outlined_text(names.effect(i) + "Label", e.label, LABEL_SIZE_M * 0.8,
                                mat=mat, align="CENTER",
                                location=(lx, ly, grid.sample(lx, ly) + LABEL_LIFT_M))
            txt.constraints.new("COPY_ROTATION").target = bpy.context.scene.camera
            roots.append((e, txt))
    # Csak az aktív ablakban kulcsolunk (±1 kocka), a láthatóságot csak a váltásoknál:
    # a több ezer kockás idővonalon a kockánkénti kulcsolás nagyon lassú lenne.
    for e, obj in roots:
        active = [f for f in frames if timeline.effect_intensity(e, f) > 0]
        parts = (obj, *obj.children_recursive)
        starts_visible = bool(active) and active[0] == timeline.frame_start
        keyframe_visibility(parts, timeline.frame_start, hidden=not starts_visible)
        if not active:
            continue
        keyframe_visibility(parts, active[0], hidden=False)
        keyframe_visibility(parts, active[-1] + 1, hidden=True)
        for f in range(active[0] - 1, active[-1] + 2):
            k = timeline.effect_intensity(e, f)
            obj.scale = (max(k, 1e-3), max(k, 1e-3), max(k, 1e-3))
            obj.keyframe_insert("scale", frame=f)
            if e.kind == "army" and e.from_x is not None and obj.get(MOVES_KEY):
                t = e.progress(timeline.year_at(f))
                x = e.from_x + (e.x - e.from_x) * t
                y = e.from_y + (e.y - e.from_y) * t
                obj.location = (x, y, grid.sample(x, y))
                obj.keyframe_insert("location", frame=f)
    for i, e in enumerate(timeline.effects):
        if e.kind == "wall" and e.paths:
            dyke = next((d for d in timeline.effects if d.kind == "dyke" and d.paths), None)
            build_wall(i, e, grid, timeline, exaggeration, dyke)
        if e.kind == "dyke" and e.paths:
            wall = next((w for w in timeline.effects if w.kind == "wall"), None)
            build_dyke(i, e, grid, timeline, exaggeration, wall)
        if is_front(timeline, e):  # war.armies: a build_scene tüze és a plan_check is ezt
            build_front_arrow(i, e, grid, timeline)
            if troops_of(e):  # Szfv k16 (#549): a kora újkori sereg (citylapse.siege)
                build_troops(i, e, grid, timeline, buildings or [], water_level, exaggeration)
        if e.kind == "route" and e.paths:
            build_route(i, e, grid, timeline)
        if e.kind == "monument":
            build_monument(i, e, grid, timeline)
        # 7. kör: az előtörténet (csak ha az idővonal ilyen korán kezdődik)
        if e.kind == "castrum" and e.paths and e.year >= timeline.keys[0][1]:
            build_castrum(i, e, grid, timeline, exaggeration, water_level)
        if e.kind == "village" and e.year >= timeline.keys[0][1]:
            build_village(i, e, grid, timeline, exaggeration, water_level)
        if e.kind == "settlers" and e.items:
            build_settlers(i, e, grid, timeline, exaggeration)
        if e.kind == "fleet" and e.paths and e.legs:
            build_fleet(i, e, grid, timeline, water_level)
        if e.kind == "structure" and e.shape:
            build_structure(i, e, grid, timeline, water_level)
    for b in scene_blasts(timeline):  # Szfv k17 (#570): robbanás tűz nélkül
        build_blast(b, grid, timeline)
    flooded = flood_frames(timeline, frames)
    if plane_hidden(timeline, plane_drop, frames):
        # k11 (#516): árvíz nélkül a meder alatti vízsík csak z-fightinggal látszana (a távoli
        # képeken csíkosan, kockánként; plan_check „a víz nem villog kockánként”). Szfv k12 (#521,
        # kritika-szekesfehervar-k11 P1-1): csak a kamera elől rejtett – a k11-es `hide_render`
        # mellett a földre vetett árnyékok 1:23,8–1:45 között halványak és szemcsések lettek (a
        # 2300-as kocka kék árnyékpixele 3107 → 1421); a jelölt próbán a renderben hagyott síkkal
        # a k10-é pixelre (probe p12w, p12v). tests/test_repo_rules.py: a víz nem vehető ki a
        # renderből
        water.visible_camera = False
    if flooded and plane_drop > 0:
        # a medret és a parti sávot átlépő sík fokozatosan látszik (9. kör: egy kockán ugrott;
        # citylapse.flood.water_alpha); DITHERED: a BLENDED-et a DoF-elmosás rosszul kezeli
        water.data.materials[0].surface_render_method = "DITHERED"
    for f in flooded:
        offset = water_offset(timeline, f, exaggeration, plane_drop)
        water.location.z = offset
        water.keyframe_insert("location", frame=f)
        if plane_drop > 0:  # a visszahúzódó víz el is halványul (k14, #60: lépcsős partvonal)
            fade_keys(water.data.materials[0],
                      ((f, plane_alpha(timeline, f, exaggeration, plane_drop)),))


def fade_out(mat: bpy.types.Material, start: int, end: int) -> None:
    """Az anyag átlátszósága `start` és `end` kocka között 1 → 0 (ditherelt alfa)."""
    fade_keys(mat, ((start, 1.0), (end, 0.0)))


def fade_keys(mat: bpy.types.Material, keys):
    """Az anyag átlátszóságának kulcsai: (kocka, alfa) párok (6. kör: semmi ne ugorjon be). A
    puha szélű földfoltnál (`_ground_patch`) a „Fade” értékcsomópontot kulcsolja; a kulcsolt
    socketet adja vissza."""
    fade = mat.node_tree.nodes.get("Fade")
    alpha = fade.outputs[0] if fade is not None else \
        mat.node_tree.nodes["Principled BSDF"].inputs["Alpha"]
    for frame, value in keys:
        alpha.default_value = value
        alpha.keyframe_insert("default_value", frame=round(frame))
    return alpha


def build_front_arrow(i: int, e, grid: HeightGrid, timeline: Timeline) -> None:
    """A front érthetővé tétele (a tulajdonos: „front jelenet érthetetlen”; kutatás: a
    hadmozdulat kirajzolódó nyíl, a kamera közben áll): a kiindulóponttól a célpontig
    szakaszonként kirajzolódó vörös nyíl, az effekt végén eltűnik."""
    polys = arrow_shape(e)  # a plan_check is ebből (war.arrow_shape, arrow_z)
    # a háborús szürkítés alatt se legyen lazacszínű (kritika-k6 P2-14): erősebb önfény
    mat = material(f"ArrowMat{i}", ARROW_RGB, emission=ARROW_RGB, strength=1.4, haze=False)
    start, end = arrow_window(e, timeline)
    draw = ARROW_DRAW * (end - start)
    shaft, head = polys[:-1], polys[-1]
    # 6. kör (a tulajdonos: „a nyíl hegye és teste még mindig nem érnek össze”): a terepet
    # követő szár és a fej töve más magasságban járt, perspektívában elváltak. Most a teljes
    # nyíl egy vízszintes síkban lebeg a pálya legmagasabb pontja fölött (térképszerű)
    z_flat = arrow_z(e, grid)
    fade_out(mat, round(end) - ARROW_FADE_FRAMES, round(end))
    for k, poly in enumerate(shaft):
        mesh = bpy.data.meshes.new(f"FrontArrow{i}_{k}")
        mesh.from_pydata([(x, y, z_flat) for x, y in poly], [],
                         [tuple(range(len(poly)))])
        mesh.materials.append(mat)
        obj = link(bpy.data.objects.new(mesh.name, mesh))
        obj.visible_shadow = False
        show = round(start + draw * k / len(shaft))  # a szár a fej töve alá is ér
        for frame, hidden in ((timeline.frame_start, True), (show, False), (round(end), True)):
            keyframe_visibility([obj], frame, hidden=hidden)
    # a fej a kirajzolás elejétől látszik, és maga után húzza a szárat (kritika-k4 P1-3:
    # „ma csak sáv látszik”): a hegye a szár épp kirajzolt végén halad
    bx, by = (head[0][0] + head[2][0]) / 2, (head[0][1] + head[2][1]) / 2  # a fej töve
    mesh = bpy.data.meshes.new(f"FrontArrow{i}_head")
    mesh.from_pydata([(x - bx, y - by, 0.0) for x, y in head], [], [(0, 1, 2)])
    mesh.materials.append(mat)
    tip = link(bpy.data.objects.new(mesh.name, mesh))
    tip.visible_shadow = False
    sx, sy = e.from_x, e.from_y
    for k in range(ARROW_SEGMENTS + 1):
        u = k / ARROW_SEGMENTS
        x, y = sx + (bx - sx) * u, sy + (by - sy) * u
        tip.location = (x, y, z_flat + 0.5)
        tip.keyframe_insert("location", frame=round(start + draw * u))
    for frame, hidden in ((timeline.frame_start, True), (round(start), False), (round(end), True)):
        keyframe_visibility([tip], frame, hidden=hidden)
    if has_tanks(e):  # k3 (#437): a harckocsi előtti korok seregénél nincs tank (war.has_tanks)
        build_tanks(i, e, grid, timeline)


def tank_materials(name: str, fade) -> list[bpy.types.Material]:
    """A tank részeinek anyagai (TANK_PARTS sorrendben) közös be- és kiúszással (`fade`: kocka,
    alfa párok). Pára nélkül (mint a nyíl): a messzi tank se olvadjon az ég színébe."""
    mats = []
    for part in TANK_PARTS:
        mat = material(f"{name}_{part}", TANK_RGBS[part], roughness=0.9 if part == "outline"
                       else 0.6, haze=False)
        fade_keys(mat, fade)
        mat.surface_render_method = "BLENDED"
        mats.append(mat)
    return mats


def tank_mesh(name: str, mats: list[bpy.types.Material]) -> bpy.types.Mesh:
    """A tank hálója (citylapse.war.tank_parts: körvonal-lap, test, torony, löveg), részenként a
    saját anyagával."""
    verts, faces, index = [], [], []
    for k, (_part, v, f) in enumerate(tank_parts()):
        base = len(verts)
        verts += v
        faces += [tuple(base + i for i in face) for face in f]
        index += [k] * len(f)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    for mat in mats:
        mesh.materials.append(mat)
    mesh.polygons.foreach_set("material_index", index)
    mesh.update()
    return mesh


def build_tanks(i: int, e: Effect, grid: HeightGrid, timeline: Timeline) -> None:
    """A nyíl mellett haladó harckocsik (5. kör, a tulajdonos: „nem látom, tankok voltak vagy
    emberek”). k19 (#160, a tulajdonos: „fura, hogy ennyire picik a tankok … mozognak egy
    darabig, aztán megállnak”): 40 m-es térképjel, és az oszlop a nyíl kiemelésének végéig halad,
    lassulva áll meg a fej töve mögött. k19-2 (a helyi állókép: a nyíl sávjában lebegő szürke
    téglalapok „ablakok egy piros csíkon”): saját, felismerhető alak (ferde orrú test, torony,
    előre néző löveg, sötét körvonal; war.tank_parts) a nyíl két oldalán; k23 (#233) a tetők
    fölötti síkon (war.tank_z), hogy a házak ne szúrják át. A pálya kockánként a
    citylapse.war.tank_pose-ból (a plan_check ugyanezt méri)."""
    start, _draw, rest, end = column_frames(e, timeline)
    first, last = math.ceil(start), math.ceil(rest)
    for t in range(TANK_COUNT):
        if (arrive := tank_appear_frame(e, timeline, t)) is None:
            continue
        appear = round(arrive)
        # a kép közepén nem „pattan” elő, hanem beúszik (9. kör, tervteszt: hirtelen
        # megjelenés), a végén a nyíllal együtt kiúszik
        mats = tank_materials(f"TankMat{i}_{t}", ((appear, 0.0), (appear + TANK_FADE_IN, 1.0),
                                                  (round(end) - ARROW_FADE_FRAMES, 1.0),
                                                  (round(end), 0.0)))
        obj = link(bpy.data.objects.new(f"Tank{i}_{t}", tank_mesh(f"Tank{i}_{t}", mats)))
        # kockánként kulcsolva (a Bezier-görbe a sűrű kulcsok közt nem lassít be); a megállás
        # után az utolsó kulcs tart. Az irány a nyíl tengelye (állandó)
        for f in range(first, last + 1):
            pose = tank_pose(e, timeline, t, f)
            obj.location = (pose.x, pose.y, tank_z(grid, pose, e))
            obj.rotation_euler = (0.0, 0.0, pose.rot_z)
            obj.keyframe_insert("location", frame=f)
            obj.keyframe_insert("rotation_euler", frame=f)
        for frame, hidden in ((timeline.frame_start, True), (appear, False),
                              (min(round(end), timeline.frame_end + 1), True)):
            keyframe_visibility([obj], frame, hidden=hidden)


ROUTE_RGB = names.HIGHLIGHT_RGB  # a kiemelt út (11-es, régi országút); issue #17


def build_route(i: int, e: Effect, grid: HeightGrid, timeline: Timeline) -> None:
    """A kiemelt út (kritika-k4 P1-2: „a 11-es út nem látszik”): az effekt idejének
    ROUTE_DRAW részéig darabonként, a hosszával arányosan kirajzolódó borostyán sáv, az
    effekt végén eltűnik. A vonalak hosszuk szerint egymás után rajzolódnak."""
    mat = material(f"RouteMat{i}", ROUTE_RGB, emission=ROUTE_RGB, strength=0.6, haze=False)
    start, end = timeline.effect_frames(e)
    pieces = []  # (kezdet métere, négyszög)
    done = 0.0
    for path in e.paths:
        pts = densify([tuple(p) for p in path], ROUTE_STEP_M)
        for (ax, ay), (bx, by) in zip(pts, pts[1:], strict=False):
            n = math.hypot(bx - ax, by - ay)
            if n == 0:
                continue
            nx, ny = -(by - ay) / n * ROUTE_WIDTH_M / 2, (bx - ax) / n * ROUTE_WIDTH_M / 2
            pieces.append((done, [(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny),
                                  (ax - nx, ay - ny)]))
            done += n
    total = max(done, 1.0)
    cap = next((c for c in timeline.captions if c.year == e.year), None)
    if cap is not None:  # 6. kör: a fejezettel együtt halványul el, ne a kamera elmenése után
        end = min(end, timeline.caption_window(cap)[1])
    draw = ROUTE_DRAW * (end - start)
    fade_out(mat, round(end) - ARROW_FADE_FRAMES, round(end))
    # szellemterv (issue #17): a teljes nyomvonal halványan, a kirajzolás előtt beúszva
    ghost_mat = material(f"RouteGhostMat{i}", ROUTE_RGB, emission=ROUTE_RGB, strength=0.3,
                         haze=False)
    ghost_mat.surface_render_method = "DITHERED"
    ghost_keys = route_ghost_keys(start=start, end=end, fps=timeline.fps,
                                  first=timeline.frame_start)
    fade_keys(ghost_mat, ghost_keys)
    ghost_mesh = bpy.data.meshes.new(f"RouteGhost{i}")
    verts, faces = [], []
    for _at, quad in pieces:
        faces.append(tuple(range(len(verts), len(verts) + 4)))
        verts += [(x, y, grid.sample(x, y) + ROUTE_LIFT_M * 0.5) for x, y in quad]
    ghost_mesh.from_pydata(verts, [], faces)
    ghost_mesh.materials.append(ghost_mat)
    ghost = link(bpy.data.objects.new(ghost_mesh.name, ghost_mesh))
    ghost.visible_shadow = False
    for frame, hidden in ((timeline.frame_start, True), (ghost_keys[0][0], False),
                          (min(round(end), timeline.frame_end + 1), True)):
        keyframe_visibility([ghost], round(frame), hidden=hidden)
    for k, (at, quad) in enumerate(pieces):
        mesh = bpy.data.meshes.new(f"Route{i}_{k}")
        mesh.from_pydata([(x, y, grid.sample(x, y) + ROUTE_LIFT_M) for x, y in quad], [],
                         [(0, 1, 2, 3)])
        mesh.materials.append(mat)
        obj = link(bpy.data.objects.new(mesh.name, mesh))
        obj.visible_shadow = False
        show = round(start + draw * at / total)
        gone = min(round(end), timeline.frame_end + 1)  # a prológusban már ne látsszon
        for frame, hidden in ((timeline.frame_start, True), (show, False), (gone, True)):
            keyframe_visibility([obj], frame, hidden=hidden)




def build_monument(i: int, e: Effect, grid: HeightGrid, timeline: Timeline) -> None:
    """A Fő téri pestiskereszt (8. kör: citylapse.monument, docs/kutatas-k8-pestiskereszt.md)
    a valódi helyén: kerítés, lépcső, posztamens volutákkal, ikonos pillér, korona, aranyozott
    kereszt; az effekt első harmadában (monument.RISE_SHARE) alulról kinő – utána, szünettel jön
    a fotó –, és a film végéig áll; a prológusban az évszám szerint (rise_level)."""
    parts = plague_cross()
    kinds = list(dict.fromkeys(kind for kind, _ in parts))
    verts, faces, mats = [], [], []
    for kind, polys in parts:
        for poly in polys:
            faces.append(tuple(range(len(verts), len(verts) + len(poly))))
            verts += [tuple(v * MONUMENT_SCALE for v in p) for p in poly]
            mats.append(kinds.index(kind))
    mesh = bpy.data.meshes.new(f"Monument{i}")
    mesh.from_pydata(verts, [], faces)
    for kind in kinds:
        rgb = srgb_to_linear(tuple(c / 255 for c in MONUMENT_COLORS[kind]))
        mesh.materials.append(material(f"Monument{i}_{kind}", rgb,
                                       roughness=0.35 if kind == "gold" else 0.7))
    mesh.polygons.foreach_set("material_index", mats)
    mesh.update()
    root = link(bpy.data.objects.new(f"Monument{i}", mesh))
    ground = grid.sample(e.x, e.y)
    # a prológus (visszatekerés) kockáin az évszám szerint (monument.rise_keys, 2026-11-02: a
    # nyitó visszatekerésben 1763 előtt is kint maradt)
    shown = None
    for frame, level, visible in rise_keys(timeline, e):
        root.location, root.scale = (e.x, e.y, ground), (1.0, 1.0, max(level, 0.01))
        root.keyframe_insert("scale", frame=frame)
        root.keyframe_insert("location", frame=frame)
        if visible != shown:
            keyframe_visibility([root], max(frame, timeline.frame_start), hidden=not visible)
            shown = visible


STRUCTURE_KEYS = 8  # ennyi kulcs a `rise` darab növekedésére (az év → kocka nem lineáris)


def build_structure(i: int, e: Effect, grid: HeightGrid, timeline: Timeline,
                    water_level: float) -> None:
    """Sydney k2 (#351): a különleges szerkezet darabjai (citylapse.structures.pieces): az
    `appear` darab az építési ablaka végén jelenik meg, a `rise` darab alulról nő; a nyitó
    visszatekerésben (prológus) az építés kezdete előtt eltűnik."""
    first, start_year = timeline.frame_start, timeline.keys[0][1]
    for n, piece in enumerate(structures.pieces(e, grid.sample, water_level)):
        mat_name = f"Structure_{piece.material}"
        mat = bpy.data.materials.get(mat_name) or material(
            mat_name, STRUCTURE_RGB[piece.material], roughness=0.6)
        z0 = min(v[2] for v in piece.verts)
        mesh = bpy.data.meshes.new(f"Structure{i}_{n}")
        mesh.from_pydata([(x, y, z - z0) for x, y, z in piece.verts], [], piece.faces)
        mesh.materials.append(mat)
        obj = link(bpy.data.objects.new(f"Structure{i}_{n}", mesh))
        obj.location = (0.0, 0.0, z0)
        a, b = piece.grow
        show = a if piece.mode == "rise" else b
        if show > start_year:
            keyframe_visibility([obj], first, hidden=True)
            keyframe_visibility([obj], round(timeline.frame_at(show)), hidden=False)
        if piece.mode == "rise" and b > start_year:
            for k in range(STRUCTURE_KEYS + 1):
                year = a + (b - a) * k / STRUCTURE_KEYS
                if year < start_year:
                    continue
                obj.scale = (1.0, 1.0, max(structures.grown(piece, year), 1e-3))
                obj.keyframe_insert("scale", frame=round(timeline.frame_at(year)))
        if piece.mode == "rise" and b > start_year:  # Codex k2 #5: a visszatekerésben is fogy
            for k in range(STRUCTURE_KEYS + 1):
                year = a + (b - a) * k / STRUCTURE_KEYS
                if year >= start_year and (f := timeline.prologue_gone_frame(year)) is not None:
                    obj.scale = (1.0, 1.0, max(structures.grown(piece, year), 1e-3))
                    obj.keyframe_insert("scale", frame=f)
        if (gone := timeline.prologue_gone_frame(show)) is not None:
            keyframe_visibility([obj], gone, hidden=True)
        # Sydney k4 (1:10,4 villanás): az `appear` darab a láthatóság kockájától
        # structures.APPEAR_GROW_S alatt nő ki (a tető a falon), nem egy kocka alatt
        for f, level in structures.appear_keys(piece, timeline):
            obj.scale = (1.0, 1.0, level)
            obj.keyframe_insert("scale", frame=f)
        # #426, #427: a kész darab későbbi sorsa (leég és újra kinő, romlik, eltűnik) – a szint a
        # film és a visszatekerés kockáin (structures.later_keys); a lapos darab rejtett
        hidden = None
        for f, level in structures.later_keys_after_appear(piece, timeline):
            obj.scale = (1.0, 1.0, max(level, 1e-3))
            obj.keyframe_insert("scale", frame=f)
            if (low := level < structures.HIDDEN_LEVEL) != hidden:
                if hidden is not None or low:
                    keyframe_visibility([obj], f, hidden=low)
                hidden = low
        # Székesfehérvár k2 review P1: a kulcsok közt lineárisan, ahogy a later_keys számol (a
        # Bezier a lépcső előtti és utáni kulcs közt is ívelne)
        make_linear(obj, "scale")


def own_structure_materials(i: int) -> list[str]:
    """Szfv k17 (#565): az `i`-edik szerkezet a közös `Structure_…` anyagok saját másolatát kapja,
    hogy a kiemelése alatt külön színes maradhasson; visszaadja a másolatok nevét."""
    own: dict[str, bpy.types.Material] = {}
    for obj in bpy.data.objects:
        if not obj.name.startswith(f"Structure{i}_"):
            continue
        for slot in obj.material_slots:
            shared = slot.material
            if shared.name not in own:
                own[shared.name] = shared.copy()
                own[shared.name].name = f"Structure{i}{shared.name.removeprefix('Structure')}"
            slot.material = own[shared.name]
    return [m.name for m in own.values()]


def keyframe_visibility(parts, frame: int, *, hidden: bool) -> None:
    for part in parts:
        part.hide_render = part.hide_viewport = hidden
        part.keyframe_insert("hide_render", frame=frame)
        part.keyframe_insert("hide_viewport", frame=frame)



NETWORK_LIFT_M = 0.9  # a szerelvény a talaj fölött (a sín az útréteg része)


def build_networks(networks: list[dict], grid: HeightGrid, timeline: Timeline,
                   shots: list[dict], *, track: list[CameraKey], lens_mm: float,
                   aspect: float) -> None:
    """A hálózat (pl. a HÉV) átadása: a szerelvény a fejezet célpontjába (a végállomásra) fut be,
    ott áll az állomásépület. A sín az útréteg része (landuse.ROAD_STYLE); a k24 óta nincs külön
    izzó kiemelése (#250, a tulajdonos: „a hévnél a sárga kiemelés nem kell (most nem is egyezik
    meg a sínnel)” – a szalag egyetlen vágányt követett, a raszter az összeset rajzolja)."""
    for i, net in enumerate(networks):
        if not net["lines"]:
            continue
        line = train_line(net, shots)
        # a szerelvény a fejezet (`years`) végéig a végállomáson áll, és csak akkor tűnik el,
        # amikor már nincs a képen (k18, #117)
        after = min(round(timeline.frame_at(net["year"] + net["years"])), timeline.frame_end)
        end = line[-1]
        until = train_hide_frame((*end, grid.sample(*end)), track, after, lens_mm=lens_mm,
                                 aspect=aspect)
        build_train(i, line, grid, timeline, train_frames(timeline, net["year"]), until=until,
                    coaches=train_coaches(net))
        if net.get("station", True):  # Szfv k16 (#544): a valódi állomásépület az adatban van
            build_station(i, line, grid, timeline, net["year"])


STATION_RISE_FRAMES = 36  # ennyi kocka alatt nő ki a földből
STATION_WALL_RGB, STATION_ROOF_RGB = (0.93, 0.84, 0.62), (0.55, 0.28, 0.20)


def build_station(i: int, line, grid: HeightGrid, timeline: Timeline, year: float) -> None:
    """Végállomás-épület a vonal végén, a pálya mellett (kritika-ej1 P1-1: a szerelvény
    üres réten állt meg); az átadás évétől végig áll, nyeregtetővel."""
    w, length, h = STATION_SIZE_M
    (x, y), heading = station_pose(line)  # = a címke helye (citylapse.rail, issue #23)
    ground = grid.sample(x, y)
    parts = []
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    body = bpy.context.active_object
    body.name, body.scale = f"Station{i}", (w, length, h)
    body.location = (x, y, ground + h / 2)
    body.data.materials.append(material(f"StationWall{i}", STATION_WALL_RGB, roughness=0.8))
    parts.append(body)
    roof_mesh = bpy.data.meshes.new(f"StationRoof{i}")
    hw, hl, rh = w / 2 + 1.0, length / 2 + 1.0, h * STATION_ROOF_SHARE
    roof_mesh.from_pydata([(-hw, -hl, 0), (hw, -hl, 0), (hw, hl, 0), (-hw, hl, 0),
                           (0, -hl, rh), (0, hl, rh)], [],
                          [(0, 1, 4), (3, 5, 2), (0, 4, 5, 3), (1, 2, 5, 4)])
    roof_mesh.materials.append(material(f"StationRoofMat{i}", STATION_ROOF_RGB, roughness=0.7))
    roof = link(bpy.data.objects.new(f"StationRoof{i}", roof_mesh))
    roof.location = (x, y, ground + h)
    parts.append(roof)
    for obj in parts:
        obj.rotation_euler = (0.0, 0.0, -math.radians(heading))
    # a földből nő ki, mint a házak (a tulajdonos: „nem nőtt ki, hanem csak megjelent”)
    done = max(round(timeline.frame_at(year)), timeline.frame_start + 2)  # Codex k5: begin < done
    begin = max(done - STATION_RISE_FRAMES, timeline.frame_start + 1)
    for obj in parts:
        final_z = obj.location.z
        for frame, z in ((begin, final_z - h * 1.5), (done, final_z)):
            obj.location.z = z
            obj.keyframe_insert("location", frame=frame)
    keyframe_visibility(parts, timeline.frame_start, hidden=True)
    keyframe_visibility(parts, begin, hidden=False)
    # a nyitó időhámozásban (prológus, visszafelé az időben) az átadás éve előtt eltűnik
    if (gone := timeline.prologue_gone_frame(year)) is not None:
        keyframe_visibility(parts, gone, hidden=True)


def _build_car(i: int, c: int) -> list[bpy.types.Object]:
    """Egy jármű a saját tengelyében (hossza az Y mentén, az eleje +Y): kész modell (9. kör, a
    tulajdonos: „nincs blenderhez egy csomó kész modell”): a mozdony a Quaternius gőzmozdonya, a
    kocsik a régies személykocsija (assets/models, CC0; a hosszuk a rail.train_vehicles-é)."""
    root = link(bpy.data.objects.new(f"Train{i}_{c}", None))
    return [root, model_part(root, f"Train{i}_{c}_body", "hev_loco" if c == 0 else "hev_coach")]


def build_train(i: int, line, grid: HeightGrid, timeline: Timeline, frames: range, *,
                until: int, coaches: int) -> None:
    """Szerelvény (mozdony + kocsik) fut végig a vonalon (`frames`), a pálya irányában, és a
    végállomáson áll, amíg a kiemelés tart (`until`). A kocsik a mozdony mögött, a pálya
    mentén követik egymást (a kanyarban is a sínen maradnak)."""
    length = train_length({"coaches": coaches})
    for c, (_car, middle) in enumerate(train_vehicles(coaches)):
        parts = _build_car(i, c)
        train = parts[0]
        back = length - middle  # a jármű közepe a vonat végétől
        for frame in frames:  # lágy indulás és fékezés a végállomás előtt (citylapse.rail)
            (x, y), heading = point_along(list(line),
                                          train_distance(line, frames, frame, length) + back)
            train.location = (x, y, grid.sample(x, y) + NETWORK_LIFT_M)
            train.rotation_euler = (0.0, 0.0, -math.radians(heading))
            train.keyframe_insert("location", frame=frame)
            train.keyframe_insert("rotation_euler", frame=frame)
        # csak a kiemelés ideje alatt látszik (a szülő rejtését a render nem örökíti)
        for frame, hidden in ((timeline.frame_start, True), (frames[0], False),
                              (max(until, frames[-1]), True)):
            keyframe_visibility(parts, frame, hidden=hidden)


# a töltés (kutatas-k7 2.3): korona 7,5 m (kavicsos sétány), talp ~20 m, a víz felé burkolt,
# a város felé füves rézsű; a magasság a korzó fölött 1–2 m, a víz felől 4–6 m (a parti
# lejtőn ezt a terephez igazított talppontok adják)
# a fejgerenda és a korzó a töltés koronájának színében (k14, #50, a tulajdonos: „mobilgát közepén
# a távolodásnál megint van egy rés” – a 4 m-es szürke gerenda messziről résnek látszott)
BEAM_RGB = DYKE_CREST_RGB
SHAPE_HIDE = 0.02  # ez alatt az alakkulcs-érték alatt a darab rejtett (a terep alatt van)


def _strip_object(name: str, secs, profile, grid: HeightGrid, exaggeration: float,
                  colors: dict[str, tuple], tags: dict[str, str] | None = None,
                  flat=None) -> bpy.types.Object:
    """Egy töltés- vagy faldarab: a kész alak és a terep alá süllyesztett alak alakkulcsként
    (citylapse.embankment.strip_mesh); a lapszín a fajtája szerint (korona, oldalak, vég). A
    `tags` (lapfajta → custom property neve) fajtái saját anyagot kapnak ezzel a jelöléssel
    (Fowler k14: a tetőanyagot ne a színéből és a sorrendből kelljen kitalálni)."""
    tags = tags or {}
    sm = strip_mesh(secs, profile, grid.sample_bounds, scale_z=exaggeration)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(sm.down, [], sm.faces)
    key = {kind: (rgb, tags.get(kind)) for kind, rgb in colors.items()}
    order = list(dict.fromkeys(key.values()))
    for k, (rgb, tag) in enumerate(order):
        mat = material(f"{name}Mat{k}", rgb, roughness=0.9)
        if tag:
            mat[tag] = True
        mesh.materials.append(mat)
    mesh.polygons.foreach_set("material_index", [order.index(key[k]) for k in sm.kinds])
    mesh.update()
    obj = link(bpy.data.objects.new(name, mesh))
    obj.shape_key_add(name="lent")
    up = obj.shape_key_add(name="fent", from_mix=False)
    for v, co in zip(up.data, sm.up, strict=True):
        v.co = co
    if flat is not None:  # k23 (Codex k23 #2): a „rom” kulcs a gerincet az ereszre lapítja
        fm = strip_mesh(secs, flat, grid.sample_bounds, scale_z=exaggeration)
        rom = obj.shape_key_add(name="rom", from_mix=False)
        for v, d, u, f in zip(rom.data, sm.down, sm.up, fm.up, strict=True):
            v.co = tuple(a + (c - b) for a, b, c in zip(d, u, f, strict=True))
    return obj


def _animate_shape(obj, keys: list[tuple[float, float]], timeline: Timeline) -> None:
    """Az alakkulcs („fent”) értéke a (képkocka, érték) kulcsokon, lineárisan (a Bézier-
    túllövés a terep fölé dobná a lent alakot); a darab csak SHAPE_HIDE fölött látszik."""
    block = obj.data.shape_keys.key_blocks["fent"]
    for frame, value in keys:
        block.value = value
        block.keyframe_insert("value", frame=round(frame))
    make_linear(obj.data.shape_keys, 'key_blocks["fent"].value')
    shown = keys[0][1] > SHAPE_HIDE  # a film elején már álló (pl. a római tábor)
    keyframe_visibility([obj], timeline.frame_start, hidden=not shown)
    for (f0, v0), (f1, v1) in zip(keys, keys[1:], strict=False):
        if not shown and v1 > SHAPE_HIDE:  # a kinövés kezdetén jelenik meg
            frame = round(f0 + (f1 - f0) * max(SHAPE_HIDE - v0, 0.0) / max(v1 - v0, 1e-6))
            keyframe_visibility([obj], max(frame, timeline.frame_start + 1), hidden=False)
            shown = True
        elif shown and v1 <= SHAPE_HIDE < v0:  # a bontás végén eltűnik
            keyframe_visibility([obj], round(f1), hidden=True)
            shown = False


def _hide_in_prologue_before(objs, timeline: Timeline, year: float) -> None:
    """A nyitó időhámozásban (a prológus kockái, az év visszafelé fut) az építés éve előtt
    eltűnik (Codex k7 #1: a mai töltés a római évekig a képen maradt)."""
    if (gone := timeline.prologue_gone_frame(year)) is not None:
        keyframe_visibility(objs, gone, hidden=True)


def _eased_keys(start: float, end: float, v0: float, v1: float, steps: int = 6):
    """Lágy (smoothstep) átmenet lineáris kulcsokkal közelítve."""
    return [(start + (end - start) * k / steps, v0 + (v1 - v0) * smooth01(k / steps))
            for k in range(steps + 1)]


def build_dyke(i: int, e, grid: HeightGrid, timeline: Timeline, exaggeration: float,
               wall) -> None:
    """A Duna-korzó földtöltése (kutatas-k7 2.: az 1930-as évek, a Bükkös-torkolattól
    észak felé kb. 810 m): a part vonalán, trapéz keresztmetszettel, darabonként, egyik
    végétől a másikig nő ki a terepből. A mobilgát-fejezetben (`wall`) a mobilgát vonala
    menti darabokat a munkagépek a haladásukkal együtt visszasüllyesztik, a többi marad."""
    line = e.paths[0]
    profile = trapezoid(DYKE_HEIGHT_M, DYKE_BASE_M, DYKE_CREST_M)
    # a nyomvonal délről északra halad: a pozitív oldal (balra) a város, a negatív a Duna
    colors = {"crest": DYKE_CREST_RGB, "neg": DYKE_WATER_RGB, "pos": DYKE_TOWN_RGB,
              "cap": DYKE_TOWN_RGB}
    pieces = dyke_pieces(line)
    start, end = timeline.effect_frames(e)
    end = start + DYKE_RISE_SHARE * (end - start)
    dig = []
    if wall is not None and wall.paths:
        wall_line = wall.paths[0]
        d0, d1 = wall_phases(*timeline.effect_frames(wall))["dig"]
        dig = dug_pieces(pieces, wall_line)
    for k, piece in enumerate(pieces):
        obj = _strip_object(f"Dyke{i}_{k}", piece, profile, grid, exaggeration, colors)
        a, b = staged(k, len(pieces), start, end)
        keys = [(timeline.frame_start, 0.0), *_eased_keys(a, b, 0.0, 1.0)]
        if k in dig:  # a mobilgát vonalán egyik végétől a másikig bontják (munkagépek nélkül, #120)
            j = dig.index(k)
            ga, gb = staged(j, len(dig), d0, d1)
            keys += _eased_keys(ga, gb, 1.0, 0.0)
        _animate_shape(obj, keys, timeline)
        _hide_in_prologue_before([obj], timeline, e.year)


PAST_KEY_STEP = 2  # a prológus kockáin ennyiként kulcsolva (az évszám ott visszafelé fut)


ROOF_PROP = "citylapse_tile_roof"  # a tetős korona anyaga (_key_ruin_roof; a régi név marad)
# a tetős (koronájukon tetőszínű) hasábok – Fowler/Google k23 #12: a fajta dönt, nem a szín
ROOFED_KINDS = frozenset({"tower", "principia", "barrack", "house", "church", "belfry"})


def _blocks(name: str, blocks, grid: HeightGrid, exaggeration: float):
    for k, b in enumerate(blocks):
        side, top = BLOCK_COLORS[b.kind]
        colors = {"crest": top, "neg": side, "pos": side, "cap": side}
        # k23 (#230): a falu házain és templomán nyeregtető (roman.gable_profile)
        profile = (gable_profile(b.width, b.height, b.ridge) if b.ridge
                   else wall_profile(b.height, b.width))
        roofed = b.kind in ROOFED_KINDS
        flat = gable_profile(b.width, b.height, b.height) if b.ridge else None
        yield k, b, _strip_object(f"{name}_{k}", sections(b.line), profile, grid, exaggeration,
                                  colors, tags={"crest": ROOF_PROP} if roofed else None,
                                  flat=flat)


def _past_keys(timeline: Timeline, level, film_keys) -> list[tuple[float, float]]:
    """A film kulcsai (`film_keys`), utánuk a prológus kockái az évszám szerinti állapottal
    (`level(év)`): a nyitás és a zárás (a prológus kockái) is az évnek megfelelő képet mutatja."""
    return [*film_keys, *((f, level(timeline.year_at(f)))
                          for f in timeline.prologue_render_frames()[::PAST_KEY_STEP])]


GROUND_RGB = tuple(c / 255 for c in YARD_RGB)  # a városi udvarok döngölt földje (sRGB)
GROUND_RINGS = 16  # a folt a terepet követi: ennyi koncentrikus gyűrű …
GROUND_EDGE_STEPS = 4  # … és a széle szakaszonként ennyi pontból (a lejtőn ne vágjon bele a terep)


GROUND_DRY_M = 1.0  # a folt széle a víz fölött ennyivel (kritika-k9 P2-6: a Dunába lógott)
GROUND_SOFT = 0.3  # a folt szélének ekkora része halványul el kifelé (kritika-k9 P2-6: kemény szél)


def _ground_patch(name: str, outline, center, grid: HeightGrid, lift: float = GROUND_LIFT_M,
                  rgb=GROUND_RGB, soft: float = GROUND_SOFT):
    """Szabálytalan szélű földfolt a terepen (a terepet követő gyűrűkkel), puhán elhalványuló
    széllel (az „edge” attribútum: belül 1, a szélén 0; a sugár `soft` részén) és kulcsolható
    átlátszósággal; `rgb`: a föld színe (sRGB 0..1)."""
    rim = [(ax + (bx - ax) * t / GROUND_EDGE_STEPS, ay + (by - ay) * t / GROUND_EDGE_STEPS)
           for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1], strict=True)
           for t in range(GROUND_EDGE_STEPS)]
    cx, cy = center
    verts, faces, edge = [], [], []
    for r in range(1, GROUND_RINGS + 1):
        k = r / GROUND_RINGS
        for x, y in rim:
            px, py = cx + (x - cx) * k, cy + (y - cy) * k
            verts.append((px, py, grid.sample(px, py) + lift))
            edge.append(min((1.0 - k) / soft, 1.0))
    verts.append((cx, cy, grid.sample(cx, cy) + lift))
    edge.append(1.0)
    n, mid = len(rim), len(verts) - 1
    faces += [(mid, j, (j + 1) % n) for j in range(n)]
    for r in range(GROUND_RINGS - 1):
        a, b = r * n, (r + 1) * n
        faces += [(a + j, a + (j + 1) % n, b + (j + 1) % n, b + j) for j in range(n)]
    return _soft_patch(name, verts, faces, edge, rgb)


def _soft_patch(name: str, verts, faces, edge, rgb):
    """Földfolt a kész (terepre tett) hálóból: az „edge” csúcsattribútum (1 belül, 0 a szélén)
    és a kulcsolható „Fade” szorzata az átlátszóság (_ground_patch, k24: a falu földútja is)."""
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    attr = mesh.attributes.new("edge", "FLOAT", "POINT")
    attr.data.foreach_set("value", edge)
    mat = material(f"{name}Mat", srgb_to_linear(rgb), roughness=1.0)
    mat.surface_render_method = "BLENDED"
    nt = mat.node_tree
    edge_attr = nt.nodes.new("ShaderNodeAttribute")  # Fowler k21 #13: nem a `soft` paraméter
    edge_attr.attribute_name = "edge"
    fade = nt.nodes.new("ShaderNodeValue")
    fade.name = "Fade"
    fade.outputs[0].default_value = 1.0
    mul = nt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    nt.links.new(edge_attr.outputs["Fac"], mul.inputs[0])
    nt.links.new(fade.outputs[0], mul.inputs[1])
    nt.links.new(mul.outputs[0], nt.nodes["Principled BSDF"].inputs["Alpha"])
    mesh.materials.append(mat)
    obj = link(bpy.data.objects.new(name, mesh))
    obj.visible_shadow = False
    return obj, mat


def build_village_lanes(name: str, lanes, grid: HeightGrid, timeline: Timeline,
                        rise: tuple[float, float], founded: float, decline: float) -> None:
    """A falu földútjai (k24, #246, a tulajdonos: „tudsz egy pici falut rögtönözni itt, úttal,
    térrel?”): a főutca a templom előtti orsós térrel és a dűlőút egy puha szélű földsávként
    (citylapse.roman.lane_ribbon) a terep fölött VILLAGE_LANE_LIFT_M-rel (mint az udvarfoltok,
    grid.sample) – a tábor földje fölött, az udvarfoltok alatt. A templommal (`rise`) úszik be,
    és az utolsó ház (a templom) összeomlásával halványul el; a prológusban az év szerint
    (village_yard_alpha, u = 0)."""
    verts, faces, edge = [], [], []
    for lane in lanes:
        v, f, ed = lane_ribbon(lane)
        base = len(verts)
        verts += [(x, y, grid.sample(x, y) + VILLAGE_LANE_LIFT_M) for x, y in v]
        faces += [tuple(base + i for i in q) for q in f]
        edge += ed
    if not faces:
        return
    _obj, mat = _soft_patch(name, verts, faces, edge, VILLAGE_LANE_RGB)
    gone, gone_end = village_yard_window(0.0, decline)

    def level(year: float) -> float:
        return village_yard_alpha(year, 0.0, founded, decline)
    film = [(timeline.frame_start, 0.0), *_eased_keys(*rise, 0.0, 1.0),
            *_eased_keys(timeline.frame_at(gone), timeline.frame_at(gone_end), 1.0, 0.0)]
    _linear_fade(mat, _past_keys(timeline, level, film))


def _linear_fade(mat, keys) -> None:
    socket = fade_keys(mat, keys)
    make_linear(mat.node_tree, socket.path_from_id("default_value"))


def build_settlement_ground(name: str, center, radius: float, since: float,
                            grid: HeightGrid, timeline: Timeline, water_level: float,
                            until: float = SETTLEMENT_END, before_film: bool = False) -> None:
    """A lakott hely földtalaja (8. kör, a tulajdonos: „ahol már voltak korábban, ott nem mező
    van, hanem … normál föld alap”): szabálytalan szélű folt a terepen, évszám szerint be- és
    kiúszva – a prológusban kockaszám szerint (citylapse.roman.ground_prologue_alpha).
    `before_film`: a film előtt már megvan (a kész tábor, k18 #121), a visszatekerés végén is."""
    outline = blob(center, radius, name.rstrip("0123456789"),  # = plan_check (index nélkül)
                   ok=lambda x, y: grid.sample(x, y) > water_level + GROUND_DRY_M)
    _obj, mat = _ground_patch(name, outline, center, grid)
    out = [timeline.frame_at(until - GROUND_FADE_YEARS), timeline.frame_at(until)]
    film = [(f, ground_level(timeline.year_at(f), since, until)) for f in sorted(set(
        [timeline.frame_start, timeline.frame_at(since),
         timeline.frame_at(since + GROUND_FADE_YEARS), *out]))]
    # a prológusban kockaszám szerint (roman.ground_prologue_alpha; k15 render: az év szerint a
    # 100 → 130-as éveken 2–3 kocka alatt úszott be)
    past = [(f, ground_prologue_alpha(f, timeline, since, until, before_film=before_film))
            for f in timeline.prologue_render_frames()[::2]]
    _linear_fade(mat, [*film, *past])




def build_house_yards(name: str, blocks, rises, fades, grid: HeightGrid, timeline: Timeline,
                      order: list[float], founded: float, decline: float) -> None:
    """Házanként egy kis udvarfolt (9. kör, a tulajdonos: „az egyes föld területek nagyon
    egyszerre és nagy területen jelennek meg, ez lehetne granulárisabb”): a házzal együtt
    úszik be, és a ház összeomlásával együtt halványul el (k15, #77;
    citylapse.roman.village_yard_alpha)."""
    centres = [centroid(b.line) for b in blocks]
    # az egymást fedő udvarfoltok különböző magasságon (citylapse.roman.patch_lifts; = plan_check)
    lifts = yard_lifts(centres)
    for k, c in enumerate(centres):
        # k21 (kritika-k21 P3-10): sötétebb föld, 2,5 m-es fű–föld átmenet (citylapse.roman)
        obj, mat = _ground_patch(f"{name}_{k}", blob(c, YARD_PATCH_M, f"{name}{k}", sides=12),
                                 c, grid, lifts[k], rgb=VILLAGE_YARD_RGB,
                                 soft=VILLAGE_YARD_SOFT_M / YARD_PATCH_M)
        a, z = rises[k]
        gone, gone_end = village_yard_window(order[k], decline)

        # a visszatekerésben a ház saját évétől (Codex k13: a falu 250 év alatt nő, az udvar
        # az alapítás évétől látszott – egy 1396-os ház udvara 1200-ban is)
        def level(year: float, k=k) -> float:
            return village_yard_alpha(year, order[k], founded, decline)
        film = [(timeline.frame_start, 0.0), *_eased_keys(a, z, 0.0, 1.0),
                *_eased_keys(timeline.frame_at(gone), timeline.frame_at(gone_end), 1.0, 0.0)]
        _linear_fade(mat, _past_keys(timeline, level, film))


def _fade_ruin(obj, timeline: Timeline, u: float, quarry: bool = False,
               window: tuple[float, float] | None = None) -> None:
    """A rom (alacsony falcsonk) darabonként elhalványul (citylapse.roman.ruin_alpha; 9. kör, a
    tulajdonos: a föld alá süllyedés fura volt) – a prológusban az év szerint. `quarry`: a tábor
    darabjainak egy részét a középkorban széthordják (roman.QUARRY_YEARS)."""
    a, b = window or ruin_fade_window(u, quarry)
    film = [(timeline.frame_start,
             ruin_alpha(timeline.year_at(timeline.frame_start), u, quarry, window)),
            *_eased_keys(timeline.frame_at(a), timeline.frame_at(b), 1.0, 0.0)]
    # a prológusban kockaszám szerint, darabonként legalább roman.RUIN_MIN_S (review k11)
    keys = [*film, *((f, ruin_prologue_alpha(f, timeline, u, quarry, window))
                     for f in timeline.prologue_render_frames()[::PAST_KEY_STEP])]
    for mat in obj.data.materials:
        mat.surface_render_method = "BLENDED"
        if hasattr(mat, "use_transparent_shadow"):
            mat.use_transparent_shadow = True
        fade_keys(mat, keys)


def _key_ruin_roof(obj, keys: list[tuple[float, float]], *, roof, ruin) -> None:
    """A tetős korona színe a tetőarány (`keys`: kocka, 0..1; roman.roof_share,
    castrum_prologue_roof, village_roof) szerint a rom (`ruin`) színe felé (k14, #62): a rom
    tető nélküli. k23 (#230): a falu nádtetője és a templom zsindelye is."""
    for mat in obj.data.materials:
        if not mat.get(ROOF_PROP):  # (Fowler k14 #11: nem a színéből azonosítva)
            continue
        bsdf = mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"]
        for frame, t in keys:
            bsdf.default_value = (*(r * t + s * (1 - t) for r, s in zip(roof, ruin,
                                                                         strict=True)), 1.0)
            bsdf.keyframe_insert("default_value", frame=round(frame))


def build_castrum(i: int, e, grid: HeightGrid, timeline: Timeline, exaggeration: float,
                  water_level: float) -> None:
    """A római tábor (Ulcisia Castra, kutatas-k7 1.): a film első kockáján már áll (k18, #121: a
    visszatekerés a kész táborig fut), a feladás előtt rommá omlik, a rom 1690 után darabonként
    elhalványul (citylapse.roman.castrum_film_standing, ruin_alpha); a prológusban kockaszám
    szerint (roman.castrum_prologue_level; kritika-k10 P1-1: az évszám szerint eltűnt)."""
    blocks = castrum([tuple(p) for p in e.paths[0]])
    abandoned = e.year + e.years
    order = piece_order(len(blocks), f"castrum{i}")
    film = [(timeline.frame_start, 1.0),
            *_eased_keys(*castrum_decay_frames(timeline, abandoned), 1.0, RUIN_LEVEL)]  # = _ramp
    pro = timeline.prologue_render_frames()
    past_frames = sorted({*pro[::PAST_KEY_STEP], *pro[-1:]})
    past = [(f, castrum_prologue_level(f, timeline, abandoned)) for f in past_frames]
    # a tető: a feladás után a visszatekerésben is rom (#79)
    roof = [*((f, roof_share(v)) for f, v in film),
            *((f, castrum_prologue_roof(f, timeline, abandoned)) for f in past_frames)]
    for k, _b, obj in _blocks(f"Castrum{i}", blocks, grid, exaggeration):
        _animate_shape(obj, [*film, *past], timeline)
        _key_ruin_roof(obj, roof, roof=TILE_RGB, ruin=STONE_TOP_RGB)
        _fade_ruin(obj, timeline, order[k], quarry=True)
    # a tábor és a körülötte (nyugatra, délre) fekvő polgári település (vicus) földje
    build_settlement_ground(f"CastrumGround{i}", centroid(e.paths[0]), CASTRUM_GROUND_M,
                            castrum_ground_since(e.year), grid, timeline, water_level,
                            until=CASTRUM_GROUND_UNTIL,  # a romokkal együtt (#91)
                            before_film=True)


def build_village(i: int, e, grid: HeightGrid, timeline: Timeline, exaggeration: float,
                  water_level: float) -> None:
    """A középkori falu (Szent András falva): a fejezet elején a templom, majd a házak nőnek
    ki; a török kortól (e.year + e.years) házanként, kívülről befelé rommá omlik, az utolsók
    1690-re (citylapse.roman.village_level); a romok utána darabonként elhalványulnak; a
    prológusban az év szerint."""
    # a fejezet előtt kezd nőni (#73), és a címe alatt is nő (#100): roman.village_houses
    houses = village_houses(e, timeline, grid.sample, water_level)
    blocks = [h.block for h in houses]
    order = [h.u for h in houses]
    rises = [h.rise for h in houses]
    fade = piece_order(len(blocks), f"village{i}")
    decline = e.year + e.years
    for k, _b, obj in _blocks(f"Village{i}", blocks, grid, exaggeration):
        u = order[k]
        a, b = rises[k]

        def level(year: float, u=u) -> float:
            return village_level(year, u, e.year, decline)
        span = VILLAGE_END - decline
        f0 = timeline.frame_at(decline + span * (1.0 - u) * 0.8)
        f1 = timeline.frame_at(decline + span * ((1.0 - u) * 0.8 + 0.2))
        film = [(timeline.frame_start, 0.0), *_eased_keys(a, b, 0.0, 1.0),
                *_eased_keys(f0, f1, 1.0, RUIN_LEVEL)]
        _animate_shape(obj, _past_keys(timeline, level, film), timeline)

        def roof(year: float, u=u) -> float:
            return village_roof(year, u, e.year, decline)
        side, top = BLOCK_COLORS[_b.kind]  # k23 (#230): a rom tető nélküli, a fal színében
        _key_ruin_roof(obj, _past_keys(timeline, roof, [(timeline.frame_start, 1.0), (f0, 1.0),
                                                        *_eased_keys(f0, f1, 1.0, 0.0)]),
                       roof=top, ruin=side)

        def flatten(year: float, u=u) -> float:  # a gerinc lapítása: szint · (1 − tető)
            return level(year) * (1.0 - roof(year))
        # Codex k23 #2: a rom nem tartja meg a nyeregtető formáját – a „rom” kulcs
        # (_strip_object `flat`) a gerincet az ereszre húzza, ahogy a tető beszakad
        block = obj.data.shape_keys.key_blocks["rom"]
        for frame, value in _past_keys(timeline, flatten,
                                       [(timeline.frame_start, 0.0), (f0, 0.0),
                                        *_eased_keys(f0, f1, 0.0, RUIN_LEVEL)]):
            block.value = value
            block.keyframe_insert("value", frame=round(frame))
        make_linear(obj.data.shape_keys, 'key_blocks["rom"].value')
        # a kunyhó romja az összeomlása után hamar eltűnik (#92)
        _fade_ruin(obj, timeline, fade[k], window=village_ruin_window(u, decline))
    build_house_yards(f"VillageYard{i}", blocks, rises, fade, grid, timeline, order, e.year,
                      decline)
    # k24 (#246): a főutca a térrel és a dűlőút (= plan_check ground_patches „VillageLanes”)
    build_village_lanes(f"VillageLanes{i}", village_lanes_of(e, grid.sample, water_level), grid,
                        timeline, rises[0], e.year, decline)


def build_settlers(i: int, e, grid: HeightGrid, timeline: Timeline, exaggeration: float) -> None:
    """k21 (konkurencia-k21 P3-4): a telepesek – a szekerek és sátrak (e.items, a prepare_scene
    számolja: citylapse.settlers.settler_items) egyenként kinőnek a földből az ősi úton, a
    helyükön állnak, és a körükben épülő első ház előtt elsüllyednek (alakkulcs, mint a falu
    házai; a kockák egészek, a plan_check.check_settlers ugyanezeket nézi)."""
    blocks = [Block(it["kind"], [tuple(p) for p in it["line"]], it["width"], it["height"])
              for it in e.items]
    for k, _b, obj in _blocks(f"Settlers{i}", blocks, grid, exaggeration):
        it = e.items[k]
        # Szfv k13 (#530): a film előtt kinőtt tábor a nyitókockán áll, a `back` a zárás tábora
        _animate_shape(obj, shape_keys(it, timeline.frame_start), timeline)
        if it.get("track"):  # k6 (#486): a sor menete a cím alatt (settlers.item_position)
            _march(obj, it, grid)
    if campfire(e) and e.items:  # Szfv k14 (#534): élő jel a táborban
        build_campfire(i, e, grid, timeline, exaggeration)


CAMP_SMOKE_RGB = (0.62, 0.61, 0.58)  # világosszürke tábortűzfüst (a házégés füstjénél világosabb)
CAMP_SMOKE_ALPHA = 0.42


def camp_smoke_material() -> bpy.types.Material:
    """Szfv k14 (#534): a tábortűz füstje – a SoftSmoke lágy széle, világosabb színnel és
    fedőbben (a nyitókép zöld terepén látsszon)."""
    if (mat := bpy.data.materials.get("CampSmoke")) is not None:
        return mat
    mat = material("CampSmoke", CAMP_SMOKE_RGB, roughness=1.0)
    mat.surface_render_method = "DITHERED"
    nt = mat.node_tree
    nb = NodeBuilder(nt)
    facing = nt.nodes.new("ShaderNodeLayerWeight")
    facing.inputs["Blend"].default_value = 0.5
    core = nb.math("POWER", nb.math("SUBTRACT", 1.0, facing.outputs["Facing"]), 1.5)
    alpha = nb.math("MULTIPLY", core, CAMP_SMOKE_ALPHA)
    # Szfv k15 (#538): a pamacsonkénti áttetszőség az objektum színének alfája (build_campfire
    # kulcsolja: a füst felfelé ritkul és halványul)
    info = nt.nodes.new("ShaderNodeObjectInfo")
    if (own := info.outputs.get("Alpha")) is not None:
        alpha = nb.math("MULTIPLY", alpha, own)
    nb.set(nt.nodes["Principled BSDF"].inputs["Alpha"], alpha)
    return mat


def _scale_keys(obj, values: list[tuple[int, float, tuple[float, float, float] | None]]) -> None:
    """Kockánkénti méret (és hely) kulcsok: (kocka, méret, hely vagy None), lineárisan."""
    for f, s, loc in values:
        obj.scale = (s, s, s)
        obj.keyframe_insert("scale", frame=f)
        if loc is not None:
            obj.location = loc
            obj.keyframe_insert("location", frame=f)
    make_linear(obj, "scale")
    if any(loc is not None for _f, _s, loc in values):
        make_linear(obj, "location")


def build_campfire(i: int, e, grid: HeightGrid, timeline: Timeline, exaggeration: float) -> None:
    """Szfv k14 (#534, kritika-szekesfehervar-k13 P2-1): a tábor közepén lobogó láng és fölötte
    felszálló, sodródó, oszló füstpamacsok (citylapse.settlers: campfire_point, camp_level,
    flame_flicker, smoke_puff). Kockánként kulcsolva a tábor álló kockáin (campfire_frames),
    előttük és utánuk 0-s mérettel – a tűz a táborral nő ki
    és süllyed el, a zárás táborában újra."""
    # Szfv k15 (#538): a talppont a nagyított terepen (a `grid` már nagyított – a k14-es
    # `* exaggeration` a tüzet 118 m-rel a tábor fölé emelte, és a képen a tó szélére vetült)
    x, y, z = campfire_base(e, grid)
    frames = campfire_frames(e, timeline)
    if not frames:
        return
    edges = sorted({f - 1 for f in frames} - set(frames) | {f + 1 for f in frames} - set(frames))
    flame_mat = bpy.data.materials.get("Flame") or material(
        "Flame", FLAME_RGB, emission=FLAME_RGB, strength=FLAME_GLOW)
    bpy.ops.mesh.primitive_cone_add(vertices=7, radius1=1.0, radius2=0.0, depth=2.0,
                                    location=(x, y, z + CAMPFIRE_FLAME_M / 2))
    flame = bpy.context.active_object
    flame.name = f"Campfire{i}"
    flame.data.materials.append(flame_mat)
    flame.visible_shadow = False
    half = CAMPFIRE_FLAME_M / 2
    _scale_keys(flame, sorted([*((f, 0.0, None) for f in edges),
                               *((f, half * camp_level(e, f)
                                  * flame_flicker(campfire_phase(f, timeline)), None)
                                 for f in frames)]))
    puffs = {f: smoke_puffs(e, (x, y, z), f, timeline) for f in frames}
    if not any(puffs.values()):  # Szfv k16 (#552): `params.smoke: false` – tűz füst nélkül
        return
    smoke = camp_smoke_material()
    for k in range(CAMPFIRE_PUFFS):
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=1.0, location=(x, y, z))
        puff = bpy.context.active_object
        puff.name = f"CampSmoke{i}_{k}"
        puff.data.materials.append(smoke)
        puff.visible_shadow = False
        keys = [(f, 0.0, (x, y, z)) for f in edges]
        alphas = [(f, 0.0) for f in edges]
        for f in frames:
            centre, r, alpha = puffs[f][k]
            keys.append((f, r, centre))
            alphas.append((f, alpha))
        _scale_keys(puff, sorted(keys))
        for f, alpha in sorted(alphas):  # Szfv k15 (#538): felfelé ritkul (CampSmoke anyag)
            puff.color = (1.0, 1.0, 1.0, alpha)
            puff.keyframe_insert("color", frame=f)
        make_linear(puff, "color")


def _march(obj, item: dict, grid: HeightGrid) -> None:
    """A menetelő tárgy eltolása a végső helyéhez (a test ott épül) képest a menet kulcsain
    (`track`: [kocka, x, y]), a terep magasságkülönbségével; a kulcsok közt lineárisan, ahogy a
    plan_check item_position-je számol. Az első kulcs előtt (a kinövéskor) a kiinduló helyén áll."""
    cx, cy = centroid([tuple(p) for p in item["line"]])
    base = grid.sample(cx, cy)
    for f, x, y in item["track"]:
        # Szfv k15 (#538): a `grid` már nagyított terep – a különbség nem szorzandó újra
        obj.location = (x - cx, y - cy, grid.sample(x, y) - base)
        obj.keyframe_insert("location", frame=f)
    make_linear(obj, "location")


def build_wall(i: int, e, grid: HeightGrid, timeline: Timeline, exaggeration: float,
               dyke=None) -> None:
    """A mobilgát (kutatas-k7 2.4): a kibontott töltés helyén a résfal fejgerendája marad
    (a film végéig), rá árvízkor 1,8 m-es alumíniumfal áll fel, majd lebontják. Mindkettő a
    korzó ívét követi, és alakkulccsal nő ki a terepből (nem a föld alól emelkedő dobozok)."""
    # a kibontott töltésdarabok gerincén, a megmaradó töltés két végéig (issue #21: a saját
    # konfigvonalán réseket hagyott a végeken és egy törésnél)
    line = (wall_spine(dyke.paths[0], e.paths[0]) if dyke is not None else []) or e.paths[0]
    ph = wall_phases(*timeline.effect_frames(e))
    secs = sections(line)
    beam = _strip_object(f"WallBeam{i}", secs, wall_profile(BEAM_HEIGHT_M, BEAM_WIDTH_M), grid,
                         exaggeration, {k: BEAM_RGB for k in ("crest", "neg", "pos", "cap")})
    d0, d1 = ph["dig"]
    _animate_shape(beam, [(timeline.frame_start, 0.0), *_eased_keys(d1, d1 + 0.1 * (d1 - d0),
                                                                     0.0, 1.0)], timeline)
    _hide_in_prologue_before([beam], timeline, e.year)
    pieces = split_sections(secs, max(1, round(line_length(line) / DYKE_PIECE_M)))
    for k, piece in enumerate(pieces):
        obj = _strip_object(f"Wall{i}_{k}", piece, wall_profile(*MOBILE_WALL_M),
                            grid, exaggeration, {kind: MOBILE_WALL_RGB for kind in
                                                 ("crest", "neg", "pos", "cap")})
        a, b = staged(k, len(pieces), *ph["up"])
        c, d = ph["down"]
        _animate_shape(obj, [(timeline.frame_start, 0.0), *_eased_keys(a, b, 0.0, 1.0),
                             *_eased_keys(c, d, 1.0, 0.0)], timeline)


RING_RGB = names.HIGHLIGHT_RGB  # issue #17: egy kiemelőszín
RING_RADIUS_M = (12.0, 110.0)  # a fénygyűrű kezdő és végső sugara
RING_SECONDS = 2.2


def build_focus_rings(shots: list[dict], grid: HeightGrid, timeline: Timeline) -> None:
    """Fejezet-kiemelés a talajon (citylapse.focus párja): a név szerint megadott épületre
    néző fejezeteknél (`focus_id`) a fejezet kezdetén fénygyűrű fut szét és halványul el;
    a puszta helyre (lat/lon) néző felvételnél nem – ott a semmit jelölné (kritika-3)."""
    steps = 48
    ring = [(math.cos(2 * math.pi * k / steps), math.sin(2 * math.pi * k / steps))
            for k in range(steps)]
    for i, s in enumerate(sh for sh in shots if "focus_id" in sh):
        verts = [(x * r, y * r, 0.0) for r in (0.9, 1.0) for x, y in ring]
        faces = [(k, (k + 1) % steps, steps + (k + 1) % steps, steps + k) for k in range(steps)]
        mesh = bpy.data.meshes.new(f"FocusRing{i}")
        mesh.from_pydata(verts, [], faces)
        mat = material(f"FocusRingMat{i}", RING_RGB, emission=RING_RGB, strength=3.0,
                       haze=False)
        mat.surface_render_method = "BLENDED"
        mesh.materials.append(mat)
        obj = link(bpy.data.objects.new(f"FocusRing{i}", mesh))
        obj.visible_shadow = False
        obj.location = (s["x"], s["y"], grid.sample(s["x"], s["y"]) + 1.0)
        alpha = mat.node_tree.nodes["Principled BSDF"].inputs["Alpha"]
        start = round(timeline.frame_at(s["year"]))
        n = round(RING_SECONDS * timeline.fps)
        for k in ring_keys(n):
            u = max(k, 0) / n
            r = RING_RADIUS_M[0] + (RING_RADIUS_M[1] - RING_RADIUS_M[0]) * (1 - (1 - u) ** 2)
            obj.scale = (r, r, 1.0)
            alpha.default_value = 0.0 if k < 0 else 0.85 * (1 - u)
            obj.keyframe_insert("scale", frame=start + k)
            alpha.keyframe_insert("default_value", frame=start + k)


HULL_RGB = (0.20, 0.12, 0.07)  # kátrányos tölgy
SAIL_RGB = (0.88, 0.85, 0.76)  # vászon
TENT_RGB = (0.80, 0.76, 0.64)


def _ship(name: str, hull, sail) -> bpy.types.Object:
    """Egy vitorlás: hajótest, három árboc vitorlákkal (az irány a +x tengely)."""
    length, width, depth, mast = fleet.SHIP_M
    root = link(bpy.data.objects.new(name, None))
    primitive(bpy.ops.mesh.primitive_cube_add, root, hull, size=1,
              location=(0, 0, depth / 2 - 2.0), scale=(length, width, depth))
    for k, (dx, h) in enumerate(((-0.28, 0.8), (0.0, 1.0), (0.28, 0.85))):
        x = dx * length
        primitive(bpy.ops.mesh.primitive_cylinder_add, root, hull, vertices=6, radius=0.9,
                  depth=mast * h, location=(x, 0, depth + mast * h / 2 - 2.0))
        for lvl in (0.35, 0.68):  # két vitorla árboconként
            primitive(bpy.ops.mesh.primitive_cube_add, root, sail, size=1,
                      location=(x, 0, depth - 2.0 + mast * h * lvl),
                      scale=(1.2, width * 1.5 * (1.1 - lvl / 2), mast * h * 0.28))
        if k == 2:  # orrvitorla a kép olvashatóságáért
            primitive(bpy.ops.mesh.primitive_cube_add, root, sail, size=1,
                      location=(length * 0.45, 0, depth + mast * 0.25), scale=(8, 1.0, mast * 0.3))
    return root


def build_fleet(i: int, e: Effect, grid: HeightGrid, timeline: Timeline,
                water_level: float) -> None:
    """Sydney k2 (#349): az első flotta 11 hajója a szakaszain (citylapse.fleet.ship_pose,
    filmidőben, a fejezetek megállása alatt is), utána horgonyon az effekt végéig; a tábor
    sátrai a horgonyzás után egyenként nőnek ki (fleet.tents)."""
    hull = bpy.data.materials.get("Hull") or material("Hull", HULL_RGB, roughness=0.7)
    sail = bpy.data.materials.get("Sail") or material("Sail", SAIL_RGB, roughness=0.9)
    tent_mat = bpy.data.materials.get("Tent") or material("Tent", TENT_RGB, roughness=0.9)
    legs = fleet.legs_of(e, timeline)
    first = int(timeline.frame_start)
    last_move = int(math.ceil(fleet.motion_end_frame(e, timeline))) + 1
    gone = int(timeline.frame_at(e.year + e.years))
    for k in range(fleet.SHIPS):
        ship = _ship(f"Fleet{i}_{k}", hull, sail)
        parts = (ship, *ship.children_recursive)
        keyframe_visibility(parts, first, hidden=False)
        keyframe_visibility(parts, gone, hidden=True)
        for f in range(first, last_move + 1):
            x, y, h = fleet.ship_pose(e, timeline, k, f, legs)
            ship.location = (x, y, water_level)
            ship.rotation_euler = (0.0, 0.0, h)
            ship.keyframe_insert("location", frame=f)
            ship.keyframe_insert("rotation_euler", frame=f)
    # Sydney k3: a feltöltés előtti víz (a plan_check-kel közös feltétel)
    on_land = fleet.camp_land_test(e, timeline.effects, grid.sample, water_level)
    for n, t in enumerate(fleet.tents(e, timeline, on_land)):
        a, b = t["rise"]
        z = grid.sample(t["x"], t["y"])
        w, ln, h = fleet.TENT_M
        tent = primitive(bpy.ops.mesh.primitive_cone_add, None, tent_mat, vertices=4,
                         radius1=1.0, depth=1.0, location=(t["x"], t["y"], z))
        tent.name = f"Fleet{i}Tent{n}"
        tent.rotation_euler = (0.0, 0.0, t["heading"])
        hold = min(max(b, gone - 12), gone - 1)  # Fowler k2 #17: a kulcsok sorrendje
        for f, s in ((first, 0.0), (a, 0.0), (b, 1.0), (hold, 1.0), (gone, 0.0)):
            tent.scale = (w / 2 * max(s, 1e-3), ln / 2 * max(s, 1e-3), h * max(s, 1e-3))
            tent.location.z = z + h * max(s, 1e-3) / 2
            tent.keyframe_insert("scale", frame=f)
            tent.keyframe_insert("location", frame=f)
    # Sydney k3 (#353): az első kunyhók a sátrakon túl (fleet.huts), a terep a vízszint fölött
    hut_mesh = None
    for n, t in enumerate(fleet.huts(e, timeline, on_land)):
        hut_mesh = hut_mesh or _hut_mesh(f"Fleet{i}Hut")
        a, b = t["rise"]
        hut = link(bpy.data.objects.new(f"Fleet{i}Hut{n}", hut_mesh))
        hut.location = (t["x"], t["y"], grid.sample(t["x"], t["y"]))
        hut.rotation_euler = (0.0, 0.0, t["heading"])
        hold = min(max(b, gone - 12), gone - 1)
        for f, s in ((first, 0.0), (a, 0.0), (b, 1.0), (hold, 1.0), (gone, 0.0)):
            hut.scale = (max(s, 1e-3),) * 3
            hut.keyframe_insert("scale", frame=f)


HUT_WALL_RGB = (0.66, 0.56, 0.42)  # vályog-sövény fal (döngölt agyag)
HUT_ROOF_RGB = (0.47, 0.40, 0.28)  # nádfedél


def _hut_mesh(name: str) -> bpy.types.Mesh:
    """Egy kunyhó (fleet.HUT_M): fal négy oldala és nyeregtető (a hossz a +x tengely), a talajon
    (z = 0) álló közös háló; két anyag: fal és tető."""
    length, width, wall, ridge = fleet.HUT_M
    lx, wy, o = length / 2, width / 2, 0.8  # o: az eresz túlnyúlása
    verts = [(-lx, -wy, 0), (lx, -wy, 0), (lx, wy, 0), (-lx, wy, 0),
             (-lx, -wy, wall), (lx, -wy, wall), (lx, wy, wall), (-lx, wy, wall),
             (-lx - o, -wy - o, wall), (lx + o, -wy - o, wall), (lx + o, wy + o, wall),
             (-lx - o, wy + o, wall), (-lx - o, 0, wall + ridge), (lx + o, 0, wall + ridge)]
    walls = [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    roof = [(8, 9, 13, 12), (10, 11, 12, 13), (9, 10, 13), (11, 8, 12)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], walls + roof)
    for mat_name, rgb in (("HutWall", HUT_WALL_RGB), ("HutRoof", HUT_ROOF_RGB)):
        mesh.materials.append(bpy.data.materials.get(mat_name)
                              or material(mat_name, rgb, roughness=0.95))
    for k, poly in enumerate(mesh.polygons):
        poly.material_index = 0 if k < len(walls) else 1
    return mesh
