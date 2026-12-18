"""Renderbeállítások és képkockák kiírása."""

import time
from pathlib import Path

import bpy

from citylapse import blender_contract as names
from citylapse.timeline import Timeline

OVERLAY_SAMPLES = 8
AO_DISTANCE_M = 8.0  # a kontaktárnyék hatótávja (a nagyított házakhoz)
SHADOW_POOL_MB = "2048"  # az EEVEE árnyéktára (a legnagyobb választható; alapból 512)
WORLD_SAMPLES = 32  # EEVEE-minták a világképhez (kevesebb: gyorsabb, de zajosabb árnyék, DoF)


def configure_render(scene, timeline: Timeline, scale: int,
                     samples: int = WORLD_SAMPLES, resolution=(1920, 1080),
                     haze_scale: float = 1.0) -> None:
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x, scene.render.resolution_y = resolution  # 16:9 vagy 9:16
    scene.render.resolution_percentage = scale
    scene.render.fps = timeline.fps
    scene.frame_start, scene.frame_end = timeline.frame_start, timeline.frame_end
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_lock_interface = True  # a handler adatot módosít render közben
    scene.view_settings.view_transform = "Standard"  # tiszta, természetes színek (Latos)
    scene.eevee.taa_render_samples = samples
    # valódi kontaktárnyék (Paris PL3: a házak és fák ne „lebegjenek”): képtérbeli
    # horizontpásztázás a fénypróbás sugárkövetés mellett; rövid távolság, hogy a fekete
    # árnyékcsíkok (a tulajdonos panasza) ne jöjjenek vissza
    eevee = scene.eevee
    # Sydney k2 (kritika-sydney-k2 P1-1): a 80 km-es látótávolságon az 512 MB-os árnyéktár
    # betelt, és az árnyékcsempék kockánként véletlenül kimaradtak (álló kamerán villogás);
    # csak a nagyvárosi léptékben (Codex k2 #9: a kisváros memóriaigénye ne nőjön)
    if haze_scale > 1.0 and hasattr(eevee, "shadow_pool_size"):
        eevee.shadow_pool_size = SHADOW_POOL_MB
        # a tár egymagában nem volt elég; a kisebb felbontás kevesebb lapot kér (bugs/2026-11-09-
        # arnyektar-villogas.md: a felhős próbán 0,5-tel 27 → 2 villogó pár). Sydney k3 P1-4: a
        # 0,5 a 960×540-es próbán is betelt (13 113 / 8192 lap); a felbontás most a kép méretével
        # skálázódik (blender_contract.shadow_resolution_scale: 960×540-en 0,35, 1080p-n 0,175)
        if hasattr(eevee, "shadow_resolution_scale"):
            eevee.shadow_resolution_scale = names.shadow_resolution_scale(*resolution, scale)
    if hasattr(eevee, "use_raytracing"):
        eevee.use_raytracing = True
        eevee.ray_tracing_method = "PROBE"
        eevee.use_fast_gi = True
        eevee.fast_gi_distance = AO_DISTANCE_M


def copy_render_settings(src, dst) -> None:
    for attr in ("engine", "resolution_x", "resolution_y", "resolution_percentage", "fps",
                 "use_lock_interface"):
        setattr(dst.render, attr, getattr(src.render, attr))
    dst.render.image_settings.file_format = "PNG"
    dst.render.image_settings.color_mode = "RGBA"
    dst.view_settings.view_transform = "Standard"  # a feliratok színe ne torzuljon
    dst.frame_start, dst.frame_end = src.frame_start, src.frame_end
    # a feliratréteghez kevés minta és árnyék nélkül is elég (az alapérték 64 minta volna)
    dst.eevee.taa_render_samples = OVERLAY_SAMPLES
    if hasattr(dst.eevee, "use_shadows"):
        dst.eevee.use_shadows = False


def set_frame(scene: bpy.types.Scene, frame: int) -> None:
    """A kocka beállítása a beágyazott runtime set_frame-jével (k23, #234: az epilógus saját
    kockái a prológus tört időpontjában – Timeline.frame_position); runtime nélkül sima kocka."""
    fn = bpy.app.driver_namespace.get(names.SET_FRAME_KEY)
    if fn is None:
        scene.frame_set(frame)
    else:
        fn(scene, frame)


def render_frames(scenes: dict[str, bpy.types.Scene], frames: list[int], dest: Path, *,
                  name_by_frame: bool) -> None:
    """Minden jelenetet a saját alkönyvtárába renderel (world/, overlay/). Sorozatnál
    folytonos sorszám (0001, 0002, …), hogy az ffmpeg rést ne lásson lépésközzel sem."""
    spent = dict.fromkeys(scenes, 0.0)
    for idx, f in enumerate(frames, start=1):
        stem = f"{f if name_by_frame else idx:04d}"
        for sub, scene in scenes.items():
            t0 = time.perf_counter()
            set_frame(scene, f)
            scene.render.filepath = str(dest / sub / stem)
            bpy.ops.render.render(write_still=True, scene=scene.name)
            spent[sub] += time.perf_counter() - t0
    per = ", ".join(f"{sub} {s / max(len(frames), 1):.2f} s" for sub, s in spent.items())
    print(f"[citylapse] {len(frames)} képkocka: {dest} (kockánként: {per})", flush=True)
