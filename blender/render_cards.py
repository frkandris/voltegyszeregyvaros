"""Nyitó- és záróképernyő renderelése PNG-be (a compose.py fűzi a videóhoz).

Használat:
  blender -b -P blender/render_cards.py -- data/<város>/cards.json --out out/<város>/cards
A szövegeket a prepare_scene.py írja (citylapse.cards); a címkártya átlátszó hátterű (a
teaser-képre kerül), a záróképernyő sötét hátterű.
"""

import argparse
import json
import sys
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "blender"))

from scenekit.common import link  # noqa: E402
from scenekit.overlay import fading_material, outline_material, outlined_text  # noqa: E402

from citylapse.cards import wrap_card  # noqa: E402

DIST = 10.0  # a szövegsík távolsága a kamerától
SIZES = {"big": 0.085, "mid": 0.040, "small": 0.020, "head": 0.024, "line": 0.017,
         "credit": 0.016}
GAPS = {"big": 0.06, "mid": 0.035, "small": 0.03, "head": 0.034, "line": 0.026, "credit": 0.024}
CREDITS_Y = -0.205  # a záró kihúzás forrássorai alul (issue #36), a HUD sávja fölött
# záróképernyő: balra igazított, keskeny hasáb; a jobb ~45% a YouTube-zárólemezeké (kritika-2)
END_SIZES = {"big": 0.050, "small": 0.013, "head": 0.019, "line": 0.0145}
END_GAPS = {"big": 0.06, "small": 0.03, "head": 0.031, "line": 0.0205}
END_LEFT, END_WRAP = -0.46, {"line": 74, "small": 90}
VERTICAL_ZOOM = 0.289 / 0.514  # 9:16-on a kép szélessége ennyiszerese a 16:9-ének


def render_card(lines, out: Path, *, scale: int, transparent: bool, sizes=SIZES, gaps=GAPS,
                left: float | None = None, resolution=(1920, 1080), zoom: float = 1.0,
                center_y: float = 0.0) -> None:
    """`zoom`: a szövegek méretszorzója (függőleges képen a keskenyebb szélességhez)."""
    scene = bpy.data.scenes.new(out.stem)
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x, scene.render.resolution_y = resolution
    scene.render.resolution_percentage = scale
    scene.render.film_transparent = transparent
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.view_settings.view_transform = "Standard"
    world = bpy.data.worlds.new(out.stem)
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.012, 0.014, 0.02, 1)
    scene.world = world
    cam = link(bpy.data.objects.new(f"{out.stem}Cam", bpy.data.cameras.new(out.stem)), scene)
    cam.data.lens = 35.0
    scene.camera = cam
    white = fading_material(f"{out.stem}Text")
    edge = outline_material(f"{out.stem}Edge", fading=True)
    sizes = {k: v * zoom for k, v in sizes.items()}
    gaps = {k: v * zoom for k, v in gaps.items()}
    total = sum(gaps[s] for _, s in lines)
    y = total / 2 + center_y * zoom
    x, align = (0.0, "CENTER") if left is None else (left * zoom, "LEFT")
    for i, (text, style) in enumerate(lines):
        y -= gaps[style] / 2
        # a főcím-sorok antikvával (Cinzel), minden más a keskeny UI-betűvel
        outlined_text(f"{out.stem}{i}", text, sizes[style] * DIST, mat=white, align=align,
                      parent=cam, location=(x * DIST, y * DIST, -DIST), scene=scene,
                      outline=edge, font_kind="title" if style == "big" else "ui")
        y -= gaps[style] / 2
    scene.render.filepath = str(out)
    with bpy.context.temp_override(scene=scene):
        bpy.ops.render.render(write_still=True, scene=scene.name)


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("spec", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--scale", type=int, default=100)
    args = ap.parse_args(argv)
    spec = json.loads(args.spec.read_text())
    args.out.mkdir(parents=True, exist_ok=True)
    # függőleges (TikTok) képen a szöveg a keskenyebb szélességhez kicsinyítve
    fmt = {"resolution": (1080, 1920), "zoom": VERTICAL_ZOOM} \
        if spec.get("format") == "vertical" else {}
    render_card(spec["title"], args.out / "title.png", scale=args.scale, transparent=True, **fmt)
    if spec.get("hook"):  # a hook-nyitás felirata a mai városon (átlátszó)
        render_card(spec["hook"], args.out / "hook.png", scale=args.scale, transparent=True,
                    **fmt)
    if spec.get("credits"):  # a források a záró kihúzás alatt (issue #36), átlátszó
        render_card(spec["credits"], args.out / "credits.png", scale=args.scale,
                    transparent=True, center_y=CREDITS_Y, **fmt)
    render_card(wrap_card(spec["end"], END_WRAP), args.out / "end.png", scale=args.scale,
                transparent=False, sizes=END_SIZES, gaps=END_GAPS, left=END_LEFT, **fmt)


main()
