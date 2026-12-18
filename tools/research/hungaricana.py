"""Hungaricana Térképtár (maps.hungaricana.hu): keresés és rekord-metaadatok.

Csak a nyilvános oldalak (bejelentkezés nélkül) és a nyilvános, legfeljebb 512 px-es bélyegkép
(``static-cdn.hungaricana.hu/tile/thumb/…``). A nagyfelbontású csempék URL-je a nézőben titkosított:
azt nem kerüljük meg, a részleteket a böngészős nézőben nézzük meg.
"""

# ruff: noqa: E501 – hosszú forrás-URL-ek és adatsorok
from __future__ import annotations

import html
import re
import urllib.parse

from . import web

HG = "https://maps.hungaricana.hu"
HG_THUMB = "https://static-cdn.hungaricana.hu/tile/thumb/maps/"
HG_SIZE = "https://static-cdn.hungaricana.hu/tile/imagesize/maps/"


def _txt(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def search(query: str, max_pages: int = 10, client: web.Client | None = None) -> list[dict]:
    """Keresés a Térképtárban; találatonként rekord-URL, cím és a bélyegkép ``.ecw``-útvonala."""
    out, seen = [], set()
    url = HG + "/hu/search/results/?" + urllib.parse.urlencode({"query": query})
    client = client or web.DEFAULT
    first = client.get(url, ua=web.UA_BROWSER, min_interval=1.5).decode("utf-8", "replace")
    m = re.search(r"\?list=([A-Za-z0-9=_-]+)", first)
    lst = m.group(1) if m else None
    for page in range(1, max_pages + 1):
        if page == 1 and lst is None:
            t = first
        else:
            t = client.get(
                f"{HG}/hu/search/results/?list={lst}&per_page=100&page={page}",
                ua=web.UA_BROWSER,
                min_interval=1.5,
            ).decode("utf-8", "replace")
        n0 = len(out)
        # találati blokkok: rekordlink + cím; a bélyegkép a blokkban
        for blk in re.split(r'(?=<div[^>]+class="[^"]*\bresult\b)', t):
            mm = re.search(r'href="(?:https?:)?//maps\.hungaricana\.hu/hu/([A-Za-z]+)/(\d+)/', blk)
            if not mm:
                continue
            key = f"{mm.group(1)}/{mm.group(2)}"
            if key in seen:
                continue
            seen.add(key)
            th = re.search(r"tile/thumb/maps/([^\"']+\.ecw)", blk)
            title = re.search(r"<h\d[^>]*>(.*?)</h\d>", blk, re.S)
            out.append(
                {
                    "key": key,
                    "url": f"{HG}/hu/{key}/",
                    "title": _txt(title.group(1)) if title else "",
                    "ecw": th.group(1) if th else "",
                }
            )
        if len(out) == n0:
            break
    return out


def record(key: str, client: web.Client | None = None) -> dict:
    """A rekordoldal metaadatai (Jelzet, Főcím, Keletkezés éve, Méretarány, Tartalmi leírás …)."""
    t = (client or web.DEFAULT).get(f"{HG}/hu/{key}/", ua=web.UA_BROWSER, min_interval=1.5).decode("utf-8", "replace")
    i = t.find("record-metadata-table")
    meta = {}
    if i >= 0:
        seg = t[i : i + 20000]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", seg, re.S):
            cells = [_txt(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
            cells = [c for c in cells if c]
            if len(cells) >= 2:
                meta[cells[0]] = " ".join(cells[1:])[:600]
        for k, v in re.findall(r"([A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű ]+)\s*</[^>]+>\s*:\s*([^<]+)", seg):
            meta.setdefault(k.strip(), _txt(v))
        flat = _txt(seg)
        for key, pat in (
            ("Kiadó", r"Kiadó\s*:\s*(.{0,90}?)(?:Szerzeményszám|Nyomda|$)"),
            ("Készítő", r"Készítő\s*:\s*(.{0,60}?)(?:Technikai|Kiadó|$)"),
            ("Keletkezés éve", r"Keletkezés éve\s*:\s*(\S+)"),
        ):
            m = re.search(pat, flat)
            if m and key not in meta:
                meta[key] = m.group(1).strip()
    tt = re.search(r"<title>(.*?)</title>", t, re.S)
    meta["_title"] = _txt(tt.group(1)) if tt else ""
    return meta
