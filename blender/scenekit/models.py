"""Kész 3D modellek (assets/models/*.glb, CC0; tools/import_models.py készíti) a jelenetben: a
GLB egyszer töltődik be, a példányok a hálóját megosztják (9. kör, a tulajdonos: „nincs
blenderhez egy csomó kész modell … és akkor nem neked kellene feltalálnod a kotrógépet”).
A modellek egységesek: a hossztengely +Y (a jármű eleje), az alja z = 0, a közepe az origó."""

from pathlib import Path

import bpy

from .common import link

MODELS_DIR = Path(__file__).resolve().parents[2] / "assets" / "models"
_meshes: dict[tuple[str, str], bpy.types.Mesh] = {}


def _alive(mesh) -> bool:
    """A gyorsítótárazott háló még létezik-e (új fájl után a hivatkozás érvénytelen)."""
    try:
        return mesh is not None and mesh.name in bpy.data.meshes
    except ReferenceError:
        return False


def _source_mesh(name: str) -> bpy.types.Mesh:
    if not _alive(_meshes.get((name, ""))):
        before = set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=str(MODELS_DIR / f"{name}.glb"))
        new = [o for o in bpy.data.objects if o not in before]
        mesh = next((o.data for o in new if o.type == "MESH"), None)
        if mesh is None:
            raise ValueError(f"{name}.glb: nincs benne háló (tools/import_models.py)")
        mesh.name = f"Model_{name}"
        for o in new:  # az importált objektum nem kell, csak a hálója
            bpy.data.objects.remove(o)
        _meshes[(name, "")] = mesh
    return _meshes[(name, "")]


def model_mesh(name: str, material: bpy.types.Material | None = None) -> bpy.types.Mesh:
    """A modell hálója; `material` esetén egy másolat, amelynek minden lapja ezt az anyagot
    kapja (a beúszáshoz és a szürkítéshez a saját anyagunk kell)."""
    src = _source_mesh(name)
    if material is None:
        return src
    key = (name, material.name)
    if not _alive(_meshes.get(key)):
        mesh = src.copy()
        mesh.materials.clear()
        mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", [0] * len(mesh.polygons))
        _meshes[key] = mesh
    return _meshes[key]


def model_part(root, name: str, model: str, material: bpy.types.Material | None = None,
               scale: float = 1.0) -> bpy.types.Object:
    """A modell egy példánya a `root` gyermekeként (a gyökér helyzetét és irányát követi)."""
    obj = link(bpy.data.objects.new(name, model_mesh(model, material)))
    obj.parent, obj.scale = root, (scale, scale, scale)
    return obj
