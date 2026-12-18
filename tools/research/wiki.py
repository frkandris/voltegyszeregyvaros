"""Wikipédia-szövegek és weboldalak letöltése a kutatáshoz.

- ``fetch_extracts``: szócikkek sima szövege (és koordinátája) fájlba. Két tárolási elrendezés:
  ``prefixed`` (``<nyelv>_<cím>.txt``, az első sor ``COORD lat lon``; a ``search:`` előtagú tétel az
  első találatot tölti le) és ``coords_json`` (``<cím>.txt`` + ``coords.json``).
- ``fetch_wikitext``: egy szócikk nyers wikitextje (``<nyelv>_<cím>.wiki``).
- ``to_text`` / ``fetch_web_text``: weboldal sima szöveggé alakítása (kódolás-kitalálás, címkék és
  szkriptek eltávolítása).
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
from pathlib import Path

from . import web, wikipedia


def fetch_extracts(
    out: str,
    lang: str,
    items: list[str],
    layout: str = "prefixed",
    ua: str = web.UA_BOT,
    log=print,
) -> None:
    os.makedirs(out, exist_ok=True)
    coords_all: dict = {}
    cpath = os.path.join(out, "coords.json")
    if layout == "coords_json" and os.path.exists(cpath):
        with open(cpath, encoding="utf-8") as f:
            coords_all = json.load(f)
    for it in items:
        title = it
        if layout == "prefixed" and it.startswith("search:"):
            try:
                hits = wikipedia.search(lang, it[7:], ua=ua)
            except urllib.error.HTTPError as e:
                log(f"-- HTTP {e.code}: {it}")
                continue
            if not hits:
                log(f"-- nincs találat: {it}")
                continue
            title = hits[0]
            log(f"   {it} -> {hits}")
        try:
            real, text, coords = wikipedia.extract(lang, title, ua=ua)
        except urllib.error.HTTPError as e:
            log(f"-- HTTP {e.code}: {title}")
            continue
        if real is None:
            log(f"-- hiányzik: {title}" if layout == "prefixed" else f"HIÁNYZIK: {title}")
            continue
        if layout == "prefixed":
            fn = os.path.join(out, f"{lang}_{wikipedia.safe_name(real)}.txt")
            with open(fn, "w", encoding="utf-8") as f:
                if coords:
                    f.write(f"COORD {coords.get('lat')} {coords.get('lon')}\n")
                f.write(text)
            log(f"OK {real} ({len(text)} kar.) {coords.get('lat', '')} {coords.get('lon', '')}")
        else:
            fname = re.sub(r"[^\w.-]+", "_", real) + ".txt"
            with open(os.path.join(out, fname), "w", encoding="utf-8") as f:
                f.write(text)
            c = coords or {}
            coords_all[real] = {"query": it, "lat": c.get("lat"), "lon": c.get("lon"), "file": fname}
            log(f"{real}: {len(text)} kar., koord={c.get('lat')},{c.get('lon')}")
    if layout == "coords_json":
        with open(cpath, "w", encoding="utf-8") as f:
            json.dump(coords_all, f, ensure_ascii=False, indent=1)


def fetch_wikitext(title: str, lang: str, out: str, ua: str = web.UA_BOT) -> tuple[str, int]:
    os.makedirs(out, exist_ok=True)
    real, text = wikipedia.wikitext(lang, title, ua=ua)
    path = os.path.join(out, f"{lang}_{wikipedia.safe_name(real)}.wiki")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path, len(text)


def to_text(raw: bytes, ctype: str) -> str:
    m = re.search(r"charset=([\w-]+)", ctype or "")
    m = m or re.search(rb'charset=["\']?([\w-]+)', raw[:3000])
    encs = []
    if m:
        cs = m.group(1)
        encs.append(cs.decode() if isinstance(cs, bytes) else cs)
    encs += ["utf-8", "iso-8859-2", "cp1250"]
    for enc in encs:
        try:
            t = raw.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        t = raw.decode("utf-8", "replace")
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</tr>|</div>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def fetch_web_text(out: str, pairs: list[str], client: web.Client | None = None, log=print) -> None:
    """``név=URL`` párok letöltése böngésző-UA-val; a szöveg ``<név>.txt`` (első sor az URL)."""
    os.makedirs(out, exist_ok=True)
    client = client or web.DEFAULT
    for pair in pairs:
        name, url = pair.split("=", 1)
        try:
            raw, code, ctype = client.request(url, ua=web.UA_BROWSER, min_interval=0.0, retries=1)
        except urllib.error.HTTPError as e:
            log(f"-- {name}: HTTP {e.code} {url}")
            continue
        except Exception as e:  # noqa: BLE001 - hálózati hiba, a többi URL-lel folytatjuk
            log(f"-- {name}: {e} {url}")
            continue
        text = to_text(raw, ctype)
        Path(out, f"{name}.txt").write_text(url + "\n" + text, encoding="utf-8")
        log(f"OK {name}: HTTP {code}, {len(text)} kar.")
