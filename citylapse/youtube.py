"""YouTube-csomag: fejezetjelek a leíráshoz (a fejezetcímek idejéből) és a leírás szövege.

A YouTube szabályai: az első fejezet 0:00-nál, legalább három fejezet, mindegyik legalább
10 másodperces; a közelebbi fejezetek összevonódnak.
"""

import re

from .cards import format_year
from .timeline import Timeline

MIN_CHAPTER_S = 10.0
CHAPTER_SLACK_S = 1.0  # a fejezetjel ennyivel később is állhat, ha így meglesz a 10 s


def _stamp(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


_SMALL = {"a", "an", "and", "at", "by", "for", "in", "of", "on", "the", "to"}


def headline(text: str) -> str:
    """CSUPA NAGY fejezetcímből olvasható címbetűs („THE GREAT FIRE” → „The Great Fire”);
    a kis kötőszavak a cím belsejében kisbetűsek."""
    # 6. kör: a videó magyar – mondatkezdő nagybetű, a többi kisbetű (a tulajdonnevek is
    # kisbetűsek lennének, ezért a `config.language == "hu"` ágon nincs címbetűsítés)
    words = text.lower().split()
    return " ".join(w if i and w in _SMALL else w[:1].upper() + w[1:]
                    for i, w in enumerate(words))


ACRONYMS = ("HÉV", "MI")  # a kisbetűsítés után is nagybetűs rövidítések (kritika-k8 P3-10)


def headline_hu(text: str) -> str:
    """Magyar fejezetcím a leírásba: a CSUPA NAGY cím mondatkezdő nagybetűvel, a többi
    kisbetűvel („A NAGY TŰZVÉSZ” → „A nagy tűzvész”); a rövidítések (HÉV) nagybetűsek
    maradnak. Tulajdonnévhez a fejezet saját `headline` mezője kell."""
    out = text.lower()
    for word in ACRONYMS:  # a nagy kezdőbetű előtt: a cím eleji rövidítés is illeszkedjen
        out = re.sub(rf"\b{word.lower()}\b", word, out)
    return out[:1].upper() + out[1:]


def _title(cap) -> str:
    # „1:05 1800: A nagy tűzvész” (CityEons M3)
    return f"{cap.year}: {cap.headline or headline_hu(cap.title)}"


def video_title(city: str, first: int, last: int) -> str:
    """YouTube-cím a műfaj legnézettebb videójának formájában (Paris PK1, 9,7 M megtekintés):
    „PARIS - 3D TIMELAPSE - 300 BCE to 2025 (No AI)” – városnév + műfaj, kereshető. Az MI-utalás
    nélkül: a tulajdonos szerint a magyar csatornán furcsa (2026-10-30)."""
    # korszakjelölés nélkül (rendező, 2026-11-07: a „KR. U.” is fura; a kritika-k9 P3-10 óta
    # állt a római egyesnek olvasható „I. SZ.” helyett)
    span = plain_span(f"{format_year(first)} – {format_year(last)}")
    return f"{city.upper()} – 3D TIMELAPSE – {span}"


def alt_title(city: str) -> str:
    """B változat a YouTube „Test & compare” méréséhez (CityEons M2); az évek száma nem
    kerül bele (a tulajdonos kérése, 2026-10-29)."""
    return f"Így nőtt {city.title()} – 3D timelapse"


# a technika (OSM, Blender, domborzat) és az MI-mentesség nem kerül elő (a tulajdonos, 2026-10-30);
# az OSM-et a forráslista nevezi meg
DISCLAIMER = "Az 1850 előtti épületek kora becslés."
QUESTION = "Melyik várost csináljam meg legközelebb? Írd meg kommentben!"
# a város neve után álló, városfüggetlen címkék (Szfv k16, #562: a TAGS a szentendrei címkéket
# – „szentendre”, „dunakanyar”, „szerb templom” – és a technikai „blender, openstreetmap”-et vitte
# minden város youtube.md-jébe); a város saját címkéi a konfig `youtube.tags` listájából jönnek
GENERIC_TAGS = ("3d timelapse", "city growth", "city timelapse", "urban history",
                "history animation", "map animation", "town history", "historical map",
                "how cities grow")
HUNGARIAN_TAGS = ("várostörténet", "magyar történelem", "hungary", "hungarian history")
# a nyilvános címkékben nincs technika (memória: csatornaszöveg technika nélkül)
TECH_TAG_WORDS = ("blender", "openstreetmap", "osm", "eevee")


def release_tags(cfg: dict) -> str:
    """A „Címkék:” sor a youtube.md végén (tools/publish.py a címkemezőbe teszi): a konfig
    `youtube.tags` listája, ha van; különben a város neve, „<város> története”/„<város> history”
    és a városfüggetlen címkék (GENERIC_TAGS), magyar videónál a magyar címkékkel."""
    if tags := cfg.get("youtube", {}).get("tags"):
        return ", ".join(tags)
    city = cfg["title"].lower()
    hungarian = cfg.get("language", "hu") == "hu"
    own = (city, f"{city} története", f"{city} history") if hungarian else (city, f"{city} history")
    return ", ".join([*own, *GENERIC_TAGS, *(HUNGARIAN_TAGS if hungarian else ())])


def _fold(text: str) -> str:
    """Kisbetűs, ékezet nélküli alak a városnevek összevetéséhez
    („Székesfehérvár” → „szekesfehervar”)."""
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))


def other_city_names(cfg: dict) -> set[str]:
    """A repó többi városának neve (config/*.json és archive/config/*.json `title`-je és fájlneve,
    a változatjelölés nélkül) ékezet nélkül, a `cfg` saját városa nélkül: ezek nem kerülhetnek a
    kiadási szövegbe (Szfv k16, #562)."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    names: set[str] = set()
    for path in [*root.glob("config/*.json"), *root.glob("archive/config/*.json")]:
        names.add(path.stem.split("-")[0])
        try:
            title = json.loads(path.read_text()).get("title")
        except (OSError, ValueError):
            continue
        if title:
            names.add(title)
    own = {_fold(cfg.get("title", "")), _fold(str(cfg.get("name", "")).split("-")[0])}
    return {f for f in map(_fold, names) if f and f not in own}


def foreign_city_mentions(text: str, cfg: dict) -> list[str]:
    """A kiadási szövegben előforduló idegen városnevek (other_city_names), szóhatáron."""
    folded = _fold(text)
    return sorted(n for n in other_city_names(cfg) if re.search(rf"\b{re.escape(n)}\b", folded))


def _seconds_of(line: str) -> float:
    m, s = line.split(" ", 1)[0].split(":")
    return int(m) * 60 + int(s)


def chapter_lines(tl: Timeline, *, intro: float = 0.0) -> list[str]:
    """„m:ss ÉV – Cím” sorok; az első mindig 0:00 (a teaser alatt is az első fejezet)."""
    first, last = tl.keys[0][1], tl.keys[-1][1]
    caps = sorted((c for c in tl.captions if first <= c.year <= last and c.show),
                  key=lambda c: c.year)
    lines, prev = [], None
    for cap in caps:
        t = intro + tl.film_seconds(cap.year)
        if prev is None:
            lines.append(f"0:00 {_title(cap)}")
            prev = 0.0
        elif t - prev >= MIN_CHAPTER_S - CHAPTER_SLACK_S:
            # legfeljebb CHAPTER_SLACK_S-mal később jelölve, hogy meglegyen a 10 s (kritika-k9
            # P3-10: az 1146 kimaradt, mert az 1690 9,96 s-mal utána jött)
            t = max(t, prev + MIN_CHAPTER_S)
            lines.append(f"{_stamp(t)} {_title(cap)}")
            prev = t
        elif len(lines) > 1 and t - _seconds_of(lines[-2]) >= MIN_CHAPTER_S:
            # túl közel: a későbbi (eseményesebb) fejezet lép az előző helyére, ha az előtte
            # lévőtől még elég messze van (kritika-ej3: 1944 kimaradt 1926 mögött)
            lines[-1] = f"{_stamp(t)} {_title(cap)}"
            prev = t
    return lines


YOUTUBE_DESC_BYTES = 5000  # a YouTube a leírást UTF-8 bájtban korlátozza (ékezetes betű: 2)


def _nbytes(lines: list[str]) -> int:
    return len("\n".join(lines).encode())


def description(title: str, chapters: list[str], credits: list[str], *,
                story: str = "", summary: str = "", facts: list[str] | tuple[str, ...] = (),
                facts_heading: str = "", tags: str = ", ".join(GENERIC_TAGS),
                limit: int = YOUTUBE_DESC_BYTES) -> str:
    """A leírás (rendező, 2026-11-07): összefoglaló mondat a fő eseményekkel, a fejezetek
    (mikor mi van a videóban), utána lexikonszerű állítások, amíg a YouTube 5000 bájtos
    korlátjába belefér; a végén a becslés megjegyzése, a kérdés a nézőhöz és a források
    (oldal szinten, `credits`). A „Címkék:” sor a címkemezőbe megy (tools/publish.py), a
    korlátba nem számít. A tények sorrendben kerülnek be, az első be nem férőnél megállunk;
    üres elem bekezdéshatár."""
    head = [summary or f"{title} – egy város növekedése 3D timelapse-ben.",
            *(["", story] if story else []), "", "Fejezetek:", *chapters]
    tail = ["", DISCLAIMER, "", QUESTION, "", "Források:", *credits]
    body: list[str] = []
    for fact in facts:
        para = fact.strip()
        if not para:  # bekezdéshatár: csak tény után, egyszer
            if body and body[-1] != "":
                body.append("")
            continue
        if not body:  # az első tény: üres sor (és a címsor) után új bekezdés
            joined = ["", *([facts_heading] if facts_heading else []), para]
        elif body[-1] == "":  # bekezdéshatár után új bekezdés
            joined = [*body, para]
        else:  # a bekezdés folytatása egy szóközzel
            joined = [*body[:-1], f"{body[-1]} {para}"]
        if _nbytes([*head, *joined, *tail]) > limit:
            break
        body = joined
    while body and body[-1] == "":
        body.pop()
    return "\n".join([*head, *body, *tail, "", f"Címkék: {tags}", ""])


THUMB_LEAD_S = 2.0  # a bélyegkép ennyivel az esemény éve után (a lángok már látszanak)


def thumbnail_index(tl: Timeline, year: float, *, step: int = 1) -> int:
    """A bélyegkép fájlsorszáma (1-től) a renderelt kockák között: a render a
    render_frames(step) kockáit sorszámozva írja, ezért a kívánt timeline-kockához
    legközelebbi renderelt kocka helye kell, nem maga a kockaszám."""
    frames = tl.render_frames(step)
    target = tl.frame_at(year) + THUMB_LEAD_S * tl.fps
    return min(range(len(frames)), key=lambda i: abs(frames[i] - target)) + 1


TIKTOK_TAGS = "#magyarország #timelapse #3d #történelem"  # a város hashtagje elé (tiktok_tags)
# 2026-11-22 (Szfv k16 elfogadás): a nem magyar videó (Sydney, `language: "en"`) angol
# hashtageket kap, nem „#magyarország #történelem”-et
TIKTOK_TAGS_EN = "#timelapse #3d #history #cityhistory"


def tiktok_tags(cfg: dict) -> str:
    """A TikTok-leírás hashtag-sora: a város neve szóköz nélkül, utána a nyelv városfüggetlen
    hashtagjei (magyar videónál TIKTOK_TAGS, másként TIKTOK_TAGS_EN; #562: a „#szentendre” be
    volt égetve)."""
    generic = TIKTOK_TAGS if cfg.get("language", "hu") == "hu" else TIKTOK_TAGS_EN
    return f"#{cfg['title'].lower().replace(' ', '')} {generic}"


def is_tiktok_release(cfg: dict) -> bool:
    """A változat TikTok-kiadás-e (TikTok-k5 review, Fowler P3-8): a függőleges vágás TikTokra
    (és Shortsba) megy – csak `tiktok.md`-t kap (release_texts), fejezetjel nélkül. Az egyetlen
    hely, ahol a kiadás fajtája a képformátumból dől el; egy függőleges YouTube-feltöltéshez itt
    kell változtatni."""
    return cfg.get("format", "horizontal") == "vertical"


def has_youtube_chapters(cfg: dict) -> bool:
    """A változat kiadása YouTube-fejezetlistával megy-e ki (TikTok-k1 review #11): a nem TikTok-
    kiadás igen (release_description, chapter_lines). A fejezetlista ellenőrzései
    (plan_check.check_release, check_release_texts) ezt kérdezik; a kiadás fajtája
    (is_tiktok_release) egy helyen dől el."""
    return not is_tiktok_release(cfg)


def tiktok_description(title: str, credits: list[str], caption: list[str] | None = None,
                       tags: str = TIKTOK_TAGS) -> str:
    """TikTok-leírás (docs/tiktok-youtube-valtozatok.md 4.): a kulcsszavak az első sorban
    (a hírfolyam csak ~100–150 karaktert mutat, a keresés a leírást indexeli), 3–5 hashtag,
    a források röviden; fejezetjel nincs (a TikTok nem ismeri).

    A `caption` (konfig: `tiktok_caption`, `{title}` helyőrzővel) a teljes, rendező hangú felirat
    a saját hashtagjeivel (2026-11-07: horog, érdekes tények, kérdés); ekkor forráslista nincs
    („a jog nem érdekel”, „kit érdekel ez”). Ha nincs, az általános sor + hashtagek + források."""
    if caption:
        return "\n".join([line.format(title=title) for line in caption]) + "\n"
    return "\n".join([
        f"{title} – egy város növekedése 3D timelapse-ben.", "", tags, "",
        "Források:", *credits, ""])



# a licenc linkkel ([CC BY 3.0](url)) vagy – licenc-URL nélkül, pl. közkincs metszetnél – csupaszon
# („Public domain”; #561: e nélkül a magyar belső sor került a leírásba)
_PHOTO_LINE = re.compile(r"^- (\d{4}), File:[^:]+: (.+?), (?:\[([^\]]+)\]\([^)]*\)|([^,\[]+?)), "
                         r"forrás: (\S+)")


def public_credit(line: str) -> str:
    """A belső (magyar, fájlútvonalas) forrássor nyilvános, angol alakja a leíráshoz
    (kritika-ej3 P1-5): „- 1763, File:…: Szerző, [CC BY-SA 4.0](…), forrás: URL (fájl: …)”
    → „- Photo (1763): Szerző, CC BY-SA 4.0, URL”."""
    if m := _PHOTO_LINE.match(line):
        year, author, linked, plain, url = m.groups()
        lic = linked or plain
        return f"- Photo ({year}): {author}, {lic}, {url}"
    return re.sub(r"\s*\(fájl: [^)]*\)", "", line)


# TikTok-k2 (#279): a kész 3D modellek közül melyiket melyik scene.json-mező hozza a jelenetbe
# (blender/scenekit/effects.py: a HÉV-szerelvény; a többi modellt a jelenet nem használja)
MODEL_USES = {"hev_loco.glb": "networks", "hev_coach.glb": "networks"}
_FILE_REF = re.compile(r"\(fájl: ([^)]*)\)")
_MODEL_REF = re.compile(r"^- `([^`]+\.glb)`")


def used_sources(data_dir) -> tuple[set[str], set[str]]:
    """(a látható fejezetek fotófájljai, a jelenet modelljei) a data/<név>/scene.json-ból."""
    import json
    from pathlib import Path

    scene = json.loads((Path(data_dir) / "scene.json").read_text())
    photos = {c["photo"]["file"] for c in scene["timeline"]["captions"]
              if c.get("photo") and c.get("show", True)}
    models = {m for m, key in MODEL_USES.items() if scene.get(key)}
    return photos, models


def _is_used(line: str, photos: set[str], models: set[str]) -> bool:
    if m := _FILE_REF.search(line):
        return m.group(1) in photos
    if m := _MODEL_REF.match(line):
        return m.group(1) in models
    return True


def _is_kept(line: str, photos: set[str], models: set[str], *, used_only: bool) -> bool:
    """A forrássor bekerül-e: a fotósor csak a film fotójáról; a modellsor `used_only` esetén
    csak a jelenetben használt modellről."""
    if _FILE_REF.search(line):
        return _is_used(line, photos, models)
    return not used_only or _is_used(line, photos, models)


def release_credits(data_dir, *, used_only: bool = False) -> list[str]:
    """A leírás forrássorai: az adatok, és a data/<név>/ hang- és fotóforrás-listái
    (a YouTube- és a TikTok-leírás is ezt használja). Fotó csak akkor, ha a film látható fejezete
    mutatja (Szfv k16, #562: a k12-ben kivett 1860-as fotó forrássora a k14 youtube.md-jében
    maradt); scene.json nélkül minden fotósor marad.
    `used_only` (TikTok-k2, #279, kritika-tiktok-k1 P3-8: a TikTok-leírás a hosszú film HÉV-
    modelljeit is felsorolta): a modellekből is csak a jelenetben használtak (used_sources)."""
    from pathlib import Path

    from .audio import MODIFICATION_NOTES
    from .cards import DATA_CREDITS

    data_dir = Path(data_dir)
    has_scene = (data_dir / "scene.json").exists()
    photos, models = used_sources(data_dir) if has_scene else (set(), set())
    credits = [*DATA_CREDITS]
    models_md = Path(__file__).resolve().parent.parent / "assets" / "models" / "CREDITS.md"
    for f in (data_dir / "AUDIO-CREDITS.md", data_dir / "photos" / "CREDITS.md", models_md):
        if f.exists():
            credits += [public_credit(ln) for ln in f.read_text().splitlines()
                        if (ln.startswith("- ") or ln in MODIFICATION_NOTES.values())
                        and (not has_scene or _is_kept(ln, photos, models, used_only=used_only))]
    # ugyanaz a hang több eseménynél (a harang négyszer): egyszer elég (kritika-k8 P3-10)
    return list(dict.fromkeys(credits))


_PUBLIC_PHOTO = re.compile(r"^- Photo \(\d{4}\): ([^,]+),")


def required_attributions(credits: list[str]) -> list[str]:
    """A forráslistából a nevesítést kívánó szerzők (CC BY, CC BY-SA – a CC0 és az adatsorok
    nem): a fotó szerzője („- Photo (1888): Fortepan, …” → „Fortepan”), másutt a zárójel előtti
    rész utolsó „ – ” utáni tagja („- J. Pachelbel: Canon in D – Kevin MacLeod (…)” → „Kevin
    MacLeod”). Az oldalszintű forráslista (youtube.sources) ezeket nem hagyhatja ki."""
    out = []
    for line in credits:
        if not line.startswith("- ") or re.search(r"\bCC0\b", line):
            continue
        if m := _PUBLIC_PHOTO.match(line):
            name = m.group(1)
        else:
            name = line[2:].split(" (")[0].split(", ")[0].split(" – ")[-1].split(": ")[-1]
        out.append(name.strip())
    return list(dict.fromkeys(out))


def release_title(cfg: dict) -> str:
    """A leírás címsora („Szentendre 100–2026”): korszakjelölés nélkül (rendező, 2026-11-07:
    az „i. sz.” a szövegben fura; a kritika-k8 P3-10 kisbetűs „i. sz.”-e helyett); a nagybetűs
    kártyákon „I. SZ.” marad."""
    from .cards import year_span

    return f"{cfg['title'].title()} {plain_span(year_span(cfg))}"


def plain_span(span: str) -> str:
    """„I. SZ. 100 – 2026” → „100–2026”: a leírás, a TikTok-szöveg és a bélyegkép évköze
    korszakjelölés nélkül (rendező, 2026-11-07)."""
    return span.replace("I. SZ. ", "").replace(" – ", "–")


def release_description(cfg: dict, data_dir, tl: Timeline, intro: float | None = None) -> str:
    """A YouTube-leírás teljes szövege, ahogy a scripts/youtube_meta.py kiírja; a render
    előtti ellenőrzés (plan_check.check_release_texts) is ezt nézi."""
    from .post import INTRO_SECONDS

    yt = cfg.get("youtube", {})
    # oldalszintű forráslista a konfigból (rendező, 2026-11-07: nem a konkrét linkek); ha nincs,
    # a teljes forráslista (a kötelező szerzőket a plan_check.check_release_texts nézi)
    return description(release_title(cfg),
                       chapter_lines(tl, intro=INTRO_SECONDS if intro is None else intro),
                       yt.get("sources") or release_credits(data_dir), story=yt.get("story", ""),
                       summary=yt.get("summary", ""), facts=yt.get("facts", ()),
                       facts_heading=yt.get("facts_heading", ""), tags=release_tags(cfg))


RELEASE_FILES = ("youtube.md", "tiktok.md")


def release_texts(cfg: dict, data_dir, tl: Timeline, intro: float | None = None) -> dict[str, str]:
    """A kiadás leírásai fájlnév → szöveg, ahogy a scripts/youtube_meta.py kiírja. A TikTok-
    kiadás (is_tiktok_release) csak TikTok-leírást kap (TikTok-k5, #310, kritika-tiktok-k4 P3-4: a
    mellette írt youtube.md a hosszú film fejezetlistáját, a TikTokban nem szereplő fotókat és
    modelleket, és technikai címkéket hozott – a döntés szerint a függőleges változatnak nincs
    fejezetlistája); a többi YouTube-leírást (cím, B-cím, fejezetlista, teljes forráslista)."""
    if is_tiktok_release(cfg):
        # TikTok-k2 (#279): csak a ténylegesen használt fotók és modellek
        return {"tiktok.md": tiktok_description(release_title(cfg),
                                                release_credits(data_dir, used_only=True),
                                                cfg.get("tiktok_caption"), tiktok_tags(cfg))}
    first, last = int(cfg["timeline"]["keys"][0][1]), int(cfg["timeline"]["keys"][-1][1])
    return {"youtube.md": f"{video_title(cfg['title'], first, last)}\n"
                          f"(B: {alt_title(cfg['title'].title())})\n\n"
                          f"{release_description(cfg, data_dir, tl, intro)}"}
