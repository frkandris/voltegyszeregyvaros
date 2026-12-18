"""A Blender-jelenet objektum- és tulajdonságnevei: a build_scene.py ezeken a neveken hozza
létre az objektumokat, a runtime.py ezeken keresi őket. Egy helyen, hogy ne csússzanak el.

Stdlib-only és önálló: a .blend-be is beágyazódik szöveg-adatblokkként.
"""

# A .blend-be ágyazott citylapse-modulok, függőségi sorrendben (a build_scene.py ezeket
# ágyazza be, a runtime.py ebben a sorrendben tölti be; egyetlen forrás, hogy ne csússzanak el)
# TikTok-k2 Codex re-review R1: a contract önálló (a runtime _module_list-je üres scope-ban
# futtatja), a timeline importálja (Timeline.title_weight), ezért előtte töltődik
EMBEDDED_MODULES = ("interp", "formulas", "flags", "blender_contract", "timeline", "labels",
                    "photos")

TIMELINE_PROP = "citylapse_timeline"  # a jelenetek tulajdonsága: a forgatókönyv JSON-ként
CAMERA_PROP = "citylapse_camera"  # képkockánkénti kamerahely és célpont, JSON-ként
# k23 (#234): a runtime set_frame-je a bpy.app.driver_namespace-ben (a helyi és a felhős render
# is ezen át állítja a kockát; tools/cloud_frames.py ugyanezt a nevet írja – teszt őrzi)
SET_FRAME_KEY = "citylapse_set_frame"
# a felhőárnyék shader-csoportja és az eltolás-csomópontja (k24, #252: a runtime set_frame a
# záró kitartásban timeline.epilogue_cloud_offset-re állítja)
CLOUD_GROUP, CLOUD_OFFSET_NODE = "CloudShadow", "CloudOffset"
# Szfv k16 (#547): a jelenet tulajdonsága, hogy a renderelt kocka a saját záró visszatekerésé-e
# (a runtime set_frame írja a kocka beállítása előtt, mert a kiértékelt idő a prológus tört
# időpontja; az update ebből rejti a teljes feliratréteget – closing_hidden)
CLOSING_PROP = "citylapse_closing"


def camera_at(track: dict, frame: float):
    """(kamerahely, célpont) a kockán a kockánkénti pályából (`track`: kocka → [hely, célpont]);
    tört kockán (az epilógus saját kockái, k23 #234) a két szomszéd között lineárisan, a pálya
    két végén túl a szélső kocka."""
    f = min(max(frame, min(track)), max(track))
    lo = int(f)
    if f == lo or lo + 1 not in track:
        return track[lo]
    u, a, b = f - lo, track[lo], track[lo + 1]
    return [[p + (q - p) * u for p, q in zip(pa, pb, strict=True)]
            for pa, pb in zip(a, b, strict=True)]
CAMERA_LENS_PROP = "citylapse_lens"  # a világkamera objektívje (mm) a feliratok vetítéséhez
WORLD_POS_KEY = "citylapse_world"  # felirat-objektum tulajdonsága: [x, y, z_felső, z_talaj]
OVERLAY_DIST = 10.0  # a feliratréteg síkja ennyi méterre van az Overlay-kamera előtt
OVERLAY_LENS_MM = 35.0  # az Overlay-kamera objektívje (a feliratelrendezés erre méretezett)
LABEL_TEXT_SIZE = 0.031  # a helyszínfeliratok betűmérete (1 m-es távolságra értve)
LABEL_REF_DISTANCE = 1500.0  # ennél a kameratávolságnál 1 a helyszínfelirat méretszorzója
LABEL_STILL_WINDOW = 8  # ennyi kockán belül nézzük, mozog-e a kamera (a címkék ki-be úsznak)
LABEL_CLEAR_FADE = 12.0  # kocka: a címkék ennyi alatt úsznak ki a felirat nélküli záráskor
LABEL_NEAR, LABEL_FADE = 650.0, 250.0  # kritika-ej2: 900/300 → túl sok címke egyszerre
# (a célponttól ennyin belül látszik a felirat, ennyi alatt tűnik el)
MAX_LABELS = 2  # egyszerre legfeljebb ennyi helyszínfelirat (a konfigban előbbi az erősebb)
OVERLAY_SCENE = "Overlay"  # külön, átlátszó jelenet a feliratoknak (a DoF ne mossa el)

YEAR = "Year"
CAPTION = "Caption"
SUBTITLE = "Subtitle"
TITLE = "Title"  # a város neve
# a prológus és az epilógus alatt középen nagyban a város neve, alatta a pörgő évszám (6. kör,
# a tulajdonos: „legyen kiírva, h szentendre, és alatta évszám, ami visszateker és előreteker”)
PROLOGUE_TITLE = "PrologueTitle"
PROLOGUE_YEAR = "PrologueYear"
PROLOGUE_MATERIALS = ("PrologueText", "PrologueTextOutline")
# TikTok-k2 (#266, kritika-tiktok-k1 P1-1, ⚑): horogsor a középső városnév fölött (a scene.json
# `meta.prologue_tagline`-ja, a konfig `output.intro.tagline`-je; csak a `prologue_tagline`-ot tartó
# elrendezésben), a városnév anyagán – vele együtt úszik be és ki
PROLOGUE_TAGLINE = "PrologueTagline"
# k18 (#121, a tulajdonos: „jelenjen meg először a szentendre felirat, még 3 másodperc így
# nagytotálban, aztán jelenjen meg az évszám visszaszámlálás”): a pörgő évszám saját anyaga; csak a
# prológus első kockáján (a nyitó, csak címes állókép) rejtett – az epilógus ezt a kockát kihagyja
# (post.epilogue_plan), így ott és a film határán nem villan el (Codex k18 #2)
PROLOGUE_YEAR_MATERIALS = ("PrologueYearText", "PrologueYearTextOutline")


def counter_alpha(frame: float, frame_end: int, title_only_opening: bool, fps: int) -> float:
    """A prológus pörgő évszámának átlátszósága: `title_only_opening` mellett a prológus első
    kockáján 0, máshol 1. k25 (#282, a tulajdonos: „a szentendre feliratnál egy pillanatra
    felvillan a 2026, majd eltűnik, majd újra megjelenik a számolás elején”): a film utolsó
    TITLE_FADE_S-ában is 0 (az `fps` kötelező, Fowler/Google k25 #1) – a középső cím ott a csak
    városneves zárókép
    (az epilógus title_hold-ja, a prológus első kockája) felé úszik be, a 2026 csak utána, a
    visszaszámolás előtti kitartáson jelenik meg, egyszer."""
    if not title_only_opening:
        return 1.0
    if round(frame) == frame_end + 1:
        return 0.0
    if frame_end - TITLE_FADE_S * fps < frame <= frame_end:
        return 0.0
    return 1.0
HUD_MATERIALS = ("HudText", "HudTextOutline")  # az éra és a lakosság (és az ember-ikon)
# k21 (konkurencia-k21 P2-2): a bal alsó évszám saját anyaga – amíg az idő áll, elhalványul
# (timeline.year_alpha); a HUD áttűnése (hud_alpha) ezt is szorozza
YEAR_MATERIALS = ("HudYearText", "HudYearTextOutline")
# TikTok-k3 (#292): a lakosságszám és az ember-ikon saját anyaga – a filmben megjelenve beúszik
# (timeline.population_alpha); a HUD áttűnése (hud_alpha) ezt is szorozza
POPULATION_MATERIALS = ("HudPopulationText", "HudPopulationTextOutline")
# a középső cím és a bal alsó HUD ennyi idő alatt tűnik át egymásba (a film elején a cím ki,
# a HUD be; a végén fordítva) – egyszerre ne pörögjön két évszám (a tulajdonos, 6. kör)
TITLE_FADE_S = 0.75



def title_weight(frame: float, frame_start: int, frame_end: int, fps: int,
                 closing_s: float = 0.0) -> float:
    """A középső cím súlya (0..1); a HUD-é ennek kiegészítője: a prológusban (és az
    epilógusban) 1, a film elején TITLE_FADE_S alatt 0-ra fogy, a film végén ugyanannyi
    idő alatt 1-re nő. `closing_s` (TikTok-k2, #271, `timeline.closing_title_s`): a film utolsó
    ennyi másodpercében már teljesen látszik (záró szöveg a mai képen; alapból 0)."""
    if frame > frame_end:
        return 1.0
    n = TITLE_FADE_S * fps
    out = 1.0 - (frame - frame_start) / n
    back = 1.0 - (frame_end - closing_s * fps - frame) / n
    return min(max(out, back, 0.0), 1.0)


def hud_alpha(w: float) -> float:
    """A HUD (évszám, korszak, lakosság) átlátszósága a középső cím súlyából: az áttűnés első
    felében tűnik el (9. kör, kritika-k9 P3-9: félúton a HUD és a zárócím „2026”-ja egyszerre
    látszott)."""
    return min(max(1.0 - 2.0 * w, 0.0), 1.0)


def title_alpha(w: float) -> float:
    """A középső cím (városnév, pörgő évszám) átlátszósága: az áttűnés második felében jön."""
    return min(max(2.0 * w - 1.0, 0.0), 1.0)


ERA = "Era"  # az államalakulat neve, korszakonként (bal fent)
POPULATION = "Population"  # lakosságszám (jobb fent, az évszám alatt)
POPULATION_ICON = "PopulationIcon"  # ember-ikon a lakosságszám előtt
# a saját anyagú HUD-szövegek (review Fowler 11, Google 8): szöveg → (anyag, körvonal-anyag); az
# overlay ebből köti a szöveget (és a lakosságszám ikonját) az anyagához, a runtime ebből írja az
# átlátszóságukat (az évszám halványítása, a lakosságszám beúszása)
HUD_TEXT_MATERIALS = {YEAR: YEAR_MATERIALS, POPULATION: POPULATION_MATERIALS}
BANNER = "Banner"  # felső sáv a kiemelt épületnél (Civ: „A WORLD WONDER HAS BEEN CREATED”)
BANNER_BAND = "BannerBand"
BANNER_RULES = "BannerRules"  # két vékony vonal a kiemelés felirata fölött és alatt
OUTLINE_SUFFIX = "Outline"  # minden szöveg mögött 8 irányba eltolt sötét másolat
OUTLINE_COPIES = 8

# az ember-ikon a lakosságszám (jobbra igazított, Cinzel) elé kerül; 1 m-es távolságra értve.
# k19 (a tulajdonos: „az ember ikon a lakos számhoz y viszonya nem jó”): a szélességek a k18-as
# próbarenderen mérve („27 300” 53,5 px, „3 400” 45 px 960 px-en, 0,030-as betűméretnél) – a
# korábbi becslés 35%-kal szélesebb volt, az ikon 24 px-re állt a számtól
POP_RIGHT, POP_DIGIT_W, POP_SPACE_W, POP_ICON_GAP = 0.49, 0.0078, 0.0106, 0.012
# a számjegyek függőleges közepe a (CENTER-re igazított) szöveg horgonyához képest, a betűméret
# arányában (k18-as render: 6,5 px-lel az akkori ikonközép alatt); az ikon (fej + váll, blender/
# scenekit/overlay.py build_person_icon) közepe a saját origója fölött
POP_DIGIT_MID = -0.046
ICON_MID_Y = 0.0016
# az ember-ikon kiterjedése a saját origójához képest, a sötét körvonallal (blender/scenekit/
# overlay.build_person_icon: fej r 0,0032 a +0,0045-ön, váll r 0,0060-as félkör a −0,0045-ön, a
# körvonal 1,35 × 1,25-szörös; TikTok-k1 review #3: a plan_check HUD-dobozához)
ICON_BOX = (-0.0060 * 1.35, -0.0045 * 1.25, 0.0060 * 1.35, (0.0045 + 0.0032) * 1.25)


def population_icon_x(text: str) -> float:
    """Az ikon x-e a szám becsült szélessége alapján (4 és 5 jegyű számnál is ugyanakkora
    a rés)."""
    width = sum(POP_SPACE_W if ch == " " else POP_DIGIT_W for ch in text)
    return POP_RIGHT - width - POP_ICON_GAP


CAPTION_BAND = "CaptionBand"  # sötét sáv a fejezetcím mögött
# Szfv k12 (#522, p12h: a PANELVÁROS alcímének kontrasztja a 0,32-es sávon 82, a cél ≥ 90):
# 0,32 → 0,45; a Sydney sáv nélkül fut (output.caption_band: false), rá nem hat. Szfv k13 (#532/1,
# kritika-szekesfehervar-k12 P3-1, a Codex k12 P3 szövegmaszkos mércéjével a k12-es PANELVÁROS-alcím
# 79, a cél ≥ 90): 0,45 → 0,6 – a p13a próbán 81 (a k12-es kocka ugyanígy mérve 58); a 0,7 (p13c)
# csak 83-at adott, a gyűrű nagyrészt a betűk saját széle, nem a sáv
CAPTION_BAND_ALPHA = 0.6
CAPTION_MATERIALS = ("CaptionText", "CaptionOutline")  # a runtime ezek átlátszóságát állítja
BANNER_TEXT = {"building": "A NEW LANDMARK RISES", "done": "LANDMARK COMPLETED"}


def outline_alpha(alpha: float, copies: int = OUTLINE_COPIES) -> float:
    """k16 P2: a szöveg és `copies` körvonalmásolata egymásra rajzolódik, az együttes fedettség
    1 − (1 − a)^(copies + 1) – az egyenként alkalmazandó `a` alfa, amellyel ez pontosan a kért
    `alpha` (1/12-es áttűnésnél a nyers alfa ~54%-os fedettséget adott a 9 rétegen)."""
    alpha = min(max(alpha, 0.0), 1.0)
    if alpha >= 1.0:
        return 1.0
    return 1.0 - (1.0 - alpha) ** (1.0 / (copies + 1))


def outlines(name: str) -> list[str]:
    """A szöveg körvonal-másolatainak nevei (a runtime ezeket is frissíti/rejti)."""
    return [f"{name}{OUTLINE_SUFFIX}{k}" for k in range(OUTLINE_COPIES)]


def label(i: int) -> str:
    return f"Label{i}"


def label_pin(i: int) -> str:
    return f"LabelPin{i}"


def label_materials(i: int) -> tuple[str, str]:
    """A felirat (és tűje) saját, áttűnő anyaga és a körvonalé."""
    return f"LabelMat{i}", f"LabelOutline{i}"


def label_plate(i: int) -> str:
    """A felirat hátlap-objektuma (a felirat gyereke, de a rejtést a szülő nem örökíti)."""
    return f"{label(i)}Plate"


def label_plate_material(i: int) -> str:
    """A felirat sötét hátlapjának anyaga (a runtime a felirattal együtt áttűnteti)."""
    return f"LabelPlate{i}"


def label_fact(i: int) -> str:
    """A felirat ténysora (Szfv k17, #565): a felirat gyereke, az anyaga a felirattal közös."""
    return f"{label(i)}Fact"


def label_objects(i: int) -> list[str]:
    """Az i. címke minden objektuma: a rejtést a gyerekek nem öröklik a szülőtől (Codex iter2
    #1), ezért mindet állítani kell (a ténysor csak annál a címkénél létezik, amelyiknek van)."""
    return [label(i), *outlines(label(i)), label_pin(i), label_plate(i), label_fact(i),
            *outlines(label_fact(i))]


PLATE_ALPHA = 0.45  # a feliratok hátlapjának átlátszatlansága teljes láthatóságnál
HUD_BAND = "HudBand"  # sötét sáv a felső HUD mögött
HUD_BAND_ALPHA = 0.38
# Szfv k12 (#523, kritika-szekesfehervar-k11 HUD 2., 3.: a fehér lakosságszám világos utcán
# 53–72-es, a korszakfelirat a tarka városképen 52–55-ös kontraszttal elveszett; cél ≥ 90): lágy
# szélű, sötét alátét a korszak és a lakosság mögött (a közös HUD-sáv a jobb oldalon már
# elhalványul). Az elrendezés `hud_plates` mezője: név → (közép x, közép y, szélesség, magasság)
# az 1 m-es síkon
ERA_PLATE = "EraPlate"
POPULATION_PLATE = "PopulationPlate"
HUD_PLATE_ALPHA = 0.55
# Szfv k12 (#526a, kritika k11 HUD 4.: a cím alatt álló évszám halványítása – fényesség 199 – a
# tarka képen gyenge, kontraszt 99–101): a megállás jele lehet aláhúzás is (timeline.year_stop_mark
# „underline”): ilyenkor az évszám fehér marad, alatta egy vékony vonal úszik be
YEAR_RULE = "YearRule"
YEAR_RULE_ALPHA = 0.9


def hud_plates(lay: "Layout") -> dict[str, tuple[float, float, float, float]]:
    """A HUD-szövegek alátétjei az elrendezésben (#523; a függőlegesben nincs: ott a HUD-sáv
    teljes szélességű és nem halványul)."""
    return dict(getattr(lay, "hud_plates", None) or {})


def year_rule_box(lay: "Layout") -> tuple[float, float, float, float] | None:
    """Az évszám alatti vonal (#526a): (közép x, közép y, szélesség, magasság) az 1 m-es síkon,
    a balra igazított négyjegyű évszám alatt; None, ha az elrendezés évszáma középre igazított."""
    if (lay.aligns or {}).get("year") != "LEFT":
        return None
    (x, y), size = lay.year
    width = 4 * YEAR_DIGIT_EM * size
    base = y - size * (FONT_ASCENT - FONT_DESCENT) / 2
    return x + width / 2, base - YEAR_RULE_GAP * size, width, YEAR_RULE_H * size


YEAR_DIGIT_EM = 0.56  # a Cinzel számjegy szélessége a betűméret arányában (becslés, #526a)
YEAR_RULE_GAP, YEAR_RULE_H = 0.12, 0.05  # a vonal a talpvonal alatt, a betűméret arányában


def flag(i: int) -> str:
    """Az i-edik korszak zászlaja (a runtime mindig csak az aktuálisat mutatja)."""
    return f"Flag{i}"


PHOTO_ANCHOR = (0.255, 0.035)  # a fotókártya nyugalmi közepe (1 m-es távolságra értve)
PHOTO_HEIGHT = 0.27  # a kép magassága; a szélesség a kép arányából
PHOTO_WIDTH_KEY = "citylapse_photo_w"  # a kártya-gyökér tulajdonsága: a kártya szélessége


def photo(i: int) -> str:
    """Az i-edik fejezet fotókártyájának gyökere (kép, keret, árnyék, forrássor)."""
    return f"Photo{i}"


def photo_credit(i: int) -> str:
    """A fotó forrássora: rögzített helyen (jobbra igazítva a kép szélén), nem mozog a
    kártyával, így sosem lóg ki a képből, amíg a fotó látszik."""
    return f"PhotoCredit{i}Text"


PHOTO_TODAY = "A HELYSZÍN MA"  # címke a forrássor fölött a mai fotóknál; régi képnél
# a `photo.label` (pl. „1930 KÖRÜL”, 6. kör: a tulajdonos régebbi képeket is kér)


def closing_hidden(lay: "Layout", eras: int, captions: int, labels: int) -> list[str]:
    """Szfv k16 (#547): a saját záró visszatekerés kockáin rejtett objektumok – a HUD (évszám,
    korszak, zászló, lakosság, sávok, alátétek, aláhúzás), a középső cím és évszám, a műemléksáv,
    a fotókártyák és a helyszínfeliratok. Mindegyiket a runtime update a többi kockán a saját
    állapota szerint újra beállítja (a felhős gépek tetszőleges sorrendben renderelnek); a
    fejezetcím szövege és sávja nem rejtődik, hanem üres és átlátszó (closing_blank)."""
    names = [PROLOGUE_TITLE, PROLOGUE_YEAR, PROLOGUE_TAGLINE, YEAR, ERA, POPULATION, HUD_BAND,
             *hud_plates(lay), YEAR_RULE, TITLE, POPULATION_ICON, BANNER_BAND, BANNER_RULES]
    names += [flag(i) for i in range(eras)]
    names += [n for i in range(captions) for n in (photo(i), photo_credit(i))]
    names += [n for i in range(labels) for n in label_objects(i)]
    return names


def closing_blank() -> tuple[list[str], list[str]]:
    """(üresre írt szövegek, nullára állított anyagok) a saját záró visszatekerés kockáin (a
    fejezetcím, az alcím, a műemléksáv szövege; a fejezetcím anyagai és sávja)."""
    return [CAPTION, SUBTITLE, BANNER], [*CAPTION_MATERIALS, CAPTION_BAND]


def photo_today(i: int) -> str:
    """Az „A HELYSZÍN MA” címke (a forrássor gyereke: vele rejtődik és úszik be)."""
    return f"PhotoToday{i}Text"



PHOTO_CREDIT_POS = (0.49, -0.135)  # a forrássor jobb széle (1 m-es távolságra értve)


def photo_materials(i: int) -> tuple[str, str, str, str, str]:
    """Kép, fehér keret, árnyék, forrássor szövege és körvonala (a runtime áttűnteti)."""
    return (f"PhotoImg{i}", f"PhotoFrame{i}", f"PhotoShadow{i}", f"PhotoCredit{i}",
            f"PhotoCreditOutline{i}")


PHOTO_SHADOW_ALPHA = 0.35
PHOTO_MODE_KEY = "citylapse_photo_mode"  # a kártya-gyökér tulajdonsága: "card" vagy "match"
FRAME_HALF = (0.514, 0.289)  # az Overlay-kamera képének fél szélessége/magassága 1 m-en


def effect(i: int) -> str:
    return f"Effect{i}"


# --- Elrendezés: vízszintes (YouTube, 16:9) és függőleges (TikTok, 9:16) ------------------
# A koordináták 1 m-es távolságra értendők (az Overlay-kamera 35 mm-es, sensor_fit=AUTO: a
# hosszabb oldal fél kiterjedése 0,514, a rövidebbé 0,289).
LAYOUT_PROP = "citylapse_layout"  # a jelenetek tulajdonsága: az elrendezés neve


class Layout:
    """A HUD, a fejezetcím, a kiemelés-sáv, a fotók és a helyszínfeliratok helye és mérete
    egy képformátumra. (Egyszerű osztály: a .blend-be ágyazva is betölthető.)"""

    def __init__(self, **kw):
        self.__dict__.update(kw)


LAYOUTS = {
    # CityEons-szerű alsó blokk (kritika, vágás/ütem-kutatás): bal lent nagy évszám, fölötte
    # a korszak, fölöttük a fejezetcím és az alcím (balra igazítva), jobb lent a lakosság;
    # mögöttük állandó sötét sáv (a tulajdonos: hátlap nélkül egybefolyt a képpel)
    "horizontal": Layout(
        resolution=(1920, 1080), frame_half=(0.514, 0.289),
        # Szfv k12 (#523, kritika-szekesfehervar-k11 HUD 3.: a korszak 1080p-n kb. 14 px, az évszám
        # 20%-a): 0,020 → 0,030 (≥ 20 px, az évszám ≥ 30%-a)
        title=((-0.47, 0.255), 0.018), era=((-0.47, -0.178), 0.030),
        year=((-0.47, -0.232), 0.070), population=((0.47, -0.240), 0.030),
        banner=((0.0, 0.255), 0.015), banner_band=(0.255, 0.026), rule=(0.20, 0.268, 0.242),
        # 5. kör (a tulajdonos): a „mi történik” felirat fent középen, ahová a szem néz –
        # lent bal oldalt csak az évszám és az éra, jobbra a lakosság
        # konkurencia-k10 P1-2: a nagybetű a képmagasság 2,4%-a volt (a referencia 3,7%), telefonon
        # olvashatatlan – 0,036 → 0,052 (≈ 3,5%), a helyszínfelirat 0,019 → 0,024 (0,026-nál az
        # 1146-os címke nem fért ki)
        # Szfv k12 (#522, kritika-szekesfehervar-k11 HUD 1.: az alcím 1080p-n kb. 18 px, a cím
        # 35%-a, a PANELVÁROS alatt olvashatatlan): 0,022 → 0,030 (a cím 58%-a), lejjebb, és a
        # címsáv lejjebb ér (0,200 / 0,095 → 0,200 / 0,094: alja 0,153, a nyitócím fölött)
        caption=((0.0, 0.212), 0.052), subtitle=((0.0, 0.174), 0.030),
        aligns={"caption": "CENTER", "subtitle": "CENTER", "year": "LEFT"},
        # Szfv k12 (#526b, kritika k11 HUD 5.: a helynévcímke 1080p-n kb. 14 px): 0,024 → 0,035
        caption_band=(0.200, 0.094), label_size=0.035, hud_band=(-0.215, 0.17),
        hud_plates={ERA_PLATE: (-0.31, -0.180, 0.48, 0.060),
                    POPULATION_PLATE: (0.43, -0.241, 0.28, 0.064)},
        # helyszínfeliratok: vízszintes határ, felső (a fejezetcím alatt) és alsó határ
        safe=(0.514 * 0.95, 0.140, -0.19),  # kritika-k5 P1-3
        # a fotókártya jobbra középen úszik be az esemény után (a kép közepe a témáé)
        photo_anchor=(0.32, -0.02), photo_height=0.20, credit=(0.49, -0.165),
        # 12. kör (kritika-k11 P2-5, issue #14): a tábor fölött; 13. kör (issue #31): a fejezetcím-
        # sáv alatt (0,165-nél a „RÓMAI TÁBOR ÉPÜL”-re úszott)
        prologue_title=((0.0, 0.105), 0.060), prologue_year=((0.0, 0.050), 0.035),
        # a horogsornak (TikTok-k2 #266) itt nincs helye: a konfig hibának veszi (review F6)
        prologue_tagline=None,
        # a sávok lágy szélűek (overlay._soften): nincs mérhető felső és alsó margó; a hosszú
        # film alcímei a konfig `timeline.subtitles`-ától függnek
        soft_bands=True, subtitles=True),
    # TikTok: a fontos elemek x 120–960, y 240–1260 px között, y 840 px alatt x 900 px-ig
    # (docs/tiktok-youtube-valtozatok.md 2.; plan_check.TIKTOK_UI); fent a HUD, alatta a
    # fejezetcím sávja, a helyszínfeliratok y 700–1260 px között
    "vertical": Layout(
        resolution=(1080, 1920), frame_half=(0.289, 0.514),
        # fent bal: a korszak (a filmben rejtett városnév helyén), fent jobb: lakosság; középen
        # nagyban az évszám
        # TikTok-k1 (2026-11-03): a lakosság számjegyei 0,372-n y 209 px-ig értek (a felső 240 px
        # a fülek alatt van), a bal és a jobb szél 0,225-ön 0,4 px-re kilógott – 0,355 és ±0,222
        title=((-0.222, 0.355), 0.017), population=((0.222, 0.355), 0.030),
        # 7. kör: az évszám a TikTok felső sávja alatt
        # TikTok-k2 (#275, kritika-tiktok-k1 P3-4, ⚑ a kritikus javaslata): a korszakcímke
        # 1,5-szörös (0,0175 → 0,02625; 1080p-n kb. 18 → 27 px-es nagybetű)
        # TikTok-k5 (#304, a tulajdonos: „a felső szürke sávban balra lent van a kor, az lehetne
        # balra fent (ugyanabban a magasságban, mint a lélekszám) és akkor jobban férnénk”): a
        # korszak a lakosság magasságában bal fent (0,238 → 0,355; a városnév a filmben rejtett,
        # runtime); a HUD-sáv alja az évszám alá kerül (0,218 → 0,245), a fejezetcím, az alcím és
        # a címsáv ugyanannyival (0,027, 1080p-n kb. 50 px) feljebb – a kép közepe szabadabb
        year=((0.0, 0.298), 0.085), era=((-0.222, 0.355), 0.02625),
        aligns={"year": "CENTER"},
        # TikTok-k3 (#293, kritika-tiktok-k2 P3-6): az alcím 0,026 → 0,032 (a kisbetű 1080p-n kb.
        # 18 → 22 px; plan_check.min_vertical_size), a sáv aljához közelebb
        caption=((0.0, 0.217), 0.040), subtitle=((0.0, 0.177), 0.032),
        # TikTok-k2 (#277, P3-6): a címsáv teteje a HUD-sáv alja (k5: 0,245), nincs köztük rés
        # TikTok-k7 (#320, a tulajdonos: „nem kell title és subtitle, elég a title […] a fekete
        # csík úgy legyen méretezve, h a benne lévő szövegek súlya rendben legyen (most pl. az
        # alján kisebb a hely, mint a tetején)”): alcím nélkül (`subtitles` False) a címsáv alja
        # a cím nagybetűi alatt annyira, amennyire a sáv teteje a korszak és a lakosság fölött
        # (text_rows; plan_check „a címsáv kiegyensúlyozott”): 0,205 / 0,080 → 0,2125 / 0,065,
        # felül és alul 0,021 (1080p-n kb. 39 px); a k6-ban az alcím szára a sáv alá ért.
        # TikTok-k7 review (Google G3): a korszak ékezetes nagybetűje (RÓMAI, TÖRÖK) a
        # nagybetűnél 0,2 betűmérettel magasabb, a felső hely valójában 0,0167 volt (alul 0,021,
        # 21% eltérés) – a címsáv alja 0,18 → 0,18435 (a teteje marad 0,245, a HUD-sáv alja),
        # felül és alul 0,0167 (1080p-n kb. 31 px)
        caption_band=(0.214675, 0.06065), hud_band=(0.315, 0.140),
        soft_bands=False, subtitles=False,
        banner=((0.0, 0.110), 0.014), banner_band=(0.110, 0.020), rule=(0.15, 0.120, 0.100),
        # TikTok-k1: a címkék sávja (y 726–1260 px) nagyrészt y 840 px alatt van, ott a jobb
        # oldali gombsor miatt x 900 px a határ – szimmetrikusan x 180–900 px (0,1926)
        # Review #9 (szándékosan szimmetrikus): a `safe[0]` egyetlen ±x-határ, amelyet a
        # labels.LabelSafety és a Blender runtime (címkeelhelyezés) is így olvas; aszimmetrikus
        # zónához mindkettőt módosítani kellene, és a runtime Blender nélkül nem ellenőrizhető. A
        # bal oldalon így 60 px-et (x 120–180) a címkék nem használnak. Az érték forrása a
        # plan_check.TIKTOK_UI["right_low"] (a gombsor, x 900 px); a teszt összeveti
        label_size=0.026, safe=(0.1926, 0.125, -0.1606),
        # k6 P3-29: a kártya lejjebb, hogy a vonat látsszon; a forrássor alatta
        # 7. kör (tools/plan_check.py): a TikTok alsó leírás-sávja (y > 1260 px) fölött
        # TikTok-k1: a forrássor jobb széle 0,20-on x 914 px-nél, y 840 px alatt – 0,19 (895 px)
        photo_anchor=(0.0, -0.01), photo_height=0.17, credit=(0.19, -0.145),
        prologue_title=((0.0, 0.060), 0.062), prologue_year=((0.0, 0.010), 0.042),
        prologue_tagline=((0.0, 0.112), 0.034)),
}


# A feliratbetű (Barlow Condensed, assets/fonts) függőleges metrikája a betűméret arányában
# (hhea: ascender 1000, descender −200 egység – a FONT_DESCENT ennek abszolút értéke, 0,2 –,
# OS/2 capHeight 700, unitsPerEm 1000; a Regular, a Light és a Medium is). A Blender középre
# igazított szövege (align_y="CENTER") a [descender, ascender] doboz közepén áll, így a talpvonal
# a horgony alatt (FONT_ASCENT − FONT_DESCENT) / 2 = 0,4 betűméretnyire van (TikTok-k7, #320). A
# sor teteje a legmagasabb karaktere (TikTok-k7 review, Google G3): a számjegyek legfeljebb
# FONT_DIGIT_H, az ékezetes nagybetűk (Á, É, Í, Ó, Ö, Ő, Ú, Ü, Ű) legfeljebb FONT_ACCENT_H
# (a glifák yMax-a 891–908 egység); a tests/test_tiktok_k7.py a TTF-ből olvasva veti össze
# (citylapse.ttf)
FONT_ASCENT, FONT_DESCENT, FONT_CAP_H = 1.0, 0.2, 0.7
FONT_DIGIT_H, FONT_ACCENT_H = 0.711, 0.908
ACCENTED_CAPS = "ÁÉÍÓÖŐÚÜŰ"


def ink_top(text: str | None) -> float:
    """A sor tintájának teteje a talpvonal fölött, betűméretben: a legmagasabb karaktere szerint
    (ékezetes nagybetű, számjegy, egyéb nagybetű); szöveg nélkül a legrosszabb eset, az ékezetes
    nagybetű."""
    if text is None:
        return FONT_ACCENT_H
    if any(c in ACCENTED_CAPS for c in text):
        return FONT_ACCENT_H
    return FONT_DIGIT_H if any(c.isdigit() for c in text) else FONT_CAP_H


def text_rows(y: float, size: float, *, descenders: bool = False,
              text: str | None = "H") -> tuple[float, float]:
    """Egy középre igazított szövegsor tintájának alja és teteje az 1 m-es síkon: a talpvonaltól
    a `text` legmagasabb karakteréig (ink_top; None: ékezetes nagybetű, a legrosszabb eset);
    `descenders`: kisbetűs szöveg, a szárak FONT_DESCENT-nyire a talpvonal alá érnek."""
    base = y - size * (FONT_ASCENT - FONT_DESCENT) / 2
    return base - (size * FONT_DESCENT if descenders else 0.0), base + size * ink_top(text)


FLAG_W, FLAG_H = 0.034, 0.022  # a korszakzászló mérete 1 m-es távolságra értve
FLAG_GAP = 0.008  # a zászló és a korszakszöveg közti rés (k22: az overlay és a plan_check közös)
FLAG_EDGE = 0.06  # a zászló sötét kerete a magasság arányában (overlay.build_flags)


TOP_ROW = ("era", "population")  # a felső HUD-sor (a korszak a zászlóval, és a lakosság)

# A látható tinta (TikTok-k7 3. review, FR3-1): ami a kész képen tintának számít – a check_render
# ugyanezzel a küszöbbel keresi (tools/check_render.INK_LEVEL). A zászlóból csak a világos sávok;
# a sötét keret és a sötét sávok (Habsburg fekete, vörös) a sötét sávon nem látszanak tintának.
# 3. review (CR3-3): a küszöb a sávon át látszó legvilágosabb háttér (255 · (1 − alfa) ≈ 173)
# fölött van – eddig 150 volt, és a fehér háttérfolt a sávban szöveg nélkül is tintának számított
INK_MARGIN = 10  # ennyivel világosabb a tinta a sávon átlátszó legvilágosabb háttérnél
INK_LEVEL = int(255 * (1 - min(CAPTION_BAND_ALPHA, HUD_BAND_ALPHA))) + 1 + INK_MARGIN  # 0–255
# fényesség (BT.601 luma), ettől látható tinta a képpont (169; a 0,38-es HUD-sávon át)


def is_ink(rgb: tuple[float, float, float]) -> bool:
    """Az (egységnyi) szín látható tinta-e a sötét sávon: fényessége legalább INK_LEVEL."""
    r, g, b = rgb
    return 255 * (0.299 * r + 0.587 * g + 0.114 * b) >= INK_LEVEL


def flag_ink_rows(flag: "list[list[str]] | None", centre_y: float) -> list[tuple[float, float]]:
    """A `centre_y` magasságban (függőlegesen középre) álló zászló világos sávjai (alja, teteje)
    az 1 m-es síkon (flags.flag_rects, is_ink); a keret és a sötét sáv nem tinta."""
    from .flags import flag_rects

    if not flag:
        return []
    bottom = centre_y - FLAG_H / 2
    return sorted({(bottom + y0 * FLAG_H, bottom + y1 * FLAG_H)
                   for _x0, y0, _x1, y1, rgb in flag_rects(flag) if is_ink(rgb)})


def flag_extent(centre_y: float) -> tuple[float, float]:
    """A zászló a sötét keretével (FLAG_EDGE) együtt: alja és teteje az 1 m-es síkon."""
    half = FLAG_H * (0.5 + FLAG_EDGE)
    return centre_y - half, centre_y + half


def top_row_inks(lay: Layout, era_text: str | None, *, flag: "list[list[str]] | None" = None,
                 population: bool = True) -> list[tuple[float, float]]:
    """A felső HUD-sor elemeinek LÁTHATÓ tintája (alja, teteje) eltolás nélkül, az 1 m-es síkon:
    a korszak szövege (ink_top), a zászló világos sávjai (flag_ink_rows; 3. review, FR3-1: a
    sötét keret nem tinta) és a lakosság számjegyei (a sorban álló elemek, TOP_ROW, a korszak
    magasságában; `population` False: nem látszik)."""
    (_, ey), size = lay.era
    out = [text_rows(ey, size, text=era_text), *flag_ink_rows(flag, ey)]
    (_, py), psize = lay.population
    if population and population_in_top_row(lay):
        out.append(text_rows(py, psize, text="0"))
    return out


def population_in_top_row(lay: Layout) -> bool:
    """A lakosság (és az ikonja) a korszak sorában áll-e – csak akkor mozdul vele, és csak akkor
    számít a sor tintájába (3. review, FR3-6: a mérés és a runtime egy szabálya)."""
    return abs(lay.population[0][1] - lay.era[0][1]) < 1e-9


def top_row_positions(lay: Layout, lift: float) -> dict[str, float]:
    """A felső HUD-sor elemeinek helye (y az 1 m-es síkon) a `lift` eltolással: a korszak, a
    zászló közepe ("flag"), és ha a sorban áll (population_in_top_row), a lakosság és az ikonja
    (az ikon origója, icon_y); a runtime ezt írja (_lift_top_row)."""
    (_, ey), _ = lay.era
    (_, py), _ = lay.population
    pop = lift if population_in_top_row(lay) else 0.0
    return {ERA: ey + lift, "flag": ey + lift, POPULATION: py + pop,
            POPULATION_ICON: icon_y(lay) + pop}


def top_row_lift(lay: Layout, era_text: str | None, *, flag: "list[list[str]] | None" = None,
                 population: bool = True) -> float:
    """A felső HUD-sor (korszak, zászló, lakosság, ember-ikon) együttes függőleges eltolása, hogy
    a sor LÁTHATÓ tintájának teteje (top_row_inks) mindig ugyanott álljon, ahol ékezetes
    korszaknévvel (TikTok-k7 2. review, Codex CR2-1, Google GR2-1: a HABSBURG-KOR és a
    SZOCIALIZMUS kártyáján a sáv felső margója 19%-kal nagyobb volt az alsónál; 3. review, FR3-1:
    a zászló sötét kerete nem tinta). A sor elemei egymáshoz képest nem mozdulnak; a korszak
    cseréjekor a sor legfeljebb FONT_ACCENT_H − FONT_CAP_H betűméretnyit ugrik, a szöveg cseréjével
    egy kockán. A lágy szélű (vízszintes) elrendezésben nincs mérhető margó: 0."""
    if lay.soft_bands:
        return 0.0
    def top(text: str | None, f) -> float:
        return max(t for _, t in top_row_inks(lay, text, flag=f, population=population))
    return top(None, None) - top(era_text, flag)


def era_text_x(lay: Layout, flagged: bool) -> float:
    """A korszakszöveg bal széle: zászlós filmben a zászló és a rés után."""
    (ex, _), _ = lay.era
    return ex + (FLAG_W + FLAG_GAP if flagged else 0.0)


def layout(name: str | None) -> Layout:
    return LAYOUTS[name or "horizontal"]


def px_to_plane(lay: Layout, x_px: float, y_px: float) -> tuple[float, float]:
    """Képpont (a kimeneti kép bal felső sarka 0, 0; y lefelé) → az 1 m-es feliratsík
    koordinátája (a kép közepe 0, 0; y felfelé) az elrendezés felbontásából és fél
    képméretéből (TikTok-k1 review #7: a 0,289/0,514/540/960 egy helyen)."""
    (w, h), (hw, hh) = lay.resolution, lay.frame_half
    return (x_px - w / 2) * 2 * hw / w, (h / 2 - y_px) * 2 * hh / h


def band_edges(band: tuple[float, float]) -> tuple[float, float]:
    """Egy sáv (`hud_band`, `caption_band`: középvonal, magasság a síkon) alsó és felső széle a
    síkon (review Fowler P3-2: a hud_band_rows és a plan_check.band_problems közös képlete)."""
    centre, height = band
    return centre - height / 2, centre + height / 2


def band_slide(band: tuple[float, float], open_: float, k: float) -> tuple[float, float]:
    """k28 (#331): a csúszó címsáv objektumának y-skálája és y-eltolása `open_` (0..1)
    kiterjedésnél, `k` távolságra levő síkon (OVERLAY_DIST): a sáv felső széle a helyén marad,
    az alja a tetőtől open_·magasság távolságra van. A runtime a CAPTION_BAND-ra alkalmazza."""
    top = band_edges(band)[1]
    return open_, top * k * (1.0 - open_)


BAND_MIN_OPEN = 1e-3  # a zárt csúszó sáv skálája (0-ra skálázott objektum helyett)


def caption_band_state(band: tuple[float, float], open_: float, w: float,
                       k: float = OVERLAY_DIST) -> tuple[float, float, float]:
    """k28 review (Fowler/Google P2-3): a csúszó címsáv runtime-állapota – (átlátszóság, y-skála,
    y-eltolás) – `open_` kiterjedésnél (Timeline.caption_band_at_frame) és `w` középsőcím-súlynál
    (a középső cím alatt nincs fejezetcím, a sáv sem). A runtime csak alkalmazza."""
    shown = open_ * (1.0 - w)
    scale, shift = band_slide(band, max(shown, BAND_MIN_OPEN), k)
    return (CAPTION_BAND_ALPHA if shown > 0 else 0.0), scale, shift


STRIP_TOL = 1e-6  # ennyin belül összeérő sávok egy sötét csíkot adnak


def dark_strips(lay: Layout) -> list[tuple[float, float]]:
    """A kemény szélű elrendezés összeérő sötét csíkjai (a HUD- és a címsáv egy csík, ha
    összeérnek): (alsó, felső) szél a síkon. A plan_check.strip_margins és a
    tools/check_render.py sávmérése közös forrása (2. review, CR2-2); lágy szélű sávnál üres."""
    if lay.soft_bands:
        return []
    out: list[tuple[float, float]] = []
    for lo, hi in sorted([band_edges(lay.hud_band), band_edges(lay.caption_band)]):
        if out and lo <= out[-1][1] + STRIP_TOL:
            out[-1] = (out[-1][0], max(hi, out[-1][1]))
        else:
            out.append((lo, hi))
    return out


def plane_row(lay: Layout, y: float) -> float:
    """A sík `y` magassága a kész kép sorában, a képmagasság arányában, fentről, a képre metszve."""
    half = lay.frame_half[1]
    return min(max((half - y) / (2 * half), 0.0), 1.0)


def strip_rows(lay: Layout) -> list[tuple[float, float]]:
    """A sötét csíkok (dark_strips) sorai a kész képen: (teteje, alja) a képmagasság arányában."""
    return [(plane_row(lay, hi), plane_row(lay, lo)) for lo, hi in dark_strips(lay)]


def hud_band_rows(lay: Layout) -> tuple[float, float]:
    """A HUD-sáv sorai a kész képen: (teteje, alja) a képmagasság arányában, fentről, a képre
    metszve (TikTok-k6 #317: a check_render villanásmérése ezt hagyja ki, mert az évszám váltása
    egy kockán a teljes kép YDIF-jét adta)."""
    lo, hi = band_edges(lay.hud_band)
    return plane_row(lay, hi), plane_row(lay, lo)


def icon_x(text: str, lay: Layout) -> float:
    """A lakosság-ikon x-e az elrendezésben (a szám jobbra igazított, a betűmérettel arányos
    szélességű)."""
    (right, _), size = lay.population
    k = size / 0.026  # POP_DIGIT_W stb. a vízszintes 0,026-os betűmérethez mért
    width = sum((POP_SPACE_W if ch == " " else POP_DIGIT_W) * k for ch in text)
    return right - width - POP_ICON_GAP * k


def icon_y(lay: Layout) -> float:
    """A lakosság-ikon origójának y-a: a közepe a számjegyek közepével egy magasságban."""
    (_, py), size = lay.population
    return py + size * POP_DIGIT_MID - ICON_MID_Y


SUN_ROT_Z_DEG = -40.0  # a nap (Blender-lámpa) Z-forgatása: a fény északkelet felé (40°) halad, a
# nap tehát délnyugat felől (220°) süt – a blender/scenekit/camera.py és az ellenfény-ellenőrzés


def sun_bearing_deg() -> float:
    """Az égtáj (fok, észak = 0, kelet = 90), ahonnan a nap süt."""
    return (180.0 - SUN_ROT_Z_DEG) % 360.0


# egy kiemelőszín, egy jelentéssel: „ez a téma most” (issue #17, konkurencia-k11: a NYC-videóban
# a sárga mindig ezt jelenti) – a kiemelt út, a HÉV-hálózat és a fókuszgyűrű (a front vörös
# nyila más jelentés: a támadó)
HIGHLIGHT_RGB = (1.0, 0.72, 0.16)

# légköri pára (blender/scenekit/common.add_haze): a kamerától távolodva a felület az ég színébe
# (a világ alsó színe, SKY_RGB) olvad – kritika-k7 P2-9: 4 km-től a nagytotálban a város fakó
# volt; 8. kör: a nagytotál 8 km-ről, a pára utána kezd; 11. kör (a tulajdonos: elszürkülés a
# nagytotálba távolodáskor): a zárás 10–11,5 km-ről néz, a pára 12,5 km-től (plan_check:
# párás képközép); a terep szélét az EDGE_FADE_M sáv takarja
HAZE_START_M, HAZE_END_M, HAZE_MAX = 12500.0, 19000.0, 0.6
# a terep szélétől befelé ennyi méteren a pára teljesre nő: a terep széle nem látszik (konkurencia-
# k10: a hook első kockáján és a zárásban kb. 20 s-ig szürke háromszög a jobb felső sarokban)
EDGE_FADE_M = 1500.0


def _smooth(t: float) -> float:  # = interp.smoothstep (a contract csak stdlib-et használhat)
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


CLIP_END_M = 20000.0  # a kamera látótávolsága 1-es párán (blender/scenekit/camera.py ebből)


def clip_end(camera: dict | None) -> float:
    """A kamera látótávolsága (m): CLIP_END_M × `haze_scale` (Sydney: 100 km)."""
    return CLIP_END_M * haze_scale(camera)


def haze_scale(camera: dict | None) -> float:
    """A pára és a látóhatár léptéke (`camera.haze_scale`, alapból 1): Sydney k2 (#350) – a
    70 km-es nagyváros nagytotálja 30–40 km-ről néz, a kisvárosra hangolt 12,5 km-es pára ott
    a kép felét fehérre fátyolozta (plan_check: pára-fátyol)."""
    return float((camera or {}).get("haze_scale", 1.0))


# Sydney k3 P1-4 (bugs/2026-11-09-arnyektar-villogas.md): az EEVEE árnyéktára (2048 MB = 8192 lap,
# a legnagyobb választható) a párás nagyvárosban betelt – a k3 vágásos próbaklipjén (960×540,
# felbontás 0,5) egy gép 13 113 és 8527 lapot kért. A kért lapok száma a képpontszám és az
# árnyékfelbontás négyzetének szorzatával arányos (a lap a képpont méretéhez igazodik), ezért a
# felbontás a kép méretével fordítottan skálázódik: 960×540-en SHADOW_RES_REF (0,35² / 0,5² ≈ 0,49 →
# kb. 6400 lap a 13 113 helyett), 1920×1080-on a fele – így a teljes render sem kér négyszer annyi
# lapot, mint a próba (0,5-tel ott kb. 52 000 lett volna). Csak `haze_scale` > 1 mellett.
SHADOW_RES_REF, SHADOW_RES_REF_PX = 0.35, 960 * 540
DEFAULT_DOF_FSTOP = 0.02  # a kamera f-száma `camera.dof_fstop` nélkül (blender/scenekit/common.py)
SHADOW_RES_MIN = 0.1


def shadow_resolution_scale(width: int, height: int, percent: int) -> float:
    """Az EEVEE `shadow_resolution_scale`-je a párás nagyvárosban a renderelt kép méretéhez
    (`width`×`height` a `percent`%-ában): SHADOW_RES_REF a 960×540-es képen, a képpontszám
    négyzetgyökével fordítottan, SHADOW_RES_MIN és 1 közé szorítva."""
    pixels = max(1.0, width * height * (percent / 100) ** 2)
    return min(1.0, max(SHADOW_RES_MIN, SHADOW_RES_REF * (SHADOW_RES_REF_PX / pixels) ** 0.5))


def haze_factor(view_dist: float, edge_dist: float, scale: float = 1.0) -> float:
    """A pára aránya (0: tiszta felület, 1: az ég színe) a kamerától mért távolságból és a terep
    szélétől mért távolságból – a Blender-anyag (add_haze) ugyanezt számolja. A `scale` a
    `haze_scale`: a pára kezdete és vége ennyiszerese."""
    lo, hi = HAZE_START_M * scale, HAZE_END_M * scale
    view = HAZE_MAX * _smooth((view_dist - lo) / (hi - lo))
    edge = _smooth(1.0 - edge_dist / EDGE_FADE_M)
    return max(view, edge)
