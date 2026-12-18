"""Műemlék-referenciák közös elemei: OSM-elem kiválasztása, forrás-URL-ek, markdown-render.

A városi adapter (``szfv_landmark_refs.py``, ``sydney_landmark_refs.py``) tartja a műemléklistát
(kulcs → Wikipédia-cím), a Wikidata-tulajdonságok bővítését, az OSM-címkelistát és a képválogatást;
ide a valóban közös rész került: a ``docs/<város>-muemlek-referenciak.md`` generált része a JSON-ból
(a városi szövegek a ``render`` ``cfg`` szótárából), az OSM-elem kiválasztása és a forrás-URL-ek.
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import json
import re
import sys
import urllib.parse
from pathlib import Path


def fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:g}".replace(".", ",")
    return (
        str(v).replace(".", ",")
        if isinstance(v, int) is False and re.fullmatch(r"[\d.]+", str(v))
        else str(v)
    )


def flag(f: str) -> str:
    kind = f.split(":", 1)[0].strip()
    rest = f.split(":", 1)[1].strip() if ":" in f else ""
    return f"[{kind}{': ' + rest if rest else ''}]"


def quote(s: str) -> str:
    return urllib.parse.quote(s)


def apply_osm(lm: dict, osm: dict | None, keep_tags: bool = False) -> None:
    """A kiválasztott OSM-elem középpontja és befoglaló téglalapja a műemlék-rekordba."""
    if not osm:
        return
    lm["lat"], lm["lon"] = osm.get("lat"), osm.get("lon")
    if "length_m" in osm:
        lm["footprint"] = {
            "length_m": osm["length_m"],
            "width_m": osm["width_m"],
            "axis_deg": osm["axis_deg"],
            "source": f"OSM {osm['osm']} min. befoglaló téglalap",
        }
    if keep_tags:
        lm["osm_tags"] = {k: v for k, v in osm.get("tags", {}).items() if k != "name"}


def pick_osm(lm: dict, refs_entry: dict, pool_keys: tuple[str, ...], want: str | None) -> dict | None:
    """A kívánt ``osm_id`` elem a medencéből; ha nincs kívánt id, a legnagyobb ``osm`` elem
    (és az id a rekordba kerül)."""
    pool = [c for k in pool_keys for c in refs_entry.get(k, [])]
    osm = next((c for c in pool if c["osm"] == want), None)
    if osm is None and not want and refs_entry.get("osm"):
        osm = refs_entry["osm"][0]
        lm["osm_id"] = osm["osm"]
    return osm


def render(doc_path: Path, out_path: Path, head_path: Path, cfg: dict) -> None:
    """A ``docs/<város>-muemlek-referenciak.md`` landmarkonkénti része a JSON-ból; a bevezető a
    ``head_path`` fájlból (kézzel írt fej, a ``<!-- GENERATED -->`` sorig).

    ``cfg``: ``tool`` (a generáló parancs, a megjegyzéshez), ``photo_note`` (a képlista bevezetője),
    ``no_photo`` (a kép nélküli sor), ``extra_rows`` (a Wikidata-sor utáni mezők:
    ``{"field", "label", "fmt"}`` vagy ``{"field", "label", "tags": true}``)."""
    doc = json.loads(doc_path.read_text())
    head = head_path.read_text().split("<!-- GENERATED -->")[0]
    L = [
        head.rstrip() + "\n",
        "<!-- GENERATED -->",
        f"<!-- Az alábbi rész generált: python3 -I {cfg['tool']} render -->",
        "",
    ]
    L += [
        "## Összefoglaló táblázat",
        "",
        "| # | Landmark | OSM | Középpont (lat, lon) | Alaprajz (OSM-téglalap) | Magasság "
        "| Építés |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, lm in enumerate(doc["landmarks"], 1):
        fp = lm.get("footprint") or {}
        fps = f"{fmt(fp['length_m'])} × {fmt(fp['width_m'])} m, {fp['axis_deg']}°" if fp else "–"
        ll = f"{lm['lat']:.5f}, {lm['lon']:.5f}" if lm.get("lat") else "–"
        by = lm.get("built_years") or []
        kind = lm["height_flag"].split(":")[0].strip()
        years = f"{by[0]}–{by[-1]}" if len(by) > 1 and by[0] != by[-1] else (by or ["–"])[0]
        L.append(
            f"| {i} | [{lm['name']}](#{lm['key'].replace('_', '-')}) | {lm.get('osm_id', '–')} "
            f"| {ll} | {fps} | {fmt(lm['height_m'])} m [{kind}] | {years} |"
        )
    L.append("")
    for lm in doc["landmarks"]:
        L += [f'<a id="{lm["key"].replace("_", "-")}"></a>', f"## {lm['name']}", ""]
        L += ["| Mező | Érték |", "|---|---|"]
        L.append(f"| OSM | {lm.get('osm_id', '–')} |")
        L.append(f"| Wikidata | {lm.get('wikidata', '–')} |")
        for row in cfg.get("extra_rows", []):
            v = lm.get(row["field"])
            if not v:
                continue
            if row.get("tags"):
                L.append(f"| {row['label']} | " + ", ".join(f"`{k}={x}`" for k, x in v.items()) + " |")
            else:
                L.append(f"| {row['label']} | " + row["fmt"].format(v=v) + " |")
        if lm.get("lat"):
            L.append(f"| Középpont | {lm['lat']:.6f}, {lm['lon']:.6f} |")
        fp = lm.get("footprint")
        if fp:
            L.append(
                "| Alaprajz (OSM min. téglalap) | "
                f"{fmt(fp['length_m'])} × {fmt(fp['width_m'])} m, "
                f"hossztengely {fp['axis_deg']}° (É=0, K=90) |"
            )
        L.append(f"| Magasság | **{fmt(lm['height_m'])} m** {flag(lm['height_flag'])} |")
        L.append(f"| Tervező | {lm.get('architect', '–')} |")
        for k, (v, f) in lm.get("dims", {}).items():
            L.append(f"| `{k}` | {fmt(v)} {flag(f)} |")
        for k, (rgb, f) in lm.get("colors", {}).items():
            L.append(f"| szín `{k}` | RGB {tuple(rgb)} {flag(f)} |")
        L += ["", f"**Forma.** {lm['shape']}", "", "**Építési szakaszok.**", ""]
        for st in lm.get("stages", []):
            L.append(f"- **{st['year']}** – {st['what']} {flag(st['flag'])}")
        if lm.get("video_note"):
            L += ["", f"**A videóhoz.** {lm['video_note']}"]
        im = lm.get("images") or {}
        L += ["", f"**Referenciaképek** ({cfg['photo_note']}):", ""]
        for x in im.get("photos", []):
            meta = ", ".join(
                z for z in (x.get("license"), x.get("author"), x.get("px"), x.get("note")) if z
            )
            L.append(f"- [{x['file'][5:]}]({x['page']}) – {meta}")
        if not im.get("photos"):
            L.append(cfg["no_photo"])
        if im.get("construction"):
            L += ["", "Építés közben:", ""]
            L += [
                f"- [{x['file'][5:]}]({x['page']}) – {x.get('license')}" for x in im["construction"]
            ]
        if im.get("plans"):
            L += ["", "Tervrajz / metszet / SHR-határrajz:", ""]
            L += [f"- [{x['file'][5:]}]({x['page']}) – {x.get('license')}" for x in im["plans"]]
        L += ["", "**Források:** " + " · ".join(f"<{u}>" for u in lm.get("source_urls", [])), ""]
    out_path.write_text("\n".join(L) + "\n")
    print(f"kész: {out_path}", file=sys.stderr)
