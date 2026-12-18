"""Közös: színek, fény- és kamerakonstansok, anyagok, pára, node-segédek."""


import bpy
from mathutils import Vector

from citylapse import blender_contract as names
from citylapse.interp import smoothstep
from citylapse.timeline import cloud_clock

WALL_RGB = (0.93, 0.88, 0.80)


ROOF_RGB = (0.78, 0.36, 0.20)


GRASS_RGB = ((0.19, 0.35, 0.11), (0.30, 0.45, 0.17))


TREE_RGB = (0.12, 0.27, 0.10)


SKY_RGB = (0.70, 0.70, 0.66)  # meleg, szürkés pára (a hideg kék helyett, kritika): ebbe olvad a táj


ZENITH_RGB = (0.24, 0.40, 0.70)  # fent tompább kék ég


SUN_RGB = (1.0, 0.80, 0.60)  # meleg délutáni fény


SUN_ELEVATION_DEG = 36  # 24°-nál a dombok és erdők árnyéka fekete csíkokként húzódott a mezőkön


SUN_ENERGY = 5.0
SKY_STRENGTH = 1.0  # az égbolt fénye nappal (éjjel a NIGHT_DEPTH-szel halványított része)


# légköri pára: a képlet és a számok közösek a render előtti ellenőrzéssel (haze_factor)
HAZE_START_M, HAZE_END_M, HAZE_MAX = names.HAZE_START_M, names.HAZE_END_M, names.HAZE_MAX
EDGE_FADE_M = names.EDGE_FADE_M
_haze_extent: tuple[float, float, float, float] | None = None  # a terep (x0, y0, x1, y1)
_haze_scale = 1.0  # names.haze_scale (camera.haze_scale)


def set_haze_scale(scale: float) -> None:
    """A pára léptéke (`camera.haze_scale`, Sydney k2): az anyagok létrehozása előtt kell."""
    global _haze_scale
    _haze_scale = scale


def set_haze_extent(extent: tuple[float, float, float, float]) -> None:
    """A terep kiterjedése a párához: a szélétől befelé EDGE_FADE_M-en minden anyag az ég
    színébe olvad (konkurencia-k10: látszott a világ széle). Az anyagok létrehozása előtt kell."""
    global _haze_extent
    _haze_extent = extent


def haze_extent_set() -> bool:
    return _haze_extent is not None


OUTLINE_RGB = (0.03, 0.03, 0.04)


OUTLINE_WIDTH = 0.04  # a körvonal vastagsága a betűméret arányában (4. kör: 0,07 → vékonyabb)
# címsáv nélkül (Sydney k3 P2-7, `output.caption_band`: false) a fejezetcím és az alcím körvonala
# vastagabb: a sötét sáv helyett ez választja el a betűt a világos háttértől (a 4. kör előtti érték)
CAPTION_SOFT_OUTLINE_WIDTH = 0.07


FLAME_RGB, ARMY_RGB = (1.0, 0.12, 0.01), (0.45, 0.06, 0.05)


CLIP_START_M = 5.0


OVERLAY_DIST = names.OVERLAY_DIST  # a kamerához rögzített feliratok távolsága


OVERLAY_LENS_MM = names.OVERLAY_LENS_MM


# enyhe mélységélesség (0.006 körül már erős makett-hatás); a plan_check is ezt használja
DEFAULT_DOF_FSTOP = names.DEFAULT_DOF_FSTOP


def material(name: str, rgb, *, roughness=0.8, emission=None, strength=1.0,
             haze=True) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    bsdf.inputs["Roughness"].default_value = roughness
    if emission is not None:
        bsdf.inputs["Emission Color"].default_value = (*emission, 1.0)
        bsdf.inputs["Emission Strength"].default_value = strength
    if haze:
        add_haze(mat)
    return mat


HAZE_SKY_NODE = "HazeSky"


def add_haze(mat: bpy.types.Material) -> None:
    """Légköri pára: a kamerától távolodva a felület az ég színébe olvad (Latos-videók),
    így a terep széle nem látszik („terepasztal”-hatás ellen)."""
    nt = mat.node_tree
    out = nt.nodes["Material Output"]
    surface = out.inputs["Surface"].links[0].from_socket
    dist = nt.nodes.new("ShaderNodeCameraData").outputs["View Distance"]
    ramp = nt.nodes.new("ShaderNodeMapRange")
    ramp.interpolation_type = "SMOOTHSTEP"
    ramp.inputs["From Min"].default_value = HAZE_START_M * _haze_scale
    ramp.inputs["From Max"].default_value = HAZE_END_M * _haze_scale
    ramp.inputs["To Max"].default_value = HAZE_MAX
    nt.links.new(dist, ramp.inputs["Value"])
    fac = ramp.outputs["Result"]
    # = blender_contract.haze_factor: a `ramp` a távolsági tag (HAZE_MAX · smoothstep), a `fade`
    # a szél felőli (smoothstep(1 − szél/EDGE_FADE_M)), a kettő maximuma a pára
    if _haze_extent is not None:  # a terep széle felé teljes pára
        x0, y0, x1, y1 = _haze_extent
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(nt.nodes.new("ShaderNodeNewGeometry").outputs["Position"], sep.inputs[0])
        edge = None
        for axis, lo, hi in (("X", x0, x1), ("Y", y0, y1)):
            for sign, bound in ((1.0, lo), (-1.0, hi)):
                d = nt.nodes.new("ShaderNodeMath")  # a szélig mért távolság: ±(c − határ)
                d.operation = "MULTIPLY_ADD"
                d.inputs[1].default_value = sign
                d.inputs[2].default_value = -sign * bound
                nt.links.new(sep.outputs[axis], d.inputs[0])
                if edge is None:
                    edge = d.outputs[0]
                else:
                    m = nt.nodes.new("ShaderNodeMath")
                    m.operation = "MINIMUM"
                    nt.links.new(edge, m.inputs[0])
                    nt.links.new(d.outputs[0], m.inputs[1])
                    edge = m.outputs[0]
        fade = nt.nodes.new("ShaderNodeMapRange")
        fade.interpolation_type = "SMOOTHSTEP"
        fade.inputs["From Min"].default_value = 0.0
        fade.inputs["From Max"].default_value = EDGE_FADE_M
        fade.inputs["To Min"].default_value, fade.inputs["To Max"].default_value = 1.0, 0.0
        nt.links.new(edge, fade.inputs["Value"])
        both = nt.nodes.new("ShaderNodeMath")
        both.operation = "MAXIMUM"
        nt.links.new(fac, both.inputs[0])
        nt.links.new(fade.outputs["Result"], both.inputs[1])
        fac = both.outputs[0]
    sky = nt.nodes.new("ShaderNodeEmission")
    sky.name = HAZE_SKY_NODE  # éjjel az égbolttal együtt halványul (camera.animate_night)
    sky.inputs["Color"].default_value = (*SKY_RGB, 1.0)
    mix = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(fac, mix.inputs["Fac"])
    nt.links.new(surface, mix.inputs[1])
    nt.links.new(sky.outputs["Emission"], mix.inputs[2])
    nt.links.new(mix.outputs["Shader"], out.inputs["Surface"])


def uv_nodes(nt, kind_math: str, kind_coord_out, extent):
    """(pozíció − sarok) / méret → 0..1 textúrakoordináta (shader- és GN-fában is)."""
    x0, y0, x1, y1 = extent
    sub = nt.nodes.new(kind_math)
    sub.operation = "SUBTRACT"
    sub.inputs[1].default_value = (x0, y0, 0.0)
    nt.links.new(kind_coord_out, sub.inputs[0])
    div = nt.nodes.new(kind_math)
    div.operation = "DIVIDE"
    div.inputs[1].default_value = (x1 - x0, y1 - y0, 1.0)
    nt.links.new(sub.outputs[0], div.inputs[0])
    return div.outputs[0]


def transparent_material(name: str, rgb, alpha: float, haze=False) -> bpy.types.Material:
    mat = material(name, rgb, roughness=1.0, haze=haze)
    mat.surface_render_method = "BLENDED"
    mat.node_tree.nodes["Principled BSDF"].inputs["Alpha"].default_value = alpha
    return mat


def vec(d: dict) -> Vector:
    return Vector((d["x"], d["y"], d["z"]))


def link(obj: bpy.types.Object, scene: bpy.types.Scene | None = None) -> bpy.types.Object:
    (scene or bpy.context.scene).collection.objects.link(obj)
    return obj


class NodeBuilder:
    """Vékony segéd a node-gráf építéséhez: az értékeket beállítja, a socketeket köti."""

    def __init__(self, group: bpy.types.NodeTree):
        self.nodes, self.links = group.nodes, group.links

    def new(self, kind: str, **inputs):
        node = self.nodes.new(kind)
        for key, val in inputs.items():
            self.set(node.inputs[key], val)
        return node

    def set(self, sock, val) -> None:
        if isinstance(val, bpy.types.NodeSocket):
            self.links.new(val, sock)
        else:
            sock.default_value = val

    def math(self, op: str, a, b, clamp=False):
        node = self.nodes.new("ShaderNodeMath")
        node.operation, node.use_clamp = op, clamp
        self.set(node.inputs[0], a)
        self.set(node.inputs[1], b)
        return node.outputs[0]

    def compare(self, op: str, a, b):
        node = self.nodes.new("FunctionNodeCompare")
        node.data_type, node.operation = "FLOAT", op
        self.set(node.inputs[0], a)
        self.set(node.inputs[1], b)
        return node.outputs[0]

    def attr(self, name: str, data_type: str = "FLOAT"):
        node = self.nodes.new("GeometryNodeInputNamedAttribute")
        node.data_type = data_type
        node.inputs["Name"].default_value = name
        return node.outputs["Attribute"]


def new_socket(group, name, in_out, kind):
    return group.interface.new_socket(name, in_out=in_out, socket_type=kind)


def smoothstep01(t: float) -> float:
    """= citylapse.interp.smoothstep (0..1-re szorítva)."""
    return smoothstep(t)



# felhőárnyékok (konkurencia-kritika 4.): nagy, lassan úszó foltok a terepen, a fákon, a
# házakon és a vízen; a filmidőhöz kötve, így a megállásoknál is él a kép
CLOUD_SCALE_M = 700.0  # a foltok jellemző mérete
CLOUD_DRIFT_M_S = (18.0, 7.0)  # sodródás a filmidőben (m/s), nagyjából keletnek
CLOUD_DARK = 0.78  # a felhő alatt ennyire sötét a felszín (1 = nincs árnyék); 13. kör (konkurencia-
# k12, issue #36): 0,85-nél a sötétzöld füvön alig látszott
CLOUD_COVER = (0.52, 0.66)  # a zaj értéktartománya, amelyen az árnyék lágyan átmegy


def cloud_group() -> bpy.types.NodeTree:
    """Közös shader-csoport: kimenete a felhőárnyék-szorzó (CLOUD_DARK…1)."""
    if (g := bpy.data.node_groups.get(names.CLOUD_GROUP)) is not None:
        return g
    g = bpy.data.node_groups.new(names.CLOUD_GROUP, "ShaderNodeTree")
    new_socket(g, "Factor", "OUTPUT", "NodeSocketFloat")
    nt = g
    out = nt.nodes.new("NodeGroupOutput")
    pos = nt.nodes.new("ShaderNodeNewGeometry").outputs["Position"]
    clock = nt.nodes.new("ShaderNodeValue")  # a filmidő (s), animate_clouds kulcsolja
    clock.name = "CloudTime"
    # k24 (#252): a záró kitartás kockáin a runtime set_frame növeli (epilogue_cloud_offset)
    offset = nt.nodes.new("ShaderNodeValue")
    offset.name = names.CLOUD_OFFSET_NODE
    drift = nt.nodes.new("ShaderNodeMath")
    drift.operation = "ADD"
    nt.links.new(clock.outputs[0], drift.inputs[0])
    nt.links.new(offset.outputs[0], drift.inputs[1])
    move = nt.nodes.new("ShaderNodeVectorMath")
    move.operation = "MULTIPLY_ADD"  # pozíció − idő · sebesség
    nt.links.new(pos, move.inputs[0])
    move.inputs[1].default_value = (1.0, 1.0, 0.0)
    speed = nt.nodes.new("ShaderNodeCombineXYZ")
    for axis, v in zip("XY", CLOUD_DRIFT_M_S, strict=True):
        m = nt.nodes.new("ShaderNodeMath")
        m.operation = "MULTIPLY"
        nt.links.new(drift.outputs[0], m.inputs[0])
        m.inputs[1].default_value = -v
        nt.links.new(m.outputs[0], speed.inputs[axis])
    nt.links.new(speed.outputs[0], move.inputs[2])
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.noise_dimensions = "2D"
    noise.inputs["Scale"].default_value = 1.0 / CLOUD_SCALE_M
    noise.inputs["Detail"].default_value = 3.0
    nt.links.new(move.outputs[0], noise.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeMapRange")
    ramp.interpolation_type = "SMOOTHSTEP"
    ramp.inputs["From Min"].default_value, ramp.inputs["From Max"].default_value = CLOUD_COVER
    ramp.inputs["To Min"].default_value, ramp.inputs["To Max"].default_value = 1.0, CLOUD_DARK
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Value"])
    nt.links.new(ramp.outputs["Result"], out.inputs["Factor"])
    return g


def add_cloud_shadow(mat: bpy.types.Material) -> None:
    """A Principled BSDF alapszínét megszorozza a felhőárnyékkal (cloud_group)."""
    nt = mat.node_tree
    base = nt.nodes["Principled BSDF"].inputs["Base Color"]
    if base.links:
        src = base.links[0].from_socket
    else:
        rgb = nt.nodes.new("ShaderNodeRGB")
        rgb.outputs[0].default_value = tuple(base.default_value)
        src = rgb.outputs[0]
    group = nt.nodes.new("ShaderNodeGroup")
    group.node_tree = cloud_group()
    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type, mul.blend_type = "RGBA", "MULTIPLY"
    mul.inputs["Factor"].default_value = 1.0
    nt.links.new(src, mul.inputs["A"])
    nt.links.new(group.outputs["Factor"], mul.inputs["B"])
    nt.links.new(mul.outputs["Result"], base)


SCENE_DESAT_NODE = "SceneDesat"  # k24 (#251): a kép többi részének szürkítése (0..1, kulcsolva)


def scene_desat_node(nt) -> bpy.types.NodeSocket:
    """Az anyag SceneDesat értéke (Value node; a desaturate_world kulcsolja)."""
    node = nt.nodes.new("ShaderNodeValue")
    node.name = SCENE_DESAT_NODE
    return node.outputs[0]


def keeps_colour(mat: bpy.types.Material) -> bool:
    """Színes marad-e az anyag a szürkítésben (Google k24 #13: eddig `is_light_sign`, de a nem
    Principled anyagokra is igazat adott): az önálló fényjel (fénygyűrű, kiemelt út, hálózat,
    nyíl – a Principled BSDF fénylése nem kötött, és nem nulla; ezek maguk is kiemelések), és
    minden nem Principled anyag (a szöveg- és fotóanyagok), amihez nem nyúlunk."""
    bsdf = mat.node_tree.nodes.get("Principled BSDF") if mat.node_tree else None
    if bsdf is None:
        return True  # nem Principled (pl. a szöveg- és fotóanyagok): nem nyúlunk hozzá
    strength = bsdf.inputs["Emission Strength"]
    return not strength.links and strength.default_value > 0.0


def _move_fcurves(tree, old_path: str, new_path: str) -> None:
    """A node-fa animációjának `old_path` görbéi `new_path`-ra (Blender 4.4+ réselt action)."""
    ad = tree.animation_data
    if ad is None or ad.action is None:
        return
    from bpy_extras import anim_utils

    bag = anim_utils.action_get_channelbag_for_slot(ad.action, ad.action_slot)
    for fc in (bag.fcurves if bag is not None else ()):
        if fc.data_path == old_path:
            fc.data_path = new_path


def add_scene_desat(mat: bpy.types.Material) -> None:
    """k24 (#251): a Principled BSDF alapszíne a SceneDesat (0..1) szerint a saját szürke
    (RGBToBW) változata felé keveredik – a kiemelés idején a kép többi része szürkül. A végén
    fut (az iszap, a felhőárnyék és a többi alapszín-módosítás után), hogy mindet szürkítse."""
    nt = mat.node_tree
    base = nt.nodes["Principled BSDF"].inputs["Base Color"]
    if base.links:
        src = base.links[0].from_socket
    else:
        rgb = nt.nodes.new("ShaderNodeRGB")
        rgb.outputs[0].default_value = tuple(base.default_value)
        src = rgb.outputs[0]
        # Codex k24 #1: az animált alapszín (a tető → rom átmenet, effects._key_ruin_roof)
        # kulcsai az új színcsomópontra kerülnek, különben a leválasztott socketen maradnak
        _move_fcurves(nt, base.path_from_id("default_value"),
                      src.path_from_id("default_value"))
    bw = nt.nodes.new("ShaderNodeRGBToBW")
    nt.links.new(src, bw.inputs["Color"])
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    nt.links.new(scene_desat_node(nt), mix.inputs["Factor"])
    nt.links.new(src, mix.inputs["A"])
    nt.links.new(bw.outputs["Val"], mix.inputs["B"])
    nt.links.new(mix.outputs["Result"], base)


def desaturate_world(keys: list[tuple[int, float]],
                     own: dict[str, list[tuple[int, float]]] | None = None) -> list[str]:
    """k24 (#251): a világ minden anyaga (a fényjelek kivételével) SceneDesat-et kap, és mind
    ugyanazokat a kulcsokat (citylapse.focus.desaturation_keys). A Wall/Roof a sajátját már a
    color_attribute_material-ban kapta (az izzó házakat kímélve). Az Overlay-jelenet (HUD,
    feliratok, fotók) előtt fut, így az nem érintett. Visszaadja a szürkülő anyagok nevét. Az
    `own` (Szfv k17, #565): anyagnév → saját kulcsok (a kiemelt szerkezet a saját fejezetében
    színes marad)."""
    names_out = []
    for mat in bpy.data.materials:
        if mat.node_tree is None:
            continue
        if SCENE_DESAT_NODE not in mat.node_tree.nodes:
            if keeps_colour(mat):
                continue
            add_scene_desat(mat)
        names_out.append(mat.name)
        out = mat.node_tree.nodes[SCENE_DESAT_NODE].outputs[0]
        for frame, value in (own or {}).get(mat.name, keys):
            out.default_value = value
            out.keyframe_insert("default_value", frame=frame)
    return names_out


def make_linear(id_data, data_path: str) -> None:
    """Az `id_data` `data_path` fcurve-jének minden kulcsa lineáris (a Blender 5 rétegzett
    actionjeinek csatornacsomagjában). k13 Fowler P3 / #43: a globális
    `keyframe_new_interpolation_type` átállítása helyett."""
    from bpy_extras.anim_utils import action_get_channelbag_for_slot

    ad = id_data.animation_data
    if ad is None or ad.action is None:
        return
    bag = action_get_channelbag_for_slot(ad.action, ad.action_slot)
    if bag is None:  # a slotnak még nincs csatornacsomagja (Google k14)
        return
    for fc in bag.fcurves:
        if fc.data_path == data_path:
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR"


def animate_clouds(timeline) -> None:
    """A felhők órája (citylapse.timeline.cloud_clock): lineáris kulcsok a film elején és végén,
    a prológus végén (a visszatekeréskor vissza 0-ra; k15) – nincs driver, nincs szkript."""
    group = cloud_group()
    node = group.nodes["CloudTime"]
    for frame in sorted({timeline.frame_start, timeline.frame_end, timeline.last_frame}):
        node.outputs[0].default_value = cloud_clock(timeline, frame)
        node.outputs[0].keyframe_insert("default_value", frame=frame)
    make_linear(group, 'nodes["CloudTime"].outputs[0].default_value')
