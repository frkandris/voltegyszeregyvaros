# ruff: noqa: E501
"""A három régi városmappa forráslistáinak (sources.csv) összeállítása a fő projekt kutatási anyagaiból.

Csak hivatkozásokat gyűjt (cím, link, kiadó, licenc, felhasználás); képet, térképfájlt, PDF-et nem másol.
Használat:
    python3 tools/import/build_sources.py --src /út/a/fő/projekthez --dst cities
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path
from urllib.parse import quote, unquote

HEAD = ["id", "jel", "tipus", "cim", "link", "gyujtemeny_kiado", "licenc", "felhasznalas"]
URL_RE = re.compile(r"https?://[^\s>\]`*]+")
# belső jelölések, amik nem kerülhetnek a nyilvános listába
SCRUB = [
    (re.compile(r"\s*\((?:kritika|issue)[^)]*\)", re.I), ""),
    (re.compile(r"\b[kK]\d{1,2}\b\.? ?(?:kör)?"), ""),
    (re.compile(r"#\d{2,4}"), ""),
    (re.compile(r"\[elemzés\]\s*"), ""),
    (re.compile(r"`[^`]*(?:tools|docs|data|config)/[^`]*`"), ""),
]


def scrub(text: str) -> str:
    text = text.replace("**", "").replace("`", "")
    for rx, rep in SCRUB:
        text = rx.sub(rep, text)
    return re.sub(r"\s+", " ", text).strip(" -–;,.")


def commons_url(title: str) -> str:
    name = title.removeprefix("File:").strip().replace(" ", "_")
    return "https://commons.wikimedia.org/wiki/File:" + quote(name, safe="_(),.-")


def classify(url: str, title: str = "") -> str:
    u = url.lower()
    if "commons.wikimedia.org/wiki/file:" in u:
        t = (title + unquote(u)).lower()
        if re.search(r"t[ée]rk[ée]p|map|lageplan|katonai|plan|chart|survey|atlas|metszet", t):
            return "térkép"
        return "fotó"
    if re.search(
        r"overpass|openstreetmap|overture|ghsl|ghs-built|terrain|microsoft|dlr|abs\.gov|arcgis|"
        r"geoportal|ksh\.hu|github\.com|zenodo|worldpop|data\.gov",
        u,
    ):
        return "adat"
    return "szöveg"


def host_name(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url)
    h = m.group(1).removeprefix("www.") if m else ""
    return {
        "hu.wikipedia.org": "Wikipédia (hu)",
        "en.wikipedia.org": "Wikipedia (en)",
        "de.wikipedia.org": "Wikipedia (de)",
        "commons.wikimedia.org": "Wikimedia Commons",
        "library.hungaricana.hu": "Hungaricana",
        "mek.oszk.hu": "Magyar Elektronikus Könyvtár",
    }.get(h, h)


def clean_url(url: str) -> str:
    url = url.rstrip(".,;:")
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return url


def title_from_url(url: str) -> str:
    parts = [unquote(p) for p in url.split("?")[0].rstrip("/").split("/")[3:]] or [url]
    seg = parts[-1]
    if len(seg) < 8 and len(parts) > 1:
        seg = parts[-2] + " / " + seg
    return seg.replace("_", " ")


class Collector:
    def __init__(self, prefix: str):
        self.prefix = prefix
        self.rows: list[dict] = []
        self.seen: set[str] = set()
        self.count: dict[str, int] = {}

    def add(self, tipus, cim, link, kiado="", licenc="", felhasznalas="", jel=""):
        link = clean_url(link.strip())
        if jel == "WP" and "nem érhető el" in cim.lower():
            return
        if not link or link in self.seen:
            return
        self.seen.add(link)
        letter = {"térkép": "m", "fotó": "f", "szöveg": "t", "adat": "a"}[tipus]
        n = self.count[letter] = self.count.get(letter, 0) + 1
        self.rows.append(
            {
                "id": f"{self.prefix}-{letter}{n:03d}",
                "jel": jel,
                "tipus": tipus,
                "cim": scrub(cim)[:220],
                "link": link,
                "gyujtemeny_kiado": scrub(kiado),
                "licenc": licenc.strip(),
                "felhasznalas": scrub(felhasznalas)[:300],
            }
        )

    def add_url(self, url, cim, jel="", felhasznalas="", kiado="", licenc=""):
        self.add(
            classify(url, cim),
            cim or title_from_url(url),
            url,
            kiado or host_name(url),
            licenc,
            felhasznalas,
            jel,
        )

    def write(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, HEAD)
            w.writeheader()
            w.writerows(self.rows)

    def stats(self):
        out = {}
        for r in self.rows:
            out[r["tipus"]] = out.get(r["tipus"], 0) + 1
        return out


def md_sources(
    doc: Path,
    col: Collector,
    felhasznalas: str,
    numbered_prefix: str = "",
    start_rx=r"^#{2,3} .*(Forr|Bibli)",
    stop_rx=r"^#{1,2} ",
):
    """A „Források” szakaszok felsorolásait olvassa: jel, cím, link."""
    if not doc.exists():
        return
    lines = doc.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines):
        if re.match(start_rx, lines[i]):
            j = i + 1
            block = []
            while j < len(lines) and not (
                re.match(stop_rx, lines[j]) and not re.match(start_rx, lines[j])
            ):
                block.append(lines[j])
                j += 1
            bullets, cur = [], ""
            for ln in block:
                if (re.match(r"^\s*(?:[-*]|\d+\.)\s", ln) or not ln.strip()) and cur:
                    bullets.append(cur)
                    cur = ""
                cur += " " + ln.strip()
            if cur.strip():
                bullets.append(cur)
            for b in bullets:
                for url in [clean_url(u) for u in URL_RE.findall(b)]:
                    pre = b[: b.index(url)]
                    m = re.search(r"\[\[?([^\]]{1,24})\]?\]", b) or re.match(
                        r"\s*(?:[-*]|\d+\.)?\s*\**([\w.\- ]{1,20}):", b
                    )
                    jel = m.group(1).strip() if m else ""
                    nm = re.match(r"\s*(\d+)\.\s", b)
                    if numbered_prefix and nm and not jel:
                        jel = numbered_prefix + nm.group(1)
                    head = re.sub(
                        r"^\s*(?:[-*]|\d+\.)\s*", "", b[: b.index(URL_RE.findall(b)[0])]
                    ).rstrip(" :")
                    head = re.sub(r"^\**\[[^\]]*\]\**\s*", "", head)
                    head = (
                        re.sub(r"^\**[\w.\- ]{1,20}:\**\s*", "", head)
                        if jel and not b.lstrip("-* ").startswith("[")
                        else head
                    )
                    tail = pre.split(" · ")[-1] if " · " in pre else ""
                    cim = scrub(head)
                    if not cim or cim == jel:
                        cim = title_from_url(url)
                    if len(URL_RE.findall(b)) > 1 and tail:
                        cim = f"{cim} – {scrub(tail)}"
                    col.add_url(url, cim[:200], jel=jel, felhasznalas=felhasznalas)
            i = j
        else:
            i += 1


def commons_tables(doc: Path, col: Collector, felhasznalas: str):
    """`File:…` sorok a kutatási táblákból (szerző, licenc a 3., 4. oszlopban)."""
    if not doc.exists():
        return
    for ln in doc.read_text(encoding="utf-8").splitlines():
        m = re.search(r"`(File:[^`]+)`", ln)
        if not (m and ln.lstrip().startswith("|")):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        idx = next((k for k, c in enumerate(cells) if "File:" in c), None)
        if idx is None or len(cells) < idx + 3:
            continue
        title = m.group(1)
        author, lic = cells[idx + 1], cells[idx + 2]
        what = cells[idx + 4] if len(cells) > idx + 4 else ""
        col.add(
            classify(commons_url(title), title),
            title.removeprefix("File:"),
            commons_url(title),
            f"Wikimedia Commons / {scrub(author)}",
            scrub(lic),
            felhasznalas + (": " + what[:160] if what else ""),
        )


def tsv_photos(path: Path, col: Collector, cols: dict, felhasznalas: str):
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            title = r[cols["file"]]
            col.add(
                "fotó",
                title,
                commons_url(title),
                "Wikimedia Commons"
                + (
                    f" / {r[cols['author']]}"
                    if cols.get("author") and r.get(cols["author"])
                    else ""
                ),
                r.get(cols.get("license", ""), ""),
                f"{felhasznalas}: {r[cols['theme']]}",
            )


DATASETS = [
    (
        "OpenStreetMap közreműködők: épületek, utak, vizek, műemlékek (Overpass API)",
        "https://www.openstreetmap.org/copyright",
        "OpenStreetMap",
        "ODbL",
        "épületlábnyomok, úthálózat, víz, műemlékek",
    ),
    (
        "AWS Terrain Tiles (Mapzen, terrarium)",
        "https://registry.opendata.aws/terrain-tiles/",
        "Amazon Web Services Open Data",
        "nyílt (forrásoknál: SRTM, EU-DEM stb.)",
        "domborzat",
    ),
]
EXTRA = {
    "szekesfehervar": [
        (
            "Overture Maps Foundation: buildings",
            "https://overturemaps.org/",
            "Overture Maps Foundation",
            "ODbL",
            "épületek és magasságuk a közigazgatási határon belül",
        ),
        (
            "Microsoft Global ML Building Footprints",
            "https://github.com/microsoft/GlobalMLBuildingFootprints",
            "Microsoft",
            "ODbL",
            "pótló épületlábnyomok (csak a 40 m² feletti épületek)",
        ),
        (
            "DLR World Settlement Footprint Evolution (Marconcini et al. 2021)",
            "https://download.geoservice.dlr.de/WSF_EVO/",
            "DLR",
            "CC BY 4.0",
            "beépülési évek 1985–2015 között",
        ),
    ],
    "sydney": [
        (
            "Overture Maps Foundation: buildings",
            "https://overturemaps.org/",
            "Overture Maps Foundation",
            "ODbL",
            "épületek és magasságuk a nagyváros területén",
        ),
        (
            "Microsoft Global ML Building Footprints",
            "https://github.com/microsoft/GlobalMLBuildingFootprints",
            "Microsoft",
            "ODbL",
            "épületlábnyomok",
        ),
        (
            "GHS-BUILT-S (Európai Bizottság JRC)",
            "https://human-settlement.emergency.copernicus.eu/ghs_buil2023.php",
            "JRC",
            "CC BY 4.0",
            "beépülési évek 1990-től",
        ),
    ],
}


def build(src: Path, dst: Path):
    docs = src / "docs"
    out = {}

    # ---- Szentendre ----
    c = Collector("szt")
    for name in [
        "szentendre-tortenet",
        "szentendre-esemenyek-web",
        "kutatas-k6",
        "kutatas-k7",
        "kutatas-k8-lakossag",
        "kutatas-k8-pestiskereszt",
        "kutatas-k9-hev",
        "kutatas-k9-11es-ut",
        "kutatas-k23-anyagok",
    ]:
        md_sources(
            docs / f"{name}.md",
            c,
            "Szentendre történeti kutatása (fejezetek, népesség, beépülés, anyagok)",
            numbered_prefix="H" if name == "szentendre-tortenet" else "",
        )
        commons_tables(docs / f"{name}.md", c, "fotójelölt")
    # a végső videóban használt fotók, licenccel
    cred = src / "archive/data/szentendre/photos/CREDITS.md"
    if cred.exists():
        for ln in cred.read_text(encoding="utf-8").splitlines():
            m = re.match(r"- (\d+), File:(.+?): (.+?), \[(.+?)\].*forrás: (\S+)", ln)
            if m:
                year, title, auth, lic, url = m.groups()
                for r in c.rows:
                    if r["link"] == url:
                        r["felhasznalas"] = "a filmben szerepel; " + r["felhasznalas"]
                        break
                else:
                    c.add(
                        "fotó", title, url, f"Wikimedia Commons / {auth}", lic, "a filmben szerepel"
                    )
    p = docs / "foto-valogatas-pontok.tsv"
    if p.exists():
        tsv_photos(p, c, {"file": "title", "theme": "theme"}, "fejezetfotó-jelölt")
    out["szentendre"] = c

    # ---- Székesfehérvár ----
    c = Collector("szf")
    with (docs / "szekesfehervar-terkepek.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r["url"]:
                continue
            used = "megnézve: " if r["megnezve"] == "igen" else "katalógus-jelölt: "
            c.add(
                "térkép",
                f"{r['cim']} ({r['ev']}{', ' + r['keszito'] if r['keszito'] and r['keszito'] != 'ismeretlen' else ''})",
                r["url"],
                r["forras"],
                r["licenc"],
                used + (r["mit_mutat"] or "nincs megjegyzés"),
                r["id"],
            )
    with (docs / "szekesfehervar-szovegek.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            url = r["URL"].split()[0] if r["URL"] else ""
            c.add(
                "szöveg",
                f"{r['szerző']}: {r['cím']} ({r['év']})",
                url,
                host_name(url),
                r["elérhetőség/licenc"],
                f"{r['típus']}, {r['korszak']}: {r['mit ad a videóhoz']}",
            )
    tsv_photos(
        docs / "szekesfehervar-foto-pontok.tsv",
        c,
        {"file": "file", "author": "author", "license": "license", "theme": "landmark"},
        "fejezetfotó-jelölt",
    )
    for name in [
        "kutatas-szekesfehervar-tortenet",
        "kutatas-szekesfehervar-epuletadat",
        "kutatas-szekesfehervar-terkepek",
    ]:
        md_sources(docs / f"{name}.md", c, "Székesfehérvár történeti és épületadat-kutatása")
    out["szekesfehervar"] = c

    # ---- Sydney ----
    c = Collector("syd")
    with (docs / "sydney-terkepek.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r["url"]:
                continue
            c.add(
                "térkép",
                f"{r['title']} ({r['year']})",
                r["url"],
                r["source"],
                r["license"],
                ("megnézve: " if r["analysed"] == "igen" else "katalógus-jelölt: ")
                + (r["note"] or "nincs megjegyzés"),
                r["id"],
            )
    tsv_photos(
        docs / "sydney-foto-pontok.tsv",
        c,
        {"file": "file", "author": "author", "license": "license", "theme": "landmark"},
        "fejezetfotó-jelölt",
    )
    for name in [
        "kutatas-sydney-tortenet",
        "kutatas-sydney",
        "kutatas-sydney-epuletadat",
        "kutatas-sydney-terkepek",
    ]:
        md_sources(docs / f"{name}.md", c, "Sydney történeti és épületadat-kutatása")
    out["sydney"] = c

    for city, col in out.items():
        for cim, url, kiado, lic, mire in DATASETS + EXTRA.get(city, []):
            col.add("adat", cim, url, kiado, lic, mire)
        col.write(dst / city / "research" / "sources.csv")
        print(city, len(col.rows), col.stats())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--dst", required=True, type=Path)
    a = ap.parse_args()
    sys.exit(build(a.src, a.dst))
