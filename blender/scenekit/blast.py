"""A robbanás tűz nélkül (Szfv k17 Ú1, #570; citylapse.blast): villanás, a talajon szétfutó
porgyűrű, gyorsan oszló porpamacsok és kődarabok. A mozgás a `blast.state` kockánként kulcsolva;
a torony és a tetők leomlása a szerkezet darabjainak sorsa (structures.basilica)."""

import math

import bpy

from citylapse import blast, looks, structures
from citylapse.terrain import HeightGrid
from citylapse.timeline import Timeline

from .common import NodeBuilder, link, material


def _dust(name: str) -> bpy.types.Material:
    """Lágy szélű por: a szegélye felé elfogy (mint az effects.soft_smoke_material), és a „Fade”
    értékcsomópont (effects.fade_keys) halványítja."""
    mat = material(name, looks.BLAST_DUST_RGB, roughness=1.0)
    mat.surface_render_method = "DITHERED"
    nt = mat.node_tree
    nb = NodeBuilder(nt)
    facing = nt.nodes.new("ShaderNodeLayerWeight")
    facing.inputs["Blend"].default_value = 0.5
    fade = nt.nodes.new("ShaderNodeValue")
    fade.name = "Fade"
    nb.set(nt.nodes["Principled BSDF"].inputs["Alpha"],
           nb.math("MULTIPLY", nb.math("SUBTRACT", 1.0, facing.outputs["Facing"]),
                   fade.outputs[0]))
    return mat


def build_blast(b: blast.Blast, grid: HeightGrid, timeline: Timeline) -> None:
    """Egy robbanás (blast.scene_blasts eleme) a torony talpánál; előtte és utána rejtett."""
    from .effects import fade_keys, keyframe_visibility

    x, y, z, top = structures.blast_tower(b.effect, grid.sample)
    root = link(bpy.data.objects.new(f"Blast{b.index}", None))
    root.location = (x, y, z)
    ops = bpy.ops.mesh

    def add(op, mat, **kwargs) -> bpy.types.Object:
        op(**kwargs)
        obj = bpy.context.active_object
        obj.data.materials.append(mat)
        obj.parent = root
        return obj

    ring_mat, puff_mat = _dust(f"Blast{b.index}Ring"), _dust(f"Blast{b.index}Puff")
    stone_mat = material(f"Blast{b.index}Stone", looks.BLAST_STONE_RGB, roughness=0.9)
    flash_mat = material(f"Blast{b.index}Flash", looks.BLAST_FLASH_RGB,
                         emission=looks.BLAST_FLASH_RGB, strength=looks.BLAST_FLASH_GLOW,
                         haze=False)
    flash = add(ops.primitive_uv_sphere_add, flash_mat, radius=1.0, segments=24, ring_count=12)
    flash.location = (0.0, 0.0, (top - z) / 2)
    ring = add(ops.primitive_torus_add, ring_mat, major_radius=1.0,
               minor_radius=looks.BLAST_RING_TUBE, major_segments=64, minor_segments=12)
    puffs = [add(ops.primitive_ico_sphere_add, puff_mat, subdivisions=3, radius=1.0)
             for _ in range(blast.PUFFS)]
    stones = [add(ops.primitive_cube_add, stone_mat, size=blast.STONE_M)
              for _ in range(blast.STONES)]
    for obj in (flash, ring, *puffs):
        obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
    parts = [flash, ring, *puffs, *stones]
    first = math.ceil(b.frame)
    last = math.ceil(b.frame + blast.BLAST_S * timeline.fps)
    keyframe_visibility(parts, timeline.frame_start, hidden=True)
    keyframe_visibility(parts, first, hidden=False)
    keyframe_visibility(parts, last, hidden=True)
    for f in range(first, last + 1):
        t = (f - b.frame) / timeline.fps
        s = blast.state(t)
        _place(flash, f, scale=(blast.FLASH_M * s.flash,) * 3)
        _place(ring, f, scale=(s.ring.radius, s.ring.radius, s.ring.radius * looks.BLAST_RING_FLAT))
        fade_keys(ring_mat, ((f, s.ring.alpha),))
        fade_keys(puff_mat, ((f, s.puffs[0].alpha),))  # a pamacsok együtt oszlanak
        for obj, p in zip(puffs, s.puffs, strict=True):
            _place(obj, f, at=(p.x, p.y, p.z), scale=(p.radius,) * 3)
        for k, (obj, p) in enumerate(zip(stones, s.stones, strict=True)):
            _place(obj, f, at=tuple(p))
            if p.z > 0:  # a földön nem forog tovább
                obj.rotation_euler = (*(t * w for w in blast.stone_spin(k)), 0.0)
            obj.keyframe_insert("rotation_euler", frame=f)


def _place(obj, frame: int, *, at=None, scale=None) -> None:
    if at is not None:
        obj.location = at
        obj.keyframe_insert("location", frame=frame)
    if scale is not None:
        obj.scale = tuple(max(v, 1e-3) for v in scale)
        obj.keyframe_insert("scale", frame=frame)
