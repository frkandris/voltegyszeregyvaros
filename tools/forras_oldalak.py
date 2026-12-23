"""A filmek részletes oldalai: site/reszletek/<város>.json → site/reszletek/<város>/index.html.

A „Hol nézhető meg” lista a site/filmek.json-ból jön (youtube, youtube_allo, linkek).

    uv run python tools/forras_oldalak.py             # oldalak újraírása
    uv run python tools/forras_oldalak.py --commons   # előbb a fotók szerzője és licence is
    uv run python tools/forras_oldalak.py --linkek    # a hivatkozások ellenőrzése (nem ír)

A hivatkozásszámokat a szkript osztja ki, az első említés sorrendjében. Hiányzó vagy fel nem
használt forrásnál hibával leáll. Az oldalban mindkét nyelv benne van, a html lang választ.
"""

import argparse
import html
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
DIR = SITE / "reszletek"
CACHE = DIR / "commons.json"
AGENT = {"User-Agent": "Mozilla/5.0 (compatible; source-page-builder/1.0)"}


def esc(s):
    return html.escape(str(s), quote=True)


def ket(hu, en=None):
    """Kétnyelvű szöveg; ha azonos, egyszer szerepel."""
    if en is None or en == hu:
        return esc(hu)
    return f'<span class="hu" lang="hu">{esc(hu)}</span><span class="en" lang="en">{esc(en)}</span>'


def link(url, inner):
    return f'<a href="{esc(urllib.parse.quote(url, safe=":/?#&=%()~+,;@!$*"))}">{inner}</a>'


def commons_url(name):
    return "https://commons.wikimedia.org/wiki/File:" + urllib.parse.quote(name, safe="(),!:;@$*")


def commons_files(data):
    return [m["commons"] for m in data["terkepek"] if "commons" in m] + [
        k for f in data["fotok"] for k in f["kepek"]
    ]


def clean_artist(value):
    s = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value))).strip()
    if m := re.search(r"Fortepan — ID \d+ ?: ?Adományozó/Donor: (.+?)\.?( archive copy.*)?$", s):
        return f"Fortepan / {m[1]}"
    return "Wikimedia Commons" if s in ("", "own photo") else s


def fetch_commons(names):
    """Szerző és licenc a Commons API-ból; a nem létező fájl hiba."""
    names, meta = sorted(set(names)), {}
    for i in range(0, len(names), 40):
        q = urllib.parse.urlencode(
            {
                "action": "query",
                "format": "json",
                "formatversion": 2,
                "prop": "imageinfo",
                "iiprop": "extmetadata",
                "iiextmetadatafilter": "Artist|LicenseShortName",
                "titles": "|".join("File:" + n for n in names[i : i + 40]),
            }
        )
        req = urllib.request.Request("https://commons.wikimedia.org/w/api.php", q.encode(), AGENT)
        res = json.load(urllib.request.urlopen(req, timeout=60))["query"]
        norm = {n["to"]: n["from"] for n in res.get("normalized", [])}
        for p in res["pages"]:
            if "imageinfo" not in p:
                raise SystemExit(f"Nincs ilyen fájl a Commonson: {p['title']}")
            m = p["imageinfo"][0]["extmetadata"]
            meta[norm.get(p["title"], p["title"])[5:]] = {
                "szerzo": clean_artist(m.get("Artist", {}).get("value", "")),
                "licenc": m.get("LicenseShortName", {}).get("value", ""),
            }
    return meta


def number_sources(data):
    """{kulcs: (szám, [hivatkozó állítások])} az első említés sorrendjében."""
    nums, uses = {}, {}
    for i, a in enumerate(data["allitasok"], 1):
        for k in a["forras"] + a.get("megj_forras", []):
            if k not in data["szovegek"]:
                raise SystemExit(f"{data['varos']}: ismeretlen forrás: {k}")
            nums.setdefault(k, len(nums) + 1)
            uses.setdefault(k, [])
            if i not in uses[k]:
                uses[k].append(i)
        if not a["forras"]:
            raise SystemExit(f"{data['varos']}: forrás nélküli állítás: {a['hu']}")
    if unused := set(data["szovegek"]) - set(nums):
        raise SystemExit(f"{data['varos']}: fel nem használt forrás: {sorted(unused)}")
    return nums, uses


PLATFORMS = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "facebook": "Facebook",
    "substack": "Substack",
    "reddit": "Reddit",
}


def watch_links(slug):
    """A film összes nyilvános helye a filmek.json szerint; ismeretlen platform hiba."""
    items = []
    for f in json.loads((SITE / "filmek.json").read_text())["filmek"]:
        if f.get("reszletek") != f"reszletek/{slug}/":
            continue
        if f.get("youtube"):
            url = f"https://www.youtube.com/watch?v={f['youtube']}"
            items.append(link(url, "YouTube") + f" ({ket('fekvő', 'landscape')})")
        if f.get("youtube_allo"):
            url = f"https://www.youtube.com/shorts/{f['youtube_allo']}"
            items.append(link(url, "YouTube Shorts") + f" ({ket('álló', 'portrait')})")
        links = f.get("linkek", {})
        if unknown := set(links) - set(PLATFORMS):
            raise SystemExit(f"{slug}: ismeretlen platform: {sorted(unknown)}")
        items += [link(links[k], name) for k, name in PLATFORMS.items() if links.get(k)]
    if not items:
        raise SystemExit(f"{slug}: nincs nézhető film a filmek.json-ban")
    return "\n".join(f"<li>{i}</li>" for i in items)


def render(slug, data, meta):
    nums, uses = number_sources(data)

    def cites(keys):
        refs = "".join(f'<a href="#f{nums[k]}">[{nums[k]}]</a>' for k in keys)
        return f"<sup>{refs}</sup>" if refs else ""

    claims = []
    for i, a in enumerate(data["allitasok"], 1):
        head = f"<h3>{ket(a['felirat'], a['caption'])}</h3>" if "felirat" in a else ""
        note = ""
        if "megj_hu" in a:
            sups = cites(a.get("megj_forras", []))
            note = f'<p class="note">{ket(a["megj_hu"], a["megj_en"])}{sups}</p>'
        claims.append(
            f'<li id="a{i}"><div class="year">{ket(a["ev"], a.get("ev_en"))}</div><div>{head}'
            f"<p>{ket(a['hu'], a['en'])}{cites(a['forras'])}</p>{note}</div></li>"
        )

    maps = []
    for m in data["terkepek"]:
        url = commons_url(m["commons"]) if "commons" in m else m["url"]
        host = esc(m.get("hol", "Wikimedia Commons"))
        maps.append(
            f'<li><span class="when">{ket(m["ev"], m.get("ev_en"))}</span> '
            f"<span>{link(url, ket(m['hu'], m['en']))}, {host}</span></li>"
        )

    photos = []
    for f in data["fotok"]:
        items = []
        for k in f["kepek"]:
            items.append(
                f"{link(commons_url(k), esc(meta[k]['szerzo']))} ({esc(meta[k]['licenc'])})"
            )
        items += [link(e["url"], ket(e["hu"], e["en"])) for e in f.get("egyeb", [])]
        photos.append(f"<li><b>{ket(f['hu'], f['en'])}</b> {', '.join(items)}</li>")

    refs = []
    for k in nums:
        s = data["szovegek"][k]
        claims_of = [(i, data["allitasok"][i - 1]) for i in uses[k]]
        back = " ".join(f'<a href="#a{i}">{ket(a["ev"], a.get("ev_en"))}</a>' for i, a in claims_of)
        refs.append(
            f'<li id="f{nums[k]}">{link(s["url"], esc(s["cim"]))} '
            f'<span class="back">↑ {back}</span></li>'
        )

    extra = [f"<li>{link(e['url'], ket(e['hu'], e['en']))}</li>" for e in data["adatok"]]
    v = data["varos"]
    if missing := [k for k in ("keszito", "ai_hu", "ai_en") if not data.get(k)]:
        raise SystemExit(f"{v}: hiányzó készítő vagy AI: {missing}")
    maker = ket(data["keszito"], data.get("keszito_en"))
    if data.get("linkedin"):
        maker = link(data["linkedin"], maker)
    parts = {
        "VAROS": esc(v),
        "SLUG": slug,
        "KESZITO": maker,
        "AI": ket(data["ai_hu"], data["ai_en"]),
        "LINKEK": watch_links(slug),
        "ALLITASOK": "\n".join(claims),
        "TERKEPEK": "\n".join(maps),
        "FOTOK_BEV": ket(data["fotok_bev_hu"], data["fotok_bev_en"]),
        "FOTOK": "\n".join(photos),
        "SZOVEGEK": "\n".join(refs),
        "ADATOK": "\n".join(extra),
    }
    page = (DIR / "sablon.html").read_text()
    return re.sub(r"\{\{(\w+)\}\}", lambda m: parts[m[1]], page)


def cities():
    return {p.stem: json.loads(p.read_text()) for p in sorted(DIR.glob("*.json")) if p != CACHE}


def check_links(all_data, meta):
    urls = {commons_url(n) for n in meta}
    for d in all_data.values():
        urls |= {s["url"] for s in d["szovegek"].values()} | {e["url"] for e in d["adatok"]}
        urls |= {m["url"] for m in d["terkepek"] if "url" in m}
        urls |= {e["url"] for f in d["fotok"] for e in f.get("egyeb", [])}

    def status(u):
        q = urllib.parse.quote(u, safe=":/?#&=%()~+,;@!$*")
        try:
            return urllib.request.urlopen(
                urllib.request.Request(q, headers=AGENT), timeout=30
            ).status, u
        except Exception as e:  # a hiba fajtája a kimenetben látszik
            return getattr(e, "code", repr(e)), u

    # a Commons-fájlok létezését a --commons már ellenőrizte
    with ThreadPoolExecutor(12) as pool:
        bad = [
            r
            for r in pool.map(status, sorted(u for u in urls if "commons.wiki" not in u))
            if r[0] != 200
        ]
    for code, u in bad:
        print(code, u)
    print(f"{len(bad)} gyanús hivatkozás")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--commons", action="store_true")
    ap.add_argument("--linkek", action="store_true")
    args = ap.parse_args()
    data = cities()
    if args.commons:
        meta = fetch_commons([n for d in data.values() for n in commons_files(d)])
        CACHE.write_text(json.dumps(meta, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    meta = json.loads(CACHE.read_text())
    if args.linkek:
        return check_links(data, meta)
    for slug, d in data.items():
        out = DIR / slug / "index.html"
        out.parent.mkdir(exist_ok=True)
        out.write_text(render(slug, d, meta))
        print(out.relative_to(SITE.parent))


if __name__ == "__main__":
    main()
