"""Hidak: kőszínű hídpálya pillérekkel a víz fölött, a saját évüktől láthatóan
(citylapse.bridges)."""

import math

import bpy

from citylapse.bridges import deck_outline
from citylapse.looks import BRIDGE_CLEARANCE_M, BRIDGE_DECK_M, BRIDGE_PIER_M, BRIDGE_RGB
from citylapse.terrain import HeightGrid
from citylapse.timeline import Timeline

from .common import link, material


def _prism(verts, faces, ring, z0, z1) -> None:
    n, start = len(ring), len(verts)
    verts += [(x, y, z0) for x, y in ring] + [(x, y, z1) for x, y in ring]
    faces.append(tuple(range(start + n - 1, start - 1, -1)))  # alja
    faces.append(tuple(range(start + n, start + 2 * n)))  # teteje
    for i in range(n):
        k = (i + 1) % n
        faces.append((start + i, start + k, start + n + k, start + n + i))


def _piers(points, width) -> list[list[tuple[float, float]]]:
    """Pillérek alaprajza a középvonal mentén BRIDGE_PIER_M-enként."""
    out = []
    for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
        length = math.hypot(bx - ax, by - ay)
        if length == 0:
            continue
        ux, uy = (bx - ax) / length, (by - ay) / length
        for k in range(1, int(length // BRIDGE_PIER_M) + 1):
            cx, cy = ax + ux * k * BRIDGE_PIER_M, ay + uy * k * BRIDGE_PIER_M
            hw, hl = width * 0.6, 3.0
            out.append([(cx - uy * hw - ux * hl, cy + ux * hw - uy * hl),
                        (cx + uy * hw - ux * hl, cy - ux * hw - uy * hl),
                        (cx + uy * hw + ux * hl, cy - ux * hw + uy * hl),
                        (cx - uy * hw + ux * hl, cy + ux * hw + uy * hl)])
    return out


def build_bridges(bridges: list[dict], grid: HeightGrid, water_level: float,
                  exaggeration: float, timeline: Timeline) -> None:
    stone = material("Stone", BRIDGE_RGB, roughness=0.85)
    for i, b in enumerate(bridges):
        pts = [tuple(p) for p in b["points"]]
        ends = max(grid.sample(*pts[0]), grid.sample(*pts[-1]))
        deck_z = max(ends, water_level + BRIDGE_CLEARANCE_M * exaggeration)
        verts, faces = [], []
        _prism(verts, faces, deck_outline(pts, b["width"]), deck_z - BRIDGE_DECK_M, deck_z)
        for ring in _piers(pts, b["width"]):
            cx, cy = sum(p[0] for p in ring) / 4, sum(p[1] for p in ring) / 4
            if grid.sample(cx, cy) < water_level:  # csak a víz fölött
                _prism(verts, faces, ring, water_level - 3.0, deck_z - BRIDGE_DECK_M)
        mesh = bpy.data.meshes.new(f"Bridge{i}")
        mesh.from_pydata(verts, [], faces)
        mesh.materials.append(stone)
        obj = link(bpy.data.objects.new(f"Bridge{i}", mesh))
        # a híd évétől látszik (az idővonal előtti híd már az elején áll, a prológusban is)
        appear = timeline.frame_at(b["year"]) if b["year"] > timeline.keys[0][1] else None
        obj.hide_render = obj.hide_viewport = appear is not None
        obj.keyframe_insert("hide_render", frame=timeline.frame_start)
        obj.keyframe_insert("hide_viewport", frame=timeline.frame_start)
        if appear is not None:
            obj.hide_render = obj.hide_viewport = False
            obj.keyframe_insert("hide_render", frame=round(appear))
            obj.keyframe_insert("hide_viewport", frame=round(appear))
            # a nyitó visszatekerésben az éve előtt eltűnik (2026-11-02: a pestiskereszttel
            # együtt a hidak is a római évekig a képen maradtak)
            if (gone := timeline.prologue_gone_frame(b["year"])) is not None:
                obj.hide_render = obj.hide_viewport = True
                obj.keyframe_insert("hide_render", frame=gone)
                obj.keyframe_insert("hide_viewport", frame=gone)
