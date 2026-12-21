"""Iterációnéző: egy város összes változata egy helyben megnyitható oldalon.

Használat:
    uv run python tools/iteraciok.py budapest
    # → out/budapest/iteraciok.html

Végignézi az out/<város>/ alatti változatmappákat (v01, v02, …): a 3D-vázlatot (index.html),
a videókat (*.mp4) és a változat jegyzetét (notes.md, ha van), valamint a
cities/<város>/reviews/ alatti visszajelzéseket. A kimenet relatív linkekkel dolgozik, ezért
böngészőben fájlként is megnyitható, és a mappa együtt másolható vagy feltölthető.
"""

from __future__ import annotations

import argparse
import html
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _verzio_kulcs(p: Path) -> tuple[int, str]:
    m = re.search(r"\d+", p.name)
    return (int(m.group()) if m else 10**9, p.name)


def _md(szoveg: str) -> str:
    return f"<pre>{html.escape(szoveg.strip())}</pre>"


def epit(varos: str, root: Path = ROOT) -> Path:
    out_dir = root / "out" / varos
    if not out_dir.is_dir():
        raise SystemExit(f"Nincs még változat: {out_dir} (előbb: scripts/sketch.sh {varos} v01)")
    verziok = sorted(
        (d for d in out_dir.iterdir() if d.is_dir() and re.fullmatch(r"v\d+\w*", d.name)),
        key=_verzio_kulcs,
        reverse=True,
    )
    blokkok = []
    for d in verziok:
        reszek = [f"<h2 id='{d.name}'>{html.escape(d.name)}</h2>"]
        if (d / "index.html").exists():
            reszek.append(f"<p><a href='{d.name}/index.html'>3D-vázlat megnyitása</a></p>")
        for mp4 in sorted(d.glob("*.mp4")):
            rel = f"{d.name}/{mp4.name}"
            reszek.append(
                f"<figure><video src='{html.escape(rel)}' controls preload='metadata'></video>"
                f"<figcaption>{html.escape(mp4.name)}</figcaption></figure>"
            )
        if (d / "notes.md").exists():
            reszek.append(_md((d / "notes.md").read_text(encoding="utf-8")))
        blokkok.append("<section>" + "".join(reszek) + "</section>")

    reviews = root / "cities" / varos / "reviews"
    visszajelzes = ""
    if reviews.is_dir():
        for f in sorted(reviews.glob("*.md")):
            visszajelzes += f"<h3>{html.escape(f.name)}</h3>" + _md(f.read_text(encoding="utf-8"))

    menu = " · ".join(f"<a href='#{d.name}'>{d.name}</a>" for d in verziok)
    oldal = f"""<!DOCTYPE html>
<html lang="hu"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(varos)} – változatok</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 1000px; margin: 0 auto;
  padding: 24px; background: #f6f1e7; color: #1f1b16; }}
section {{ background: #fffdf8; border: 1px solid #e2d9c8; border-radius: 10px;
  padding: 8px 20px 16px; margin: 20px 0; }}
video {{ width: 100%; max-height: 70vh; background: #000; border-radius: 6px; }}
pre {{ white-space: pre-wrap; background: #efe6d6; padding: 12px; border-radius: 6px; }}
a {{ color: #9c3d1f; }}
</style></head><body>
<h1>{html.escape(varos)} – változatok</h1>
<p>A legfrissebb van felül. {menu or "Még nincs változat."}</p>
{"".join(blokkok)}
{"<section><h2>Visszajelzések</h2>" + visszajelzes + "</section>" if visszajelzes else ""}
</body></html>
"""
    cel = out_dir / "iteraciok.html"
    cel.write_text(oldal, encoding="utf-8")
    return cel


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("varos", help="a város azonosítója (a cities/ alatti mappa neve)")
    print(epit(ap.parse_args().varos))


if __name__ == "__main__":
    main()
