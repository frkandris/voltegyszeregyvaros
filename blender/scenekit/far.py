"""A kétszintű LOD távoli szintje: dobozok egyetlen könnyű hálóban (Sydney k2, #347).

A `prepare_scene` a `far.bin`-be írja a dobozokat (citylapse/far.py, `FAR_FIELDS`: x, y, z,
half, height, year; float32). A háló numpy-jal épül (1 M doboz Python-listákkal percekig
tartana), és a részletes házak Grow node-csoportjával nő ki: ugyanazokat a pontattribútumokat
kapja, mint a `buildings.build_buildings` hálója. A hiányzó attribútumot a geometry nodes 0-nak
olvasná (a `gone_from` = 0 például azt jelentené, hogy a ház a 0. évtől eltűnt), ezért minden
attribútum a részletes ház alapértékét kapja.
"""

from pathlib import Path

import bpy
import numpy as np

from citylapse.far import FAR_FIELDS, FLAT_ROOF_FROM, ROOF_NEW_SRGB, ROOF_OLD_SRGB
from citylapse.focus import FOCUS_SLOTS, NEVER_WINDOW
from citylapse.ruins import NO_SWAP_FRAME
from citylapse.style import srgb_to_linear

from .buildings import NEVER_YEAR, ROOF_MAT, WALL_MAT, color_attribute_material
from .common import link

# falszínek (homokkő, vörös és barna tégla, vakolat) – a távolban csak a város összhatása
# számít; a tetőszínek (citylapse.far.ROOF_*_SRGB) a scene.json meta.far `roof_old`/`roof_new`
# mezőjével városonként felülírhatók (Sydney k3)
WALL_SRGB = [(0.78, 0.69, 0.53), (0.62, 0.38, 0.28), (0.52, 0.33, 0.26), (0.86, 0.84, 0.79),
             (0.74, 0.72, 0.68)]

# a doboz 8 csúcsa: 0–3 a talp, 4–7 a tető (az óramutatóval ellentétes sorrendben)
CORNERS = np.array([(-1, -1), (1, -1), (1, 1), (-1, 1)], dtype=np.float32)
FACES = np.array([(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (4, 5, 6, 7)],
                 dtype=np.int32)


def load_far(path: Path) -> np.ndarray:
    data = np.fromfile(path, dtype="<f4")
    return data.reshape(-1, len(FAR_FIELDS))


def _palette(srgb: list[tuple[float, float, float]]) -> np.ndarray:
    return np.array([(*srgb_to_linear(c), 1.0) for c in srgb], dtype=np.float32)


def build_far(path: Path, roof_old=None, roof_new=None) -> bpy.types.Object | None:
    rec = load_far(path)
    n = len(rec)
    if n == 0:
        return None
    x, y, z, half, h, year = (rec[:, i] for i in range(len(FAR_FIELDS)))
    co = np.empty((n, 8, 3), dtype=np.float32)
    co[:, :4, 0] = x[:, None] + CORNERS[None, :, 0] * half[:, None]
    co[:, :4, 1] = y[:, None] + CORNERS[None, :, 1] * half[:, None]
    co[:, 4:, :2] = co[:, :4, :2]
    co[:, :4, 2] = z[:, None]
    co[:, 4:, 2] = (z + h)[:, None]
    loops = (FACES[None, :, :] + 8 * np.arange(n, dtype=np.int32)[:, None, None]).ravel()

    mesh = bpy.data.meshes.new("FarBuildings")
    mesh.vertices.add(8 * n)
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.loops.add(len(loops))
    mesh.loops.foreach_set("vertex_index", loops)
    mesh.polygons.add(5 * n)
    mesh.polygons.foreach_set("loop_start", np.arange(0, len(loops), 4, dtype=np.int32))
    mesh.update(calc_edges=True)
    mesh.materials.append(color_attribute_material("Wall", roughness=0.8, mask_attr="keep"))
    mesh.materials.append(color_attribute_material("Roof", roughness=0.65, mask_attr="keep"))
    mat = np.tile(np.array([WALL_MAT] * 4 + [ROOF_MAT], dtype=np.int32), n)
    mesh.polygons.foreach_set("material_index", mat)

    per_vert = {  # a részletes házak alapértékei (buildings.build_buildings)
        "year": year, "grow": 0.0, "regrow": 0.0, "sink": 0.0, "rise": 0.0, "rewood": 0.0,
        "burnt": 0.0, "abandoned": 0.0, "burn_from": NEVER_YEAR, "base_z": z, "tall": h,
        "eave": z + h, "slope_top": 0.0, "gone_from": NEVER_YEAR, "wood_until": -NEVER_YEAR,
        "wood_until_frame": NO_SWAP_FRAME, "rebuild": year,
        **{f"focus_a{k}": NEVER_WINDOW[0] for k in range(FOCUS_SLOTS)},
        **{f"focus_b{k}": NEVER_WINDOW[1] for k in range(FOCUS_SLOTS)},
    }
    for name, value in per_vert.items():
        arr = (np.repeat(value.astype(np.float32), 8) if isinstance(value, np.ndarray)
               else np.full(8 * n, value, dtype=np.float32))
        mesh.attributes.new(name, "FLOAT", "POINT").data.foreach_set("value", arr)
    mesh.attributes.new("keep", "FLOAT", "FACE").data.foreach_set(
        "value", np.zeros(5 * n, dtype=np.float32))

    idx = np.arange(n)
    walls = _palette(WALL_SRGB)[(idx * 7919) % len(WALL_SRGB)]
    old, new = _palette(roof_old or ROOF_OLD_SRGB), _palette(roof_new or ROOF_NEW_SRGB)
    roofs = np.where((year >= FLAT_ROOF_FROM)[:, None], new[(idx * 104729) % len(new)],
                     old[(idx * 104729) % len(old)])
    face_rgb = np.stack([walls] * 4 + [roofs], axis=1)  # (n, 5, 4)
    corner_rgb = np.repeat(face_rgb, 4, axis=1)  # laponként 4 sarok
    col = mesh.color_attributes.new("col", "BYTE_COLOR", "CORNER")
    col.data.foreach_set("color", corner_rgb.ravel())
    mesh.update()
    return link(bpy.data.objects.new("FarBuildings", mesh))
