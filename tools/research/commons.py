"""Wikimedia Commons API: kategóriatagok, keresés, képinfó, bélyegkép-URL."""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import html
import re

from . import web

API = "https://commons.wikimedia.org/w/api.php"
# a régi szfv_maps_common.get alapértéke: a kategória-, kereső- és képinfó-hívások 2 s közzel
DEFAULT_INTERVAL = 2.0
EXTMETA_FILTER = "DateTimeOriginal|LicenseShortName|ImageDescription|Artist"


def strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", html.unescape(s)).strip()


def api(client: web.Client | None = None, *, min_interval: float | None = None, **params) -> dict:
    params.setdefault("format", "json")
    kw = {"min_interval": DEFAULT_INTERVAL if min_interval is None else min_interval}
    return (client or web.DEFAULT).get_json(web.api_url(API, **params), **kw)


def category(cat: str, kind: str = "file", client: web.Client | None = None) -> list[str]:
    """A kategória ``file`` vagy ``subcat`` tagjai (címek)."""
    out, cont = [], {}
    while True:
        d = api(
            client,
            action="query",
            list="categorymembers",
            cmtitle="Category:" + cat,
            cmtype=kind,
            cmlimit=500,
            **cont,
        )
        out += [m["title"] for m in d.get("query", {}).get("categorymembers", [])]
        if "continue" not in d:
            return out
        cont = {"cmcontinue": d["continue"]["cmcontinue"]}


def search(q: str, limit: int = 100, client: web.Client | None = None) -> list[str]:
    d = api(client, action="query", list="search", srsearch=q, srnamespace=6, srlimit=limit)
    return [m["title"] for m in d.get("query", {}).get("search", [])]


def info(titles: list[str], thumb_px: int = 3000, client: web.Client | None = None) -> dict:
    """Képinfó (méret, URL, bélyegkép ≤ ``thumb_px``, licenc, dátum, leírás) címenként."""
    out = {}
    for i in range(0, len(titles), 40):
        d = api(
            client,
            action="query",
            titles="|".join(titles[i : i + 40]),
            prop="imageinfo",
            iiprop="url|size|extmetadata",
            iiurlwidth=thumb_px,
        )
        for p in d.get("query", {}).get("pages", {}).values():
            ii = (p.get("imageinfo") or [{}])[0]
            em = ii.get("extmetadata", {})

            def val(k, em=em):
                return _tags(em.get(k, {}).get("value", ""))

            out[p["title"]] = {
                "pageid": p.get("pageid"),
                "width": ii.get("width"),
                "height": ii.get("height"),
                "url": ii.get("url"),
                "thumb": ii.get("thumburl"),
                "page": ii.get("descriptionurl"),
                "license": val("LicenseShortName"),
                "date": val("DateTimeOriginal"),
                "artist": val("Artist"),
                "desc": val("ImageDescription")[:300],
            }
    return out


def search_pages(
    query: str, limit: int, client: web.Client | None = None, min_interval: float | None = 0.4
) -> list[dict]:
    """``generator=search`` találatok (kategóriákkal és képinfóval), ``limit`` oldalig."""
    out, cont = [], {}
    while len(out) < limit:
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": 6,
            "gsrlimit": 50,
            "prop": "imageinfo|categories",
            "cllimit": "max",
            "clshow": "!hidden",
            "iiprop": "url|size|extmetadata",
            "iiextmetadatafilter": EXTMETA_FILTER,
        }
        params.update(cont)
        js = api(client, min_interval=min_interval, **params)
        out.extend(js.get("query", {}).get("pages", {}).values())
        if "continue" not in js:
            break
        cont = dict(js["continue"])
    return out[:limit]


def pages_by_ids(
    pageids: list[str], client: web.Client | None = None, min_interval: float | None = 0.4
) -> list[dict]:
    """Megnevezett fájlok (page id) oldalai képinfóval és kategóriákkal."""
    js = api(
        client,
        min_interval=min_interval,
        action="query",
        format="json",
        pageids="|".join(pageids),
        prop="imageinfo|categories",
        cllimit="max",
        clshow="!hidden",
        iiprop="url|size|extmetadata",
        iiextmetadatafilter=EXTMETA_FILTER,
    )
    return list(js.get("query", {}).get("pages", {}).values())


def thumb_url(pageid: str, width: int, client: web.Client | None = None) -> str:
    """Egy fájl (page id) ``width`` széles bélyegkép-URL-je (különben az eredeti)."""
    d = api(
        client,
        min_interval=0.5,  # a régi Sydney-get alapértéke
        action="query",
        format="json",
        pageids=pageid,
        prop="imageinfo",
        iiprop="url",
        iiurlwidth=width,
    )
    ii = d["query"]["pages"][pageid]["imageinfo"][0]
    return ii.get("thumburl") or ii["url"]


# --- kategória-böngészés (műemlék-képjelöltekhez) ---------------------------------------------------


def cat_files(cat: str, limit: int = 400, client: web.Client | None = None) -> list[str]:
    files, cont = [], {}
    while len(files) < limit:
        d = web.jget(
            API,
            client,
            action="query",
            list="categorymembers",
            cmtitle=f"Category:{cat}",
            cmtype="file",
            cmlimit=200,
            format="json",
            **cont,
        )
        files += [m["title"] for m in d["query"]["categorymembers"]]
        if "continue" not in d:
            break
        cont = {"cmcontinue": d["continue"]["cmcontinue"]}
    return files


def subcats(cat: str, client: web.Client | None = None) -> list[str]:
    d = web.jget(
        API,
        client,
        action="query",
        list="categorymembers",
        cmtitle=f"Category:{cat}",
        cmtype="subcat",
        cmlimit=200,
        format="json",
    )
    return [m["title"].split(":", 1)[1] for m in d["query"]["categorymembers"]]


def file_info(titles: list[str], client: web.Client | None = None) -> dict:
    """Képjellemzők címenként: méret, MIME, URL, oldal, szerző, licenc, dátum."""
    out = {}
    for i in range(0, len(titles), 50):
        d = web.jget(
            API,
            client,
            action="query",
            titles="|".join(titles[i : i + 50]),
            prop="imageinfo",
            iiprop="url|size|extmetadata|mime",
            format="json",
            formatversion=2,
        )
        for p in d["query"]["pages"]:
            if "imageinfo" not in p:
                continue
            ii = p["imageinfo"][0]
            md = ii.get("extmetadata", {})

            def g(k, md=md):
                return re.sub(r"<[^>]+>", "", md.get(k, {}).get("value", "")).strip()

            out[p["title"]] = {
                "w": ii.get("width"),
                "h": ii.get("height"),
                "mime": ii.get("mime"),
                "url": ii.get("url"),
                "page": ii.get("descriptionurl"),
                "author": g("Artist")[:80],
                "license": g("LicenseShortName"),
                "date": g("DateTimeOriginal")[:20],
            }
    return out
