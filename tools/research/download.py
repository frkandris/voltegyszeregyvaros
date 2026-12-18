"""Kiválasztott történeti térképek letöltése.

Két forrásmód, közös mentéssel (meglévő, nem üres fájlt nem tölt le újra):

- ``selection`` (spec ``download.selection``): ``[id, forrás]`` párok, a forrás Commons-fájlcím
  (``File:…``, a ≤ 3000 px-es bélyegkép) vagy közvetlen URL (a ``{NÉV}`` helyőrzőket a
  ``download.bases`` bővíti ki). ``<id>.<kiterjesztés>`` néven kerül a kimeneti mappába.
- ``catalog``: a ``docs/<város>-terkepek.csv`` + ``catalog_meta.json`` ``--ids`` tételei
  (``<id>.jpg``), Commons-bélyegkép vagy David Rumsey-lap a Luna IIIF-szolgáltatásból
  (``--region``-nel csak egy kivágás); a CSV ``downloaded_path`` oszlopát kitölti.

A letöltés nem megbízható adat: csak a ``tools/sydney_map_view.py`` (Pillow, ``-I``) nyitja meg.
"""

from __future__ import annotations

import csv
import json
import os
import pathlib
import sys

from . import commons, web


def expand_source(src: str, bases: dict) -> str:
    for k, v in bases.items():
        src = src.replace("{" + k + "}", v)
    return src


def download_selection(
    spec: dict, out: pathlib.Path, only: set[str] | None = None, client: web.Client | None = None,
    log=print, err=lambda *a: print(*a, file=sys.stderr),
) -> None:
    d = spec["download"]
    bases = d.get("bases", {})
    only = only or set()
    out.mkdir(parents=True, exist_ok=True)
    sel = [(i, expand_source(s, bases)) for i, s in d["selection"] if not only or i in only]
    files = [s for _, s in sel if s.startswith("File:")]
    info = commons.info(files, client=client) if files else {}
    client = client or web.DEFAULT
    for i, s in sel:
        url = (
            (info.get(s, {}).get("thumb") or info.get(s, {}).get("url"))
            if s.startswith("File:")
            else s
        )
        if not url:
            err("nincs URL:", i, s)
            continue
        ext = pathlib.Path(url.split("?")[0]).suffix.lower() or ".jpg"
        dst = out / f"{i}{ext}"
        if dst.exists() and dst.stat().st_size > 0:
            continue
        try:
            dst.write_bytes(
                client.get(url, ua=web.UA_BOT if "wikimedia" in url else web.UA_BROWSER,
                           timeout=300)
            )
            log(f"ok {i} {dst.stat().st_size // 1024} KB")
        except Exception as e:  # noqa: BLE001
            err("hiba", i, url, e)


def rumsey_iiif(rid: str, region: str | None, max_px: int, client: web.Client | None = None) -> str:
    """Luna IIIF-URL egy Rumsey-laphoz (a régió hányadban, a méret ``max_px`` széles)."""
    luna = "RUMSEY~8~1~" + "~".join(rid.split("-")[-2:])
    base = f"https://www.davidrumsey.com/luna/servlet/iiif/{luna}"
    if not region:
        return f"{base}/full/{max_px},/0/default.jpg"
    info = (client or web.DEFAULT).get_json(base + "/info.json", min_interval=1.0)
    x0, y0, x1, y1 = map(float, region.split(","))
    w, h = info["width"], info["height"]
    box = f"{int(x0 * w)},{int(y0 * h)},{int((x1 - x0) * w)},{int((y1 - y0) * h)}"
    return f"{base}/{box}/{min(max_px, int((x1 - x0) * w))},/0/default.jpg"


def download_catalog(
    catalog: str, meta_path: str, dest: str, ids: list[str], max_px: int = 3000,
    region: str | None = None, client: web.Client | None = None, log=print,
) -> None:
    client = client or web.DEFAULT
    with open(catalog, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    os.makedirs(dest, exist_ok=True)
    by_id = {r["id"]: r for r in rows}
    for rid in ids:
        r, m = by_id.get(rid), meta.get(rid)
        if not r or not m or not m.get("file_url"):
            log(f"{rid}: nincs a katalógusban / nincs fájl-URL")
            continue
        suffix = ""
        if region:
            if not rid.startswith("rum-"):
                log(f"{rid}: --region csak Rumsey-lapra")
                continue
            suffix = "_r" + "-".join(region.split(",")[:2])
        path = os.path.join(dest, f"{rid}{suffix}.jpg")
        if not os.path.exists(path):
            if rid.startswith("cmn-"):
                w = min(int(m.get("width") or max_px), max_px)
                url = commons.thumb_url(rid[4:], w, client)
            else:
                url = rumsey_iiif(rid, region, max_px, client)
            try:
                data = client.get(url, min_interval=1.0, timeout=180, retries=3, backoff=5,
                                  net_backoff=3)
            except Exception as e:  # noqa: BLE001
                log(f"{rid}: HIBA {e}")
                continue
            with open(path, "wb") as f:
                f.write(data)
        if not suffix:
            r["downloaded_path"] = os.path.relpath(path)
        log(f"{rid}: {os.path.getsize(path) // 1024} KB")
    with open(catalog, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
