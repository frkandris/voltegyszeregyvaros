"""A Blender-jelenet és a vázlatnéző közös színei és méretei (Szfv k17 review): egy szám, egy hely.

A Blender (blender/scenekit) és a vázlat (citylapse.vazlat, az oldal `latvany` adatán át a
tools/vazlat.html) is innen olvas; bpy nélküli, tiszta adat. A színek lineárisak. Ahol a vázlat
szándékosan eltér a filmtől, ott a szám SKETCH_ kezdetű."""

from .style import WOOD_ROOF_RGB, srgb_to_linear

WATER_RGB = (0.13, 0.25, 0.27)  # sötét, matt Duna (CityEons; a tulajdonos: matt víz)

# a robbanás (citylapse.blast)
BLAST_DUST_RGB = (0.55, 0.49, 0.40)
BLAST_STONE_RGB = (0.50, 0.46, 0.40)
BLAST_FLASH_RGB, BLAST_FLASH_GLOW = (1.0, 0.93, 0.74), 14.0  # rövid, fehéres villanás (nem láng)
BLAST_RING_TUBE = 0.16  # a porgyűrű vastagsága a sugarához képest (egységnyi tórusz)
BLAST_RING_FLAT = 0.6  # … és a lapítása

# a tank részeinek színe (war.TANK_PARTS sorrendjében): sötét olívzöld test, kicsit világosabb
# torony (a test és a torony elváljon), sötét löveg és majdnem fekete körvonal-lap. A
# 0,10/0,12/0,06-os tompa olív a szürkítés és a pára alatt szürkének látszott (k19-2, #160)
TANK_RGBS = {"outline": (0.012, 0.012, 0.008), "hull": (0.075, 0.105, 0.022),
             "turret": (0.11, 0.15, 0.035), "gun": (0.03, 0.035, 0.015)}

STRUCTURE_RGB = {  # a citylapse.structures.Piece.material színei
    "steel": (0.20, 0.21, 0.22),  # a híd szürke acélja
    "granite": (0.42, 0.38, 0.32),  # a pilonok és a felhajtók gránitja
    "shell": (0.88, 0.86, 0.80),  # az operaház krémfehér csempéje
    "podium": (0.45, 0.30, 0.22),  # a pódium vörösesbarna gránitja
    "fill": (0.30, 0.29, 0.25),  # a feltöltött reptér és kikötő (aszfalt, beton)
    # a Gladesville Bridge betonja (docs/sydney-muemlek-referenciak.md: sRGB 178,175,166)
    "concrete": (0.445, 0.429, 0.381),
    "concrete_deck": (0.445, 0.429, 0.381),
    "concrete_pier": (0.445, 0.429, 0.381),
    # Székesfehérvár k2 (#426, #427): a palánk fája, a bazilika mészköve (Romkert, sRGB
    # 205,200,185 – docs/szekesfehervar-muemlek-referenciak.md) és sötét (ólom-, cserép-) teteje
    "wood": (0.16, 0.10, 0.05),
    "stone": (0.61, 0.58, 0.50),
    "roof": (0.13, 0.12, 0.12),
}

# a kiemelt út (kritika-k9 P3-9): a citromsárga 60 m-es sáv helyett tompább és keskenyebb
ROUTE_WIDTH_M, ROUTE_LIFT_M, ROUTE_DRAW = 24.0, 6.0, 0.40
ROUTE_STEP_M = 40.0  # ennyi méterenként rajzolódik ki egy darab

# a házak füstje; k14 (#53, a tulajdonos: „a füst sokat eltakar, lehetne kevésbé markáns”)
SMOKE_RGB = (0.17, 0.16, 0.15)
SMOKE_SHARE = 0.18  # a házaknak csak ennyi része füstöl: néhány magas oszlop, nem egy vattafelhő
SMOKE_ALPHA = 0.26  # a pamacs közepének átlátszatlansága (a széle felé elfogy)
SMOKE_CYCLE_FRAMES = 110  # egy pamacs ennyi kocka alatt száll fel és oszlik el
SMOKE_RISE_M, SMOKE_DRIFT_M = 120.0, 70.0  # emelkedés és szél felőli sodródás egy ciklus alatt

# a mobilgát: alumínium elemek, a valódi 1,8 m magas (kutatas-k7 2.4); vastagítva, hogy látsszon
MOBILE_WALL_RGB = (0.62, 0.64, 0.66)
MOBILE_WALL_M = (1.8, 2.5)  # magasság, vastagság
DYKE_CREST_RGB = (0.62, 0.58, 0.49)  # kavicsos sétány
DYKE_WATER_RGB = (0.42, 0.42, 0.40)  # betonkő-burkolat a víz felé
DYKE_TOWN_RGB = (0.26, 0.36, 0.13)  # füves rézsű a város felé (a rét zöldjénél sárgább)

BRIDGE_RGB = (0.46, 0.43, 0.39)  # szürke kő (Latos: sötét híd)
BRIDGE_CLEARANCE_M = 12.0  # a hídpálya magassága a víz fölött (valós méter)
BRIDGE_DECK_M = 2.5
BRIDGE_PIER_M = 70.0  # a pillérek köze

# a római tábor, a falu és az érkezők hasábjai (roman.Block.kind)
STONE_RGB = (0.62, 0.58, 0.48)  # mészkő fal
STONE_TOP_RGB = (0.50, 0.47, 0.40)
TILE_RGB = (0.48, 0.17, 0.10)  # római tegula / cseréptető
PLASTER_RGB = (0.82, 0.78, 0.68)
# k23 (#230, docs/kutatas-k23-anyagok.md 3.1–3.2, sRGB): a falu háza meszelt sövény- vagy
# sárfal öreg nádtetővel (a régi (0,30; 0,22; 0,11)-es nád az udvarba olvadt, ΔE ≈ 7), a
# templom szürkésfehér kő zsindelytetővel (a városi zsindely: style.WOOD_ROOF_RGB)
WHITEWASH_RGB = srgb_to_linear((0.86, 0.83, 0.74))
THATCH_RGB = srgb_to_linear((0.76, 0.68, 0.48))
CHURCH_STONE_RGB = srgb_to_linear((0.78, 0.75, 0.67))
SHINGLE_RGB = srgb_to_linear(WOOD_ROOF_RGB)  # k24 (#261): egy forrás, ne másolat
CANVAS_RGB, WOOD_RGB = (0.62, 0.56, 0.44), (0.22, 0.13, 0.07)  # sátorvászon, szekérfa
BLOCK_COLORS = {  # (fal, tető)
    "wall": (STONE_RGB, STONE_TOP_RGB), "tower": (STONE_RGB, TILE_RGB),
    "principia": (PLASTER_RGB, TILE_RGB), "barrack": (PLASTER_RGB, TILE_RGB),
    "house": (WHITEWASH_RGB, THATCH_RGB), "church": (CHURCH_STONE_RGB, SHINGLE_RGB),
    "belfry": (CHURCH_STONE_RGB, SHINGLE_RGB),
    # k21 (konkurencia-k21 P3-4): az érkezés sátrai (vászon) és ponyvás szekerei (fa, vászon)
    "tent": (CANVAS_RGB, CANVAS_RGB), "wagon": (WOOD_RGB, CANVAS_RGB),
}

BROADLEAF_SHARE = 0.6  # ennyi a kerek lombú fa, a többi fenyő
CITY_BROADLEAF_SHARE = 0.85  # a liget, a kert és a gyümölcsös többnyire lombos
TREE_MARGIN_M = 1500.0  # ennyivel a város körül vannak fák; távolabb a pára úgyis elnyeli
TREE_SHORE_M = 12.0  # a víz partjától ennyire nincs fa (a maszk tágítása)
TREE_LINE_M = 1.5  # a víz szintje fölött ennél alacsonyabban nincs fa

# a vázlat szándékos eltérései: nincs izzás és ragyogás, ezért a láng és a villanás világosabb;
# a vonat modell helyett két színű doboz
SKETCH_FLASH_RGB = (1.0, 0.97, 0.86)
SKETCH_FLAME_RGB = (1.0, 0.42, 0.06)
SKETCH_TRAIN_RGBS = ((0.03, 0.03, 0.03), (0.20, 0.05, 0.03))  # mozdony, kocsik
