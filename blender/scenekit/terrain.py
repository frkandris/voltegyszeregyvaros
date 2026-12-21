"""Terep: domborzat, víz, felszínborítás (mezők, utak korszakhűen), fák."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import bpy

from citylapse import formulas

# a meder és a part faragása közös a render előtti ellenőrzéssel (árvíz, 9. kör)
from citylapse.flood import WATER_MASK_MIN, carved_height, carved_height_frac
from citylapse.landuse import (
    DIRT_RGB,
    FINE_STEPS,
    PAVE,
    PAVE_FADE_YEARS,
    YEAR_CODE,
    LayerCode,
    layer_code_from_meta,
)
from citylapse.looks import (
    BROADLEAF_SHARE,
    CITY_BROADLEAF_SHARE,
    TREE_LINE_M,
    TREE_SHORE_M,
    WATER_RGB,
)
from citylapse.style import srgb_to_linear
from citylapse.terrain import HeightGrid, sky_view

from .common import (
    GRASS_RGB,
    TREE_RGB,
    NodeBuilder,
    haze_extent_set,
    link,
    material,
    new_socket,
    uv_nodes,
)

RAIL_LUMA_MAX = 0.2  # ennél sötétebb (lineáris) útpixel sín: az útburkolat kora nem hat rá
ROAD_YEAR_NODE = "RoadYear"  # az év az útburkolat korához (k14, #64), kulcsolva
CURRENT_YEAR_NODE = "CurrentYear"  # a terep-shader évszám-csomópontja (utcák)


TREE_DENSITY_PER_M2 = 0.0025  # felszínborítás nélkül, egyenletesen


TREE_DENSITY_MAX_PER_M2 = 0.006  # felszínborítással: ennyi az erdőben (alfa = 1)


TRUNK_RGB = (0.30, 0.20, 0.12)


@dataclass(frozen=True)
class Landcover:
    """Felszínborítási textúra (RGB: terepszín, alfa: fasűrűség) és kiterjedése helyi
    méterben (x0, y0, x1, y1)."""

    image: bpy.types.Image
    streets: bpy.types.Image | None  # lakóutcák, alfa = a megjelenés kódolt éve
    extent: tuple[float, float, float, float]
    water: bpy.types.Image | None = None  # vízmaszk (R = 1 a vízen), sima partvonalhoz
    ground: bpy.types.Image | None = None  # udvarok és terek, alfa = a megjelenés kódolt éve
    ground_extent: tuple[float, float, float, float] | None = None  # alapból az `extent`
    city_streets: bpy.types.Image | None = None  # utak a városi rácson (ground_extent)
    streams: bpy.types.Image | None = None  # patakmaszk (R = 1), csak szín, nincs süllyesztés
    code: LayerCode = YEAR_CODE  # a rétegek alfakódja (évszám, vagy k14, #55: filmidő)
    core: tuple[float, float] | None = None  # a mag helye: az útburkolat kora ettől (#64)
    # k20 (#191): a szőlőhegyek (RGB a szín, alfa a telepítés kódja) a városi rácson, és a vége
    # (filoxéra): (óra, átmenet hossza) – utána kaszáló
    eras: bpy.types.Image | None = None
    eras_extent: tuple[float, float, float, float] | None = None
    eras_until: tuple[float, float] | None = None
    # k24 (#253): az udvarok és terek finom kódja (R = landuse.LayerCode.encode_fine) és beúszása
    ground_fine: bpy.types.Image | None = None
    ground_fade: float | None = None
    # k6 (#484): a mocsár száraz pereme a házak körül (R = lefedettség, alfa = a talajréteg kódja;
    # a ground_extent-en, scene.marsh_dry_layer)
    marsh_dry: bpy.types.Image | None = None
    # k7 (#495): a ground_fine G-je a lefedettség, B-je a kód (landuse.soften_ground_edges)
    ground_cover: bool = False
    # k9 (#509): a mesterséges tavak (R = vízfedés, alfa = az építési év kódja; scene.
    # dated_water_layer) – az évük előtt nincsenek
    dated_water: bpy.types.Image | None = None
    # k9 (#505): a lefedettség lépcsőfüggvénye (landuse.cover_steps_layer; a `cover` ág vágja vele)
    ground_steps: bpy.types.Image | None = None
    # k10 (#513): az útrétegek élsimított lefedettsége (landuse.render_street_cover: R = a
    # lefedettség, A = a kód a vonalnál szélesebben) – year_layer `street_cover`
    streets_cover: bpy.types.Image | None = None
    city_streets_cover: bpy.types.Image | None = None
    # Szfv k12 (#528a): a távoli utak látszása a látótávon (near, far, keep; formulas.street_far)
    street_far: tuple[float, float, float] | None = None

    @cached_property
    def _water_red(self) -> tuple[list[float], tuple[int, int]] | None:
        """A vízmaszk vörös csatornája (j alulról) és mérete, egyszer kiolvasva (Fowler k14)."""
        if self.water is None:
            return None
        w, h = self.water.size
        px = [0.0] * (w * h * 4)
        self.water.pixels.foreach_get(px)
        return px[0::4], (w, h)

    @property
    def has_water(self) -> bool:
        """Van-e nem üres vízmaszk (a vízsík ilyenkor a meder alá kerül)."""
        return self._water_red is not None and max(self._water_red[0],
                                                   default=0.0) >= WATER_MASK_MIN

    @property
    def wet(self) -> Callable[[float, float], bool] | None:
        """(x, y) → a pont vízen van-e, vagy None (citylapse.flood.wet_lookup)."""
        from citylapse.flood import wet_lookup

        if not self.has_water:
            return None
        red, (w, h) = self._water_red
        return wet_lookup(lambda i, j: red[j * w + i], (w, h), self.extent, any_wet=True)

    def wet_fraction(self, radius_m: float) -> Callable[[float, float], float] | None:
        """(x, y) → a vízmaszk aránya (0..1) `radius_m` sugárban, vagy None
        (flood.wet_fraction_lookup; #70: a terep rácslépésével, hogy a part lejtsen)."""
        from citylapse.flood import wet_fraction_lookup

        if not self.has_water:
            return None
        red, (w, h) = self._water_red
        return wet_fraction_lookup(lambda i, j: red[j * w + i], (w, h), self.extent,
                                   any_wet=True, radius_m=radius_m)


def load_landcover(meta: dict, scene_dir: Path) -> Landcover | None:
    spec = meta.get("landcover")
    if not spec or not (scene_dir / spec["file"]).exists():
        return None
    def load(name):
        img = bpy.data.images.load(str(scene_dir / name))
        img.alpha_mode = "CHANNEL_PACKED"  # az alfa adat (fasűrűség, évkód), nem átlátszóság
        img.pack()  # a .blend a projekt nélkül is hordozható maradjon
        return img

    def optional(key):
        name = spec.get(key)
        return load(name) if name and (scene_dir / name).exists() else None

    water, streams = optional("water"), optional("streams")
    ground_fine, marsh_dry = optional("ground_fine"), optional("marsh_dry")
    dated, steps = optional("dated_water"), optional("ground_steps")
    s_cover, c_cover = optional("streets_cover"), optional("city_streets_cover")  # k10 (#513)
    for img in (water, streams, ground_fine, marsh_dry, dated, steps, s_cover, c_cover):
        if img is not None:
            img.colorspace_settings.name = "Non-Color"
    extent = tuple(spec["extent"])
    eras = spec.get("eras")
    eras_img = (load(eras["file"]) if eras and (scene_dir / eras["file"]).exists() else None)
    return Landcover(load(spec["file"]), optional("streets"), extent, water, optional("ground"),
                     tuple(spec.get("ground_extent", extent)), optional("city_streets"),
                     streams, layer_code_from_meta(spec),
                     tuple(spec["core"]) if spec.get("core") else None,
                     eras_img, tuple(eras["extent"]) if eras_img else None,
                     (eras["until"], eras["fade"]) if eras_img else None,
                     ground_fine, spec.get("ground_fade") if ground_fine else None,
                     marsh_dry, bool(ground_fine and spec.get("ground_cover")), dated,
                     steps if ground_fine else None, s_cover, c_cover,
                     tuple(meta["street_far"]) if meta.get("street_far") else None)


def grass_material(lc: Landcover | None) -> bpy.types.Material:
    """Terepszín: a felszínborítási textúrából (mezők, erdők, utak — Latos), enyhe
    zajjal élénkítve; textúra nélkül két zöld árnyalat zajjal keverve."""
    mat = material("Grass", GRASS_RGB[0], roughness=0.95)
    nt = mat.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    coord = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 0.004
    noise.inputs["Detail"].default_value = 6.0
    nt.links.new(coord.outputs["Object"], noise.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    if lc is None:
        ramp.color_ramp.elements[0].color = (*GRASS_RGB[0], 1)
        ramp.color_ramp.elements[1].color = (*GRASS_RGB[1], 1)
        nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
        return mat
    ramp.color_ramp.elements[0].color = (0.82, 0.82, 0.82, 1)  # világosság-ingadozás
    ramp.color_ramp.elements[1].color = (1.08, 1.08, 1.08, 1)
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = lc.image
    tex.extension = "EXTEND"
    nt.links.new(uv_nodes(nt, "ShaderNodeVectorMath", coord.outputs["Object"], lc.extent),
                 tex.inputs["Vector"])
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
    mix.inputs["Factor"].default_value = 1.0
    nt.links.new(tex.outputs["Color"], mix.inputs["A"])
    nt.links.new(ramp.outputs["Color"], mix.inputs["B"])
    ground = mix.outputs["Result"]
    # az aktuális év (vagy filmidő, `lc.code`), képkockánként kulcsolva (build_scene)
    road_year = nt.nodes.new("ShaderNodeValue")  # az év (az útburkolat korához, #64)
    road_year.name = road_year.label = ROAD_YEAR_NODE
    era = (lc.core, road_year.outputs[0]) if lc.core is not None else None
    current = nt.nodes.new("ShaderNodeValue")
    current.name = current.label = CURRENT_YEAR_NODE
    # rétegek alulról: beépített talaj (udvarok, terek) → utak → víz
    city = lc.ground_extent or lc.extent
    pos = coord.outputs["Object"]
    if lc.eras is not None:  # k20 (#191): a szőlő a telepítéstől a filoxéráig, sorokkal
        ground = year_layer(nt, lc.eras, lc.eras_extent, pos, ground, current.outputs[0],
                            code=lc.code, until=lc.eras_until, rows=True)
    if lc.ground is not None:
        ground = year_layer(nt, lc.ground, city, pos, ground, current.outputs[0], code=lc.code,
                            fine=lc.ground_fine, fade=lc.ground_fade, cover=lc.ground_cover,
                            steps=lc.ground_steps)
    far = None
    if lc.street_far is not None:  # Szfv k12 (#528a): a távoli utak halványabbak
        cam = nt.nodes.new("ShaderNodeCameraData")
        far = formulas.street_far(NodeBuilder(nt), cam.outputs["View Distance"], *lc.street_far)
    if lc.streets is not None:  # a városi rácson belül a finomabb városi útréteg látszik
        outside = (outside_extent(nt, pos, city) if lc.city_streets is not None else None)
        if far is not None:
            outside = far if outside is None else NodeBuilder(nt).math("MULTIPLY", outside, far)
        ground = year_layer(nt, lc.streets, lc.extent, pos, ground, current.outputs[0],
                            mask=outside, code=lc.code, era=era, street_cover=lc.streets_cover)
    if lc.city_streets is not None:
        ground = year_layer(nt, lc.city_streets, city, pos, ground, current.outputs[0],
                            mask=far, code=lc.code, era=era, street_cover=lc.city_streets_cover)
    if lc.streams is not None:  # a patakok az utak fölött, a Duna alatt
        ground = water_layer(nt, lc, coord.outputs["Object"], ground, image=lc.streams,
                             rgb=STREAM_RGB)
    if lc.dated_water is not None:  # k9 (#509): a mesterséges tavak az építési évüktől
        ground = dated_water_layer(nt, lc, pos, ground, current.outputs[0])
    if lc.water is not None:  # a víz a legfelső réteg: sima partvonal a textúrából
        ground = water_layer(nt, lc, coord.outputs["Object"], ground)
    nt.links.new(hillshade(nt, ground), bsdf.inputs["Base Color"])
    return mat


def outside_extent(nt, position, extent):
    """1 a téglalapon (x0, y0, x1, y1) kívül, 0 belül."""
    nb = NodeBuilder(nt)
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(position, sep.inputs[0])
    x0, y0, x1, y1 = extent
    inside_x = nb.math("MULTIPLY", nb.math("GREATER_THAN", sep.outputs["X"], x0),
                       nb.math("LESS_THAN", sep.outputs["X"], x1))
    inside_y = nb.math("MULTIPLY", nb.math("GREATER_THAN", sep.outputs["Y"], y0),
                       nb.math("LESS_THAN", sep.outputs["Y"], y1))
    return nb.math("SUBTRACT", 1.0, nb.math("MULTIPLY", inside_x, inside_y))


def _road_era(nt, nb, position, rgb, era):
    """Az út színe a korszak szerint (= citylapse.landuse.road_color, paved_year): a burkolás
    éve (a magtól mért távolság szerint) előtt földszín, utána PAVE_FADE_YEARS alatt a saját
    színe (k14, #64)."""
    (cx, cy), year = era
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(position, sep.inputs[0])
    dist = nb.math("POWER", nb.math("ADD", nb.math("POWER", nb.math("SUBTRACT", sep.outputs["X"],
                                                                     cx), 2.0),
                                    nb.math("POWER", nb.math("SUBTRACT", sep.outputs["Y"], cy),
                                            2.0)), 0.5)
    # a képlet a Pythonnal közös (citylapse.formulas; Fowler k14 #1)
    paved = formulas.paved_year(nb, dist, **PAVE)
    done = formulas.paved_done(nb, year, paved, PAVE_FADE_YEARS)
    # a sín (sötét, landuse.ROAD_STYLE rail/light_rail) nem kap földszínt (Google k14)
    bw = nt.nodes.new("ShaderNodeRGBToBW")
    nb.set(bw.inputs["Color"], rgb)
    done = nb.math("MAXIMUM", done, nb.math("LESS_THAN", bw.outputs["Val"], RAIL_LUMA_MAX))
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    nb.set(mix.inputs["Factor"], done)
    mix.inputs["A"].default_value = (*srgb_to_linear(tuple(c / 255 for c in DIRT_RGB)), 1.0)
    nb.set(mix.inputs["B"], rgb)
    return mix.outputs["Result"]


VINE_ROW_M = 6.0  # a szőlősorok távolsága a terepen (a valódi ~2 m a távoli képen vibrálna)
VINE_ROW_CONTRAST = 0.12  # a sor és a köz világosságkülönbsége (±)


def year_layer(nt, image, extent, position, ground, current, mask=None, code=YEAR_CODE,
               era=None, until=None, rows=False, fine=None, fade=None, cover=False, steps=None,
               street_cover=None):
    """Korszakhű réteg (utak, udvarok): csak akkor látszik, ha az aktuális év (`current`)
    elérte a pixel évét: kód = alfa·255, év = 1600 + 2·kód (4 év alatt jelenik meg). A
    `code` (landuse.LayerCode) filmidő-kódjánál (k14, #55) a `current` is filmidő. A `mask`
    (0..1) tovább szűkíti, hol látszik. k20 (#191, a szőlő): `until` = (vég, átmenet) után
    a réteg az átmenet alatt eltűnik; `rows`: kelet–nyugati sorok (VINE_ROW_M), mert a D-i
    lejtőn a sor a szintvonallal párhuzamos. k24 (#253): a `fine` kép (R = a finom kód,
    landuse.LayerCode.encode_fine) a kódlépés FINE_STEPS-edrészéig pontosítja az értéket, a
    `fade` a beúszás (alapból a kódé). k7 (#495): `cover` mellett (landuse.soften_ground_edges) a
    kód a `fine` kép B csatornája (a szegélyen kívüli fél pixelen is érvényes), és a pixel
    látszását a G lefedettség lineáris mintája adja (formulas.cover_edge) az alfa > 0 lépcsője
    helyett: a szegély sima vonal. k9 (#505): a `steps` kép (landuse.cover_steps_layer) mellett a
    látszás a négy szomszéd texel lépcsős lefedettségének (formulas.cover_steps) bilineáris mosása
    az aktuális időben (cover_steps_present): a szegélyt az akkor látszó elemek sima mezője vágja,
    nem a Closest évkód texelhatára. k10 (#513): a `street_cover` (landuse.render_street_cover)
    mellett a kód a kép alfájából (a vonalnál szélesebben), a látszás az élsimított lefedettség
    lineáris mintájából (formulas.street_edge) – az útsáv széle nem az alfa > 0 lépcsője."""
    uv = uv_nodes(nt, "ShaderNodeVectorMath", position, extent)
    # (a `code` a kódolás módja – a textúra neve ne takarja el: k14, az állóképen így az utak
    # és udvarok évkódként, 1600 + 2·kód évvel sosem jelentek meg)
    color, code_tex = (nt.nodes.new("ShaderNodeTexImage") for _ in range(2))
    for tex, interpolation in ((color, "Linear"), (code_tex, "Closest")):
        tex.image, tex.extension, tex.interpolation = image, "CLIP", interpolation
        nt.links.new(uv, tex.inputs["Vector"])
    if street_cover is not None:  # k10 (#513): a kód a szélesített alfából
        code_tex.image = street_cover
    # a szín simán mintázva (ne legyen lépcsős), az évkód Closest (ne mosódjon össze)
    nb = NodeBuilder(nt)
    alpha = code_tex.outputs["Alpha"]
    # a kódból az érték és a beúszás a Pythonnal közös képlettel (formulas; Fowler/Google k14)
    year = formulas.layer_value(nb, nb.math("MULTIPLY", alpha, 255.0), step=code.step,
                                base=code.base, offset=float(code.offset))
    present = nb.math("GREATER_THAN", alpha, 0.002)
    if street_cover is not None:  # k10 (#513): élsimított lefedettség, lineárisan
        cov_tex = nt.nodes.new("ShaderNodeTexImage")
        cov_tex.image, cov_tex.extension, cov_tex.interpolation = street_cover, "CLIP", "Linear"
        nt.links.new(uv, cov_tex.inputs["Vector"])
        cov = nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(cov_tex.outputs["Color"], cov.inputs["Color"])
        present = formulas.street_edge(nb, cov.outputs["Red"])
    if fine is not None:  # a landuse.LayerCode.decode_fine közös képlete (Fowler/Google k24 #4)
        fine_tex = nt.nodes.new("ShaderNodeTexImage")
        fine_tex.image, fine_tex.extension, fine_tex.interpolation = fine, "CLIP", "Closest"
        nt.links.new(uv, fine_tex.inputs["Vector"])
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(fine_tex.outputs["Color"], sep.inputs["Color"])
        if cover:  # k7 (#495): a kód a B-ben, a szegélyen kívül is (soften_ground_edges)
            year = formulas.layer_value(nb, nb.math("MULTIPLY", sep.outputs["Blue"], 255.0),
                                        step=code.step, base=code.base,
                                        offset=float(code.offset))
            edge_tex = nt.nodes.new("ShaderNodeTexImage")
            edge_tex.image, edge_tex.extension, edge_tex.interpolation = fine, "CLIP", "Linear"
            nt.links.new(uv, edge_tex.inputs["Vector"])
            edge = nt.nodes.new("ShaderNodeSeparateColor")
            nt.links.new(edge_tex.outputs["Color"], edge.inputs["Color"])
            present = formulas.cover_edge(nb, edge.outputs["Green"])
        year = formulas.fine_value(nb, year, sep.outputs["Red"], step=code.step,
                                   steps=FINE_STEPS)
    shown = formulas.layer_shown(nb, current, year, code.fade if fade is None else fade)
    if street_cover is not None:  # k11 (#518): a látszás a négy texelé, bilineárisan mosva
        shown = street_shown_present(nt, nb, street_cover, uv, current, code,
                                     code.fade if fade is None else fade)
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    if cover and fine is not None and steps is not None:  # k9 (#505): a lépcsős lefedettség
        factor = formulas.cover_edge(nb, cover_steps_present(
            nt, nb, fine, steps, uv, current, code, code.fade if fade is None else fade))
    else:
        factor = nb.math("MULTIPLY", shown, present)
    if until is not None:  # a vége után `fade` alatt eltűnik (a kódolás a Pythonnal közös)
        end, fade = until
        factor = nb.math("MULTIPLY", factor, nb.math(
            "SUBTRACT", 1.0, formulas.layer_shown(nb, current, end, max(fade, 1e-3))))
    nb.set(mix.inputs["Factor"], factor if mask is None else nb.math("MULTIPLY", factor, mask))
    nb.set(mix.inputs["A"], ground)
    rgb = color.outputs["Color"]
    if rows:
        wave = nt.nodes.new("ShaderNodeTexWave")
        wave.wave_type, wave.bands_direction = "BANDS", "Y"
        # Blender: a sáv periódusa 2π/20 a skálázott koordinátában
        wave.inputs["Scale"].default_value = 2 * 3.141592653589793 / 20.0 / VINE_ROW_M
        nt.links.new(position, wave.inputs["Vector"])
        shade = nb.math("ADD", 1.0 - VINE_ROW_CONTRAST,
                        nb.math("MULTIPLY", wave.outputs["Fac"], 2 * VINE_ROW_CONTRAST))
        tint = nt.nodes.new("ShaderNodeMix")
        tint.data_type, tint.blend_type = "RGBA", "MULTIPLY"
        tint.inputs["Factor"].default_value = 1.0
        nb.set(tint.inputs["A"], rgb)
        gray = nt.nodes.new("ShaderNodeCombineColor")
        for ch in ("Red", "Green", "Blue"):
            nb.set(gray.inputs[ch], shade)
        nb.set(tint.inputs["B"], gray.outputs["Color"])
        rgb = tint.outputs["Result"]
    nb.set(mix.inputs["B"], _road_era(nt, nb, position, rgb, era) if era else rgb)
    return mix.outputs["Result"]


def _texel_taps(nt, image, uv):
    """Az `image` négy texelközépi Closest mintája az `uv` (0..1) pont körül, ahogy a Blender
    Linear szűrője súlyozza: ({(dx, dy): Image Texture node}, a súly x-ben, y-ban)."""
    w, h = image.size
    size = (float(w), float(h), 1.0)

    def vec(op, a, b):
        node = nt.nodes.new("ShaderNodeVectorMath")
        node.operation = op
        for k, v in enumerate((a, b)):
            if isinstance(v, tuple):
                node.inputs[k].default_value = v
            else:
                nt.links.new(v, node.inputs[k])
        return node.outputs[0]

    p = vec("SUBTRACT", vec("MULTIPLY", uv, size), (0.5, 0.5, 0.0))  # texelközép = egész
    base = nt.nodes.new("ShaderNodeVectorMath")
    base.operation = "FLOOR"
    nt.links.new(p, base.inputs[0])
    frac = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(vec("SUBTRACT", p, base.outputs[0]), frac.inputs[0])
    taps = {}
    for dx in (0, 1):
        for dy in (0, 1):
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image, tex.extension, tex.interpolation = image, "CLIP", "Closest"
            at = vec("DIVIDE", vec("ADD", base.outputs[0], (dx + 0.5, dy + 0.5, 0.0)), size)
            nt.links.new(at, tex.inputs["Vector"])
            taps[dx, dy] = tex
    return taps, frac.outputs["X"], frac.outputs["Y"]


def cover_steps_present(nt, nb, fine, steps, uv, current, code, fade):
    """k9 (#505): a talajréteg lefedettsége (0..1, a cover_edge előtt) a `current` időben: a négy
    szomszéd texel lépcsőfüggvénye (formulas.cover_steps; a `fine` G-je a teljes, R/B-je a saját
    finom kód, a `steps` R/G/B/A-ja a korai kód, a korai lefedettség, a késői kód és a saját
    kódig vett lefedettség) bilineárisan mosva, mint a Linear szűrő."""
    fine_taps, fx, fy = _texel_taps(nt, fine, uv)
    step_taps, _sx, _sy = _texel_taps(nt, steps, uv)

    def channels(tex):
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(tex.outputs["Color"], sep.inputs["Color"])
        return sep.outputs["Red"], sep.outputs["Green"], sep.outputs["Blue"], tex.outputs["Alpha"]

    def value(c):
        return formulas.layer_value(nb, nb.math("MULTIPLY", c, 255.0), step=code.step,
                                    base=code.base, offset=float(code.offset))

    cover = {}
    for key, ftex in fine_taps.items():
        f_red, c_all, f_code, f_alpha = channels(ftex)
        early, c_early, late, c_own = channels(step_taps[key])
        coarse = value(f_code)
        own = formulas.fine_value(nb, coarse, f_red, step=code.step, steps=FINE_STEPS)
        # k10 (#514): a saját kódú lépcső a finom idővel (formulas.own_code_time); k11 (#518): a
        # korai és a késői lépcső is az elemének finom idejével (a fine alfája, step_fracs)
        frac_early, frac_late = formulas.step_fracs(nb, f_alpha)
        early_t = formulas.own_code_time(nb, value(early), coarse, own, code.step, frac_early)
        late_t = formulas.own_code_time(nb, value(late), coarse, own, code.step, frac_late)
        cover[key] = formulas.cover_steps(nb, current, early_t, c_early, own, c_own,
                                          late_t, c_all, fade)

    def lerp(a, b, t):
        return nb.math("ADD", a, nb.math("MULTIPLY", nb.math("SUBTRACT", b, a), t))

    return lerp(lerp(cover[0, 0], cover[1, 0], fx), lerp(cover[0, 1], cover[1, 1], fx), fy)


def street_shown_present(nt, nb, image, uv, current, code, fade):
    """k11 (#518, Codex k10 P2, surface_checks.py:1177): az útréteg látszása (0..1) a `current`
    időben: a négy szomszéd texel kódjának beúszása (formulas.street_shown; a kód nélküli texel 0)
    bilineárisan mosva, mint a Linear szűrő. A Closest kódból vett látszás két eltérő idejű út
    határán a beúszás alatt a texelhatáron ugrott (pixellépcső); a plan_check ugyanezt méri
    (surface_checks.street_factor_share)."""
    taps, fx, fy = _texel_taps(nt, image, uv)
    shown = {}
    for key, tex in taps.items():
        alpha = tex.outputs["Alpha"]
        value = formulas.layer_value(nb, nb.math("MULTIPLY", alpha, 255.0), step=code.step,
                                     base=code.base, offset=float(code.offset))
        shown[key] = formulas.street_shown(nb, current, value, alpha, fade)

    def lerp(a, b, t):
        return nb.math("ADD", a, nb.math("MULTIPLY", nb.math("SUBTRACT", b, a), t))

    return lerp(lerp(shown[0, 0], shown[1, 0], fx), lerp(shown[0, 1], shown[1, 1], fx), fy)


SKY_VIEW_ATTR = "svf"
SKY_VIEW_RADIUS_M = 450.0  # ennyi méteren belül keresi a horizontot
SKY_VIEW_GAMMA = 4.0  # a terepszín szorzója svf^gamma: a 0,9-es völgy ~0,66-szor sötétebb
HILLSHADE_LIGHT = (-0.45, 0.45, 0.77)  # északnyugati fény, mint a domborzati térképeken
HILLSHADE_STRENGTH = 1.0  # 0: nincs; a lejtők sötétedése/világosodása a sík terephez képest


def hillshade(nt, color):
    """Domborzati árnyékolás a terepszínen (a nap fényétől függetlenül): a lejtő a
    HILLSHADE_LIGHT felé világosabb, tőle elfordulva sötétebb, így a lankás dombok is
    kirajzolódnak; az égboltláthatóság (svf attribútum) a völgyeket sötétíti. Sík,
    nyílt terepen 1-es szorzó."""
    nb = NodeBuilder(nt)
    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_type, attr.attribute_name = "GEOMETRY", SKY_VIEW_ATTR
    sky = nb.math("POWER", attr.outputs["Fac"], SKY_VIEW_GAMMA)
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    dot = nt.nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    nt.links.new(geo.outputs["Normal"], dot.inputs[0])
    n = sum(v * v for v in HILLSHADE_LIGHT) ** 0.5
    dot.inputs[1].default_value = tuple(v / n for v in HILLSHADE_LIGHT)
    flat = HILLSHADE_LIGHT[2] / n
    rel = nb.math("DIVIDE", nb.math("SUBTRACT", dot.outputs["Value"], flat), flat)
    factor = nb.math("MULTIPLY", sky, nb.math("MINIMUM", nb.math("MAXIMUM", nb.math(
        "ADD", 1.0, nb.math("MULTIPLY", rel, HILLSHADE_STRENGTH)), 0.5), 1.35))
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
    mix.inputs["Factor"].default_value = 1.0
    nb.set(mix.inputs["A"], color)
    gray = nt.nodes.new("ShaderNodeCombineColor")
    for ch in ("Red", "Green", "Blue"):
        nb.set(gray.inputs[ch], factor)
    nb.set(mix.inputs["B"], gray.outputs["Color"])
    return mix.outputs["Result"]


STREAM_RGB = (0.16, 0.30, 0.32)  # lineáris; a Dunánál kicsit világosabb, zöldes patak


def water_layer(nt, lc: Landcover, position, ground, image=None, rgb=None):
    """A vízmaszk (lineárisan mintázva, így a part nem lépcsős) a víz színével; `image` és
    `rgb` megadásával más maszk (pl. patakok) a saját színével."""
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image, tex.extension, tex.interpolation = image or lc.water, "EXTEND", "Linear"
    nt.links.new(uv_nodes(nt, "ShaderNodeVectorMath", position, lc.extent), tex.inputs["Vector"])
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    nt.links.new(tex.outputs["Color"], mix.inputs["Factor"])
    nt.links.new(ground, mix.inputs["A"])
    mix.inputs["B"].default_value = (*(rgb or WATER_RGB), 1.0)
    return mix.outputs["Result"]


def dated_water_layer(nt, lc: Landcover, position, ground, current):
    """k9 (#509): a mesterséges tavak (lc.dated_water) a víz színével, ahol a lineárisan
    mintázott R (vízfedés, sima part) és az építési év kódja (alfa, Closest; a part pixelein is
    ugyanaz) szerint az óra (`current`) már elérte az évüket – előtte a terep marad (nincs meder,
    gát, körvonal)."""
    nb = NodeBuilder(nt)
    uv = uv_nodes(nt, "ShaderNodeVectorMath", position, lc.extent)
    cover, code_tex = (nt.nodes.new("ShaderNodeTexImage") for _ in range(2))
    for tex, interpolation in ((cover, "Linear"), (code_tex, "Closest")):
        tex.image, tex.extension, tex.interpolation = lc.dated_water, "EXTEND", interpolation
        nt.links.new(uv, tex.inputs["Vector"])
    code = lc.code
    year = formulas.layer_value(nb, nb.math("MULTIPLY", code_tex.outputs["Alpha"], 255.0),
                                step=code.step, base=code.base, offset=float(code.offset))
    shown = formulas.layer_shown(nb, current, year, code.fade)
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(cover.outputs["Color"], sep.inputs["Color"])
    nb.set(mix.inputs["Factor"], nb.math("MULTIPLY", sep.outputs["Red"], shown))
    nt.links.new(ground, mix.inputs["A"])
    mix.inputs["B"].default_value = (*WATER_RGB, 1.0)
    return mix.outputs["Result"]


def city_bounds(buildings: list[dict], margin: float) -> tuple[float, float, float, float]:
    """Az épületek befoglaló téglalapja `margin` méterrel kibővítve (xmin, xmax, ymin, ymax)."""
    xs = [x for b in buildings for x, _ in b["footprint"]] or [0.0]
    ys = [y for b in buildings for _, y in b["footprint"]] or [0.0]
    return (min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin)


def build_terrain(grid: HeightGrid, water_level: float,
                  lc: Landcover | None = None) -> bpy.types.Object:
    """Vízmaszkkal a meder lapos és vízszínű (a partvonal a textúra felbontásával sima, nem
    a rácséval lépcsős), a part a vízszint fölé emelve; maszk nélkül a vízszint közeli
    terepet a víz alá nyomjuk, különben a két felület csíkosan átvillan (z-fighting)."""
    # a terep anyagai a szél párájával készülnek (common.set_haze_extent a build_scene elején)
    assert haze_extent_set(), "set_haze_extent hiányzik: a terep széle látszana"
    frac = lc.wet_fraction(grid.step) if lc is not None else None

    def z(i, j):
        x, y = grid.x0 + i * grid.step, grid.y0 + j * grid.step
        if frac is None:
            return carved_height(grid.at(i, j), water_level, None)
        # a maszk aránya szerint lejtő part, nem lépcső (#70; flood.carved_height_frac)
        return carved_height_frac(grid.at(i, j), water_level, frac(x, y))

    verts = [(grid.x0 + i * grid.step, grid.y0 + j * grid.step, z(i, j))
             for j in range(grid.ny) for i in range(grid.nx)]
    faces = [(j * grid.nx + i, j * grid.nx + i + 1, (j + 1) * grid.nx + i + 1,
              (j + 1) * grid.nx + i)
             for j in range(grid.ny - 1) for i in range(grid.nx - 1)]
    mesh = bpy.data.meshes.new("Terrain")
    mesh.from_pydata(verts, [], faces)
    mesh.shade_smooth()
    # égboltláthatóság a terepszínhez (hillshade): a völgyek sötétebbek (Kennelly–Stewart)
    mesh.attributes.new(SKY_VIEW_ATTR, "FLOAT", "POINT").data.foreach_set(
        "value", sky_view(grid, radius=SKY_VIEW_RADIUS_M))
    mesh.materials.append(grass_material(lc))
    obj = link(bpy.data.objects.new("Terrain", mesh))
    # 6. kör (a tulajdonos: „a talaj fekete csíkosra vált”): a lapos, súroló fényű domboldalon
    # a terep önárnyéka csíkos árnyék-pattanást (shadow acne) adott; a terep nem vet árnyékot,
    # a házak és fák árnyéka továbbra is ráesik, a domborzatot a normálok árnyalják
    obj.visible_shadow = False
    return obj


WATER_LIGHT_RGB = (0.20, 0.33, 0.33)  # kicsit világosabb, zöldes foltok (áramlás)
WATER_ROUGHNESS, WATER_SPECULAR = 0.6, 0.0  # matt, csillogás nélkül (a tulajdonos kérése)


def water_material() -> bpy.types.Material:
    """Víz (konkurencia-kritika 5.): nagy foltos zajjal két kék árnyalat (áramlás, mélység
    érzete), matt felülettel. Csillogás és hullám nincs: távolról csak villogott."""
    mat = material("Water", WATER_RGB, roughness=WATER_ROUGHNESS)
    nt = mat.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    bsdf.inputs["Specular IOR Level"].default_value = WATER_SPECULAR
    pos = nt.nodes.new("ShaderNodeNewGeometry").outputs["Position"]
    big = nt.nodes.new("ShaderNodeTexNoise")
    big.noise_dimensions = "2D"
    big.inputs["Scale"].default_value = 1.0 / 260.0
    nt.links.new(pos, big.inputs["Vector"])
    tint = nt.nodes.new("ShaderNodeMix")
    tint.data_type = "RGBA"
    tint.inputs["A"].default_value = (*WATER_RGB, 1.0)
    tint.inputs["B"].default_value = (*WATER_LIGHT_RGB, 1.0)
    band = nt.nodes.new("ShaderNodeMapRange")
    band.inputs["From Min"].default_value, band.inputs["From Max"].default_value = 0.45, 0.7
    band.inputs["To Max"].default_value = 0.6
    nt.links.new(big.outputs["Fac"], band.inputs["Value"])
    nt.links.new(band.outputs["Result"], tint.inputs["Factor"])
    nt.links.new(tint.outputs["Result"], bsdf.inputs["Base Color"])
    return mat


def build_water(grid: HeightGrid, level: float) -> bpy.types.Object:
    x1, y1 = grid.x0 + (grid.nx - 1) * grid.step, grid.y0 + (grid.ny - 1) * grid.step
    mesh = bpy.data.meshes.new("Water")
    mesh.from_pydata([(grid.x0, grid.y0, level), (x1, grid.y0, level), (x1, y1, level),
                      (grid.x0, y1, level)], [], [(0, 1, 2, 3)])
    mesh.materials.append(water_material())
    return link(bpy.data.objects.new("Water", mesh))




def tree_node_group(water_level: float, bounds: tuple[float, float, float, float],
                    lc: Landcover | None = None,
                    water: bpy.types.Object | None = None,
                    name: str = "Trees",
                    zones: list | None = None,
                    pick: int | None = None,
                    materials: tuple | None = None) -> bpy.types.NodeTree:
    """Fák a terepen (a víz fölött, a `bounds` = (xmin, xmax, ymin, ymax) téglalapon belül):
    hatszögű kúp, véletlen mérettel. Statikus erdő. A téglalapon kívül nincs fa: a
    kiterjesztett terepen több százezer fa lassítaná a renderet, és a pára úgyis elnyeli.
    k9 (#507) → k10 (#514): a `zones` (marsh.tree_zones: felső él, x, y, sugár, domborzati
    attribútum) a mocsarak fazónái; `pick` None: a minden zónán kívüli fák, i: az i. zóna fái,
    amelyek egy korábbi zónában sincsenek (marsh.zone_of felosztása; a mocsár erejével halványuló
    külön objektum, `materials`: (lomb, törzs))."""
    g = bpy.data.node_groups.new(name, "GeometryNodeTree")
    new_socket(g, "Geometry", "INPUT", "NodeSocketGeometry")
    new_socket(g, "Geometry", "OUTPUT", "NodeSocketGeometry")
    nb = NodeBuilder(g)
    gin, gout = nb.new("NodeGroupInput"), nb.new("NodeGroupOutput")
    dist = nb.new("GeometryNodeDistributePointsOnFaces", Mesh=gin.outputs["Geometry"],
                  Density=TREE_DENSITY_PER_M2)
    if lc is not None:  # sűrűség a felszínborítás alfájából: erdőben sűrű, szántón, úton nincs
        tex = nb.new("GeometryNodeImageTexture", Image=lc.image)
        uv = uv_nodes(g, "ShaderNodeVectorMath",
                       nb.new("GeometryNodeInputPosition").outputs[0], lc.extent)
        nb.set(tex.inputs["Vector"], uv)
        density = nb.math("MULTIPLY", tex.outputs["Alpha"], TREE_DENSITY_MAX_PER_M2)
        if lc.streets is not None:  # az utakon nincs fa (az utak külön rétegben vannak)
            roads = nb.new("GeometryNodeImageTexture", Image=lc.streets)
            roads.interpolation = "Closest"
            nb.set(roads.inputs["Vector"], uv)
            density = nb.math("MULTIPLY", density,
                              nb.math("LESS_THAN", roads.outputs["Alpha"], 0.002))
        # a vízszínű parti sávon és a patakokon sincs fa (a tulajdonos: „fák a vízben” – a
        # durva terepháló partja a maszk szerint már víz)
        # 9. kör (a tulajdonos: „a vízben lévő fa … nem az igazi”): a maszkot TREE_SHORE_M-rel
        # kitágítva – a fa a víz négy irányú szomszédságában sem nő
        pos = nb.new("GeometryNodeInputPosition").outputs[0]
        for mask in (m for m in (lc.water, lc.streams) if m is not None):
            for off in ((0, 0), (TREE_SHORE_M, 0), (-TREE_SHORE_M, 0), (0, TREE_SHORE_M),
                        (0, -TREE_SHORE_M)):
                shifted = nb.new("ShaderNodeVectorMath")
                shifted.operation = "ADD"
                nb.set(shifted.inputs[0], pos)
                shifted.inputs[1].default_value = (*off, 0.0)
                wet = nb.new("GeometryNodeImageTexture", Image=mask)
                nb.set(wet.inputs["Vector"], uv_nodes(g, "ShaderNodeVectorMath",
                                                      shifted.outputs[0], lc.extent))
                sep_w = nb.new("FunctionNodeSeparateColor", Color=wet.outputs["Color"])
                density = nb.math("MULTIPLY", density,
                                  nb.math("LESS_THAN", sep_w.outputs["Red"], 0.05))
        nb.set(dist.inputs["Density"], density)
    sep = nb.new("ShaderNodeSeparateXYZ", Vector=nb.new("GeometryNodeInputPosition").outputs[0])
    line = water_level + TREE_LINE_M
    if water is not None:  # árvíznél a víz emelkedik: a fahatár vele (különben fák lebegnek)
        info = nb.new("GeometryNodeObjectInfo")
        info.inputs["Object"].default_value = water
        rise = nb.new("ShaderNodeSeparateXYZ", Vector=info.outputs["Location"]).outputs["Z"]
        line = nb.math("ADD", rise, line)
    drop = nb.compare("LESS_THAN", sep.outputs["Z"], line)
    xmin, xmax, ymin, ymax = bounds
    for axis, op, limit in (("X", "LESS_THAN", xmin), ("X", "GREATER_THAN", xmax),
                            ("Y", "LESS_THAN", ymin), ("Y", "GREATER_THAN", ymax)):
        outside = nb.new("FunctionNodeBooleanMath")
        outside.operation = "OR"
        nb.set(outside.inputs[0], drop)
        nb.set(outside.inputs[1], nb.compare(op, sep.outputs[axis], limit))
        drop = outside.outputs[0]
    def bool_op(op, a, b=None):
        node = nb.new("FunctionNodeBooleanMath")
        node.operation = op
        nb.set(node.inputs[0], a)
        if b is not None:
            nb.set(node.inputs[1], b)
        return node.outputs[0]

    inside = []
    for top, zx, zy, zr, attr_name in zones or []:  # k10 (#514): minden mocsár zónája
        attr = nb.new("GeometryNodeInputNamedAttribute")
        attr.data_type = "FLOAT"
        attr.inputs["Name"].default_value = attr_name
        low = nb.compare("LESS_THAN", attr.outputs["Attribute"], top)
        dx = nb.math("SUBTRACT", sep.outputs["X"], zx)
        dy = nb.math("SUBTRACT", sep.outputs["Y"], zy)
        near = nb.compare("LESS_THAN", nb.math("ADD", nb.math("MULTIPLY", dx, dx),
                                               nb.math("MULTIPLY", dy, dy)), zr * zr)
        inside.append(bool_op("AND", low, near))
    if inside:
        if pick is None:  # a zónán kívüliek: egyik zónában sem
            wrong = inside[0]
            for z in inside[1:]:
                wrong = bool_op("OR", wrong, z)
        else:  # az i. zóna fái, egy korábbiban sem (marsh.zone_of)
            wrong = bool_op("NOT", inside[pick])
            for z in inside[:pick]:
                wrong = bool_op("OR", wrong, z)
        drop = bool_op("OR", drop, wrong)
    points = nb.new("GeometryNodeDeleteGeometry", Geometry=dist.outputs["Points"],
                    Selection=drop)
    inst = _tree_instances(nb, points.outputs["Geometry"], BROADLEAF_SHARE, materials=materials)
    # csak a fák: a terep saját objektum, így a fák külön objektumon ki-be kapcsolhatók
    nb.set(gout.inputs["Geometry"], inst)
    return g


def _tree_instances(nb, points, broadleaf_share: float, scale=None, ids=None, materials=None):
    """Fák a pontokon (vegyes erdő, Latos): kerek lombú fák barna törzzsel és kúpos fenyők,
    véletlen mérettel (0,6–1,4; a `scale` ezt még szorozza). `ids`: a véletlen fajta és méret
    ebből az (egész) mezőből, nem az indexből (a törlés után is ugyanaz – Codex k20-3 P1)."""
    crown_mat, trunk_mat = materials or (material("Tree", TREE_RGB, roughness=0.9),
                                         material("Trunk", TRUNK_RGB, roughness=0.9))
    cone = nb.new("GeometryNodeMeshCone", Vertices=6, **{"Radius Bottom": 3.0}, Depth=9.0)
    conifer = nb.new("GeometryNodeTransform", Geometry=cone.outputs["Mesh"],
                     Translation=(0, 0, 4.0))
    conifer = nb.new("GeometryNodeSetMaterial", Geometry=conifer.outputs["Geometry"],
                     Material=crown_mat)
    ball = nb.new("GeometryNodeMeshIcoSphere", Radius=3.6, Subdivisions=1)
    crown = nb.new("GeometryNodeTransform", Geometry=ball.outputs["Mesh"],
                   Translation=(0, 0, 6.0), Scale=(1.0, 1.0, 0.85))
    crown = nb.new("GeometryNodeSetMaterial", Geometry=crown.outputs["Geometry"],
                   Material=crown_mat)
    stem = nb.new("GeometryNodeMeshCylinder", Vertices=5, Radius=0.5, Depth=4.0)
    trunk = nb.new("GeometryNodeTransform", Geometry=stem.outputs["Mesh"],
                   Translation=(0, 0, 2.0))
    trunk = nb.new("GeometryNodeSetMaterial", Geometry=trunk.outputs["Geometry"],
                   Material=trunk_mat)
    broadleaf = nb.new("GeometryNodeJoinGeometry")
    nb.set(broadleaf.inputs[0], crown.outputs["Geometry"])
    nb.set(broadleaf.inputs[0], trunk.outputs["Geometry"])
    kinds = nb.new("GeometryNodeGeometryToInstance")
    nb.set(kinds.inputs[0], conifer.outputs["Geometry"])
    nb.set(kinds.inputs[0], broadleaf.outputs["Geometry"])
    pick = nb.new("FunctionNodeRandomValue")
    pick.data_type = "BOOLEAN"  # a bemenetei a típustól függnek: előbb a típus
    pick.inputs["Probability"].default_value = broadleaf_share
    which = nb.math("MULTIPLY", pick.outputs[0], 1.0)  # 1 = lombos, 0 = fenyő
    sizer = nb.new("FunctionNodeRandomValue", Min=0.6, Max=1.4)
    if ids is not None:
        nb.set(pick.inputs["ID"], ids)
        nb.set(sizer.inputs["ID"], ids)
    size = sizer.outputs["Value"]
    if scale is not None:
        size = nb.math("MULTIPLY", size, scale)
    inst = nb.new("GeometryNodeInstanceOnPoints", Points=points,
                  Instance=kinds.outputs["Instances"], Scale=size,
                  **{"Pick Instance": True, "Instance Index": which})
    return inst.outputs["Instances"]


def fading_tree_materials(keys: list[tuple[int, float]]) -> tuple:
    """k9 (#507): a mocsárzóna fáinak lombja és törzse (TreeMarsh, TrunkMarsh) a kulcsolt
    láthatósággal (marsh.tree_alpha_keys) átlátszó felé keverve – a pára utáni kimenetre, így a
    pára sem marad meg a fa helyén."""
    out = []
    for name, rgb in (("TreeMarsh", TREE_RGB), ("TrunkMarsh", TRUNK_RGB)):
        mat = material(name, rgb, roughness=0.9)
        mat.surface_render_method = "DITHERED"
        if hasattr(mat, "use_transparent_shadow"):
            mat.use_transparent_shadow = True
        nt = mat.node_tree
        output = nt.nodes["Material Output"]
        surface = output.inputs["Surface"].links[0].from_socket
        alpha = nt.nodes.new("ShaderNodeValue")
        alpha.name = alpha.label = MARSH_TREE_ALPHA_NODE
        for frame, value in keys:
            alpha.outputs[0].default_value = value
            alpha.outputs[0].keyframe_insert("default_value", frame=frame)
        mix = nt.nodes.new("ShaderNodeMixShader")
        nt.links.new(alpha.outputs[0], mix.inputs["Fac"])
        nt.links.new(nt.nodes.new("ShaderNodeBsdfTransparent").outputs[0], mix.inputs[1])
        nt.links.new(surface, mix.inputs[2])
        nt.links.new(mix.outputs[0], output.inputs["Surface"])
        out.append(mat)
    return tuple(out)


MARSH_TREE_ALPHA_NODE = "MarshTreeAlpha"
CITY_TREE_CLOCK_NODE = "TreeClock"  # a városi fák órája (a réteg órája, kockánként kulcsolva)


def city_tree_node_group(water_level: float, water: bpy.types.Object | None = None,
                         name: str = "CityTrees") -> bpy.types.NodeTree:
    """A várossal változó fák (k20, #189, #191; citylapse.vegetation): a pontfelhő pontjain
    (a0, b0, a1, b1 attribútum: két álló szakasz a réteg órájában) csak az áll, amelyiknek egy
    szakasza tartalmazza a TreeClock órát; a szakasz elején vegetation.TREE_FADE_S alatt kinő, a
    végén ugyanannyi alatt elzsugorodik (vegetation.alive_at, a széleken lágyítva). A víz
    (árvíznél a vízobjektum emelkedése) alatti fa nem látszik, mint a statikus erdőnél."""
    from citylapse.vegetation import TREE_FADE_S

    g = bpy.data.node_groups.new(name, "GeometryNodeTree")
    new_socket(g, "Geometry", "INPUT", "NodeSocketGeometry")
    new_socket(g, "Geometry", "OUTPUT", "NodeSocketGeometry")
    nb = NodeBuilder(g)
    gin, gout = nb.new("NodeGroupInput"), nb.new("NodeGroupOutput")
    clock = nb.new("ShaderNodeValue")
    clock.name = clock.label = CITY_TREE_CLOCK_NODE
    t = clock.outputs[0]

    def grown(a: str, b: str):
        rise = formulas.ramp(nb, t, nb.attr(a), TREE_FADE_S)
        fall = nb.math("DIVIDE", nb.math("SUBTRACT", nb.attr(b), t), TREE_FADE_S, clamp=True)
        return nb.math("MINIMUM", rise, fall)

    size = nb.math("MAXIMUM", grown("a0", "b0"), grown("a1", "b1"))
    sep = nb.new("ShaderNodeSeparateXYZ", Vector=nb.new("GeometryNodeInputPosition").outputs[0])
    line = water_level + TREE_LINE_M
    if water is not None:  # árvíznél a víz emelkedik: a fahatár vele
        info = nb.new("GeometryNodeObjectInfo")
        info.inputs["Object"].default_value = water
        rise = nb.new("ShaderNodeSeparateXYZ", Vector=info.outputs["Location"]).outputs["Z"]
        line = nb.math("ADD", rise, line)
    drop = nb.new("FunctionNodeBooleanMath")
    drop.operation = "OR"
    nb.set(drop.inputs[0], nb.compare("LESS_THAN", sep.outputs["Z"], line))
    nb.set(drop.inputs[1], nb.compare("LESS_THAN", size, 0.02))
    points = nb.new("GeometryNodeDeleteGeometry", Geometry=gin.outputs["Geometry"],
                    Selection=drop.outputs[0])
    points.domain = "POINT"
    # a fa véletlen fajtája és mérete a tartós `id`-ból (vegetation.city_tree_mesh): a Delete
    # Geometry után az index kockánként átszámozódik (Codex k20-3 P1)
    nb.set(gout.inputs["Geometry"], _tree_instances(nb, points.outputs["Geometry"],
                                                     CITY_BROADLEAF_SHARE, scale=size,
                                                     ids=nb.attr("id", "INT")))
    return g


MUD_NOISE_M, MUD_NOISE_SCALE = 0.6, 0.04  # az iszapszél zaja (m) és mérete (1/m)
MUD_REACH_EDGE_M = 250.0  # az iszap határa ennyi alatt fogy el (k17, #104)


def add_flood_mud(mat: bpy.types.Material, below_z: float, keys, above_z: float,
                  lc: "Landcover | None" = None, reach: tuple[float, float, float] | None = None
                  ) -> None:
    """Iszap az árvíz után (issue #35): a Principled BSDF alapszíne az `above_z` (a vízszint: a
    meder nem barnul – review k13) és a `below_z` (az árvíz csúcsszintje) közötti terepen az
    iszapszín felé keveredik, a `keys` (kocka, 0..1) szerint."""
    from citylapse.flood import MUD_EDGE_M, MUD_RGB

    nt = mat.node_tree
    base = nt.nodes["Principled BSDF"].inputs["Base Color"]
    if not base.links or not keys:
        return
    src = base.links[0].from_socket
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geo.outputs["Position"], sep.inputs[0])
    # k14 (#60, kritika-k13 P2-5: az éles küszöb a terep rácsát rajzolta ki): lágy, zajjal
    # megtört szél (citylapse.flood.mud_band; MUD_NOISE_M-es zaj a magasságon)
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = MUD_NOISE_SCALE
    nt.links.new(geo.outputs["Position"], noise.inputs["Vector"])
    jitter = nt.nodes.new("ShaderNodeMath")
    jitter.operation = "MULTIPLY_ADD"
    nt.links.new(noise.outputs["Fac"], jitter.inputs[0])
    jitter.inputs[1].default_value = MUD_NOISE_M
    jitter.inputs[2].default_value = -MUD_NOISE_M / 2
    z = nt.nodes.new("ShaderNodeMath")
    z.operation = "ADD"
    nt.links.new(sep.outputs["Z"], z.inputs[0])
    nt.links.new(jitter.outputs[0], z.inputs[1])

    nb = NodeBuilder(nt)
    zs = z.outputs[0]
    # a képletek a Pythonnal közösek (citylapse.formulas.mud_band / mud_top; Fowler k14 #1)
    if lc is not None and lc.water is not None:
        # a meder széle a (lineárisan mintázott, sima) vízmaszkból: a magasság szerinti alsó él a
        # 30 m-es rácsra kivájt mederparton lépcsőt rajzolt (k14, #60, helyi állókép 1841)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image, tex.extension, tex.interpolation = lc.water, "EXTEND", "Linear"
        nt.links.new(uv_nodes(nt, "ShaderNodeVectorMath", geo.outputs["Position"], lc.extent),
                     tex.inputs["Vector"])
        band = formulas.mud_band_masked(nb, zs, nb.math("SUBTRACT", 1.0, tex.outputs["Color"]),
                                         below=below_z, edge=MUD_EDGE_M)
    else:  # az alsó él a zaj fele fölött kezdődik: a meder nem barnul (Google k14)
        band = formulas.mud_band(nb, zs, above=above_z + MUD_NOISE_M / 2, below=below_z,
                                 edge=MUD_EDGE_M)
    amount = nt.nodes.new("ShaderNodeValue")  # kulcsolt erősség
    for frame, value in keys:
        amount.outputs[0].default_value = value
        amount.outputs[0].keyframe_insert("default_value", frame=round(frame))
    factor = nb.math("MULTIPLY", band, amount.outputs[0])
    if reach is not None:  # k17 (#104): az árvíz pontjától `r`-en túl elfogy (formulas.mud_reach)
        cx, cy, r = reach
        dx, dy = (nb.math("SUBTRACT", sep.outputs[a], c) for a, c in (("X", cx), ("Y", cy)))
        dist = nb.math("POWER", nb.math("ADD", nb.math("MULTIPLY", dx, dx),
                                        nb.math("MULTIPLY", dy, dy)), 0.5)
        factor = nb.math("MULTIPLY", factor,
                         formulas.mud_reach(nb, dist, radius=r, edge=MUD_REACH_EDGE_M))
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    nt.links.new(factor, mix.inputs["Factor"])
    nt.links.new(src, mix.inputs["A"])
    mix.inputs["B"].default_value = (*MUD_RGB, 1.0)
    nt.links.new(mix.outputs["Result"], base)



def marsh_dry_mask(nt, nb, lc: Landcover, geo, clock):
    """A száraz perem (0..1) a pixelen (k6, #484): a lefedettség (R, lineárisan mintázva, a perem
    széle így nem lépcsős) és a kódolt idő (alfa, Closest) a talajréteg képletével
    (formulas.layer_value, layer_shown) a `clock` (a kulcsolt perem-óra, marsh.dry_clock_keys)
    szerint."""
    code = lc.code
    uv = uv_nodes(nt, "ShaderNodeVectorMath", geo.outputs["Position"],
                  lc.ground_extent or lc.extent)
    cover, code_tex = (nt.nodes.new("ShaderNodeTexImage") for _ in range(2))
    for tex, interpolation in ((cover, "Linear"), (code_tex, "Closest")):
        tex.image, tex.extension, tex.interpolation = lc.marsh_dry, "CLIP", interpolation
        nt.links.new(uv, tex.inputs["Vector"])
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(cover.outputs["Color"], sep.inputs["Color"])
    alpha = code_tex.outputs["Alpha"]
    value = formulas.layer_value(nb, nb.math("MULTIPLY", alpha, 255.0), step=code.step,
                                 base=code.base, offset=float(code.offset))
    fade = lc.ground_fade if lc.ground_fade is not None else code.fade
    shown = formulas.layer_shown(nb, clock.outputs[0], value, fade)
    return nb.math("MULTIPLY", sep.outputs["Red"],
                   nb.math("MULTIPLY", shown, nb.math("GREATER_THAN", alpha, 0.002)))


POOL_GATE_NODE = "MarshPoolGate"  # k8 (#500): a foltminta kulcsolt kapuja (add_marsh)


def key_pool_gate(mat: bpy.types.Material, gate: dict[int, tuple[float, float]]) -> None:
    """k8 (#500): a mocsár foltmintájának kapuja (marsh.pattern_gate: kocka → (erő, kapu))
    kockánként kulcsolva; csak ahol változik (a kapu máshol 1)."""
    node = mat.node_tree.nodes.get(POOL_GATE_NODE)
    if node is None:
        return
    prev = None
    for frame in sorted(gate):
        value = round(gate[frame][1], 4)
        if value != prev:
            if prev is not None and frame - 1 in gate:  # a kulcsok közt ne csússzon
                node.outputs[0].default_value = prev
                node.outputs[0].keyframe_insert("default_value", frame=frame - 1)
            node.outputs[0].default_value = value
            node.outputs[0].keyframe_insert("default_value", frame=frame)
            prev = value


def marsh_lake_image(lc: "Landcover", e, name: str) -> bpy.types.Image | None:
    """k11 (#516): a mocsár tavainak lefedettsége (citylapse.marsh.marsh_lake_cover) a vízmaszk
    rácsán, Non-Color képként (R = G = B); None, ha nincs vízmaszk vagy a mocsárnak nincs tava."""
    from array import array

    from citylapse.marsh import marsh_lake_cover

    if lc is None or lc._water_red is None:
        return None
    red, (w, h) = lc._water_red
    cover = marsh_lake_cover(e, red, (w, h), lc.extent, top_down=False)
    if not any(cover):
        return None
    img = bpy.data.images.new(name, w, h, alpha=False)
    img.colorspace_settings.name = "Non-Color"
    px = array("f", bytes(4 * 4 * w * h))
    for c in range(3):
        px[c::4] = array("f", cover)
    px[3::4] = array("f", [1.0]) * (w * h)
    img.pixels.foreach_set(px)
    img.pack()
    return img


def add_marsh(mat: bpy.types.Material, keys, *, water_z: float, lc: "Landcover | None" = None,
              reach: tuple[float, float, float] | None = None,
              island: tuple[float, float, float, list] | None = None,
              dry_keys: list[tuple[int, float]] | None = None,
              pool_band: tuple[float, float] = (2900.0, 5800.0),
              relief_attr: str | None = None,
              lake_keys: list[tuple[int, float]] | None = None,
              lake_cover: bpy.types.Image | None = None) -> None:
    """A mocsár (#425, citylapse.marsh): a terep színe a vízszint (`water_z`) és a kulcsolt felső
    él között a nádas és a nyílt vízfoltok színe felé keveredik, a kulcsolt erővel; a `keys`
    (kocka, felső él a túlzott terepen, erő) a marsh_keys-ből. A vízfoltok fényesebbek. A meder
    (vízmaszkkal) nem színeződik, mint az iszapnál (add_flood_mud); a `reach` (x, y, sugár)
    pontjától távolabb elfogy. k5 (#478): az `island` (x, y, sugár, kulcsok: kocka, többlet a
    túlzott terepen; marsh.island_keys) körül a felső él magasabb (formulas.marsh_island_top).
    k6 (#485): a foltminta a `pool_band` (near, far; marsh.scene_pool_band) sávjában olvad
    összefüggő vízzé. k6 (#484): a `dry_keys` (marsh.dry_clock_keys) órájával a házak körüli
    száraz perem (lc.marsh_dry, marsh_dry_mask) kivágja a mocsarat. k7 (#491): a `relief_attr`
    (a terepháló pontattribútuma, marsh.relief_attribute) a felső élt a feltöltött, simított
    domborzaton méri, nem a nyers terepen: a víz a part felől, összefüggően terjed. k8 (#503): a
    tó a `lake_keys` (marsh.lake_keys) órájával, a mocsár előtt és a kiterjedésétől függetlenül
    veszi fel a vízfolt színét. k11 (#516, #519): csak a mocsár tavai (`lake_cover`,
    marsh_lake_image) színeződnek; a színezett tavat a mocsár is lefedi (a tó partján nem marad a
    terep saját, világos vízszínéből körvonal), a tó széle Cubic mintával sima."""
    from citylapse.marsh import (
        ISLAND_EDGE_M,
        MARSH_EDGE_M,
        MARSH_LAKE_TINT,
        MARSH_POOL_RGB,
        MARSH_POOL_ROUGHNESS,
        MARSH_POOL_SCALE,
        MARSH_POOL_SHARE,
        MARSH_REACH_EDGE_M,
        MARSH_REED_RGB,
    )

    nt = mat.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    base = bsdf.inputs["Base Color"]
    if not base.links or not keys:
        return
    src = base.links[0].from_socket
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geo.outputs["Position"], sep.inputs[0])
    nb = NodeBuilder(nt)
    top = nt.nodes.new("ShaderNodeValue")  # kulcsolt felső él (túlzott m)
    amount = nt.nodes.new("ShaderNodeValue")  # kulcsolt erő
    for frame, z, value in keys:
        top.outputs[0].default_value = z
        top.outputs[0].keyframe_insert("default_value", frame=frame)
        amount.outputs[0].default_value = value
        amount.outputs[0].keyframe_insert("default_value", frame=frame)
    lake_clock = amount.outputs[0]
    if lake_keys:  # k8 (#503): a tó saját, előre futó órája (marsh.lake_keys)
        clock_node = nt.nodes.new("ShaderNodeValue")
        for frame, value in lake_keys:
            clock_node.outputs[0].default_value = value
            clock_node.outputs[0].keyframe_insert("default_value", frame=frame)
        lake_clock = clock_node.outputs[0]
    lake = None
    if lc is not None and lc.water is not None:  # a meder széle a sima vízmaszkból (mint az iszap)
        uv = uv_nodes(nt, "ShaderNodeVectorMath", geo.outputs["Position"], lc.extent)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image, tex.extension, tex.interpolation = lc.water, "EXTEND", "Linear"
        nt.links.new(uv, tex.inputs["Vector"])
        wet = tex.outputs["Color"]
        dry = nb.math("SUBTRACT", 1.0, wet)
        if lake_cover is not None:
            # k11 (#519, kritika-szekesfehervar-k10 P3-1/P3-2: 6025-ön két tókörvonal, 6097-en
            # lépcsős, világos tóhatár): a mocsár a `1 − víz` részt fedte, a tó tintje a `víz`
            # részt, így a parton (víz ≈ 0,5) a terep saját, világos vízszínéből víz · (1 − víz)
            # maradt – a mocsár tavának medrét a mocsár is fedi (dry = 1 − víz + tó · óra), a tó
            # színe a Cubic mintájú lefedettséggel keveredik rá (sima, nem texellépcsős szél)
            lin, cub = (nt.nodes.new("ShaderNodeTexImage") for _ in range(2))
            for node, interpolation in ((lin, "Linear"), (cub, "Cubic")):
                node.image, node.extension, node.interpolation = lake_cover, "EXTEND", interpolation
                nt.links.new(uv, node.inputs["Vector"])
            own = nb.math("MULTIPLY", lin.outputs["Color"], lake_clock)
            dry = formulas.marsh_lake_dry(nb, wet, own)
            lake = cub.outputs["Color"]
    else:  # maszk nélkül a vízszint fölötti rámpa
        wet = None
        dry = formulas.smooth01(nb, formulas.ramp(nb, sep.outputs["Z"], water_z, MARSH_EDGE_M))
    top_z = top.outputs[0]
    if island is not None and island[3]:  # k5 (#478): a sziget gyűrűje (marsh.island_top)
        ix, iy, ir, ikeys = island
        extra = nt.nodes.new("ShaderNodeValue")  # kulcsolt többlet (túlzott m)
        for frame, value in ikeys:
            extra.outputs[0].default_value = value
            extra.outputs[0].keyframe_insert("default_value", frame=frame)
        dx, dy = (nb.math("SUBTRACT", sep.outputs[a], c) for a, c in (("X", ix), ("Y", iy)))
        idist = nb.math("POWER", nb.math("ADD", nb.math("MULTIPLY", dx, dx),
                                         nb.math("MULTIPLY", dy, dy)), 0.5)
        top_z = formulas.marsh_island_top(nb, top_z, extra.outputs[0], idist, radius=ir,
                                          edge=ISLAND_EDGE_M)
    height = sep.outputs["Z"]
    if relief_attr is not None:  # k7 (#491): a mocsár domborzata (marsh.marsh_relief)
        attr = nt.nodes.new("ShaderNodeAttribute")
        attr.attribute_type, attr.attribute_name = "GEOMETRY", relief_attr
        height = attr.outputs["Fac"]
    band = formulas.marsh_band(nb, height, top_z, dry, edge=MARSH_EDGE_M)
    factor = nb.math("MULTIPLY", band, amount.outputs[0])
    if lc is not None and lc.marsh_dry is not None and dry_keys:
        # k6 (#484): a házak körüli száraz perem (marsh.MARSH_DRY_M) a ház idejétől kivágja a
        # mocsarat; az órája a házak évével jár (marsh.dry_clock_keys; a plan_check._marsh_dry
        # ugyanezt számolja)
        clock = nt.nodes.new("ShaderNodeValue")
        for frame, value in dry_keys:
            clock.outputs[0].default_value = value
            clock.outputs[0].keyframe_insert("default_value", frame=frame)
        factor = nb.math("MULTIPLY", factor,
                         nb.math("SUBTRACT", 1.0, marsh_dry_mask(nt, nb, lc, geo, clock)))
    if reach is not None:  # a mocsár pontjától `r`-en túl elfogy (formulas.mud_reach)
        cx, cy, r = reach
        dx, dy = (nb.math("SUBTRACT", sep.outputs[a], c) for a, c in (("X", cx), ("Y", cy)))
        dist = nb.math("POWER", nb.math("ADD", nb.math("MULTIPLY", dx, dx),
                                        nb.math("MULTIPLY", dy, dy)), 0.5)
        reach_f = formulas.mud_reach(nb, dist, radius=r, edge=MARSH_REACH_EDGE_M)
        factor = nb.math("MULTIPLY", factor, reach_f)
    # nádas és nyílt vízfoltok: egy nagy léptékű zaj küszöbe (a foltok szélén lágyan)
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = MARSH_POOL_SCALE
    nt.links.new(geo.outputs["Position"], noise.inputs["Vector"])
    pool = formulas.smooth01(nb, formulas.ramp(nb, noise.outputs["Fac"],
                                               1.0 - MARSH_POOL_SHARE - 0.05, 0.1))
    # k5 (#476): messziről a foltminta összefüggő vízzé olvad (marsh.pool_far a Python-tükre)
    view = nt.nodes.new("ShaderNodeCameraData").outputs["View Distance"]
    near, far = pool_band  # k6 (#485): a folt képi méretéből (marsh.scene_pool_band)
    pool = formulas.marsh_pool_far(nb, pool, view, near=near, far=far)
    # k8 (#500): a visszapörgetésben a minta fokozatosan jön (marsh.pattern_gate, key_pool_gate)
    gate = nt.nodes.new("ShaderNodeValue")
    gate.name = gate.label = POOL_GATE_NODE
    gate.outputs[0].default_value = 1.0
    pool = formulas.marsh_pool_gate(nb, pool, gate.outputs[0])
    colour = nt.nodes.new("ShaderNodeMix")
    colour.data_type = "RGBA"
    nt.links.new(pool, colour.inputs["Factor"])
    colour.inputs["A"].default_value = (*MARSH_REED_RGB, 1.0)
    colour.inputs["B"].default_value = (*MARSH_POOL_RGB, 1.0)
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    nt.links.new(factor, mix.inputs["Factor"])
    nt.links.new(src, mix.inputs["A"])
    nt.links.new(colour.outputs["Result"], mix.inputs["B"])
    result = mix.outputs["Result"]
    if lake is not None:  # k7 (#496): a mocsár tava a vízfolt színe felé (egy víz)
        # k11 (#516): csak a mocsár tavai (marsh.marsh_lake_cover), a térbeli hatótáv helyett
        mix_lake = nt.nodes.new("ShaderNodeMix")
        mix_lake.data_type = "RGBA"
        nb.set(mix_lake.inputs["Factor"], formulas.marsh_lake(nb, lake, lake_clock, 1.0,
                                                              tint=MARSH_LAKE_TINT))
        nt.links.new(result, mix_lake.inputs["A"])
        mix_lake.inputs["B"].default_value = (*MARSH_POOL_RGB, 1.0)
        result = mix_lake.outputs["Result"]
    nt.links.new(result, base)
    rough = bsdf.inputs["Roughness"]
    if not rough.links:  # a vízfolt fényes: az érdesség a fűé és a vízé közt
        shiny = nb.math("MULTIPLY", factor, pool)
        r = nt.nodes.new("ShaderNodeMix")
        r.data_type = "FLOAT"
        nt.links.new(shiny, r.inputs["Factor"])
        r.inputs["A"].default_value = rough.default_value
        r.inputs["B"].default_value = MARSH_POOL_ROUGHNESS
        nt.links.new(r.outputs["Result"], rough)
