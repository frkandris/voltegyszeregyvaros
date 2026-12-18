"""Kameratúra és fény."""

import json
import math

import bpy

from citylapse import blender_contract as names
from citylapse.camera import CameraKey
from citylapse.camera_plan import dof_fstop, plan_track, street_spans, travel_spans, travel_weight
from citylapse.terrain import HeightGrid
from citylapse.timeline import Timeline

from .common import (
    DEFAULT_DOF_FSTOP,
    HAZE_SKY_NODE,
    SKY_RGB,
    SKY_STRENGTH,
    SUN_ELEVATION_DEG,
    SUN_ENERGY,
    SUN_RGB,
    ZENITH_RGB,
    link,
)

WORLD_CLIP_START_M = 0.5  # utcaszinten (a közeli házfalak se vágódjanak le)
FAR_CLIP_START_M = 10.0  # máshol: jobb mélységpontosság távol (víz/meder nem villog)


def build_camera(cfg: dict, timeline: Timeline, shots: list[dict],
                 grid: HeightGrid, buildings: list[dict] = (), *, water: float | None = None,
                 aspect: float = 16 / 9) -> list[CameraKey]:
    cam_data = bpy.data.cameras.new("Camera")
    cam_data.lens = cfg["lens_mm"]
    # utcaszinten (illesztett fotó) a közeli házfalak se vágódjanak le
    # a látóhatár a pára léptékével (Sydney k2: a nagyváros nagytotálja 30–40 km-ről)
    cam_data.clip_start = FAR_CLIP_START_M
    cam_data.clip_end = names.clip_end(cfg)
    cam = link(bpy.data.objects.new("Camera", cam_data))
    target = link(bpy.data.objects.new("CameraTarget", None))
    track = cam.constraints.new("TRACK_TO")
    track.target = target
    track.track_axis, track.up_axis = "TRACK_NEGATIVE_Z", "UP_Y"
    # a célpontra fókuszál: közeli beállításnál a távolság miatt erősebb az elmosás (Latos)
    cam_data.dof.use_dof = True
    cam_data.dof.focus_object = target
    cam_data.dof.aperture_fstop = cfg.get("dof_fstop", DEFAULT_DOF_FSTOP)
    # a pálya a citylapse.camera_plan-ból: ugyanazt ellenőrzi render előtt a
    # tests/test_render_plan.py
    keys = plan_track(cfg, timeline, shots, grid, buildings, water=water, aspect=aspect)
    spans = street_spans(timeline, shots)
    travels = travel_spans(cfg, timeline, shots, grid)
    base_fstop = cam_data.dof.aperture_fstop
    for key in keys:
        cam.location, target.location = key.location, key.target
        near = any(a - timeline.fps <= key.frame <= b + timeline.fps for a, b in spans)
        cam_data.clip_start = WORLD_CLIP_START_M if near else FAR_CLIP_START_M
        cam_data.keyframe_insert("clip_start", frame=key.frame)
        cam.keyframe_insert("location", frame=key.frame)
        target.keyframe_insert("location", frame=key.frame)
        # közelről nagyobb f-szám, utazás közben erősebb elmosás (citylapse.camera_plan)
        cam_data.dof.aperture_fstop = dof_fstop(
            base_fstop, math.dist(key.location, key.target),
            travel_weight(key.frame, travels, timeline.fps, spans))
        cam_data.dof.keyframe_insert("aperture_fstop", frame=key.frame)
    bpy.context.scene.camera = cam
    # a runtime (feliratméret, áttűnés) ebből olvassa a kamerát, nem az animációból
    bpy.context.scene[names.CAMERA_PROP] = json.dumps(
        {k.frame: [[round(v, 2) for v in k.location], [round(v, 2) for v in k.target]]
         for k in keys})
    return keys  # a kamerapálya (k18, #117: a HÉV-szerelvény ebből tudja, mikor nincs a képen)


def build_lighting(scene: bpy.types.Scene) -> None:
    sun = link(bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN")))
    sun.data.energy = SUN_ENERGY
    sun.data.angle = math.radians(5)  # lágyabb árnyékszél
    sun.data.color = SUN_RGB
    if hasattr(sun.data, "shadow_maximum_resolution"):  # élesebb árnyék a házak tövénél
        sun.data.shadow_maximum_resolution = 0.1
    sun.rotation_euler = (math.radians(90 - SUN_ELEVATION_DEG), 0,
                          math.radians(names.SUN_ROT_Z_DEG))  # délnyugat felől (ellenfény-teszt)
    world = bpy.data.worlds.new("World")
    nt = world.node_tree
    # égbolt: a látóhatáron a pára színe, fölfelé kékbe fut (a nézési irány z-je szerint)
    coord = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(coord.outputs["Generated"], sep.inputs[0])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (*SKY_RGB, 1)
    ramp.color_ramp.elements[1].position = 0.12
    ramp.color_ramp.elements[1].color = (*ZENITH_RGB, 1)
    nt.links.new(sep.outputs["Z"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], nt.nodes["Background"].inputs["Color"])
    nt.nodes["Background"].inputs["Strength"].default_value = SKY_STRENGTH
    scene.world = world


NIGHT_SUN_RGB = (0.55, 0.65, 1.0)  # éjjel hideg, holdfényszerű maradékfény


def animate_night(scene: bpy.types.Scene, timeline) -> None:
    """Éjszakai tűz (issue #32): a nap és az égbolt fénye a citylapse.timeline.night_factor
    szerint NIGHT_DEPTH-tel halványul (a lángok emissziója marad: ők a fő fény), hajnalra vissza."""
    from citylapse.timeline import NIGHT_DEPTH, night_factor, night_keys

    keys = night_keys(timeline)
    if not keys:
        return
    sun = bpy.data.objects["Sun"].data
    bg = scene.world.node_tree.nodes["Background"].inputs["Strength"]
    # a pára (az égbolt színével kevert távoli terep) is sötétül (Codex k13: nappali maradt)
    haze = [m.node_tree.nodes[HAZE_SKY_NODE].inputs["Strength"] for m in bpy.data.materials
            if m.node_tree and HAZE_SKY_NODE in m.node_tree.nodes]
    first, last = round(keys[0][0]), round(keys[-1][0])
    for frame in range(first, last + 1, 2):
        d = night_factor(timeline, frame)
        sun.energy = SUN_ENERGY * (1.0 - NIGHT_DEPTH * d)
        sun.color = tuple(a + (b - a) * d for a, b in zip(SUN_RGB, NIGHT_SUN_RGB, strict=True))
        bg.default_value = SKY_STRENGTH * (1.0 - NIGHT_DEPTH * d)
        sun.keyframe_insert("energy", frame=frame)
        sun.keyframe_insert("color", frame=frame)
        bg.keyframe_insert("default_value", frame=frame)
        for strength in haze:
            strength.default_value = 1.0 - NIGHT_DEPTH * d
            strength.keyframe_insert("default_value", frame=frame)
