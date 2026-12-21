"""A városhatár a képen (a mező: citylapse/boundary.py): a sárga vonal a terep anyagán (Sydney k4)
és a városon kívüli táj tompítása a világ anyagain (Szfv k16, #553).

A `city_boundary.png` (16 bit, RGBA: év, meredekség, zsák-bezáródás, part) a teljes terepen
fekszik. Egy közös shader-csoport (`CITY_BOUNDARY_GROUP`) a világpozícióból olvassa, és két
tényezőt ad:

- **Line** (a sárga vonal, `line: true`): ott, ahol a mező az aktuális év szintvonalához a vonal
  félszélességénél közelebb esik: `|F − Y| / |∇F| < ½ · width_ratio · nézési távolság`. A
  szélesség így a képen állandó, a nézési távolság `near_m` sávjában be- és kiúszik, a part
  mentén, a sík (körbezárt) részen és a bezáródó zsák szélén nem rajzol.
- **Outside** (a tompítás, `dim` > 0): a szintvonalon kívül mért távolság (`(F − Y) / |∇F|`,
  méter) `dim_soft_m` alatt 0 → 1 – a beépült terület széle lágy, és az évvel együtt tágul. A
  `dim_near_m` sávjában (alapból a `near_m`) be- és kiúszik, a vonal első évétől (`from_year` +
  `fade_years`) jön be, így a város megjelenése előtt nincs tompítás.

Az év a csoport `CITY_BOUNDARY_YEAR_NODE` értéke, képkockánként kulcsolva (build_scene), mint a
felhők órája: egy kulcssor minden anyagnak, nincs runtime-frissítés.
"""

from pathlib import Path

import bpy

from citylapse.style import srgb_to_linear

from .common import NodeBuilder, _move_fcurves, keeps_colour, new_socket, uv_nodes

LINE_SOFT = 0.45  # a vonal belső része (a félszélesség arányában) teljes, utána élsimítás
CITY_BOUNDARY_GROUP = "CityBoundary"
CITY_BOUNDARY_YEAR_NODE = "CityBoundaryYear"
DIM_NODE_LABEL = "CityOutsideDim"  # a tompítás keverője (kétszer ne kerüljön egy anyagba)


def _map_range(nb: NodeBuilder, value, lo, hi, to_lo: float = 0.0, to_hi: float = 1.0):
    node = nb.nodes.new("ShaderNodeMapRange")
    node.interpolation_type = "SMOOTHSTEP"
    node.clamp = True
    nb.set(node.inputs["Value"], value)
    nb.set(node.inputs["From Min"], lo)
    nb.set(node.inputs["From Max"], hi)
    node.inputs["To Min"].default_value = to_lo
    node.inputs["To Max"].default_value = to_hi
    return node.outputs["Result"]


def load_image(spec: dict, scene_dir: Path) -> bpy.types.Image | None:
    path = scene_dir / spec["file"]
    if not path.exists():
        return None
    img = bpy.data.images.load(str(path))
    img.colorspace_settings.name = "Non-Color"
    img.alpha_mode = "CHANNEL_PACKED"  # az alfa adat (part-tényező), nem átlátszóság
    if hasattr(img, "use_half_precision"):  # a 16 bites év ne kerekedjen a GPU-n félpontosra
        img.use_half_precision = False
    img.pack()  # a .blend a projekt nélkül (a felhős gépen) is hordozható
    return img


def boundary_group(spec: dict, scene_dir: Path) -> bpy.types.NodeTree | None:
    """A közös csoport (Line, Outside kimenettel), vagy None, ha nincs kép."""
    if (g := bpy.data.node_groups.get(CITY_BOUNDARY_GROUP)) is not None:
        return g
    img = load_image(spec, scene_dir)
    if img is None:
        return None
    g = bpy.data.node_groups.new(CITY_BOUNDARY_GROUP, "ShaderNodeTree")
    new_socket(g, "Line", "OUTPUT", "NodeSocketFloat")
    new_socket(g, "Outside", "OUTPUT", "NodeSocketFloat")
    nt, nb = g, NodeBuilder(g)
    out = nt.nodes.new("NodeGroupOutput")
    year_node = nt.nodes.new("ShaderNodeValue")
    year_node.name = year_node.label = CITY_BOUNDARY_YEAR_NODE
    year = year_node.outputs[0]
    pos = nt.nodes.new("ShaderNodeNewGeometry").outputs["Position"]
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image, tex.extension, tex.interpolation = img, "EXTEND", "Linear"
    nt.links.new(uv_nodes(nt, "ShaderNodeVectorMath", pos, spec["extent"]), tex.inputs["Vector"])
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(tex.outputs["Color"], sep.inputs["Color"])
    base, span = spec["base_year"], spec["year_span"]
    field = nb.math("ADD", nb.math("MULTIPLY", sep.outputs["Red"], span), base)
    slope = nb.math("MULTIPLY", sep.outputs["Green"], spec["grad_max"])
    pocket = nb.math("ADD", nb.math("MULTIPLY", sep.outputs["Blue"], span), base)
    coast = tex.outputs["Alpha"]
    dist = nt.nodes.new("ShaderNodeCameraData").outputs["View Distance"]
    # a szintvonaltól mért előjeles távolság méterben (elsőrendű közelítés; kint pozitív)
    signed = nb.math("DIVIDE", nb.math("SUBTRACT", field, year),
                     nb.math("MAXIMUM", slope, spec["flat_gradient"]))
    appear = nb.math("DIVIDE", nb.math("SUBTRACT", year, spec["from_year"]),
                     max(spec["fade_years"], 1e-3), clamp=True)
    # a vonal
    half = nb.math("MULTIPLY", dist, 0.5 * spec["width_ratio"])
    line = _map_range(nb, nb.math("ABSOLUTE", signed, 0.0), nb.math("MULTIPLY", half, LINE_SOFT),
                      half, 1.0, 0.0)
    flat = nb.math("GREATER_THAN", slope, spec["flat_gradient"])
    closing = nb.math("DIVIDE", nb.math("SUBTRACT", pocket, year),
                      max(spec["pocket_fade_years"], 1e-3), clamp=True)
    lo, hi = spec["near_m"]
    shore = _map_range(nb, coast, 0.3, 0.7)
    for factor in (flat, closing, appear, _map_range(nb, dist, lo, hi), shore):
        line = nb.math("MULTIPLY", line, factor)
    nt.links.new(line, out.inputs["Line"])
    # a tompítás: a szintvonalon kívül dim_soft_m alatt 0 → 1
    outside = _map_range(nb, signed, 0.0, max(spec["dim_soft_m"], 1.0))
    dlo, dhi = spec.get("dim_near_m") or spec["near_m"]
    for factor in (appear, _map_range(nb, dist, dlo, dhi)):
        outside = nb.math("MULTIPLY", outside, factor)
    nt.links.new(outside, out.inputs["Outside"])
    return g


def _base_source(nt, base_in):
    """A Principled alapszín forrása (a meglévő link, vagy egy új színcsomópont)."""
    if base_in.links:
        return base_in.links[0].from_socket
    rgb = nt.nodes.new("ShaderNodeRGB")
    rgb.outputs[0].default_value = tuple(base_in.default_value)
    # az animált alapszín kulcsai az új csomópontra (mint common.add_scene_desat, Codex k24 #1)
    _move_fcurves(nt, base_in.path_from_id("default_value"),
                  rgb.outputs[0].path_from_id("default_value"))
    return rgb.outputs[0]


def add_line(mat: bpy.types.Material, group: bpy.types.NodeTree, spec: dict) -> bool:
    """A sárga vonalat a `mat` (a terep Grass anyaga) alapszínébe és fénylésébe keveri."""
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf is None:
        return False
    nb = NodeBuilder(nt)
    node = nt.nodes.new("ShaderNodeGroup")
    node.node_tree = group
    alpha = node.outputs["Line"]
    rgb = (*srgb_to_linear(tuple(spec["color"])), 1.0)
    base_in = bsdf.inputs["Base Color"]
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    nb.set(mix.inputs["Factor"], alpha)
    nt.links.new(_base_source(nt, base_in), mix.inputs["A"])
    mix.inputs["B"].default_value = rgb
    nt.links.new(mix.outputs["Result"], base_in)
    bsdf.inputs["Emission Color"].default_value = rgb
    nb.set(bsdf.inputs["Emission Strength"], nb.math("MULTIPLY", alpha, spec["emission"]))
    return True


def add_dim(mat: bpy.types.Material, group: bpy.types.NodeTree, spec: dict) -> bool:
    """A városon kívüli rész tompítása: az alapszín a saját szürke (RGBToBW) változata és a
    `dim_darken` szorzó felé, `dim` · Outside arányban. Hamis, ha az anyag nem Principled, fényjel
    (keeps_colour), vagy már tompított."""
    nt = mat.node_tree
    if nt is None or keeps_colour(mat) or any(n.label == DIM_NODE_LABEL for n in nt.nodes):
        return False
    bsdf = nt.nodes.get("Principled BSDF")
    base_in = bsdf.inputs["Base Color"]
    nb = NodeBuilder(nt)
    src = _base_source(nt, base_in)
    node = nt.nodes.new("ShaderNodeGroup")
    node.node_tree = group
    bw = nt.nodes.new("ShaderNodeRGBToBW")
    nt.links.new(src, bw.inputs["Color"])
    grey = nb.math("MULTIPLY", bw.outputs["Val"], spec["dim_darken"])
    # a teljes szürke helyett a saját szín sötétített keveréke (dim_grey: a szürke aránya)
    tint = nt.nodes.new("ShaderNodeMix")
    tint.data_type = "RGBA"
    tint.inputs["Factor"].default_value = spec["dim_grey"]
    dark = nt.nodes.new("ShaderNodeMix")
    dark.data_type, dark.blend_type = "RGBA", "MULTIPLY"
    dark.inputs["Factor"].default_value = 1.0
    nt.links.new(src, dark.inputs["A"])
    dark.inputs["B"].default_value = (spec["dim_darken"],) * 3 + (1.0,)
    nt.links.new(dark.outputs["Result"], tint.inputs["A"])
    nt.links.new(grey, tint.inputs["B"])
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    mix.label = DIM_NODE_LABEL
    nb.set(mix.inputs["Factor"], nb.math("MULTIPLY", node.outputs["Outside"], spec["dim"]))
    nt.links.new(src, mix.inputs["A"])
    nt.links.new(tint.outputs["Result"], mix.inputs["B"])
    nt.links.new(mix.outputs["Result"], base_in)
    return True


def add_city_boundary(terrain_mat: bpy.types.Material | None, spec: dict, scene_dir: Path,
                      timeline) -> dict:
    """A városhatár a jelenetben: a csoport, az év kulcsai, a tompítás a világ minden anyagán
    (`dim` > 0; a világ anyagai után, a SceneDesat előtt hívandó), és a vonal a terepen (`line`).
    Visszaadja, mi került be (`line`: bool, `dim`: a tompított anyagok száma)."""
    group = boundary_group(spec, scene_dir)
    if group is None:
        return {"line": False, "dim": 0}
    out = group.nodes[CITY_BOUNDARY_YEAR_NODE].outputs[0]
    for frame in range(timeline.frame_start, timeline.last_frame + 1):  # a prológussal
        out.default_value = timeline.year_at(frame)
        out.keyframe_insert("default_value", frame=frame)
    dimmed = 0
    if spec.get("dim", 0.0) > 0:
        for mat in list(bpy.data.materials):
            if mat.node_tree is not None and add_dim(mat, group, spec):
                dimmed += 1
    line = bool(spec.get("line", True)) and terrain_mat is not None \
        and add_line(terrain_mat, group, spec)
    return {"line": line, "dim": dimmed}
