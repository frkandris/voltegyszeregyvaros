"""A kiadás ellenőrzései (#447): kiadási adatok és leírás, hivatkozások, modellek forrása,
fotófelbontás, évszám sebessége, tempó, a videó eleje (horog, mai év) és a
körbefutás varrata.
"""

import json
import math
import re
from pathlib import Path
from typing import NamedTuple

from ..blender_contract import layout
from ..camera import apparent_change
from ..camera_plan import END_SETTLE_S, travel_spans
from ..config import EMPTY_MAX_S, PLAN_CHECK_LIMITS, pc_limit, pc_value
from .accepted import Accepted
from .core import HOOK_S, Plan, _clock, _intro, _photo_size, video_frame_order

# --- az idővonal ---
MAX_EMPTY_S = EMPTY_MAX_S  # (config.py; a változat `plan_check.empty_max_s`-e lazíthat, #555)


# --- idővonal ---

def check_pacing(plan: Plan, *, max_film_s: float | None = None,
                 cfg: dict | None = None) -> list[str]:
    """Nincs MAX_EMPTY_S-nél hosszabb szakasz esemény nélkül – esemény a látható fejezetcím, a
    megálló rejtett nagytotál (k17, #111) és az évhez kötött címke (9. kör: a templomok
    megállás nélkül, címkével nőnek ki) –, a film
    végén sem (kritika-k9 P2-5: az utolsó cím után 26 s telt el a zárásig); a film nem
    hosszabb `max_film_s`-nél (a nyitás és az epilógus nélkül). Szfv k16 (#556): a fejezethez
    kötött címke rejtett megállón (a templomtúra) is esemény – a címke ott a megálló ablakában
    áll (`timeline.labels_focus_only`); a határ a `plan_check.empty_max_s` (#555).
    A `limits_accepted.pacing` kivétel csak akkor hat, ha a szünet mindkét vége (a filmvégi
    ágon is) a kivétel év-szakaszába esik (k16 P2); a már nem szükséges
    kivétel hiba, a film teljes hosszát nem lazítja."""
    tl, out = plan.timeline, []
    max_empty = pc_limit(cfg, "empty_max_s")
    acc = Accepted(cfg, "pacing")
    # k17 (#111, a tulajdonos: „nekem oké, ha időnként picit lassul az idő és kijövünk egy olyan
    # nézetbe, ahol látszik az éppen aktuális egész város”): a megálló (hold_until) rejtett
    # nagytotál is ütem
    events = [tl.caption_window(c) for c in tl.captions if c.show]
    # a megálló valódi ideje: az évétől a kitartás végéig (Fowler k17 #10)
    events += [(tl.frame_at(s["year"]), tl.frame_at(s["hold_until"])) for s in plan.shots
               if "hold_until" in s]
    events += [(tl.frame_at(lb.from_year), tl.frame_at(lb.to_year)) for lb in tl.labels
               if lb.chapters is None and lb.from_year is not None and lb.to_year is not None]
    labelled = {y for lb in tl.labels for y in lb.chapters or ()}
    events += [tl.caption_window(c) for c in tl.captions if not c.show and c.year in labelled]
    events.sort()
    end = 0.0
    for a, b in events:
        if end and a > end:
            gap = (a - end) / tl.fps
            limit = acc.limit((tl.year_at(end), tl.year_at(a)), max_empty, gap)
            if gap > limit:
                out.append(f"{_clock(plan, end)}–{_clock(plan, a)}: {gap:.1f} s "
                           f"fejezet nélkül (legfeljebb {limit:g})")
        end = max(end, b)
    # a záró kihúzás a nagytotálba maga a zárás (9. kör, a tulajdonos: a gát után induljon,
    # és ne legyen rohanós): a film végét az indulásáig mérjük
    last = tl.frame_end
    if plan.meta["camera"].get("wide"):
        settle = tl.frame_end - END_SETTLE_S * tl.fps - 1
        # TikTok-k7 review (#324): a záró kihúzás a nagytotálon várhat (camera.max_wait_s) – az
        # út vége akkor a várakozás kezdete, a nagytotál érkezése a várakozás vége
        from ..camera_plan import max_wait_s
        wait = max_wait_s(plan.meta["camera"]) or (lambda _y: 0.0)
        closing = [d for y, d, a, _b in travel_spans(plan.meta["camera"], tl, plan.shots,
                                                    plan.grid)
                   if a + round(wait(y) * tl.fps) >= settle]
        last = closing[-1] if closing else tl.frame_end
    if events and last > end:
        gap = (last - end) / tl.fps
        limit = acc.limit((tl.year_at(end), tl.year_at(last)), max_empty, gap)
        if gap > limit:
            out.append(f"{_clock(plan, end)}–{_clock(plan, last)}: {gap:.1f} s "
                       f"fejezet nélkül a záró kihúzásig (legfeljebb {limit:g})")
    if max_film_s is not None and tl.duration_s > max_film_s:
        out.append(f"a film {tl.duration_s:.1f} s (legfeljebb {max_film_s})")
    return out + acc.stale()


def check_references(plan: Plan, cfg: dict) -> list[str]:
    """Nincs árva hivatkozás: a címkék fejezetei, a hangok évei és effektjei, az évenkénti
    kameraigazítás, a kamera lassítása és várakozása és a műemlékek fejezetei létező fejezetre
    mutatnak (7. kör: a FERENCZY
    KÁROLY címke egy törölt fejezethez tartozott, és soha nem jelent volna meg)."""
    tl, out = plan.timeline, []
    years = {c.year for c in tl.captions}
    effects = {(e.kind, e.year) for e in tl.effects}
    nets = {n["year"] for n in plan.data.get("networks", [])}
    for lb in tl.labels:
        for y in lb.chapters or ():
            if y not in years:
                out.append(f"címke {lb.text}: nincs {y}-es fejezet")
    for s in cfg.get("audio", {}).get("sfx", []):
        y = s.get("year")
        if "effect" in s and (s["effect"], y) not in effects:
            out.append(f"hang {s['file']}: nincs {s['effect']} effekt {y}-ben")
        elif s.get("at") == "arrival" and y not in nets:
            out.append(f"hang {s['file']}: nincs {y}-es hálózat (szerelvény)")
        elif "effect" not in s and y not in years:
            out.append(f"hang {s['file']}: nincs {y}-es fejezet")
    for y in cfg.get("shot_adjust", {}).get("by_year", {}):
        if not y.startswith("_") and int(y) not in years:
            out.append(f"shot_adjust.by_year {y}: nincs ilyen fejezet")
    for lm in cfg.get("landmarks", []):
        if (ch := lm.get("chapter")) is not None and ch not in years:
            out.append(f"műemlék {lm.get('_name', lm['osm_id'])}: nincs {ch}-es fejezet")
    for key in ("slow", "max_wait_s"):  # 2. review (Fowler FR2-4): a fejezetévhez kötött kamera
        table = cfg.get("camera", {}).get(key)
        for y in table if isinstance(table, dict) else ():
            if not str(y).startswith("_") and float(y) not in years:
                out.append(f"camera.{key} {y}: nincs ilyen fejezet (a rejtett is fejezet)")
    return out


PHOTO_PX_MARGIN = 1.1  # a fotó legalább ennyiszer annyi pixel, mint a kártya a képen


def check_photo_resolution(plan: Plan) -> list[str]:
    """A fotó nem elmosódott a végleges (100%-os) képen: a pixelmagassága legalább a kártyáé
    (a formátum saját felbontásából – a TikTok-kép 1920 px magas, nem 1080)."""
    lay = layout(plan.meta.get("format"))
    _hw, hh = lay.frame_half
    need = lay.photo_height / (2 * hh) * lay.resolution[1] * PHOTO_PX_MARGIN
    out = []
    for cap in plan.timeline.captions:
        if not (cap.photo and cap.show):
            continue
        size = _photo_size(plan.scene_dir / cap.photo["file"])
        if size is None:
            out.append(f"{cap.year}: a fotó nem olvasható ({cap.photo['file']})")
        elif size[1] < need:
            out.append(f"{cap.year}: a fotó {size[1]} px magas, a kártya {need:.0f} px-t kér")
    return out


def check_model_credits(plan: Plan) -> list[str]:
    """Minden kész 3D modellnek (assets/models/*.glb) van forrássora (9. kör)."""
    models = Path(__file__).resolve().parents[2] / "assets" / "models"
    if not models.exists():
        return []
    credits = (models / "CREDITS.md").read_text() if (models / "CREDITS.md").exists() else ""
    return [f"{g.name}: nincs forrássora az assets/models/CREDITS.md-ben"
            for g in sorted(models.glob("*.glb")) if f"`{g.name}`" not in credits]


MAX_YEARS_PER_S = PLAN_CHECK_LIMITS["max_years_per_s"].default


def check_year_speed(plan: Plan, cfg: dict | None = None) -> list[str]:
    """A HUD évszáma a filmben monoton nő, és nem pörög olvashatatlanul gyorsan (legfeljebb
    `plan_check.max_years_per_s`, alapból MAX_YEARS_PER_S év/s; k28, #330). A lazított határ csak
    `plan_check.max_years_per_s_until` évéig érvényes, utána az alapérték (review P2-4)."""
    tl, out = plan.timeline, []
    relaxed, until = pc_limit(cfg, "max_years_per_s"), pc_value(cfg, "max_years_per_s_until")
    years = [tl.year_at(f) for f in range(tl.frame_start, tl.frame_end + 1)]
    back = [i for i, (a, b) in enumerate(zip(years, years[1:], strict=False)) if b < a - 1e-6]
    if back:
        out.append(f"{_clock(plan, tl.frame_start + back[0])}: az évszám visszafelé lép")
    fps = tl.fps
    for i in range(0, len(years) - fps, fps):
        speed = years[i + fps] - years[i]
        # a mérési másodperc VÉGE számít: a határon átnyúló másodperc már a szigorú határ alá esik
        limit = relaxed if until is None or years[i + fps] <= until else MAX_YEARS_PER_S
        if speed > limit:
            out.append(f"{_clock(plan, tl.frame_start + i)}: az évszám {speed:.0f} év/s-mal pörög "
                       f"(legfeljebb {limit:.0f})")
            break
    return out


MAX_TITLE_CHARS = 100  # YouTube
MIN_CHAPTERS = 3  # a YouTube legalább 3 fejezetet kér a fejezetjelöléshez


def check_release(plan: Plan, cfg: dict) -> list[str]:
    """Kiadási adatok: a YouTube-cím legfeljebb 100 karakter; a fejezetek 0:00-val indulnak,
    legalább 3 van és 10 s-ra vannak egymástól; minden fotó szerepel a forrássorban."""
    from ..youtube import MIN_CHAPTER_S, chapter_lines, has_youtube_chapters, video_title

    tl, out = plan.timeline, []
    title = video_title(cfg["title"], int(tl.keys[0][1]), int(tl.keys[-1][1]))
    if len(title) > MAX_TITLE_CHARS:
        out.append(f"a YouTube-cím {len(title)} karakter (legfeljebb {MAX_TITLE_CHARS})")
    if has_youtube_chapters(cfg):
        lines = chapter_lines(tl)

        def secs(line: str) -> float:
            m, s = line.split(" ", 1)[0].split(":")
            return int(m) * 60 + int(s)
        if not lines or not lines[0].startswith("0:00"):
            out.append("az első YouTube-fejezet nem 0:00")
        if len(lines) < MIN_CHAPTERS:
            out.append(f"csak {len(lines)} YouTube-fejezet (legalább {MIN_CHAPTERS})")
        for a, b in zip(lines, lines[1:], strict=False):
            if secs(b) - secs(a) < MIN_CHAPTER_S:
                out.append(f"YouTube-fejezetek túl közel: {a!r} és {b!r}")
    for cap in tl.captions:
        if cap.photo and cap.show and not cap.photo.get("credit"):
            out.append(f"{cap.year} fotó: nincs forrássor (credit)")
    # az évek száma („1926 ÉV”) sehol nem kerül ki (a tulajdonos, 2026-10-29: évszámnak látszik)
    cards = plan.scene_dir / "cards.json"
    if cards.exists():
        for name, lines in json.loads(cards.read_text()).items():
            for line in lines if isinstance(lines, list) else ():
                if re.search(r"\d\s*ÉV\b", str(line[0]), re.I):
                    out.append(f"{name}-kártya: évek száma a szövegben: {line[0]!r}")
    return out


def video_year_at(plan: Plan, seconds: float) -> float | None:
    """A HUD éve a kész videó `seconds`-edik másodpercében a nyitás alatt, vagy None, ha az már a
    film (review Fowler P2-2: a hook_years és a mérőeszköz közös képlete)."""
    tl, order = plan.timeline, _intro(plan).order
    k = round(seconds * tl.fps)
    return tl.year_at(order[k]) if 0 <= k < len(order) else None


def hook_years(plan: Plan, seconds: float = HOOK_S) -> float:
    """Ennyi évet teker vissza a videó a `seconds`-edik másodpercéig, a videó első kockájának
    évétől (review Google P3-4: a nyitás nem feltétlenül a film utolsó évén indul); 0, ha a videó
    nem visszatekeréssel indul."""
    tl, order = plan.timeline, _intro(plan).order
    if not order or not tl.prologue_frames:
        return 0.0
    first = video_year_at(plan, 0.0)
    now = video_year_at(plan, min(seconds, (len(order) - 1) / tl.fps))
    return first - now


def check_video_starts_today(plan: Plan) -> list[str]:
    """TikTok-k7 (#322, a tulajdonos: „szentendre 2013-tól indulunk az elején, az 2026 legyen”):
    ha a videó a visszatekeréssel (a prológussal) indul, az első kockáján a film utolsó éve áll –
    a visszatekerés onnan indul (Timeline.prologue_t: a prológus első kockája t = 0)."""
    tl = plan.timeline
    if not tl.prologue_frames or not _intro(plan).order:
        return []
    first, today = video_year_at(plan, 0.0), tl.keys[-1][1]
    if first is None or round(first) == round(today):
        return []
    return [f"a videó első kockáján {first:.0f} áll, nem a mai év ({today:.0f}); a "
            f"visszatekerés a film végéről induljon"]


class SeamState(NamedTuple):
    """Egy videókocka látható állapota a körbefutás varratához (loop_seam_state): a kamera
    (helye és célpontja), az évszám (a HUD és a középső cím szövege), a középső
    cím és a HUD átlátszósága, a fejezetcím, a korszak és a lakosság (ha a HUD látszik), a felhők
    órája és a látható címkék szövege (rendezve: két különböző, egyforma számú címke is eltérés;
    review Fowler P3-3) – ahogy a Blender runtime (blender/runtime.update) írja."""
    camera: tuple
    year: tuple[int, int]
    alphas: tuple[float, float, float]
    caption: tuple[str, float]
    hud: tuple[str, str]
    clouds: float
    labels: tuple[str, ...]


def loop_seam_state(plan: Plan, frame: int) -> SeamState:
    """A `frame` timeline-kocka látható állapota (SeamState; TikTok-k7, #323)."""
    from ..blender_contract import counter_alpha, hud_alpha, title_alpha
    from ..timeline import cloud_clock

    tl = plan.timeline
    k = plan.track.get(frame)
    cam = (tuple(k.location), tuple(k.target)) if k is not None else ()
    st, w = tl.hud_state(frame), tl.title_weight(frame)  # 4. review (FR4-3): a runtime állapota
    year = st.year_value
    shown = tl.caption_at_frame(frame)
    cap, alpha = shown if shown else (None, 0.0)
    hud = hud_alpha(w) > 0.0
    return SeamState(
        camera=cam, year=(int(year), round(year)),
        alphas=(round(title_alpha(w), 3), round(hud_alpha(w), 3),
                round(counter_alpha(frame, tl.frame_end, tl.title_only_opening, tl.fps), 3)),
        caption=(cap.title if cap and alpha * (1.0 - w) > 0 else "",
                 round(alpha * (1.0 - w), 3),
                 round(tl.caption_band_at_frame(frame) * (1.0 - w), 3)),  # k28 review P2-5
        hud=(st.era_text, st.population) if hud else ("", ""),
        clouds=round(cloud_clock(tl, frame), 2),
        labels=tuple(sorted(lb.text for lb in tl.visible_labels_at(frame))))


# a varrat két kamerája ennyire térhet el (a célponttávolsághoz mért látszó elmozdulás,
# camera.apparent_change): a TikTok 8,3 km-es nagytotálján 1,4 m (0,0002) – a képen nem látszik
SEAM_CAMERA_TOL = 1e-3


def seam_differences(a: SeamState, b: SeamState) -> list[str]:
    """A két állapot eltérő mezői (SeamState._fields): a kamera SEAM_CAMERA_TOL-on belül egyező."""
    out = []
    for name, x, y in zip(SeamState._fields, a, b, strict=True):
        if name == "camera" and x and y:
            r = max(math.dist(*x), 1.0)  # a célpont elmozdulása (fordulás) is a távolsághoz
            same = max(apparent_change(x[0], x[1], y[0], y[1]),
                       math.dist(x[1], y[1]) / r) <= SEAM_CAMERA_TOL
        else:
            same = x == y
        if not same:
            out.append(name)
    return out


SEAM_FIELDS = {"camera": "a kamera", "year": "az évszám", "alphas": "a középső cím / HUD",
               "caption": "a fejezetcím", "hud": "a HUD szövege", "clouds": "a felhők",
               "labels": "a címkék"}


def check_loop_seam(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k7 (#323, a tulajdonos: „figyelj, h a videó első és az utolsó kocka ugyanaz legyen,
    mert loopol a tiktok”): a körbefutó videó (`audio.loop`) első és utolsó kockáján a látható
    állapot (loop_seam_state: kamera, évszám, feliratok, HUD, felhők, címkék) egyezik."""
    if not ((cfg or {}).get("audio") or {}).get("loop"):
        return []
    order = video_frame_order(plan)
    if not order:
        return []
    a, b = loop_seam_state(plan, order[0]), loop_seam_state(plan, order[-1])
    return [f"a körbefutás varratán {SEAM_FIELDS[name]} eltér: az első kockán "
            f"{getattr(a, name)}, az utolsón {getattr(b, name)}"
            for name in seam_differences(a, b)]


def check_hook_years(plan: Plan, cfg: dict | None = None) -> list[str]:
    """TikTok-k6 (#312, kritika-tiktok-k5 P2-1: az első 2 s-ban 2026 → kb. 2005, a horog
    képváltozása a k4-es hatoda): a `plan_check.hook_min_years` (alapból nem mér) bekapcsolja – a
    videó első HOOK_S másodpercében legalább ennyi évet teker vissza (timeline.prologue_hook)."""
    if (limit := pc_limit(cfg, "hook_min_years")) is None:
        return []
    got = hook_years(plan)
    return [] if got >= limit - 1e-9 else [
        f"a videó első {HOOK_S:g} s-ában a visszatekerés csak {got:.0f} évet teker (legalább "
        f"{limit:g}; timeline.prologue_hook)"]


def film_photo_credits(data_dir) -> set[str]:
    """A film látható fejezeteinek fotói nyilvános forrássor-alakban („- Photo (1860): …”), a
    data/<név>/photos/CREDITS.md-ből (youtube.used_sources, youtube.public_credit)."""
    from ..youtube import _FILE_REF, public_credit, used_sources

    credits = Path(data_dir) / "photos" / "CREDITS.md"
    if not credits.exists() or not (Path(data_dir) / "scene.json").exists():
        return set()
    photos, _ = used_sources(data_dir)
    return {public_credit(ln) for ln in credits.read_text().splitlines()
            if (m := _FILE_REF.search(ln)) and m.group(1) in photos}


def release_text_problems(name: str, text: str, cfg: dict, film_photos: set[str]) -> list[str]:
    """Szfv k16 (#562, T8; a k14 youtube.md címkéi „szentendre, szerb templom, …, blender,
    openstreetmap” voltak, és az 1860-as, k12-ben kivett fotó forrássora is benne maradt): a kiadási
    szövegben (`name`: youtube.md, tiktok.md) nincs másik város neve, a címkesorban nincs technikai
    szó, és fotó-forrássor csak a film fotójáról van (`film_photos`: film_photo_credits)."""
    from ..youtube import TECH_TAG_WORDS, foreign_city_mentions

    out = []
    if foreign := foreign_city_mentions(text, cfg):
        out.append(f"{name}: másik város neve a kiadási szövegben: {', '.join(foreign)} (a címkék "
                   f"a konfig youtube.tags listájából, különben a youtube.release_tags-ből "
                   f"jönnek; a youtube.summary/story/facts/sources szövegét javítsd)")
    tag_lines = [ln for ln in text.splitlines()
                 if ln.startswith("Címkék:") or (ln.startswith("#") and " #" in ln)]
    tech = sorted({w for ln in tag_lines for w in TECH_TAG_WORDS
                   if re.search(rf"\b{w}\b", ln.lower())})
    if tech:
        out.append(f"{name}: technikai szó a címkék között: {', '.join(tech)} (a nyilvános "
                   f"szövegben nincs technika; vedd ki a youtube.tags-ből)")
    stray = [ln for ln in text.splitlines() if ln.startswith("- Photo (") and ln not in film_photos]
    if stray:
        out.append(f"{name}: forrássor olyan fotóról, ami nincs a filmben: {stray[0][:70]}… (a "
                   f"photos/CREDITS.md-ből a fel nem használt fotó sorát a release_credits "
                   f"kihagyja; a kézi youtube.sources-ból töröld)")
    return out


def check_release_texts(plan: Plan, cfg: dict) -> list[str]:
    """A YouTube-leírás (a youtube_meta.py-val azonos szöveg): „HÉV” nagybetűvel, nincs
    ismétlődő forrássor, nincs „i. sz.” a folyó szövegben (rendező, 2026-11-07), nincs angol mondat
    (kritika-k8 P3-10)."""
    from ..youtube import release_description, release_texts

    text = release_description(cfg, plan.scene_dir, plan.timeline)
    out = []
    film_photos = film_photo_credits(plan.scene_dir)
    for name, release in release_texts(cfg, plan.scene_dir, plan.timeline).items():
        out += release_text_problems(name, release, cfg, film_photos)
    if re.search(r"\bhév\b", text):
        out.append("a leírásban „hév” kisbetűvel (HÉV)")
    lines = [ln for ln in text.splitlines() if ln.startswith("- ")]
    if dup := sorted({ln for ln in lines if lines.count(ln) > 1}):
        out.append(f"ismétlődő forrássor a leírásban: {dup[0][:60]}…")
    body = text.split("Források:")[0]
    if re.search(r"\bi\. sz\.", body, re.IGNORECASE):
        out.append("a leírás folyó szövegében „i. sz.” (korszakjelölés nélkül)")
    # minden látható fejezet szerepel a fejezetlistában (kritika-k9 P3-10: az 1146 kimaradt);
    # TikTok-k1: csak ha a kiadás YouTube-fejezetlistával megy (youtube.has_youtube_chapters,
    # review #11) – a függőleges vágás TikTokra és Shortsba megy, ott nincs fejezetjel
    from ..youtube import chapter_lines, has_youtube_chapters
    listed = "\n".join(chapter_lines(plan.timeline))
    chapters = has_youtube_chapters(cfg)
    for cap in plan.timeline.captions:
        if cap.show and chapters and f"{cap.year}:" not in listed:
            out.append(f"a(z) {cap.year}-es fejezet kimaradt a YouTube-fejezetlistából")
    # az angol mondat a forrásblokkban sem (kritika-k9 P3-10: a módosítási nyilatkozat)
    english = [ln for ln in text.splitlines() if not ln.startswith("- ")
               and len(re.findall(r"\b(the|and|of|with|were|was|in)\b", ln)) >= 3]
    if english:
        out.append(f"angol mondat a magyar leírásban: {english[0][:60]}…")
    # a YouTube 5000 bájtos korlátja (a „Címkék:” sor a címkemezőbe megy, nem számít bele)
    from ..youtube import YOUTUBE_DESC_BYTES, release_credits, required_attributions
    size = len(text.split("\nCímkék:")[0].encode())
    if size > YOUTUBE_DESC_BYTES:
        out.append(f"a leírás {size} bájt (a YouTube legfeljebb {YOUTUBE_DESC_BYTES})")
    # az oldalszintű forráslista (youtube.sources) minden nevesítendő szerzőt megnevez; csak a
    # YouTube-kiadásnál (a TikTok-változat örökli a mezőt, de a leírása nem használja)
    if chapters and (sources := cfg.get("youtube", {}).get("sources")):
        block = "\n".join(sources)
        missing = [a for a in required_attributions(release_credits(plan.scene_dir))
                   if a not in block]
        if missing:
            out.append(f"a youtube.sources-ból hiányzó nevesítendő szerző: {', '.join(missing)}")
    return out
