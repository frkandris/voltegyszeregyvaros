"""Archív fotók a fejezeteknél (Wikimedia Commons): a kép adatai a Commons API-ból,
forrásmegjelölő sor, és a „nyomat” kártya mozgása a fejezet ideje alatt.

A kártya jobbról úszik be, enyhén megdöntve, lassan közelít (Ken Burns), majd kiúszik;
a szerző és a licenc a kártya alatt áll (CC BY-SA esetén ez kötelező).
"""

import html
import json
import math
import re
import urllib.parse
from dataclasses import dataclass

from .interp import smoothstep

COMMONS_API = "https://commons.wikimedia.org/w/api.php"


@dataclass(frozen=True)
class PhotoInfo:
    url: str  # a letöltendő (méretezett) kép
    mime: str
    artist: str
    license: str
    page: str  # a fájl Commons-oldala
    title: str = ""  # a Commons-fájl címe
    license_url: str = ""  # a licenc szövegének URL-je (a CC BY-SA ezt is megköveteli)


@dataclass(frozen=True)
class CardPose:
    dx: float  # vízszintes eltolás a nyugalmi helyhez képest (a kép szélességének arányában)
    tilt_deg: float
    scale: float
    alpha: float
    credit_alpha: float = 1.0  # a helyben maradó forrássor („AT THE TIME”, szerző): sima áttűnés


def commons_api_url(title: str, *, width: int) -> str:
    query = {"action": "query", "format": "json", "prop": "imageinfo",
             "iiprop": "url|mime|extmetadata", "iiurlwidth": width, "titles": title}
    return f"{COMMONS_API}?{urllib.parse.urlencode(query)}"


def _plain(raw: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def parse_commons(body: bytes) -> PhotoInfo:
    pages = json.loads(body).get("query", {}).get("pages", {})
    page = next(iter(pages.values()), {})
    if "imageinfo" not in page:
        raise ValueError("a Commons-fájl nincs meg (rossz cím?)")
    ii = page["imageinfo"][0]
    meta = ii.get("extmetadata", {})
    return PhotoInfo(url=ii.get("thumburl") or ii["url"], mime=ii.get("mime", ""),
                     artist=_plain(meta.get("Artist", {}).get("value", "ismeretlen")),
                     license=_plain(meta.get("LicenseShortName", {}).get("value", "")),
                     page=ii.get("descriptionurl", ""), title=page.get("title", ""),
                     license_url=_plain(meta.get("LicenseUrl", {}).get("value", "")))


def credit_line(info: PhotoInfo, override: str | None) -> str:
    """A képernyőn a kártya alatt: szerző · licenc · Wikimedia Commons. A Commons
    szerzőmezője gyakran zajos (pl. Fortepan-azonosító): a konfigban felülírható."""
    return f"{override or info.artist} · {info.license} · Wikimedia Commons"


def _ease(t: float) -> float:
    """= interp.smoothstep (Fowler k19-2: a beágyazott modul is a közöset használja)."""
    return smoothstep(t)


IN_END, OUT_START = 0.12, 0.88  # a fejezet idejének ennyi része a be- és kiúszás


# kritika k5 P1-2: 40 s volt (3 fotó az első 50 s-ban fárasztott). 6. kör: a tulajdonos minden
# templomhoz és a pestiskereszthez is fotót kér, ezért csak az egymásra torlódó kártyát jelzi
MIN_PHOTO_GAP_S = 8.0


def crowded_photos(starts: list[tuple[int, float]], min_gap: float = MIN_PHOTO_GAP_S) -> list[str]:
    """Figyelmeztetések a túl közel eső fotókártyákra: `starts` (év, a kártya beúszásának
    kezdete másodpercben) párok, időrendben."""
    return [f"a {a}-es és a {b}-es fotókártya csak {tb - ta:.1f} s-ra van egymástól "
            f"(legalább {min_gap:.0f} s legyen)"
            for (a, ta), (b, tb) in zip(starts, starts[1:], strict=False) if tb - ta < min_gap]


CARD_DELAY = 0.38  # 5. kör: előbb az esemény (kinő az épület), a fotó csak utána úszik be jobbról
# (konkurencia-k10 P1-3: 0,45-nél a fotó 2,2–4,5 s-ig állt, a referenciában 13–25 s)
# a kártya alfája 1, amint a még hátralévő csúszás (slide) ennyi alá csökken: a kártya inkább
# mozog, mint halványodik
CARD_OPAQUE_SLIDE = 0.95
# (konkurencia-k10 P3-10: 0,3–0,5 s-ig „szellemlap” volt; kritika-k12 P3, issue #31: 0,72-nél
# még 2–3 kockán át áttetsző volt a képen – most a halványodás a képen kívül történik)


def card_start_frame(cap, tl) -> float:
    """A fotókártya beúszásának kezdő kockája: a fejezet ablakának `card_start` (alapból
    CARD_DELAY) részénél – a fotók távolsága, a zenehalkítás és a runtime is ebből számol."""
    start, end = tl.caption_window(cap)
    return start + cap.photo.get("card_start", CARD_DELAY) * (end - start)


# Sydney k4 próbafilm (2026-11-22, check_render villanás 0:27,5, First Fleet): a kártya csak a
# szélessége 0,6-szorosáig úszott ki, a bal fele a képen maradt, és a fejezet utolsó két kockáján
# ott halványult el – a „halványodás a képen kívül” (#31) csak a régi, keskenyebb kártyán volt
# igaz. Most a kiúszás távolsága a képből számolt (card_exit_dx), és a be-/kiúszás legalább
# CARD_OUT_MIN_S (rövid fejezetben a látszás legfeljebb CARD_SLIDE_MAX_SHARE része).
CARD_OUT_MIN_S = 0.5
CARD_SLIDE_MAX_SHARE = 0.4
CARD_MAX_TILT_DEG = 7.0  # a legnagyobb dőlés (card_pose: −3 + 1,5·p − 4·slide)
CARD_MAX_SCALE = 1.05  # a lassú közelítés vége (card_pose: 1 + 0,05·p)
CARD_EXIT_MARGIN = 1.03  # ráhagyás a képszélen túl
PHOTO_BORDER = 0.012  # a nyomat fehér széle a feliratsíkon (blender/scenekit/overlay.build_photos)
DEFAULT_EXIT_DX = 0.6  # a régi kiúszás (a kép mérete nélkül hívóknak: plan_check, tesztek)


def card_exit_dx(anchor_x: float, frame_half_x: float, width: float, height: float) -> float:
    """A kiúszás teljes eltolása a kártya szélességének arányában: CARD_OPAQUE_SLIDE-nál (ahol az
    alfa csökkenni kezd) a legnagyobbra nagyított és megdöntött kártya bal széle is a jobb
    képszélen (`frame_half_x`) túl van. A méretek a feliratsíkon (layout: photo_anchor,
    frame_half; a kártya a fehér széllel)."""
    t = math.radians(CARD_MAX_TILT_DEG)
    half = CARD_MAX_SCALE * (width * math.cos(t) + height * math.sin(t)) / 2
    return (frame_half_x - anchor_x + half) * CARD_EXIT_MARGIN / (CARD_OPAQUE_SLIDE * width)


def _slide_share(start: float, seconds: float | None, share: float) -> float:
    """A be- vagy kiúszás része a kártya látszási idejéből: `share`, de legalább CARD_OUT_MIN_S
    (ha a fejezet ablakának hossza, `seconds` ismert), legfeljebb CARD_SLIDE_MAX_SHARE."""
    if not seconds:
        return share
    visible = (1.0 - start) * seconds
    return max(share, min(CARD_OUT_MIN_S / max(visible, 1e-9), CARD_SLIDE_MAX_SHARE))


def card_pose(progress: float, start: float = CARD_DELAY, *,
              exit_dx: float = DEFAULT_EXIT_DX, seconds: float | None = None) -> CardPose:
    """A kártya helyzete a fejezet idejének `progress` (0..1) pontján: `start`-ig rejtett,
    utána jobbról beúszik (a sorrend: történik valami a képen, aztán a mai fotó), a végén
    kiúszik. `exit_dx`: a teljes kiúszás a kártya szélességében (card_exit_dx), `seconds`: a
    fejezet ablakának hossza (a be- és kiúszás legalább CARD_OUT_MIN_S)."""
    progress = (progress - start) / (1.0 - start)
    if progress <= 0.0:
        return CardPose(dx=exit_dx, tilt_deg=-7.0, scale=1.0, alpha=0.0, credit_alpha=0.0)
    in_end = _slide_share(start, seconds, IN_END)
    out_start = 1.0 - _slide_share(start, seconds, 1.0 - OUT_START)
    entering = 1.0 - _ease(progress / in_end)
    leaving = _ease((progress - out_start) / (1 - out_start))
    slide = max(entering, leaving)
    return CardPose(dx=exit_dx * slide, tilt_deg=-3.0 + 1.5 * progress - 4.0 * slide,
                    scale=1.0 + 0.05 * progress,
                    alpha=min((1.0 - slide) / (1.0 - CARD_OPAQUE_SLIDE), 1.0),
                    credit_alpha=1.0 - slide)


# a fejezet idejének arányai: a kamera CAMERA_HOLD_FRACTION-ig áll, addigra vissza kell tűnni;
# a leereszkedés alatt (az érkezés előtt, negatív arány) úszik be, és mire a kamera 30 m alá
# ér, takar (kritika-3); a kamera 0,30–0,45 között emelkedik a takarás alatt
MATCH_IN, MATCH_HOLD, MATCH_OUT = (-0.22, -0.09), 0.50, 0.56  # kritika-ej1 P1-6: rövidebb
# (korábbra nem tolható: a 30 m alatti leereszkedést takarnia kell, test_photos)


# teljes képes beúszás utcaszintű leereszkedés nélkül (a tulajdonos, 4. kör: „nem kell az
# utcaszintre lemenés, jó a beúszás”): a fejezet elején beúszik, a kamera megállása
# (CAMERA_HOLD_FRACTION) előtt kiúszik
FADE_IN, FADE_HOLD, FADE_OUT = (0.02, 0.12), 0.50, 0.62


def fade_alpha(progress: float) -> float:
    rise = _ease((progress - FADE_IN[0]) / (FADE_IN[1] - FADE_IN[0]))
    fall = 1.0 - _ease((progress - FADE_HOLD) / (FADE_OUT - FADE_HOLD))
    return min(rise, fall)


def match_alpha(progress: float) -> float:
    """Illesztett nézőpontú áttűnés (az Ancient Rome NOW and THEN mintájára): a kamera a
    fotó nézőpontjára ereszkedik, közben áttűnik a fotóba, kitart, és vissza. A `progress`
    a fejezet idejének aránya, az érkezés előtt negatív."""
    rise = _ease((progress - MATCH_IN[0]) / (MATCH_IN[1] - MATCH_IN[0]))
    fall = 1.0 - _ease((progress - MATCH_HOLD) / (MATCH_OUT - MATCH_HOLD))
    return min(rise, fall)


def cover_offset(*, img_w: float, img_h: float, frame_w: float, frame_h: float,
                 focus: tuple[float, float]) -> tuple[float, float]:
    """A keretet kitöltő („cover”) kép eltolása, hogy a `focus` pont (0..1, bal alsó
    sarokból) a keret közepére kerüljön, de a keret széle ne lógjon ki a képből (pl. álló
    képnél a torony csúcsa maradjon a képen)."""
    def axis(size, frame, f):
        limit = (size - frame) / 2
        return min(max((0.5 - f) * size, -limit), limit)
    return axis(img_w, frame_w, focus[0]), axis(img_h, frame_h, focus[1])


def resolve_caption_photos(captions: list[dict], lookup) -> tuple[list[dict], list[tuple]]:
    """A konfig `photo: {"commons", "credit"}` mezőiből a scene.json-ba: `{"file",
    "credit"}`; `lookup(cím) -> (letöltött kép útvonala, PhotoInfo)`. Visszaadja a
    másolandó (forrás, cél a scene.json mellett) párokat is."""
    out, copies = [], []
    for cap in captions:
        spec = cap.get("photo")
        if not spec:
            out.append(cap)
            continue
        path, info = lookup(spec["commons"])
        rel = f"photos/{path.name}"
        copies.append((path, rel))
        out.append({**cap, "photo": {
            "file": rel, "credit": credit_line(info, spec.get("credit")), "title": info.title,
            "author": spec.get("author") or spec.get("credit") or info.artist,
            "license": info.license,
            "license_url": info.license_url, "page": info.page,
            "mode": spec.get("mode", "card"), "focus": spec.get("focus", [0.5, 0.5]),
            # scene.schedule_photo_cards: a templomfotó a kinövés után (review k5: elveszett)
            **({k: spec[k] for k in ("card_start", "label") if k in spec})}})
    return out, copies


def credits_markdown(captions: list[dict]) -> str:
    """A videó leírásába és a projektbe: mű, szerző, licenc (URL-lel), forrásoldal."""
    lines = ["# Fotók forrása", ""]
    for cap in captions:
        if p := cap.get("photo"):
            lic = f"[{p['license']}]({p['license_url']})" if p.get("license_url") else p["license"]
            lines.append(f"- {cap['year']}, {p.get('title') or p['file']}: {p.get('author', '')}, "
                         f"{lic}, forrás: {p.get('page', '')} (fájl: {p['file']})")
    return "\n".join(lines) + "\n"


def missing_photos(captions: list[dict], scene_dir) -> list[tuple[int, str]]:
    """A konfigurált, de hiányzó fotófájlok (fejezet éve, útvonal): a build előtt
    hibával álljon meg, ne hiányos rendert adjon."""
    return [(c["year"], c["photo"]["file"]) for c in captions
            if c.get("photo") and not (scene_dir / c["photo"]["file"]).exists()]


CHAIN_MAX_S = 8.0  # két utcaszintű fotó ennél közelebb: láncolva, liftezés nélkül


def match_chains(tl, max_gap_s: float = CHAIN_MAX_S) -> set[int]:
    """Azoknak az illesztett fotós fejezeteknek az évei, amelyek után közvetlenül újabb
    illesztett fotó jön `max_gap_s`-on belül: ezeknél a fotó kitart, amíg a következő rá
    nem úszik, a kamera a takarás alatt utcaszinten megy át (kritika-4: ne liftezzen)."""
    caps = tl.captions
    out = set()
    for a, b in zip(caps, caps[1:], strict=False):
        if all(c.photo and c.photo.get("mode") == "match" for c in (a, b)):
            if tl.frame_at(b.year) - tl.frame_at(a.year) <= max_gap_s * tl.fps:
                out.add(a.year)
    return out


def chained_match_alpha(progress: float, next_progress: float | None) -> float:
    """Láncolt fotó átlátszósága: beúszik, mint match_alpha, majd teljesen kitart, amíg a
    következő (`next_progress`, a saját idejéhez mérve) teljesen be nem úszott fölötte;
    utána eltűnik. Lánc nélkül (`None`) a sima match_alpha."""
    if next_progress is None:
        return match_alpha(progress)
    if next_progress >= MATCH_IN[1]:
        return 0.0
    return 1.0 if progress >= MATCH_IN[1] else match_alpha(progress)


def photo_cover(timeline, frame: float) -> float:
    """A teljes képes fotók (fade, match) takarása a kockán (0..1) – a runtime
    (`_update_photos`) ugyanígy számolja; alatta a helyszínfeliratok eltűnnek. A kártya
    (`card`) nem takar. Google k14 (#70): a plan_check eddig takarás nélkül nézte a címkéket."""
    cover = 0.0
    chains = match_chains(timeline)
    caps = timeline.captions
    for i, cap in enumerate(caps):
        mode = (cap.photo or {}).get("mode")
        if mode not in ("fade", "match"):
            continue
        start, end = timeline.caption_window(cap)
        progress = (frame - start) / max(end - start, 1.0)
        if mode == "fade":
            cover = max(cover, fade_alpha(progress))
            continue
        nxt = None
        if cap.year in chains and i + 1 < len(caps):
            s2, e2 = timeline.caption_window(caps[i + 1])
            nxt = (frame - s2) / max(e2 - s2, 1.0)
        cover = max(cover, chained_match_alpha(progress, nxt))
    return cover
