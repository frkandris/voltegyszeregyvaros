"""Feliratok: kamerához rögzített Overlay-jelenet, zászló, ikon, helyszínfeliratok."""

import math
from pathlib import Path

import bpy

from citylapse import blender_contract as names
from citylapse import labels as labels_mod
from citylapse.flags import flag_rects
from citylapse.photos import PHOTO_BORDER, cover_offset
from citylapse.terrain import HeightGrid
from citylapse.timeline import Label

from .common import (
    CAPTION_SOFT_OUTLINE_WIDTH,
    CLIP_START_M,
    OUTLINE_RGB,
    OUTLINE_WIDTH,
    OVERLAY_DIST,
    OVERLAY_LENS_MM,
    link,
    material,
    transparent_material,
)
from .render import copy_render_settings

REPO = Path(__file__).resolve().parents[2]
LABEL_SIZE_M, LABEL_LIFT_M = 30.0, 25.0  # rövidebb tű (kritika-k5 P2-20, k6 P2-9)


FONTS = {  # mind OFL, a .blend-be csomagolva (más gépen is ugyanígy néz ki)
    # karcsúbb, elegánsabb Regular (a tulajdonos, 4. kör: a SemiBold „nagyon tömzsi” volt)
    "ui": REPO / "assets" / "fonts" / "BarlowCondensed-Regular.ttf",  # HUD, feliratok
    # a főcím is karcsú (kritika-k5 P2-12, a tulajdonos: karcsú betű), ritkítva
    "title": REPO / "assets" / "fonts" / "BarlowCondensed-Light.ttf",
    # az évszám és a lakosság kicsit erősebb (kritika-k4 P2-2: Regularon vékony a nagy szám)
    "year": REPO / "assets" / "fonts" / "BarlowCondensed-Medium.ttf",
}


def font(kind: str = "ui") -> bpy.types.VectorFont:
    """A keskeny, talp nélküli Barlow Condensed (jól olvasható kicsiben, telefonon is), a
    főcímhez a Cinzel – a kritika és a vágás/ütem-kutatás javaslata."""
    name = FONTS[kind].stem
    if (f := bpy.data.fonts.get(name)) is None:
        f = bpy.data.fonts.load(str(FONTS[kind]))
        f.name = name
        f.pack()
    return f


def text_object(name: str, body: str, size: float, *, align="LEFT", parent=None,
                location=(0, 0, 0), mat=None, scene=None,
                align_y="CENTER", font_kind: str = "ui") -> bpy.types.Object:
    curve = bpy.data.curves.new(name, "FONT")
    curve.font = font(font_kind)
    curve.body = body
    curve.size = size
    curve.space_character = TITLE_SPACING if font_kind == "title" else LETTER_SPACING
    curve.align_x = align
    curve.align_y = align_y
    if mat:
        curve.materials.append(mat)
    obj = link(bpy.data.objects.new(name, curve), scene)
    obj.parent = parent
    obj.location = location
    obj.visible_shadow = False  # a lebegő felirat ne vessen árnyékot a tájra (szellemkép)
    return obj


def outline_material(name: str = "Outline", fading: bool = False) -> bpy.types.Material:
    if (mat := bpy.data.materials.get(name)) is not None:
        return mat
    mat = material(name, OUTLINE_RGB, roughness=1.0, emission=OUTLINE_RGB, haze=False)
    if fading:
        mat.surface_render_method = "BLENDED"
    return mat


def plate_material(name: str) -> bpy.types.Material:
    """Félig átlátszó sötét hátlap (felirat mögé); az átlátszóságát a runtime állítja."""
    mat = material(name, PLATE_RGB, roughness=1.0, emission=PLATE_RGB, strength=1.0, haze=False)
    mat.surface_render_method = "BLENDED"
    mat.node_tree.nodes["Principled BSDF"].inputs["Alpha"].default_value = names.PLATE_ALPHA
    return mat


PLATE_RGB = (0.02, 0.025, 0.03)


def fading_material(name: str) -> bpy.types.Material:
    """Fehér szövegszín, amelynek átlátszóságát a runtime állítja (áttűnő fejezetcím)."""
    mat = material(name, (1, 1, 1), emission=(1, 1, 1), haze=False)
    mat.surface_render_method = "BLENDED"
    return mat


TEXT_BOLDEN = 0.0  # a betűméret arányában (4. kör: nincs vastagítás, a hátlap visz)
TITLE_SPACING = 1.25  # a főcím ritkított verzál
LETTER_SPACING = 1.06  # enyhén ritkított betűköz: karcsúbb, levegősebb hatás


def outlined_text(name: str, body: str, size: float, *, mat, align="LEFT", parent=None,
                  location=(0, 0, 0), scene=None, outline: bpy.types.Material | None = None,
                  align_y="CENTER", font_kind: str = "ui",
                  width: float = OUTLINE_WIDTH) -> bpy.types.Object:
    """Fehér szöveg mögötte 8 irányba eltolt sötét másolattal (körvonal), hogy fehér háttér
    (házfalak, ég) előtt is olvasható legyen. A másolatok a szöveg gyerekei: vele mozognak,
    vele fordulnak; a runtime a nevük alapján (blender_contract.outlines) frissíti őket."""
    txt = text_object(name, body, size, align=align, parent=parent, location=location,
                      mat=mat, scene=scene, align_y=align_y, font_kind=font_kind)
    txt.data.offset = size * TEXT_BOLDEN  # vastagabb betű (Latos), a görbe kontúrja kifelé tolva
    d = size * width
    for k, copy in enumerate(names.outlines(name)):
        a = 2 * math.pi * k / names.OUTLINE_COPIES
        text_object(copy, body, size, align=align, parent=txt, mat=outline or outline_material(),
                    location=(d * math.cos(a), d * math.sin(a), -size * 0.02), scene=scene,
                    align_y=align_y, font_kind=font_kind)
    return txt


BAND_ALPHA_NODE = "BandAlpha"


def _soften(mat, alpha: float, *, top: bool = True, center_x: bool = False) -> None:
    """Lágy szélű sáv: a jobb széle felé elhalványul, és a felső (`top`), illetve mindkét
    vízszintes széle (`top=False`) felé is, így nincs kemény vízszintes határ (kritika-ej1
    P1-2: „PowerPoint-hatás”), és a sötétítés a bal lenti szövegblokk mögött a legerősebb."""
    nt = mat.node_tree
    coords = nt.nodes.new("ShaderNodeTexCoord")
    xyz = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(coords.outputs["Generated"], xyz.inputs[0])
    y = xyz.outputs["Y"]
    if not top:  # mindkét szél: a középvonaltól mért távolság (0 középen, 1 a széleken)
        centered = nt.nodes.new("ShaderNodeMath")
        centered.operation = "SUBTRACT"
        centered.inputs[1].default_value = 0.5
        nt.links.new(y, centered.inputs[0])
        dist = nt.nodes.new("ShaderNodeMath")
        dist.operation = "ABSOLUTE"
        nt.links.new(centered.outputs[0], dist.inputs[0])
        twice = nt.nodes.new("ShaderNodeMath")
        twice.operation = "MULTIPLY"
        twice.inputs[1].default_value = 2.0
        nt.links.new(dist.outputs[0], twice.inputs[0])
        y = twice.outputs[0]
    x = xyz.outputs["X"]
    if center_x:  # középre igazított sáv: mindkét oldal felé halványul (5. kör: felső cím)
        cx = nt.nodes.new("ShaderNodeMath")
        cx.operation = "SUBTRACT"
        cx.inputs[1].default_value = 0.5
        nt.links.new(x, cx.inputs[0])
        ax = nt.nodes.new("ShaderNodeMath")
        ax.operation = "ABSOLUTE"
        nt.links.new(cx.outputs[0], ax.inputs[0])
        x2 = nt.nodes.new("ShaderNodeMath")
        x2.operation = "MULTIPLY"
        x2.inputs[1].default_value = 2.0
        nt.links.new(ax.outputs[0], x2.inputs[0])
        x = x2.outputs[0]
    ramps = []
    for value, lo, hi, end in ((y, 0.45 if top else 0.25, 1.0, 0.0),
                               (x, 0.40 if not center_x else 0.35, 1.0,
                                0.25 if not center_x else 0.0)):
        ramp = nt.nodes.new("ShaderNodeMapRange")
        ramp.interpolation_type = "SMOOTHSTEP"
        ramp.clamp = True
        ramp.inputs["From Min"].default_value, ramp.inputs["From Max"].default_value = lo, hi
        ramp.inputs["To Min"].default_value, ramp.inputs["To Max"].default_value = 1.0, end
        nt.links.new(value, ramp.inputs["Value"])
        ramps.append(ramp)
    mul = nt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    nt.links.new(ramps[0].outputs["Result"], mul.inputs[0])
    nt.links.new(ramps[1].outputs["Result"], mul.inputs[1])
    scale = nt.nodes.new("ShaderNodeMath")
    scale.name = BAND_ALPHA_NODE  # a runtime ezt állítja (_set_alpha), nem a BSDF-et
    scale.operation = "MULTIPLY"
    scale.inputs[1].default_value = alpha
    nt.links.new(mul.outputs[0], scale.inputs[0])
    nt.links.new(scale.outputs[0], nt.nodes["Principled BSDF"].inputs["Alpha"])


def band(name: str, cam, scene, *, cy: float, h: float, alpha: float,
         soft: bool = False, top: bool = True, center_x: bool = False,
         cx: float = 0.0, w: float = 1.1, rgb=(0.02, 0.02, 0.03)) -> bpy.types.Object:
    """Félig átlátszó sötét sáv a kamera előtt (koordináták 1 m-es távolságra értve);
    `soft`: elhalványuló felső és jobb széllel (_soften). Szfv k12 (#523): `cx`, `w` – a
    HUD-szövegek alátétje (blender_contract.hud_plates) nem teljes szélességű."""
    k = OVERLAY_DIST
    w, h, cy, cx = w * k, h * k, cy * k, cx * k
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(cx - w / 2, cy - h / 2, 0), (cx + w / 2, cy - h / 2, 0),
                      (cx + w / 2, cy + h / 2, 0), (cx - w / 2, cy + h / 2, 0)], [],
                     [(0, 1, 2, 3)])
    mat = transparent_material(name, rgb, alpha)
    if soft:
        _soften(mat, alpha, top=top, center_x=center_x)
    mesh.materials.append(mat)
    obj = link(bpy.data.objects.new(name, mesh), scene)
    obj.parent = cam
    obj.location = (0, 0, -k * 1.002)
    return obj


FLAG_W, FLAG_H = names.FLAG_W, names.FLAG_H  # a zászló mérete 1 m-es távolságra értve


def flat_mesh(name: str, polys: list[list[tuple[float, float]]], mat, scene, parent,
               location) -> bpy.types.Object:
    verts, faces = [], []
    for poly in polys:
        faces.append(tuple(range(len(verts), len(verts) + len(poly))))
        verts += [(x, y, 0.0) for x, y in poly]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.materials.append(mat)
    obj = link(bpy.data.objects.new(name, mesh), scene)
    obj.parent, obj.location = parent, location
    return obj


def build_flags(eras, cam, scene, x: float, y: float) -> bool:
    """Korszakonként egy sávos zászló sötét kerettel (Latos); a runtime mindig csak az
    aktuálisat mutatja. Igaz, ha van legalább egy zászló."""
    k, any_flag = OVERLAY_DIST, False
    w, h = FLAG_W * k, FLAG_H * k
    for i, era in enumerate(eras):
        if not era.flag:
            continue
        any_flag = True
        root = link(bpy.data.objects.new(names.flag(i), None), scene)
        root.parent, root.location = cam, (x * k, y * k - h / 2, -k)
        for j, (x0, y0, x1, y1, rgb) in enumerate(flag_rects(era.flag)):
            mat = material(f"Flag{i}_{j}", rgb, emission=rgb, haze=False)
            flat_mesh(f"Flag{i}_{j}", [[(x0 * w, y0 * h), (x1 * w, y0 * h), (x1 * w, y1 * h),
                                          (x0 * w, y1 * h)]], mat, scene, root, (0, 0, 0))
        e = 0.06 * h
        flat_mesh(f"Flag{i}_edge", [[(-e, -e), (w + e, -e), (w + e, h + e), (-e, h + e)]],
                   outline_material(), scene, root, (0, 0, -0.002 * k))
    return any_flag


def build_person_icon(cam, scene, x: float, y: float, mat) -> None:
    """Ember-ikon (fej + váll) sötét körvonallal, a lakosságszám előtt (Latos)."""
    k = OVERLAY_DIST
    r_head, r_body = 0.0032 * k, 0.0060 * k

    def disk(cx, cy, r, start=0.0, end=2 * math.pi, n=20):
        return [(cx + r * math.cos(start + (end - start) * t / n),
                 cy + r * math.sin(start + (end - start) * t / n)) for t in range(n + 1)]

    shape = [disk(0, 0.0045 * k, r_head), disk(0, -0.0045 * k, r_body, 0, math.pi)]
    root = flat_mesh(names.POPULATION_ICON, shape, mat, scene, cam, (x * k, y * k, -k))
    edge = flat_mesh(names.POPULATION_ICON + "Edge", shape, outline_material(), scene, root,
                      (0, 0, -0.002 * k))
    edge.scale = (1.35, 1.25, 1.0)


def build_overlay_scene(world_scene: bpy.types.Scene, title: str, eras=(),
                        lay: names.Layout | None = None, tagline: str = "",
                        caption_band: bool = True):
    """Külön jelenet a kamerához rögzített feliratoknak, átlátszó háttérrel és DoF nélkül,
    a világkamerától független, rögzített objektívvel (OVERLAY_LENS_MM). A szövegek
    OVERLAY_DIST méterre vannak; a koordináták 1 m-es távolságra értendők (35 mm-nél ott
    ~1,03 × 0,58 m látszik)."""
    scene = bpy.data.scenes.new(names.OVERLAY_SCENE)
    copy_render_settings(world_scene, scene)
    scene.render.film_transparent = True
    cam = link(bpy.data.objects.new("OverlayCamera", bpy.data.cameras.new("OverlayCamera")),
               scene)
    cam.data.lens = OVERLAY_LENS_MM
    cam.data.clip_start = CLIP_START_M
    scene.camera = cam
    lay = lay or names.layout(None)
    scene[names.LAYOUT_PROP] = world_scene[names.LAYOUT_PROP] = next(
        n for n, v in names.LAYOUTS.items() if v is lay)
    white = material("Overlay", (1, 1, 1), emission=(1, 1, 1), haze=False)
    k = OVERLAY_DIST
    # sötét sáv a felső HUD mögött (évszám, korszak, lakosság olvasható világos égen is)
    band(names.HUD_BAND, cam, scene, cy=lay.hud_band[0], h=lay.hud_band[1],
         alpha=names.HUD_BAND_ALPHA, soft=lay.soft_bands)
    # Szfv k12 (#523, kritika-szekesfehervar-k11 HUD 2., 3.: a fehér népességszám és korszak
    # világos utcán, tarka városképen elveszett): lágy szélű sötét alátét mögöttük
    for name, (pcx, pcy, pw, ph) in names.hud_plates(lay).items():
        band(name, cam, scene, cy=pcy, h=ph, cx=pcx, w=pw, alpha=names.HUD_PLATE_ALPHA,
             soft=True, top=False, center_x=True)
    # Szfv k12 (#526a): a megállás jele az évszám alatti vonal (timeline.year_stop_mark); a runtime
    # úszatja be (timeline.year_rule), különben rejtett
    if (rule := names.year_rule_box(lay)) is not None:
        bsdf = band(names.YEAR_RULE, cam, scene, cy=rule[1], h=rule[3], cx=rule[0], w=rule[2],
                    alpha=names.YEAR_RULE_ALPHA, rgb=(1.0, 1.0, 1.0)
                    ).data.materials[0].node_tree.nodes["Principled BSDF"]
        bsdf.inputs["Emission Color"].default_value = (1.0, 1.0, 1.0, 1.0)  # mint az évszám
        bsdf.inputs["Emission Strength"].default_value = 1.0
    band(names.BANNER_BAND, cam, scene, cy=lay.banner_band[0], h=lay.banner_band[1], alpha=0.22)
    # sötét sáv a fejezetcím mögött (olvashatóság világos háttér előtt); a runtime áttűnteti
    # Sydney k3 P2-7 (`output.caption_band`: false): sáv nélkül, vastagabb körvonallal (lent); a
    # runtime a hiányzó sáv anyagát és objektumát kihagyja (_set_alpha, bpy.data.objects.get)
    if caption_band:
        band(names.CAPTION_BAND, cam, scene, cy=lay.caption_band[0], h=lay.caption_band[1],
             alpha=names.CAPTION_BAND_ALPHA, soft=lay.soft_bands, top=False,
             center_x=lay.aligns.get("caption") == "CENTER")
    # látványosság-felirat (a Konstantinápoly-timelapse mintájára): két vékony vonal
    (rule_w, top, bottom), rule_h = lay.rule, 0.0011
    flat_mesh(names.BANNER_RULES, [[(x * k, y * k) for x, y in rect] for rect in (
        [(-rule_w, top), (rule_w, top), (rule_w, top + rule_h), (-rule_w, top + rule_h)],
        [(-rule_w, bottom - rule_h), (rule_w, bottom - rule_h), (rule_w, bottom),
         (-rule_w, bottom)])], white, scene, cam, (0, 0, -k))
    # Latos-elrendezés: bal fent korszak (+ városnév), jobb fent évszám + lakosság,
    # lent középen fejezetcím és alcím; fent középen a kiemelés-sáv (Civ-elem)
    caption_mat = fading_material(names.CAPTION_MATERIALS[0])
    caption_edge = outline_material(names.CAPTION_MATERIALS[1], fading=True)
    (ex, ey), era_size = lay.era
    era_x = names.era_text_x(lay, build_flags(eras, cam, scene, ex, ey))
    _, pop_size = lay.population
    hud_mat = fading_material(names.HUD_MATERIALS[0])
    hud_edge = outline_material(names.HUD_MATERIALS[1], fading=True)
    # saját anyagú HUD-szövegek (blender_contract.HUD_TEXT_MATERIALS; review Fowler 11): az évszám
    # a megállókon egyedül halványul (k21, P2-2), a lakosságszám a filmben megjelenve beúszik
    # (TikTok-k3, #292); a runtime ugyanebből a szótárból írja az átlátszóságukat
    own = {key: (fading_material(mats[0]), outline_material(mats[1], fading=True))
           for key, mats in names.HUD_TEXT_MATERIALS.items()}
    # az ember-ikon is áttűnik (review k6), a számmal együtt úszik be
    build_person_icon(cam, scene, names.icon_x("27 534", lay), names.icon_y(lay),
                      own[names.POPULATION][0])
    for key, body, size, align, (x, y) in (
        (names.ERA, "", era_size, "LEFT", (era_x, ey)),
        (names.TITLE, title, lay.title[1], "LEFT", lay.title[0]),
        (names.YEAR, "", lay.year[1], "RIGHT", lay.year[0]),
        (names.POPULATION, "", pop_size, "RIGHT", lay.population[0]),
        (names.BANNER, "", lay.banner[1], "CENTER", lay.banner[0]),
        (names.CAPTION, "", lay.caption[1], "CENTER", lay.caption[0]),
        (names.SUBTITLE, "", lay.subtitle[1], "CENTER", lay.subtitle[0]),
    ):
        align = lay.aligns.get(key.lower(), align)  # pl. függőlegesen középre az évszám
        if key in own:
            mat, edge = own[key]
        elif key in (names.CAPTION, names.SUBTITLE):
            mat, edge = caption_mat, caption_edge
        elif key == names.ERA:
            mat, edge = hud_mat, hud_edge
        else:
            mat, edge = white, None
        soft = not caption_band and key in (names.CAPTION, names.SUBTITLE)
        outlined_text(key, body, size * k, mat=mat, align=align,
                      parent=cam, location=(x * k, y * k, -k), scene=scene, outline=edge,
                      font_kind="year" if key in (names.YEAR, names.POPULATION) else "ui",
                      width=CAPTION_SOFT_OUTLINE_WIDTH if soft else OUTLINE_WIDTH)
    for key, body, ((x, y), size), kind, mats in (
            (names.PROLOGUE_TITLE, title.upper(), lay.prologue_title, "title",
             names.PROLOGUE_MATERIALS),
            (names.PROLOGUE_YEAR, "", lay.prologue_year, "year",
             names.PROLOGUE_YEAR_MATERIALS)):  # az évszám külön úszik be (k18, #121)
        outlined_text(key, body, size * k, mat=fading_material(mats[0]), align="CENTER",
                      parent=cam, location=(x * k, y * k, -k), scene=scene, font_kind=kind,
                      outline=outline_material(mats[1], fading=True))
    # TikTok-k2 (#266, kritika-tiktok-k1 P1-1): horogsor a középső városnév fölött
    # (`meta.prologue_tagline`, csak az ezt tartó elrendezésben); a városnév anyagán, vele úszik
    if tagline and lay.prologue_tagline is not None:
        (x, y), size = lay.prologue_tagline
        outlined_text(names.PROLOGUE_TAGLINE, tagline.upper(), size * k,
                      mat=bpy.data.materials[names.PROLOGUE_MATERIALS[0]], align="CENTER",
                      parent=cam, location=(x * k, y * k, -k), scene=scene, font_kind="ui",
                      outline=bpy.data.materials[names.PROLOGUE_MATERIALS[1]])
    banner = bpy.data.objects[names.BANNER]
    for obj in (banner, *(bpy.data.objects[n] for n in names.outlines(names.BANNER))):
        obj.data.space_character = 1.3  # ritkított verzál
    return scene


def build_labels(labels: list[Label], grid: HeightGrid, cam: bpy.types.Object, scene,
                 lift: float, lay: names.Layout | None = None) -> None:
    """Helyszínfeliratok az Overlay jelenetben (nem hat rájuk a DoF, a pára, nem vetnek
    árnyékot): a runtime képkockánként kivetíti a világbeli helyüket a képre
    (labels.project); a tű egy vékony függőleges sáv a talajpont és a felirat alja között.
    A világbeli hely a felirat-objektum WORLD_POS_KEY tulajdonsága."""
    k = OVERLAY_DIST
    for i, lb in enumerate(labels):
        mat_name, edge_name = names.label_materials(i)
        mat = fading_material(mat_name)
        txt = outlined_text(names.label(i), lb.text,
                            (lay or names.layout(None)).label_size * k, mat=mat,
                            align="CENTER", parent=cam, location=(0, 0, -k), scene=scene,
                            outline=outline_material(edge_name, fading=True), align_y="BOTTOM")
        if lb.fact:  # Szfv k17 (#565): a ténysor a név alatt, vele mozog és tűnik át
            size = (lay or names.layout(None)).label_size * k
            outlined_text(names.label_fact(i), lb.fact, labels_mod.FACT_SCALE * size, mat=mat,
                          align="CENTER", parent=txt, scene=scene, align_y="BOTTOM",
                          location=(0, -labels_mod.FACT_DROP * size, 0),
                          outline=bpy.data.materials[edge_name])
        ground = grid.sample(lb.x, lb.y) + lb.base_m  # a tű talppontja (pl. az állomás teteje)
        txt[names.WORLD_POS_KEY] = [lb.x, lb.y, ground + lift + lb.lift_m, ground]
        # sötét hátlap a felirat mögött (a tulajdonos: hátlap nélkül egybefolyik a képpel);
        # a felirat gyereke: vele mozog és rejtődik, az anyagát a runtime áttűnteti
        size = (lay or names.layout(None)).label_size * k
        x0, y0, x1, y1 = labels_mod.label_box(0.0, 0.0, lb.lines, size)
        pad = 0.35 * size - labels_mod.LABEL_OUTLINE
        half_w = (x1 - x0) / 2 - labels_mod.LABEL_OUTLINE + 0.45 * size
        bottom, top = y0 - pad, y1 + pad
        plate = flat_mesh(names.label_plate(i),
                          [[(-half_w, bottom), (half_w, bottom), (half_w, top), (-half_w, top)]],
                          plate_material(names.label_plate_material(i)), scene, txt,
                          (0, 0, -0.03 * size))
        plate.visible_shadow = False
        w = 0.0011 * k
        pin = flat_mesh(names.label_pin(i), [[(-w / 2, 0), (w / 2, 0), (w / 2, 1), (-w / 2, 1)]],
                        mat, scene, cam, (0, 0, -k * 1.001))
        pin.visible_shadow = False


def build_photos(captions, scene_dir: Path, cam: bpy.types.Object, scene,
                 lay: names.Layout | None = None) -> None:
    """Archív fotók „nyomatként” (citylapse.photos): fehér keretes, árnyékos kártya a kép
    jobb oldalán, alatta a szerző és a licenc. A runtime a fejezet ideje alatt úsztatja
    be és ki (photos.card_pose); a kép a .blend-be csomagolva."""
    k = OVERLAY_DIST
    lay = lay or names.layout(None)
    ax, ay = lay.photo_anchor
    for i, cap in enumerate(captions):
        if not cap.photo:
            continue
        img = bpy.data.images.load(str(scene_dir / cap.photo["file"]))
        img.pack()
        w_px, h_px = img.size
        img_mat, frame_mat, shadow_mat, credit_mat, credit_edge = names.photo_materials(i)
        cx, cy = lay.credit
        credit_text = outlined_text(names.photo_credit(i), cap.photo["credit"], 0.0125 * k,
                                    mat=bpy.data.materials.get(credit_mat)
                                    or fading_material(credit_mat), align="RIGHT", parent=cam,
                                    location=(cx * k, cy * k, -k * 0.995), scene=scene,
                                    outline=outline_material(credit_edge, fading=True))
        # mai fotó: a néző ne higgye korabelinek – külön, nagyobb címke a forrássor fölött, a
        # gyereke (vele rejtődik), az anyaga is közös (vele úszik be) – kritika-2, kritika-4
        outlined_text(names.photo_today(i), cap.photo.get("label") or names.PHOTO_TODAY,
                      0.024 * k,
                      mat=bpy.data.materials[credit_mat], align="RIGHT", parent=credit_text,
                      location=(0.0, 0.026 * k, 0.0), scene=scene,
                      outline=bpy.data.materials[credit_edge])
        if cap.photo.get("mode") in ("match", "fade"):  # teljes képes (fade: a kamera fent marad)
            root = build_matched_photo(i, img, cam, scene,
                                       tuple(cap.photo.get("focus", (0.5, 0.5))),
                                       frame_half=lay.frame_half)
            root[names.PHOTO_MODE_KEY] = cap.photo["mode"]
            continue
        h = lay.photo_height * k
        w = h * w_px / max(h_px, 1)
        b = PHOTO_BORDER * k  # a nyomat fehér széle (photos.card_exit_dx is ezzel számol)
        root = link(bpy.data.objects.new(names.photo(i), None), scene)
        root.parent, root.location = cam, (ax * k, ay * k, -k * 0.995)
        root[names.PHOTO_WIDTH_KEY] = w + 2 * b
        root[names.PHOTO_MODE_KEY] = "card"

        def rect(cx, cy, rw, rh):
            return [(cx - rw / 2, cy - rh / 2), (cx + rw / 2, cy - rh / 2),
                    (cx + rw / 2, cy + rh / 2), (cx - rw / 2, cy + rh / 2)]
        shadow = transparent_material(shadow_mat, (0.0, 0.0, 0.0), names.PHOTO_SHADOW_ALPHA)
        flat_mesh(f"{names.photo(i)}Shadow", [rect(0.012 * k, -0.014 * k, w + 2 * b, h + 2 * b)],
                  shadow, scene, root, (0, 0, -0.002 * k))
        flat_mesh(f"{names.photo(i)}Frame", [rect(0, 0, w + 2 * b, h + 2 * b)],
                  fading_material(frame_mat), scene, root, (0, 0, -0.001 * k))
        pic = flat_mesh(f"{names.photo(i)}Image", [rect(0, 0, w, h)], photo_material(img_mat, img),
                        scene, root, (0, 0, 0))
        pic.data.uv_layers.new(name="UVMap").data.foreach_set(
            "uv", [0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0])


PHOTO_STACK = 200  # ennyi fotóig egyedi mélység (mind a feliratok mögött, 1,003·k-tól)


def build_matched_photo(i: int, img, cam, scene, focus=(0.5, 0.5),
                        frame_half=names.FRAME_HALF) -> bpy.types.Object:
    """Illesztett nézőpontú fotó: a teljes képet kitöltő sík (a kép arányát megtartva,
    „cover”), a feliratok mögött; a runtime áttűnteti (photos.match_alpha)."""
    k = OVERLAY_DIST
    # a sík mélyebben ül (depth·k), ezért annyival nagyobb, +2% ráhagyás, hogy a kép széle
    # sehol ne látsszon ki (kritika-5)
    depth = 1.003 + 0.0001 * max(PHOTO_STACK - i, 0)
    fw, fh = (2 * v * k * depth * 1.02 for v in frame_half)
    w_px, h_px = img.size
    aspect = w_px / max(h_px, 1)
    w, h = (fh * aspect, fh) if aspect > fw / fh else (fw, fw / aspect)
    dx, dy = cover_offset(img_w=w, img_h=h, frame_w=fw, frame_h=fh, focus=focus)
    root = link(bpy.data.objects.new(names.photo(i), None), scene)
    # a feliratok mögött; a későbbi fotó közelebb, hogy láncolásnál a korábbira ússzon
    root.parent, root.location = cam, (dx, dy, -k * depth)
    root[names.PHOTO_WIDTH_KEY], root[names.PHOTO_MODE_KEY] = 0.0, "match"
    pic = flat_mesh(f"{names.photo(i)}Image",
                    [[(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]],
                    photo_material(names.photo_materials(i)[0], img), scene, root, (0, 0, 0))
    pic.data.uv_layers.new(name="UVMap").data.foreach_set(
        "uv", [0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0])
    return root


def photo_material(name: str, image) -> bpy.types.Material:
    """A fotó saját fényével (nem árnyalja a jelenet fénye), áttűnő alfával."""
    mat = fading_material(name)
    nt = mat.node_tree
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = nt.nodes["Principled BSDF"]
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Emission Color"])
    return mat
