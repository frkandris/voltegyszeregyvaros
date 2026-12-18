"""Épületek: egyetlen mesh színekkel, tornyokkal; Grow node-csoport."""


import math

import bpy

from citylapse import formulas
from citylapse.church import WINDOW_SPACING_M, nave_details, tower_details
from citylapse.focus import FOCUS_SLOTS, GLOW_RAMP, background_fade_keys, focus_slots
from citylapse.geo import centroid
from citylapse.roofs import GableRoof, building_roof, gable_faces, growth_top, hall_roof_faces
from citylapse.ruins import NO_SWAP_FRAME
from citylapse.style import (
    BELL_PROFILE,
    HALL_GLASS_RGB,
    HALL_TOOTH_RGB,
    ONION2_LANTERN,
    ONION2_LANTERN_R,
    ONION2_SPLIT,
    ONION2_TOP_R,
    ONION_PROFILE,
    WOOD_ROOF_RGB,
    WOOD_WALL_RGB,
    apse,
    building_style,
    church_towers,
    is_church,
    roof_rgb_of,
    srgb_to_linear,
)
from citylapse.timeline import (
    ABANDON_YEARS,
    EARLY_GROW_RAMP,
    EARLY_GROW_UNTIL,
    EARLY_GROW_YEARS,
    GROW_YEARS,
    RISE_BURY_M,
    RUIN_FACTOR,
    rises,
)

from .common import WALL_RGB, NodeBuilder, link, material, new_socket, scene_desat_node

WALL_MAT, ROOF_MAT = 0, 1  # az épülethálók anyagindexei (Fowler/Google k23 #13)
SPIRE_RGB = (0.12, 0.24, 0.20)  # zöld patinás toronysisak (lineáris; docs/referenciak.md)


NEVER_YEAR = 1.0e6  # „sosem pusztul el”
WALL_FOOT_SHADE = 0.72  # a falak tövének sötétítése (hamis ambient occlusion, költség nélkül)


class _MeshBuilder:
    """Csúcsok és lapok gyűjtése színnel (`col`, sarokpontonként) és anyagindexszel
    (0 fal, 1 tető)."""

    def __init__(self):
        self.verts, self.faces, self.mat_idx, self.colors = [], [], [], []

    def add_verts(self, pts) -> int:
        start = len(self.verts)
        self.verts += pts
        return start

    def face(self, idx: tuple, mat: int, rgb, corner_rgb: list | None = None) -> None:
        """Lap egyszínűen, vagy sarokpontonkénti színnel (`corner_rgb`); a szín CORNER
        tartományú attribútum, az EEVEE ezt olvassa."""
        self.faces.append(idx)
        self.mat_idx.append(mat)
        for c in corner_rgb or [rgb] * len(idx):
            self.colors += [*c, 1.0]

    def prism(self, ring, z0, z1, rgb, *, top_rgb=None) -> int:
        """Függőleges falak z0-tól z1-ig; visszaadja a felső gyűrű első indexét."""
        n = len(ring)
        start = self.add_verts([(x, y, z0) for x, y in ring] + [(x, y, z1) for x, y in ring])
        foot = tuple(c * WALL_FOOT_SHADE for c in rgb)  # hamis AO: a fal töve sötétebb
        for i in range(n):
            k = (i + 1) % n
            self.face((start + i, start + k, start + n + k, start + n + i), WALL_MAT, rgb,
                      corner_rgb=[foot, foot, rgb, rgb])
        if top_rgb is not None:
            self.face(tuple(range(start + n, start + 2 * n)), ROOF_MAT, top_rgb)
        return start + n

    def pyramid(self, ring, z0: float, z1: float, rgb) -> None:
        """Alacsony gúlasisak (sátortető) a négyzetes torony tetején."""
        cx, cy = centroid(ring)
        base = self.add_verts([(x, y, z0) for x, y in ring])
        apex = self.add_verts([(cx, cy, z1)])
        for k in range(len(ring)):
            self.face((base + k, base + (k + 1) % len(ring), apex), ROOF_MAT, rgb)

    def taper(self, ring, z0: float, z1: float, profile, rgb) -> None:
        """Gyűrűkből álló sisak (magasság-arány, szélesség-arány) profil szerint, csúcsban
        végződve (a homorú talpú gúla)."""
        rings = [self.add_verts([(x, y, z0 + (z1 - z0) * h) for x, y in _shrink(ring, r)])
                 for h, r in profile]
        n = len(ring)
        for a, b in zip(rings, rings[1:], strict=False):
            for k in range(n):
                j = (k + 1) % n
                self.face((a + k, a + j, b + j, b + k), ROOF_MAT, rgb)

    def onion(self, ring, z0: float, z1: float, rgb, sides: int = 8) -> None:
        """Hagymasisak a négyzetes torony tetején (style.ONION_PROFILE), nyolcszögű
        gyűrűkből, csúcsban végződve."""
        cx, cy = centroid(ring)
        half = max(abs(x - cx) for x, _ in ring)
        rings = []
        for h, r in ONION_PROFILE:
            z = z0 + (z1 - z0) * h
            rings.append(self.add_verts([
                (cx + half * r * math.cos(2 * math.pi * (k + 0.5) / sides),
                 cy + half * r * math.sin(2 * math.pi * (k + 0.5) / sides), z)
                for k in range(sides)]))
        for a, b in zip(rings, rings[1:], strict=False):
            for k in range(sides):
                j = (k + 1) % sides
                self.face((a + k, a + j, b + j, b + k), ROOF_MAT, rgb)



WINDOW_RGB = (0.018, 0.02, 0.026)  # lineáris: sötét üveg
# k7 (#492): a fűrészfogas csarnoktető fogai (roofs.hall_teeth)
TOOTH_RGB, GLASS_RGB = srgb_to_linear(HALL_TOOTH_RGB), srgb_to_linear(HALL_GLASS_RGB)
DOOR_RGB = (0.06, 0.035, 0.02)  # sötét fakapu
CLOCK_RGB = (0.80, 0.78, 0.72)  # világos óralap


def _trim(wall_rgb):
    """A tagozatok (párkány, lizéna) színe: világos falon kissé sötétebb, színes falon
    fehéres (a szentendrei barokk homlokzatok mintájára)."""
    if sum(wall_rgb) / 3 > 0.6:
        return tuple(c * 0.72 for c in wall_rgb)
    return (0.82, 0.80, 0.74)


def _shrink(ring, k: float):
    """A gyűrű a súlypontja körül k-szorosára kicsinyítve (a lámpás és a kis hagyma)."""
    cx, cy = centroid(ring)
    return [(cx + (x - cx) * k, cy + (y - cy) * k) for x, y in ring]


GLOW_RGB = (1.0, 0.80, 0.45)  # a záróképen izzó régi épületek aranyos tónusa
GLOW_LIGHTEN = 0.5  # az izzás színe: a ház színe és a GLOW_RGB keveréke
GLOW_STRENGTH = 0.55  # 4. kör: a téma legyen kiemelve; 7. kör: 1,8-nál a fehér fal kiégett,
# az ablakok és tagozatok eltűntek
GLOW_FADE_FRAMES = GLOW_RAMP  # be- és kiúszás (a SceneDesat is ezzel megy, k24 #251)
# k18 (#129), k19 (#150): a fejezet-kiemelés csak a tetőn – de a háttér fakulása (HeritageFade
# 0,5 a fókuszablakokban) a zárókép falizzását és erősítését is félig bekapcsolta, így a
# művésztelep falastul krémszínű tömb maradt (k20, #188, kritika-k20 P3-11). Azóta a fejezet alatt
# a tető telítettebb színt kap fénylés nélkül (formulas.highlight_rgb), a fal a sajátja; a
# zárókép izzását külön érték (HeritageGlow) kapcsolja, a szürkítéstől függetlenül.
HERITAGE_FADE_NODE = "HeritageFade"  # a nem kiemelt házak szürkítése (0..1)
HERITAGE_GLOW_NODE = "HeritageGlow"  # a zárókép izzása (0..1): csak az „AMI MA IS ÁLL” alatt
HERITAGE_FADE_FRAMES = 24  # ennyi kocka alatt szürkül el a város a záróképen
HERITAGE_GLOW_BOOST = 4.0  # a záróképen ennyiszer erősebb a régi épületek izzása


def animate_heritage_fade(timeline, focus: dict[int, list[tuple[float, float]]] | None = None
                          ) -> None:
    """A zárókép (heritage fejezet) alatt a város elszürkül, a régi épületek aranyban
    maradnak (konkurencia-kritika 1.); a fejezetek kiemelt témája alatt (`focus` ablakai)
    enyhén fakul a háttér (focus.background_fade_keys); máskor a szürkítés 0."""
    heritage = [timeline.caption_window(c) for c in timeline.captions if c.heritage]
    windows = [w for ws in (focus or {}).values() for w in ws if w[0] <= timeline.frame_end
               and not any(a <= w[0] <= b for a, b in heritage)]  # a zárókép saját kulcsai
    for frame, value in background_fade_keys(windows):
        for name in ("Wall", "Roof"):
            out = bpy.data.materials[name].node_tree.nodes[HERITAGE_FADE_NODE].outputs[0]
            out.default_value = value
            out.keyframe_insert("default_value", frame=frame)
    for cap in (c for c in timeline.captions if c.heritage):
        start, end = timeline.caption_window(cap)
        for name in ("Wall", "Roof"):
            # a szürkítés és (k20, #188) a zárókép izzása ugyanazokkal a kulcsokkal
            for node_name in (HERITAGE_FADE_NODE, HERITAGE_GLOW_NODE):
                node = bpy.data.materials[name].node_tree.nodes[node_name]
                for frame, value in ((timeline.frame_start, 0.0), (round(start), 0.0),
                                     (round(start) + HERITAGE_FADE_FRAMES, 1.0),
                                     (min(max(round(end), round(start) + HERITAGE_FADE_FRAMES),
                                          timeline.frame_end), 1.0)):  # a prológus ne írja felül
                    node.outputs[0].default_value = value
                    node.outputs[0].keyframe_insert("default_value", frame=frame)
                if timeline.prologue_frames:  # a nyitó időhámozás már színes
                    node.outputs[0].default_value = 0.0
                    node.outputs[0].keyframe_insert("default_value",
                                                    frame=timeline.frame_end + 1)


def build_buildings(buildings: list[dict],
                    focus: dict[int, list[tuple[float, float]]] | None = None) -> bpy.types.Object:
    """Egyetlen mesh az összes épülettel (falak + kontyolt vagy lapos tető, templomoknál
    torony sisakkal); lapszín (`col`, korszakhoz illő tető- és falszín) és pontonkénti
    `year`, `base_z` attribútum, amelyből a Grow modifier a növekedést számolja."""
    mb = _MeshBuilder()
    focus = focus or {}
    years, bases, gone, rebuilt, talls, grows, burnts = [], [], [], [], [], [], []
    regrows: list[float] = []  # scene.cap_rise: az újjáépülés, a süllyedés saját ideje
    sinks: list[float] = []
    rise_flags: list[float] = []  # 1: műemlék, a földből emelkedik (timeline.rises, #22)
    eaves: list[float] = []  # k24 (#253): a kinövés eresze (roofs.growth_top)
    slope_tops: list[float] = []  # a lejtő felső pontja a talp fölött (terrain.seat_buildings)
    rewoods: list[float] = []
    abandons: list[float] = []  # k21: az elvándorlás háza (romfal nélkül süllyed el)
    woods: list[float] = []
    wood_frames: list[float] = []  # Codex k19 #4: a cserépre váltás kockája (ruins.NO_SWAP_FRAME)
    burn_froms: list[float] = []
    glow = [([], []) for _ in range(FOCUS_SLOTS)]  # izzási ablakonként (eleje, vége)
    keep: list[float] = []  # k23 (#231): laponként 1, ha a fa-/zsindelyszín nem érinti
    for b in buildings:
        ring, z0 = b["footprint"], b["base_z"]
        n, start = len(ring), len(mb.verts)
        face0 = len(mb.faces)
        _roof, wall_rgb, _factor = building_style(b["id"], b["year"], b.get("kind", "yes"))
        # k8 (#502): a bevilágító sávos csarnok világos; k10 (#512): a telepesház `roof_rgb`-je;
        # #545: a `roof_forms` kapcsolóval a lapos tető szürke (style.roof_rgb_of)
        roof_rgb = roof_rgb_of(b)
        lm = b.get("landmark", {})  # műemlék: a felmérés színei (scene.attach_landmarks)
        roof_rgb = tuple(lm.get("roof", roof_rgb))
        wall_rgb = tuple(lm.get("wall", wall_rgb))
        roof_rgb, wall_rgb = srgb_to_linear(roof_rgb), srgb_to_linear(wall_rgb)
        church = is_church(b.get("kind", "yes"), b.get("name"))
        plinth = b.get("plinth", 0.0)  # a lejtő miatti lábazat (terrain.seat_buildings)
        spire = lm.get("spire", "onion")
        # a panel lapos tetős; a többi tetője a teljes magasságon belül, a fal a lábazat fölött
        # legalább MIN_WALL_M (roofs.building_roof – a plan_check.check_wall_visible is ezt)
        z1, roof = building_roof(b)
        # lejtős telken a lábazat (terrain.seat_buildings `plinth`) kőszínű támfal, nem a fal
        # ablaktalan alsó része (9. kör, kritika-k9 P1-3: „nagy, ablaktalan doboz”)
        # k29 (rendező 2026-11-06: „az összes templom egy picit mintha benne lenne a földben …
        # a templom ablaka nem hinném, hogy csak ennyivel a föld felett kezdődik”): a templom is
        # lábazatra ül – addig a hajó, az ablakok és a torony a telek legalacsonyabb pontjától
        # indultak, a domb felőli oldalon 1–5 m-rel a föld alatt
        wall0 = z0
        if plinth > PLINTH_MIN_M:
            wall0 = min(z0 + plinth, z1 - 1.0)
            mb.prism(ring, z0, wall0, PLINTH_RGB)
        eave = mb.prism(ring, wall0, z1, wall_rgb, top_rgb=roof_rgb if roof is None else None)
        if isinstance(roof, GableRoof):  # #545: nyeregtető, két tetőlap és az oromfalak
            roof_faces, gables = gable_faces(ring, z1, roof)
            for pts in roof_faces:
                mb.face(tuple(range(mb.add_verts(pts), len(mb.verts))), ROOF_MAT, roof_rgb)
            for pts in gables:
                mb.face(tuple(range(mb.add_verts(pts), len(mb.verts))), WALL_MAT, wall_rgb)
        elif roof is not None:  # kontyolt tető: az eresztől a gerinc-sokszögig + fedél
            ridge = mb.add_verts([(x, y, roof.ridge_z) for x, y in roof.ridge])
            for i in range(n):
                k = (i + 1) % n
                mb.face((eave + i, eave + k, ridge + k, ridge + i), ROOF_MAT, roof_rgb)
            mb.face(tuple(range(ridge, ridge + n)), ROOF_MAT, roof_rgb)
        # k7 (#492), k8 (#502): a nagy, lapos tetős csarnok fűrészfogas vagy bevilágító sávos
        # teteje (roofs.hall_roof_faces, a `hall_roof` szerint)
        for pts, kind in hall_roof_faces(b):
            mb.face(tuple(range(mb.add_verts(pts), len(mb.verts))),
                    ROOF_MAT if kind == "roof" else WALL_MAT,
                    TOOTH_RGB if kind == "roof" else GLASS_RGB)
        if church:  # szentély (apszis) a keleti végen, a hajónál alacsonyabban, saját tetővel
            if wall0 > z0:
                mb.prism(apse(ring), z0, wall0, PLINTH_RGB)
            mb.prism(apse(ring), wall0, wall0 + (z1 - wall0) * 0.8, wall_rgb, top_rgb=roof_rgb)
        # a torony és a sisak lapjai ettől (a hajó és az apszis teteje előtte)
        spire0 = len(mb.faces)
        # #428: a kéttornyos homlokzat (style.church_towers; egytornyosnál a régi egy torony)
        for n_tower, t in enumerate(church_towers(b) if church else []):
            # templomtorony: hagymás vagy gúla sisakkal (műemléknél valódi méretek)
            if wall0 > z0:
                mb.prism(t.base, z0, wall0, PLINTH_RGB)
            mb.prism(t.base, wall0, t.top_z, wall_rgb, top_rgb=wall_rgb)
            # 7. kör: ablakok, lizénák, párkányok, óralapok (citylapse.church)
            trim_rgb = srgb_to_linear(tuple(lm["trim"])) if "trim" in lm else _trim(wall_rgb)
            colors = {"window": WINDOW_RGB, "door": DOOR_RGB, "clock": CLOCK_RGB,
                      "trim": trim_rgb}
            # a hajó részletei egyszer (az első torony felől, mint eddig)
            details = nave_details(ring, wall0, z1, t, spacing=lm.get("bay_m", WINDOW_SPACING_M)
                                   ) if n_tower == 0 else []
            for f in [*details, *tower_details(t, wall0)]:
                mb.face(tuple(range(mb.add_verts(f.points), len(mb.verts))), WALL_MAT,
                        colors[f.kind])
            spire_rgb = srgb_to_linear(tuple(lm["spire_rgb"])) if "spire_rgb" in lm else SPIRE_RGB
            h = t.spire_z - t.top_z
            if spire == "onion":
                mb.onion(t.base, t.top_z, t.spire_z, spire_rgb)
            elif spire == "onion_spike":  # hagyma, fölötte hosszú tű (Blagovesztenszka)
                mb.onion(t.base, t.top_z, t.top_z + 0.55 * h, spire_rgb)
                mb.prism(_shrink(t.base, 0.07), t.top_z + 0.45 * h, t.spire_z, spire_rgb,
                         top_rgb=spire_rgb)
            elif spire == "onion_double":  # nagy lapos hagyma, fölötte kis hagyma (Preobr.)
                mb.onion(t.base, t.top_z, t.top_z + 0.62 * h, spire_rgb)
                mb.onion(_shrink(t.base, 0.45), t.top_z + 0.55 * h, t.spire_z, spire_rgb)
            elif spire == "bell_pyramid":  # homorú talpú gúla
                mb.taper(t.base, t.top_z, t.spire_z, BELL_PROFILE, spire_rgb)
            elif spire == "tent":  # nagyon lapos sátortető
                mb.pyramid(t.base, t.top_z, t.spire_z, spire_rgb)
            elif spire == "onion2":  # hagyma, keskeny lámpás, fölötte kis hagyma
                z_a, z_b, z_c = (t.top_z + (t.spire_z - t.top_z) * f
                                 for f in (ONION2_SPLIT, ONION2_LANTERN, 1.0))
                mb.onion(t.base, t.top_z, z_a, spire_rgb)
                mb.prism(_shrink(t.base, ONION2_LANTERN_R), z_a, z_b, spire_rgb,
                         top_rgb=spire_rgb)
                mb.onion(_shrink(t.base, ONION2_TOP_R), z_b, z_c, spire_rgb)
            elif spire == "pyramid":
                mb.pyramid(t.base, t.top_z, t.spire_z, spire_rgb if "spire_rgb" in lm or
                           lm.get("roof") is None else roof_rgb)
        # k23 (#231): a templom (fa-sora a tűzig, ruins._wood_rows) fala és tornya, sisakja a
        # saját színe marad; a hajó és az apszis teteje zsindely
        keep += [1.0 if church and (mb.mat_idx[f] == WALL_MAT or f >= spire0) else 0.0
                 for f in range(face0, len(mb.faces))]
        added = len(mb.verts) - start
        tall = max(v[2] for v in mb.verts[start:]) - z0
        talls += [tall] * added
        # az eresz; lapos tetőnél, templomnál a háló teteje (= z0 + tall; Fowler/Google k24 #3:
        # a Pythonnal közös roofs.growth_top, a tests/test_grow_node.py veti össze a hálóval)
        eaves += [growth_top(b)] * added
        slope_tops += [b.get("slope_top", plinth)] * added
        windows = focus_slots(focus.get(b["id"], []))
        for (starts, ends), (a, b_end) in zip(glow, windows, strict=True):
            starts += [float(a)] * added  # citylapse.focus: mikor izzik
            ends += [float(b_end)] * added
        years += [float(b["year"])] * added
        grows += [float(b.get("grow_years", 0.0))] * added  # scene.cap_rise, műemlék: a fejezet
        regrows += [float(b.get("regrow_years", 0.0))] * added
        sinks += [float(b.get("sink_years", 0.0))] * added
        rise_flags += [1.0 if rises(b) else 0.0] * added  # a műemlék a földből emelkedik
        rewoods += [1.0 if b.get("rewood") else 0.0] * added  # fából újjáépülő (k23, k30)
        burnts += [1.0 if b.get("burn_from") is not None else 0.0] * added  # a tűzvész háza
        abandons += [1.0 if b.get("abandoned") else 0.0] * added
        burn_froms += [float(b.get("burn_from", NEVER_YEAR))] * added  # az ablakfény kialszik
        bases += [z0] * added
        gone += [float(b.get("gone_from", NEVER_YEAR))] * added
        woods += [float(b.get("wood_until", -NEVER_YEAR))] * added  # eddig fa ház (#114)
        wood_frames += [float(b.get("wood_until_frame", NO_SWAP_FRAME))] * added
        rebuilt += [float(b.get("rebuild", b["year"]))] * added
    mesh = bpy.data.meshes.new("Buildings")
    mesh.from_pydata(mb.verts, [], mb.faces)
    mesh.materials.append(color_attribute_material("Wall", roughness=0.8, mask_attr="keep"))
    mesh.materials.append(color_attribute_material("Roof", roughness=0.65, mask_attr="keep"))
    mesh.polygons.foreach_set("material_index", mb.mat_idx)
    for name, values in (("year", years), ("grow", grows), ("regrow", regrows),
                         ("sink", sinks), ("rise", rise_flags), ("rewood", rewoods),
                         ("burnt", burnts),
                         ("abandoned", abandons),
                         ("burn_from", burn_froms),
                         ("base_z", bases), ("tall", talls),
                         ("eave", eaves), ("slope_top", slope_tops),
                         ("gone_from", gone), ("wood_until", woods),
                         ("wood_until_frame", wood_frames),
                         ("rebuild", rebuilt),
                         *((f"focus_a{k}", a) for k, (a, _) in enumerate(glow)),
                         *((f"focus_b{k}", b_) for k, (_, b_) in enumerate(glow))):
        mesh.attributes.new(name, "FLOAT", "POINT").data.foreach_set("value", values)
    mesh.attributes.new("keep", "FLOAT", "FACE").data.foreach_set("value", keep)
    mesh.color_attributes.new("col", "FLOAT_COLOR", "CORNER").data.foreach_set("color",
                                                                             mb.colors)
    mesh.update()
    return link(bpy.data.objects.new("Buildings", mesh))


PLINTH_MIN_M = 1.5  # ennél magasabb lábazat kap külön, kőszínű támfalat
PLINTH_RGB = srgb_to_linear((0.47, 0.44, 0.39))  # rakott kő támfal (szürkésbarna)
WOOD_RGB = {"Wall": srgb_to_linear(WOOD_WALL_RGB),  # fa, időjárta zsindely (citylapse.style)
            "Roof": srgb_to_linear(WOOD_ROOF_RGB)}
CHAR_RGB = (0.11, 0.095, 0.08)  # kormos rom (6. kör: a fekete villogott, sötét szürkésbarna)
CHAR_FADE = 0.6  # az új ház ekkora kinövéséig halványul el a korom


def color_attribute_material(name: str, roughness: float,
                             mask_attr: str | None = None) -> bpy.types.Material:
    """A színt a lapok `col` attribútuma adja (épületenként más tető- és falszín); a tűzvész
    házainál a Grow csoport `wood`/`char` attribútuma fa-, illetve kormos színre vált."""
    mat = material(name, WALL_RGB, roughness=roughness)
    nt = mat.node_tree
    raw = nt.nodes.new("ShaderNodeAttribute")
    raw.attribute_type, raw.attribute_name = "GEOMETRY", "col"
    colour = raw.outputs["Color"]
    for attr_name, rgb in (("wood", WOOD_RGB.get(name, WOOD_RGB["Wall"])), ("char", CHAR_RGB)):
        fac = nt.nodes.new("ShaderNodeAttribute")
        fac.attribute_type, fac.attribute_name = "GEOMETRY", attr_name
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        factor = fac.outputs["Fac"]
        if attr_name == "wood" and mask_attr:  # k23 (#231): a maszkolt lap (`keep`) nem fa
            keep = nt.nodes.new("ShaderNodeAttribute")
            keep.attribute_type, keep.attribute_name = "GEOMETRY", mask_attr
            inv = nt.nodes.new("ShaderNodeMath")
            inv.operation = "SUBTRACT"
            inv.inputs[0].default_value = 1.0
            nt.links.new(keep.outputs["Fac"], inv.inputs[1])
            only = nt.nodes.new("ShaderNodeMath")
            only.operation = "MULTIPLY"
            nt.links.new(factor, only.inputs[0])
            nt.links.new(inv.outputs["Value"], only.inputs[1])
            factor = only.outputs["Value"]
        nt.links.new(factor, mix.inputs["Factor"])
        nt.links.new(colour, mix.inputs["A"])
        mix.inputs["B"].default_value = (*rgb, 1.0)
        colour = mix.outputs["Result"]

    bsdf = nt.nodes["Principled BSDF"]
    nt.links.new(colour, bsdf.inputs["Base Color"])
    # fejezet-kiemelés: a Grow csoport „glow” attribútuma (0..1)
    glow = nt.nodes.new("ShaderNodeAttribute")
    glow.attribute_type, glow.attribute_name = "GEOMETRY", "glow"
    nb = NodeBuilder(nt)
    if name == "Roof":  # k20 (#188): a kiemelt tető telítettebb, nem világosabb; a fal a sajátja
        split = nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(colour, split.inputs["Color"])
        rgb = formulas.highlight_rgb(nb, tuple(split.outputs[k] for k in range(3)),
                                     glow.outputs["Fac"])
        join = nt.nodes.new("ShaderNodeCombineColor")
        for k, sock in enumerate(rgb):
            nb.set(join.inputs[k], sock)
        colour = join.outputs["Color"]
    # a ház saját színe a meleg fehér felé világosítva (9. kör, kritika-k9 P3-9: a szorzás az
    # oxidvörös székesegyházból telített piros tömböt csinált): felismerhető marad, nem sárga doboz
    tint = nt.nodes.new("ShaderNodeMix")
    tint.data_type, tint.blend_type = "RGBA", "MIX"
    tint.inputs["Factor"].default_value = GLOW_LIGHTEN
    nt.links.new(colour, tint.inputs["A"])
    tint.inputs["B"].default_value = (*GLOW_RGB, 1.0)
    nt.links.new(tint.outputs["Result"], bsdf.inputs["Emission Color"])
    # „AMI MA IS ÁLL” zárókép: a nem izzó házak elszürkülnek (HeritageFade 0→1, kulcsolva),
    # az izzók – a régi, ma is álló épületek – megtartják a színüket; k24 (#251): a kiemelés
    # idejére kért deszaturáció (SceneDesat) ugyanígy kíméli az izzó házakat
    fade = nt.nodes.new("ShaderNodeValue")
    fade.name = HERITAGE_FADE_NODE
    amount = formulas.rest_grey(nb, glow.outputs["Fac"], fade.outputs[0], scene_desat_node(nt))
    bw = nt.nodes.new("ShaderNodeRGBToBW")
    nt.links.new(colour, bw.inputs["Color"])
    grey = nt.nodes.new("ShaderNodeMix")
    grey.data_type = "RGBA"
    nb.set(grey.inputs["Factor"], amount)
    nt.links.new(colour, grey.inputs["A"])
    nt.links.new(bw.outputs["Val"], grey.inputs["B"])
    nt.links.new(grey.outputs["Result"], bsdf.inputs["Base Color"])
    # a záróképen (HeritageGlow, nem a háttér fakulása: k20, #188) a régi épületek fala és teteje
    # HERITAGE_GLOW_BOOST-szoros erővel izzik, hogy a távolból is kivehetők legyenek; a fejezetek
    # alatt nem fénylik semmi
    heritage = nt.nodes.new("ShaderNodeValue")
    heritage.name = HERITAGE_GLOW_NODE
    nb.set(bsdf.inputs["Emission Strength"], formulas.highlight_emission(
        nb, glow.outputs["Fac"], heritage.outputs[0], strength=GLOW_STRENGTH,
        boost=HERITAGE_GLOW_BOOST))
    return mat




def burn_socket_id(group) -> str:
    """A Grow csoport „Burn” bemenetének azonosítója (a modifier-bemenet neve)."""
    return next(i.identifier for i in group.interface.items_tree
                if getattr(i, "in_out", None) == "INPUT" and i.name == "Burn")


def grow_node_group(film_end: float, epoch: float = 0.0) -> tuple[bpy.types.NodeTree, str]:
    """A citylapse.timeline.building_z node-os megfelelője:
    növekedés g = clamp((Year − year) / grow + 1), ahol grow a sor saját ideje (`grow`,
    újjáépülésnél `regrow`; scene.cap_rise), ennek híján grow_years_for(year).
    - A ház a talajtól felfelé nyúlik (2026-11-02, a tulajdonos: a föld alól emelkedő ház „a
      földben van, csak a teteje lóg ki”), előbb a fal, utána a tető (k24, #253;
      formulas.house_growth: u = 1 − (1 − g)², fal w = u / WALL_SHARE, tető r a ROOF_FROM-tól):
      z' = base_z + (min(z, eave) − base_z)·w + max(z − eave, 0)·r. A műemlék (`rise`) a
      földből emelkedik ki, a tető végig teljes alakú: z' = max(z − (1 − g)·tall, base_z −
      RISE_BURY_M) (k29: a talpon lapuló alj a talajjal egy síkban látszott).
    - Pusztulás után legalább a tető nélküli alapfal: min(z, base_z + RUIN_FACTOR·tall).
    - A tetőlapok (ROOF_MAT) rejtettek, amíg a fal a lejtő felső pontja (base_z + slope_top)
      fölött WALL_FIRST_M-nél alacsonyabb (formulas.lid_hidden, timeline.lid_shown), és a romon,
      amíg az új ház a romfal alatt jár.
    A még el nem kezdett ház törlődik.
    Az óra (`Year`) és a csoport minden évértéke (`year`, `rebuild`, `gone_from`, `wood_until`,
    `Burn`) az `epoch` évhez mért (Codex Sydney k3): a float32 év 1788 körül 1,2e-4 éves
    lépésű, ez a Sydney-nyitás 6 perc/éves óráján egy kocka – a rövid kinövés ugrálva haladt;
    az epochához mért kis szám nyolcszor finomabb."""
    g = bpy.data.node_groups.new("Grow", "GeometryNodeTree")
    new_socket(g, "Geometry", "INPUT", "NodeSocketGeometry")
    year_sock = new_socket(g, "Year", "INPUT", "NodeSocketFloat")
    # a tűz órája (citylapse.ruins.burn_clock): az ablakfény a gyulladáskor alszik ki (k14, #63)
    new_socket(g, "Burn", "INPUT", "NodeSocketFloat")
    new_socket(g, "Geometry", "OUTPUT", "NodeSocketGeometry")
    nb = NodeBuilder(g)
    gin, gout = nb.new("NodeGroupInput"), nb.new("NodeGroupOutput")
    geometry = gin.outputs["Geometry"]

    base_z = nb.attr("base_z")

    def year_attr(name):  # az attribútum éve az epochához mérve (a float32 kivonás pontos)
        return nb.math("SUBTRACT", nb.attr(name), epoch)
    # pusztulás és újjáépülés: az eltűnés évétől az újjáépülés éve számít épülési évnek,
    # így a ház eltűnik, majd állványzatból újra kinő (citylapse.ruins)
    year = year_attr("year")
    # = citylapse.timeline.built_year (Year ≥ gone_from → rebuild)
    # = citylapse.ruins.ruin_year: a leégő ház a tűz órája (Burn) szerint dől össze (Codex k14)
    burnt_now = nb.attr("burnt")
    burn = nb.math("SUBTRACT", gin.outputs["Burn"], epoch)
    ruin_t = nb.math("ADD", gin.outputs["Year"], nb.math(
        "MULTIPLY", burnt_now, nb.math("MAXIMUM", nb.math("SUBTRACT", burn, gin.outputs["Year"]),
                                       0.0)))
    ruined = nb.math("GREATER_THAN", nb.math("ADD", ruin_t, 1e-3),
                     year_attr("gone_from"))
    year = nb.math("ADD", year, nb.math("MULTIPLY", ruined,
                                        nb.math("SUBTRACT", year_attr("rebuild"), year)))
    # = citylapse.timeline.grow_years_for: korán gyorsabban nő ki
    ramp = nb.math("DIVIDE", nb.math("SUBTRACT", year, EARLY_GROW_UNTIL - epoch),
                   EARLY_GROW_RAMP, clamp=True)
    grow = nb.math("ADD", EARLY_GROW_YEARS,
                   nb.math("MULTIPLY", ramp, GROW_YEARS - EARLY_GROW_YEARS))
    # műemléknél (scene.attach_landmarks `chapter`) a saját, rövid idő: a fejezet megállított
    # ideje alatt nő ki a kamera előtt (5. kör)
    # az újraépülés (pusztulás, elvándorlás után) a saját `regrow` idejével nő ki, nem a ház
    # eredeti idejével (9. kör, review: a kezdő állomány 0,01–1 éves ideje miatt az újraépülő
    # házak felpattantak; 2026-11-02: a `regrow` híján 12 év a templomszakaszon 30 s volt)
    own = nb.math("ADD", nb.math("MULTIPLY", nb.attr("grow"), nb.math("SUBTRACT", 1.0, ruined)),
                  nb.math("MULTIPLY", nb.attr("regrow"), ruined))
    grow = nb.math("ADD", grow, nb.math("MULTIPLY", nb.math("GREATER_THAN", own, 0.0),
                                        nb.math("SUBTRACT", own, grow)))
    elapsed = nb.math("DIVIDE", nb.math("SUBTRACT", gin.outputs["Year"], year), grow)
    growth = nb.math("ADD", elapsed, 1.0, clamp=True)
    # = citylapse.timeline._ruin_floor (k20, #187): az elhagyott (elvándorlás, `abandoned`) ház
    # romfal nélkül, ABANDON_YEARS alatt süllyed vissza a földbe – a fehér alapfalak ház nélküli
    # telek-körvonalnak látszottak; a leégett és az árvízben összedőlt ház romfala (RUIN_FACTOR)
    # marad (k21-es review: az árvíz háza is elsüllyedt)
    left = nb.attr("abandoned")
    kept = nb.math("MULTIPLY", ruined, nb.math("SUBTRACT", 1.0, left))  # romfal marad
    # a süllyedés ideje a sor `sink` ideje (scene.cap_rise), ennek híján ABANDON_YEARS
    sink_years = nb.attr("sink")
    sink_years = nb.math("ADD", sink_years, nb.math("MULTIPLY", nb.math("LESS_THAN", sink_years,
                                                                        1e-6), ABANDON_YEARS))
    gone_end = nb.math("ADD", year_attr("gone_from"), sink_years)
    sink = nb.math("DIVIDE", nb.math("SUBTRACT", gone_end, gin.outputs["Year"]), sink_years,
                   clamp=True)
    abandoned = nb.math("MULTIPLY", nb.math("MULTIPLY", ruined, left), sink)
    growth = nb.math("MAXIMUM", growth, abandoned)
    # = citylapse.timeline.solid_factor: a pusztulás után alapfalak maradnak (RUIN_FACTOR)
    factor = nb.math("MAXIMUM", growth, nb.math("MULTIPLY", kept, RUIN_FACTOR))

    sep = nb.new("ShaderNodeSeparateXYZ", Vector=nb.new("GeometryNodeInputPosition").outputs[0])
    z, tall = sep.outputs["Z"], nb.attr("tall")
    # a kiemelkedő műemlék alja a talp alatt RISE_BURY_M-rel lapul (k29), a többi a talpon
    floor = nb.math("SUBTRACT", base_z, nb.math("MULTIPLY", nb.attr("rise"), RISE_BURY_M))
    lifted = nb.math("MAXIMUM", nb.math("SUBTRACT", z, nb.math(
        "MULTIPLY", nb.math("SUBTRACT", 1.0, growth), tall)), floor)
    # a ház a talajtól nyúlik fel (2026-11-02), előbb a fal, utána a tető (k24, #253;
    # = citylapse.timeline.house_growth); a műemlék (`rise`) egyben, készen nő ki a földből
    # (12. kör, a tulajdonos, issue #22: az emelkedő vágósíkon a lapított felső szintek színe
    # szintenként váltott – villódzott)
    walls, roof_up = formulas.house_growth(nb, growth)
    eave = nb.attr("eave")
    stretched = nb.math("ADD", nb.math("ADD", base_z, nb.math(
        "MULTIPLY", nb.math("SUBTRACT", nb.math("MINIMUM", z, eave), base_z), walls)),
        nb.math("MULTIPLY", nb.math("MAXIMUM", nb.math("SUBTRACT", z, eave), 0.0), roof_up))
    risen = nb.math("ADD", stretched, nb.math("MULTIPLY", nb.attr("rise"),
                                              nb.math("SUBTRACT", lifted, stretched)))
    ruin_cut = nb.math("MINIMUM", z, nb.math("ADD", base_z, nb.math("MULTIPLY", tall,
                                                                    RUIN_FACTOR)))
    ruin_term = nb.math("ADD", floor, nb.math("MULTIPLY", kept,
                                              nb.math("SUBTRACT", ruin_cut, floor)))
    new_z = nb.math("MAXIMUM", risen, ruin_term)
    pos = nb.new("ShaderNodeCombineXYZ", X=sep.outputs["X"], Y=sep.outputs["Y"], Z=new_z)
    grown = nb.new("GeometryNodeSetPosition", Geometry=geometry, Position=pos.outputs[0])
    not_started = nb.compare("LESS_THAN", factor, 0.001)
    started = nb.new("GeometryNodeDeleteGeometry", Geometry=grown.outputs["Geometry"],
                     Selection=not_started)
    started.domain = "POINT"
    # a rom tető nélküli: amíg az új ház a romfal alatt jár, a tetőlapok (anyagindex 1)
    # rejtettek, különben tetőszínű fedőként ülnének a falcsonkon
    is_roof = nb.compare("EQUAL", nb.new("GeometryNodeInputMaterialIndex").outputs[0], ROOF_MAT)
    ruin_lid = nb.math("MULTIPLY", kept, nb.math("LESS_THAN", growth, RUIN_FACTOR))
    # = citylapse.timeline.lid_shown (k24, #253): a kinövés elején csak a fal látszik, a tető
    # (a fedél) akkor, ha a fal a lejtő felső pontja fölött legalább WALL_FIRST_M, vagy kész
    hidden = formulas.lid_hidden(nb, walls, nb.math("SUBTRACT", eave, base_z),
                                 nb.attr("slope_top"))
    early_lid = nb.math("MULTIPLY", hidden, nb.math("SUBTRACT", 1.0, nb.attr("rise")))
    lidded = nb.compare("GREATER_THAN", nb.math("MAXIMUM", ruin_lid, early_lid), 0.5)
    roof_lid = nb.new("FunctionNodeBooleanMath")
    roof_lid.operation = "AND"
    nb.set(roof_lid.inputs[0], is_roof)
    nb.set(roof_lid.inputs[1], lidded)
    solid = nb.new("GeometryNodeDeleteGeometry", Geometry=started.outputs["Geometry"],
                   Selection=roof_lid.outputs[0])
    solid.domain = "FACE"

    # = citylapse.focus: a fejezet célpontja a fejezetcím ideje alatt izzik (be- és kiúszva)
    frame = nb.new("GeometryNodeInputSceneTime").outputs["Frame"]
    fin, fout = GLOW_FADE_FRAMES
    glow = None
    for k in range(FOCUS_SLOTS):  # ablakonként egy be-ki úszó pulzus; ezek maximuma
        pulse = nb.math("MINIMUM",
                        nb.math("DIVIDE", nb.math("SUBTRACT", frame, nb.attr(f"focus_a{k}")),
                                fin, clamp=True),
                        nb.math("DIVIDE", nb.math("SUBTRACT", nb.attr(f"focus_b{k}"), frame),
                                fout, clamp=True))
        glow = pulse if glow is None else nb.math("MAXIMUM", glow, pulse)
    store = nb.new("GeometryNodeStoreNamedAttribute", Geometry=solid.outputs["Geometry"],
                   Name="glow", Value=glow)
    store.data_type, store.domain = "FLOAT", "POINT"
    # = citylapse.ruins.is_wood (k18, #114, a tulajdonos: „legyen minden fából az elején”):
    # a tűzvész előtti házak fák – a leégők a leégésig, utána kormos romok, amíg az új (kő)ház a
    # romfal fölé nem nő; a többi a tűz után fokozatosan cserépre vált. Codex k19 #4: a filmben
    # (Frame ≤ film_end) a túlélő ház a `wood_until_frame` kockáján vált (a megállóban álló év
    # szerint a tetők egyszerre váltottak), ha még nem dőlt össze; a prológus visszatekerésében
    # és a cseréppel újraépülő leégő háznál az év (`wood_until`) szerint. k20 (#184): a fából
    # újraépülő leégő ház (ruins.rebuilds_in_wood) is `wood_until_frame`-et kap, és a romjával,
    # az új házával együtt a váltás kockájáig fa – az összedőlés csak a túlélőnél vet véget a fának
    burnt = nb.attr("burnt")
    wood_year = nb.math("LESS_THAN", ruin_t, year_attr("wood_until"))
    wood_frame_at = nb.attr("wood_until_frame")
    # k23 (#231): a tűz előtt fából újjáépülő elhagyott ház (`rewood`, ruins.mark_rewood) és a
    # váltás ablakában újraépülő árvízrom (k30, ruins.mark_flood_rewood) is
    # a váltás kockájáig fa, mint a fából újraépülő leégő ház (= ruins.is_wood)
    rewood = nb.math("MAXIMUM", burnt, nb.attr("rewood"))
    wood_frame = nb.math("MULTIPLY", nb.math("LESS_THAN", frame, wood_frame_at),
                         nb.math("SUBTRACT", 1.0, nb.math("MULTIPLY", ruined,
                                                          nb.math("SUBTRACT", 1.0, rewood))))
    by_frame = nb.math("MULTIPLY", nb.math("GREATER_THAN", wood_frame_at, NO_SWAP_FRAME + 0.5),
                       nb.math("LESS_THAN", frame, film_end + 0.5))
    wood = nb.math("ADD", wood_year, nb.math("MULTIPLY", by_frame,
                                             nb.math("SUBTRACT", wood_frame, wood_year)))
    # = citylapse.ruins.sinking (Codex k21-1 #2): az elsüllyedő elhagyott ház a pusztulásakori
    # anyagát tartja (fa, ha a `wood_until` a `gone_from` utáni) – a fa ház addig kőfalúvá és
    # cseréptetőssé vált, mielőtt elsüllyedt
    sinking = nb.math("MULTIPLY", nb.math("MULTIPLY", ruined, left),
                      nb.math("LESS_THAN", ruin_t, gone_end))
    sunk_wood = nb.math("LESS_THAN", year_attr("gone_from"), year_attr("wood_until"))
    wood = nb.math("ADD", wood, nb.math("MULTIPLY", sinking, nb.math("SUBTRACT", sunk_wood, wood)))
    # 6. kör (a tulajdonos: „a földön fekete dolgok villognak”): a korom nem ugrásra tűnik el,
    # hanem ahogy az új ház kinő, fokozatosan halványul (CHAR_FADE-ig)
    char = nb.math("MULTIPLY", nb.math("MULTIPLY", burnt, ruined),
                   nb.math("SUBTRACT", 1.0, nb.math("DIVIDE", growth, CHAR_FADE, clamp=True)))
    last = store
    for name, value in (("wood", wood), ("char", char)):
        st = nb.new("GeometryNodeStoreNamedAttribute", Geometry=last.outputs["Geometry"],
                    Name=name, Value=value)
        st.data_type, st.domain = "FLOAT", "POINT"
        last = st
    nb.set(gout.inputs["Geometry"], last.outputs["Geometry"])
    return g, year_sock.identifier
