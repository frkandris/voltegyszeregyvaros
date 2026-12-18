"""A kora újkori ostromsereg a frontnyíl mellett (Szfv k16, #549; citylapse.siege): gyalog- és
lovasoszlop a tankok pályáján (war.tank_pose), ágyúsor sánccal, sáncolt tábor sátrakkal, szekérsor
és a mocsár betöltése (fascina). A helyek, a hálók és az ütemezés a citylapse.siege tiszta
függvényeiből; a plan_check (check_front_troops) ugyanezt méri."""

import math

import bpy

from citylapse.march import (
    column_of,
    part_rgbs,
    section_appear_frame,
    section_kind,
    section_parts,
    section_pose,
    section_z,
)
from citylapse.siege import (
    TROOP_RGBS,
    column_kind,
    column_slots,
    ground_state,
    item_parts,
    item_z,
    siege_items,
    standing_houses,
    unit_parts,
    unit_z,
)
from citylapse.terrain import HeightGrid
from citylapse.timeline import Effect, Timeline
from citylapse.war import (
    ARROW_FADE_FRAMES,
    TANK_FADE_IN,
    army_kind,
    column_frames,
    tank_appear_frame,
    tank_pose,
)

from .common import link, material


def _mesh(name: str, parts, mats: dict[str, bpy.types.Material]) -> bpy.types.Mesh:
    """Háló a (rész, csúcsok, lapok) listából, részenként a saját anyagával."""
    verts, faces, index, used = [], [], [], []
    for part, v, f in parts:
        if part not in used:
            used.append(part)
        base = len(verts)
        verts += v
        faces += [tuple(base + i for i in face) for face in f]
        index += [used.index(part)] * len(f)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    for part in used:
        mesh.materials.append(mats[part])
    mesh.polygons.foreach_set("material_index", index)
    mesh.update()
    return mesh


def _shared(part: str) -> bpy.types.Material:
    """Az álló elemek közös (pára nélküli) anyaga részenként."""
    name = f"Siege_{part}"
    return bpy.data.materials.get(name) or material(name, TROOP_RGBS[part], roughness=0.85,
                                                    haze=False)


def _unit(name: str, parts, rgbs, appear: int, end: float) -> bpy.types.Object:
    """Egy mozgó egység a saját anyagaival: beúszik, és a nyíllal együtt kiúszik."""
    from .effects import fade_keys

    mats = {}
    for part, *_rest in parts:
        mat = material(f"{name}_{part}", rgbs[part], roughness=0.8, haze=False)
        fade_keys(mat, ((appear, 0.0), (appear + TANK_FADE_IN, 1.0),
                        (round(end) - ARROW_FADE_FRAMES, 1.0), (round(end), 0.0)))
        mat.surface_render_method = "BLENDED"
        mats[part] = mat
    return link(bpy.data.objects.new(name, _mesh(name, parts, mats)))


def _drive(obj, poses, hidden) -> None:
    """Az egység pályája: (kocka, hely, irány) kulcsok és a láthatóság (kocka, rejtett) váltásai."""
    from .effects import keyframe_visibility

    for f, location, rot_z in poses:
        obj.location = location
        obj.rotation_euler = (0.0, 0.0, rot_z)
        obj.keyframe_insert("location", frame=f)
        obj.keyframe_insert("rotation_euler", frame=f)
    for frame, off in hidden:
        keyframe_visibility([obj], frame, hidden=off)


def build_column(i: int, e: Effect, grid: HeightGrid, timeline: Timeline) -> None:
    """A vonuló menetoszlop szakaszai (citylapse.march): a nyíl kiindulópontjánál tűnnek fel,
    egyenletesen haladnak, a végén egymás mögé torlódnak, és a nyíllal együtt kiúsznak."""
    start, _draw, rest, end = column_frames(e, timeline)
    gone = min(round(end), timeline.frame_end + 1)
    for k in range(column_of(e).sections):
        if (arrive := section_appear_frame(e, timeline, k)) is None:
            continue
        appear = round(arrive)
        obj = _unit(f"March{i}_{k}", section_parts(e, section_kind(e, k)), part_rgbs(e), appear,
                    end)
        poses = ((f, section_pose(e, timeline, k, f))
                 for f in range(math.ceil(start), math.ceil(rest) + 1))
        _drive(obj, ((f, (p.x, p.y, section_z(grid, e, k, p)), p.rot_z) for f, p in poses),
               ((timeline.frame_start, True), (appear, False), (gone, True)))


def build_troops(i: int, e: Effect, grid: HeightGrid, timeline: Timeline,
                 buildings: list[dict], water_level: float, exaggeration: float) -> None:
    """A sereg csapatai és eszközei (siege.troops_of). Az oszlopok a tankok módjára (effects.
    build_tanks): a nyíl kiindulópontjánál beúsznak, kockánként kulcsolt pályán lassulva állnak
    meg, a nyíllal együtt kiúsznak; az álló elemek a nyíl ablakának elején egyenként kinőnek
    (a fascina a nyíl hegyének elhaladásakor), és a nyíl kiúszásakor elsüllyednek."""
    from .effects import keyframe_visibility

    if army_kind(e) == "column":  # Szfv k17 (#573): vonuló menetoszlop a tömbök helyett
        build_column(i, e, grid, timeline)
    start, _draw, rest, end = column_frames(e, timeline)
    first, last = math.ceil(start), math.ceil(rest)
    gone = min(round(end), timeline.frame_end + 1)
    for k in column_slots(e):
        if (arrive := tank_appear_frame(e, timeline, k)) is None:
            continue
        kind, appear = column_kind(k), round(arrive)
        obj = _unit(f"Troop{i}_{k}", unit_parts(kind), TROOP_RGBS, appear, end)
        poses = ((f, tank_pose(e, timeline, k, f)) for f in range(first, last + 1))
        _drive(obj, ((f, (p.x, p.y, unit_z(grid, p, e, kind)), p.rot_z) for f, p in poses),
               ((timeline.frame_start, True), (appear, False), (gone, True)))
    state = ground_state(timeline, grid, water_level, exaggeration, e.year)
    clear = standing_houses(buildings, e.year)
    meshes: dict[tuple[str, int], bpy.types.Mesh] = {}
    sink = round(end) - ARROW_FADE_FRAMES
    for n, item in enumerate(siege_items(e, timeline, state, clear)):
        a = round(item.rise[0])
        if a >= sink:
            continue  # a nyíl kiúszása előtt nem nőne ki
        b = max(min(round(item.rise[1]), sink), a + 1)
        key = (item.kind, item.variant)
        if key not in meshes:
            parts = item_parts(*key)
            meshes[key] = _mesh(f"Siege{i}_{item.kind}{item.variant}", parts,
                                {p: _shared(p) for p, *_r in parts})
        obj = link(bpy.data.objects.new(f"Siege{i}_{n}", meshes[key]))
        obj.location = (item.x, item.y, item_z(grid, item))
        obj.rotation_euler = (0.0, 0.0, item.heading)
        for f, s in ((timeline.frame_start, 0.0), (a, 0.0), (b, 1.0), (sink, 1.0),
                     (round(end), 0.0)):
            obj.scale = (max(s, 1e-3),) * 3
            obj.keyframe_insert("scale", frame=f)
        for frame, hidden in ((timeline.frame_start, True), (a, False), (gone, True)):
            keyframe_visibility([obj], frame, hidden=hidden)
