"""Képkockánkénti frissítés (évszám, lakosság, korszak, fejezetcím, kiemelés-sáv,
feliratok láthatósága).

A build_scene.py ezt a fájlt és a szükséges citylapse-modulokat (a lista:
blender_contract.EMBEDDED_MODULES) szöveg-adatblokkként a .blend-be ágyazza; ez a fájl
`use_module=True`,
így a mentett jelenet újranyitva is frissül, a projekt nélkül, más gépen is — ha a Blender
engedi a beágyazott szkriptek futtatását (a figyelmeztető sávban „Allow Execution”,
vagy `blender -y`). A modulok `citylapse_embedded` csomagnéven töltődnek be, hogy ne
ütközzenek egy esetleg importálható `citylapse` csomaggal.
"""

import json
import math
import sys
import types

import bpy
from bpy.app.handlers import persistent

PACKAGE = "citylapse_embedded"
CONTRACT = "blender_contract"  # ebből olvassuk a beágyazott modulok listáját
_cache: dict[str, object] = {}




def text_name(module: str) -> str:
    return f"{PACKAGE}/{module}.py"


def _module_list() -> tuple[str, ...]:
    """A beágyazott modulok sorrendje a beágyazott blender_contract.EMBEDDED_MODULES-ból
    (egyetlen forrás a build_scene.py-val; a contract maga csak stdlib-et használ)."""
    scope: dict = {}
    exec(compile(bpy.data.texts[text_name(CONTRACT)].as_string(), CONTRACT, "exec"), scope)
    return tuple(scope["EMBEDDED_MODULES"])


def _purge() -> None:
    """A beágyazott modulok kiürítése: egy újonnan megnyitott .blend a saját (esetleg
    eltérő verziójú) moduljait töltse be, ne az előző fájlét."""
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]
    _cache.clear()


def _embedded(module: str) -> types.ModuleType:
    full = f"{PACKAGE}.{module}"
    if full not in sys.modules:
        pkg = types.ModuleType(PACKAGE)
        pkg.__path__ = []
        sys.modules[PACKAGE] = pkg
        try:
            for name in _module_list():
                mod = types.ModuleType(f"{PACKAGE}.{name}")
                mod.__package__ = PACKAGE
                sys.modules[mod.__name__] = mod  # a dataclass-ok miatt már exec előtt kell
                text = bpy.data.texts[text_name(name)]
                exec(compile(text.as_string(), text.name, "exec"), mod.__dict__)
        except Exception:
            _purge()  # ne maradjon félig betöltött csomag
            raise
    return sys.modules[full]


def _timeline(scene):
    contract = _embedded("blender_contract")
    raw = scene.get(contract.TIMELINE_PROP)
    if raw is None:
        return None
    if _cache.get("raw") != raw:
        _cache.update(raw=raw, timeline=_embedded("timeline").Timeline.from_dict(json.loads(raw)))
    return _cache["timeline"]


def _label_motion(scene, timeline, labels_mod, c, lens: float, objs: dict, lay) -> dict:
    """Címkénként a mozgás szerinti átlátszósági szorzó a mostani kockán: a teljes pályára
    egyszer számolva (labels.track_label_motion, mint a plan_check); újra, ha a pálya, az
    idővonal, a horgonyok, az objektív vagy az elrendezés változik (Codex k19-3 #4)."""
    if _camera(scene, scene.frame_current_final) is None:
        return {}
    track = _cache["camera"]
    anchors = {i: tuple(obj[c.WORLD_POS_KEY]) for i, (obj, _pin) in objs.items()}
    key = (id(track), _cache.get("raw"), lens, tuple(sorted(anchors.items())),
           tuple(lay.frame_half), tuple(lay.safe), lay.label_size)
    if _cache.get("motion_key") != key:
        frames = list(range(min(track), max(track) + 1))
        weights = labels_mod.track_label_motion(timeline, anchors, frames,
                                                [track.get(f) for f in frames], contract=c,
                                                lens_mm=lens, lay=lay)
        _cache.update(motion_key=key, motion=weights, motion_first=frames[0])
    first, last = _cache["motion_first"], max(track)
    f = round(min(max(scene.frame_current_final, first), last)) - first
    return {i: w[f] for i, w in _cache["motion"].items()}


def _camera(scene, frame: float):
    """(kamerahely, célpont) a képkockán, a build során elmentett pályából (a
    frame_change_pre idején az animáció még nincs kiértékelve)."""
    raw = scene.get(_embedded("blender_contract").CAMERA_PROP)
    if raw is None:
        return None
    if _cache.get("camera_raw") != raw:
        track = json.loads(raw)
        _cache.update(camera_raw=raw, camera={int(f): v for f, v in track.items()},
                      motion_key=None)
    # k23 (#234): az epilógus saját kockái a prológus tört időpontjain (Timeline.frame_position)
    return _embedded("blender_contract").camera_at(_cache["camera"], frame)


# Csak a ténylegesen változó értéket írjuk: minden írás újraértékelést kér (a szövegnél
# a görbe újratesszellálását), ami a feliratréteg renderidejét kockánként növelné.


def _set_alpha(name: str, alpha: float) -> None:
    if (mat := bpy.data.materials.get(name)) is not None:
        nodes = mat.node_tree.nodes  # lágy szélű sávnál a szorzó node (overlay._soften)
        socket = nodes["BandAlpha"].inputs[1] if "BandAlpha" in nodes \
            else nodes["Principled BSDF"].inputs["Alpha"]
        if abs(socket.default_value - alpha) > 1e-4:
            socket.default_value = alpha


def _set_body(name: str, body: str) -> None:
    for n in (name, *_embedded("blender_contract").outlines(name)):
        if (obj := bpy.data.objects.get(n)) is not None and obj.data.body != body:
            obj.data.body = body


def _lift_top_row(c, lay, timeline, frame) -> None:
    """A felső HUD-sor (korszak, zászló, és ha a sorában áll, a lakosság és az ember-ikon) együtt
    mozdul, hogy a látható tintája teteje mindig ugyanott álljon (blender_contract.top_row_lift,
    top_row_positions; TikTok-k7 2. review, CR2-1, GR2-1; 3. review, FR3-6); korszakonként
    állandóan (Timeline.hud_row_lift; 4. review, GR4-4). A helyek abszolútak (az overlay
    építésének képlete + az eltolás), nem halmozódnak."""
    pos = c.top_row_positions(lay, timeline.hud_row_lift(lay, frame))
    for name in (c.ERA, c.POPULATION, c.POPULATION_ICON):
        if (obj := bpy.data.objects.get(name)) is not None:
            obj.location.y = pos[name] * -obj.location.z
    for i, _e in enumerate(timeline.eras):
        if (root := bpy.data.objects.get(c.flag(i))) is not None:
            k = -root.location.z
            root.location.y = pos["flag"] * k - c.FLAG_H * k / 2


def _set_hidden(name: str, hidden: bool) -> None:
    """Az objektumot és a gyerekeit is (a láthatóság nem öröklődik)."""
    if (obj := bpy.data.objects.get(name)) is not None:
        for part in (obj, *obj.children_recursive):
            if part.hide_render != hidden or part.hide_viewport != hidden:
                part.hide_render = part.hide_viewport = hidden


def _caption_progress(timeline, cap, frame: float) -> float:
    """A fejezet idejének aránya a képkockán (előtte negatív, utána 1 fölött)."""
    start, end = timeline.caption_window(cap)
    return (frame - start) / max(end - start, 1.0)


def _chains(timeline, photos) -> set:
    """A láncolt (liftezés nélküli) utcaszintű fotók évei (photos.match_chains), egyszer."""
    if _cache.get("chains_for") is not timeline:
        _cache.update(chains_for=timeline, chains=photos.match_chains(timeline))
    return _cache["chains"]


def _update_photos(timeline, frame: float, c, lay) -> float:
    """A fejezetek fotókártyái: a fejezet ideje alatt beúsznak, lassan közelítenek, majd
    kiúsznak (photos.card_pose); máskor rejtettek. Visszaadja a teljes képes (illesztett)
    fotó átlátszóságát: ennyire takarja a helyszínfeliratokat."""
    photos = _embedded("photos")
    shown = timeline.caption_progress_at_frame(frame)  # egyszerre csak a látszó fejezeté
    for i, cap in enumerate(timeline.captions):
        root = bpy.data.objects.get(c.photo(i))
        if root is None:
            continue
        img, frame_mat, shadow, credit, edge = c.photo_materials(i)
        mode = root.get(c.PHOTO_MODE_KEY)
        if mode == "fade":  # teljes képes beúszás a légi kép fölé, utcaszint nélkül (4. kör)
            progress = _caption_progress(timeline, cap, frame)
            alpha = photos.fade_alpha(progress)
            for name in (c.photo(i), c.photo_credit(i)):
                _set_hidden(name, alpha <= 0.0)
            if alpha <= 0.0:
                continue
            root.scale = (1.0 + 0.04 * max(progress, 0.0),) * 3
            for name in (img, credit, edge):
                _set_alpha(name, alpha)
            continue
        if mode == "match":
            # teljes képes áttűnés: a saját idejéhez mérve, a fejezet előtt is (a kamera
            # leereszkedése alatt úszik be, photos.MATCH_IN), lassú közelítéssel
            progress = _caption_progress(timeline, cap, frame)
            nxt = (_caption_progress(timeline, timeline.captions[i + 1], frame)
                   if cap.year in _chains(timeline, photos) else None)
            alpha = photos.chained_match_alpha(progress, nxt)  # láncolt fotónál kitart
            for name in (c.photo(i), c.photo_credit(i)):
                _set_hidden(name, alpha <= 0.0)
            if alpha <= 0.0:
                continue
            root.scale = (1.0 + 0.04 * max(progress, 0.0),) * 3
            for name in (img, credit, edge):
                _set_alpha(name, alpha)
            continue
        active = shown is not None and shown[0] is cap
        for name in (c.photo(i), c.photo_credit(i)):
            _set_hidden(name, not active)
        if not active:
            continue
        k, (ax, ay) = c.OVERLAY_DIST, lay.photo_anchor
        # Sydney k4 (0:27,5 villanás): a kártya a képből teljesen kiúszik, csak utána halványul
        # (photos.card_exit_dx), a be- és kiúszás legalább photos.CARD_OUT_MIN_S
        width = root[c.PHOTO_WIDTH_KEY]
        exit_dx = photos.card_exit_dx(ax, lay.frame_half[0], width / k,
                                      lay.photo_height + 2 * photos.PHOTO_BORDER)
        a, b = timeline.caption_window(cap)
        pose = photos.card_pose(shown[1], (cap.photo or {}).get("card_start", photos.CARD_DELAY),
                                exit_dx=exit_dx, seconds=(b - a) / timeline.fps)
        root.location = (ax * k + pose.dx * width, ay * k, root.location.z)
        root.rotation_euler = (0.0, 0.0, math.radians(pose.tilt_deg))
        root.scale = (pose.scale,) * 3
        for name in (img, frame_mat):
            _set_alpha(name, pose.alpha)
        for name in (credit, edge):  # a forrássor helyben marad: simán áttűnik
            _set_alpha(name, pose.credit_alpha)
        _set_alpha(shadow, pose.alpha * c.PHOTO_SHADOW_ALPHA)
    # a teljes képes fotók takarása – alatta a helyszínfeliratok eltűnnek; a képlet a
    # render előtti ellenőrzéssel közös (Fowler/Google k14)
    return photos.photo_cover(timeline, frame)


def update(scene, *_args) -> None:
    timeline = _timeline(scene)
    if timeline is None:
        return
    c = _embedded("blender_contract")
    lay = c.layout(scene.get(c.LAYOUT_PROP))  # vízszintes (YouTube) vagy függőleges (TikTok)
    # az epilógus saját kockái a prológus tört időpontjain (k23, #234): a kocka tört része is
    frame = scene.frame_current_final
    if scene.get(c.CLOSING_PROP):
        # Szfv k16 (#547): a saját záró visszatekerés (a prológus tört időpontjában kiértékelve)
        # felirat, HUD, fotó és címke nélkül
        for name in c.closing_hidden(lay, len(timeline.eras), len(timeline.captions),
                                     len(timeline.labels)):
            _set_hidden(name, True)
        texts, mats = c.closing_blank()
        for name in texts:
            _set_body(name, "")
        for name in mats:
            _set_alpha(name, 0.0)
        return
    st = timeline.hud_state(frame)  # 3. review (FR3-3), 4. review (FR4-3): a plan_check-kel közös
    year = st.year_value
    _set_body(c.YEAR, st.year)
    # prológus (és belőle az epilógus): középen a város neve és a pörgő évszám, a HUD rejtve;
    # a film alatt a sarokban álló városnév sem kell (kritika-k6 P2-23)
    # a film elején és végén a kettő áttűnik egymásba (c.title_weight): egyszerre egy évszám
    w = timeline.title_weight(frame)
    prologue = w >= 0.5  # a zászló és az ember-ikon nem áttűnő: a félúton vált
    _set_body(c.PROLOGUE_YEAR, str(round(year)))  # a 2026-os zárókép ne „2025” legyen (k18)
    # a horogsor (TikTok-k2 #266, ha van) a városnévvel együtt
    for name in (c.PROLOGUE_TITLE, c.PROLOGUE_YEAR, c.PROLOGUE_TAGLINE):
        _set_hidden(name, w <= 0.0)
    for name in (c.YEAR, c.ERA, c.POPULATION, c.HUD_BAND):
        _set_hidden(name, w >= 1.0)
    for name in c.PROLOGUE_MATERIALS:  # egymás után, nem egymásra (c.hud_alpha)
        _set_alpha(name, c.title_alpha(w))
    counter = c.counter_alpha(frame, timeline.frame_end,
                              timeline.title_only_opening, timeline.fps)  # k25, #282
    for name in c.PROLOGUE_YEAR_MATERIALS:  # a cím után úszik be (k18, #121)
        _set_alpha(name, c.title_alpha(w) * counter)
    for name in c.HUD_MATERIALS:
        _set_alpha(name, c.hud_alpha(w))
    # a saját anyagú HUD-szövegek (c.HUD_TEXT_MATERIALS, az overlay ugyanebből köti őket):
    # k21 (P2-2) amíg az idő áll, az évszám halvány; TikTok-k3 (#292) a filmben megjelenő
    # lakosságszám beúszik
    own = {c.YEAR: timeline.year_alpha(frame), c.POPULATION: timeline.population_alpha(frame)}
    for key, mats in c.HUD_TEXT_MATERIALS.items():
        for name in mats:
            _set_alpha(name, c.hud_alpha(w) * own[key])
    _set_alpha(c.HUD_BAND, c.hud_alpha(w) * c.HUD_BAND_ALPHA)
    # Szfv k12 (#523): a korszak és a lakosság alátétje a szövegével együtt látszik
    for name in c.hud_plates(lay):
        shown = own[c.POPULATION] if name == c.POPULATION_PLATE else 1.0
        if name == c.POPULATION_PLATE and not st.has_population:
            shown = 0.0
        _set_hidden(name, w >= 1.0 or shown <= 0.0)
        _set_alpha(name, c.hud_alpha(w) * c.HUD_PLATE_ALPHA * shown)
    # Szfv k12 (#526a): az aláhúzás a megállás jele, ha az évszám nem halványul
    rule = timeline.year_rule(frame)
    _set_hidden(c.YEAR_RULE, w >= 1.0 or rule <= 0.0)
    _set_alpha(c.YEAR_RULE, c.hud_alpha(w) * c.YEAR_RULE_ALPHA * rule)
    _set_hidden(c.TITLE, True)
    _set_body(c.POPULATION, st.population)
    _set_hidden(c.POPULATION_ICON, not st.has_population or prologue)
    if (icon := bpy.data.objects.get(c.POPULATION_ICON)) is not None:  # a szám elé igazítva
        icon.location.x = c.icon_x(st.population, lay) * -icon.location.z
    # k21 (P3-3): a hosszú megállón a városrész is („HABSBURG-KOR · ÓVÁROS”)
    _set_body(c.ERA, st.era_text)
    for i, e in enumerate(timeline.eras):  # csak az aktuális korszak zászlaja látszik
        _set_hidden(c.flag(i), e is not st.era or prologue)
    _lift_top_row(c, lay, timeline, frame)

    # a műemléksáv a fejezetcímet ismételte meg (kritika-ej1 P1-7): csak felirat nélküli
    # kiemelésnél jelenne meg, ilyen most nincs – az izzás (highlight) marad
    highlight = None if timeline.caption_at_frame(frame) \
        else timeline.banner_at_frame(frame)
    if highlight is not None:
        h, phase = highlight
        _set_body(c.BANNER, f"{c.BANNER_TEXT[phase]}: {h.title}")
    else:
        _set_body(c.BANNER, "")
    for name in (c.BANNER_BAND, c.BANNER_RULES):
        _set_hidden(name, highlight is None)
    shown = timeline.caption_at_frame(frame)  # lent a fejezetcím (Latos)
    cap, alpha = shown if shown else (None, 0.0)
    alpha *= 1.0 - w  # a középső „SZENTENDRE” alatt nincs fejezetcím (6. kör: egymásra íródtak)
    _set_body(c.CAPTION, cap.title if cap else "")
    _set_body(c.SUBTITLE, cap.subtitle if cap else "")
    # áttűnés; k16 P2: a szöveg + 8 körvonalmásolat együttes fedettsége legyen az `alpha`
    layer_alpha = c.outline_alpha(alpha, c.OUTLINE_COPIES)
    for name in c.CAPTION_MATERIALS:
        _set_alpha(name, layer_alpha)
    if timeline.caption_band_slide_s is None:
        _set_alpha(c.CAPTION_BAND, alpha * c.CAPTION_BAND_ALPHA)
    else:  # k28 (#331): a sáv nem áttűnik, hanem az alja lecsúszik és visszacsúszik
        band_alpha, scale, shift = c.caption_band_state(
            lay.caption_band, timeline.caption_band_at_frame(frame), w)
        _set_alpha(c.CAPTION_BAND, band_alpha)
        if (band := bpy.data.objects.get(c.CAPTION_BAND)) is not None:
            if abs(band.scale.y - scale) > 1e-5 or abs(band.location.y - shift) > 1e-5:
                band.scale.y, band.location.y = scale, shift

    cover = _update_photos(timeline, frame, c, lay)

    visible = timeline.visible_labels_at(frame)
    pose = _camera(scene, frame)
    lens = scene.get(c.CAMERA_LENS_PROP, c.OVERLAY_LENS_MM)
    labels_mod = _embedded("labels")
    items, objs = [], {}
    for i, lb in enumerate(timeline.labels):
        obj, pin = bpy.data.objects.get(c.label(i)), bpy.data.objects.get(c.label_pin(i))
        if obj is None or c.WORLD_POS_KEY not in obj:
            continue
        objs[i] = (obj, pin)
        items.append((i, lb.lines, lb.near, tuple(obj[c.WORLD_POS_KEY]), lb in visible))
    # k19 (arXiv-k19 P1-3): a felirat a saját képi sebessége szerint látszik, előre nézve
    # (labels.label_motion, mint a plan_check); a prológusban is (kritika-k12 P2-3)
    motion = _label_motion(scene, timeline, labels_mod, c, lens, objs, lay)
    scale = {i: labels_mod.label_scale(w, frame,
                                       clear_frame=timeline.closing_clear_frame(),
                                       clear_fade=c.LABEL_CLEAR_FADE,
                                       frame_end=timeline.frame_end)
             for i, w in motion.items()}
    placed = {} if pose is None else labels_mod.place_labels(
        items, cam=tuple(pose[0]), target=tuple(pose[1]), lens_mm=lens,
        overlay_lens_mm=c.OVERLAY_LENS_MM, ref_distance=c.LABEL_REF_DISTANCE,
        near=c.LABEL_NEAR, fade=c.LABEL_FADE, size=lay.label_size, safe=lay.safe,
        caption_left=lay.aligns.get("caption") == "LEFT", caption_top=lay.caption[0][1] > 0,
        max_labels=c.MAX_LABELS, alpha_scale=scale)
    shown = list(placed)
    for i, lb in enumerate(timeline.labels):
        hidden = i not in shown
        # a hátlap is: a szülő rejtését a render nem örökíti (Codex iter2 #1)
        for name in c.label_objects(i):
            _set_hidden(name, hidden)
        if hidden:
            continue
        (obj, pin), (alpha, top, foot) = objs[i], placed[i]
        # Latos: a feliratréteg képernyő-állandó méretű; a tű a talajponttól a felirat aljáig
        k = c.OVERLAY_DIST
        obj.location = (top[0] * k, top[1] * k, -k)
        if pin is not None:  # a tű síkja 1,001·k-n van: ennyivel arányosan nagyobb
            (fx, fy), angle, length = labels_mod.pin_segment(foot=foot, top=top)
            pin.location = (fx * k * 1.001, fy * k * 1.001, -k * 1.001)
            pin.rotation_euler = (0.0, 0.0, angle)
            pin.scale = (1.0, length * k * 1.001, 1.0)
        # a teljes képes fotó alatt eltűnnek; a középső prológuscím alatt csak a cím mögé esők
        # (k14, #56: a w szorzó a prológusban minden címkét, a városrészneveket is nullázta)
        fade = labels_mod.label_fade(alpha, cover=cover, title_w=w, top=top,
                                     box=labels_mod.title_box(lay), text=lb.lines,
                                     size=lay.label_size)
        # a prológuscímke kiúszása (#71)
        fade *= timeline.label_weight(lb, frame)
        for mat in c.label_materials(i):
            _set_alpha(mat, fade)
        _set_alpha(c.label_plate_material(i), c.PLATE_ALPHA * fade)


@persistent
def citylapse_frame_change(scene, *args):
    update(scene, *args)


def set_frame(scene, frame: int) -> None:
    """A renderelt kocka beállítása (k23, #234): az epilógus saját kockái a prológus tört
    időpontjában (Timeline.frame_position, subframe-mel), a többi önmaga. A helyi
    (scenekit.render) és a felhős render (tools/cloud_frames.py) is ezt hívja a
    `bpy.app.driver_namespace`-ből – egy forrás, a .blend-be ágyazva."""
    timeline = _timeline(scene)
    pos = timeline.frame_position(frame) if timeline is not None else frame
    contract = _embedded("blender_contract")
    # Szfv k16 (#547): a saját záró kocka a prológus idejében értékelődik ki, de feliratréteg
    # nélkül – a jelző a kiértékelés (frame_change_pre → update) előtt kerül a jelenetre
    scene[contract.CLOSING_PROP] = int(timeline is not None and timeline.closing_overlay_off(frame))
    scene.frame_set(int(pos), subframe=pos - int(pos))
    # k24 (#252): a záró kitartásban a város áll, a felhők tovább úsznak
    if timeline is not None and (g := bpy.data.node_groups.get(contract.CLOUD_GROUP)):
        g.nodes[contract.CLOUD_OFFSET_NODE].outputs[0].default_value = \
            _embedded("timeline").epilogue_cloud_offset(timeline, frame)


def register() -> None:
    # use_module=True: minden .blend-betöltéskor lefut, ezért itt ürítjük a régi modulokat
    _purge()
    bpy.app.driver_namespace[_embedded("blender_contract").SET_FRAME_KEY] = set_frame
    handlers = bpy.app.handlers.frame_change_pre
    for h in [h for h in handlers if getattr(h, "__name__", "") == "citylapse_frame_change"]:
        handlers.remove(h)
    handlers.append(citylapse_frame_change)


register()
