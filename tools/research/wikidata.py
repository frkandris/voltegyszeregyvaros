"""Wikidata-elemek lekérése Wikipédia-címek alapján (állítások, címkék)."""

from __future__ import annotations

from . import web
from .web import jget

API = "https://www.wikidata.org/w/api.php"

# a közös (városfüggetlen) tulajdonságok; a városok újakkal bővíthetik (pl. műemlék-azonosító)
PROPS = {
    "P2048": "height",
    "P2043": "length",
    "P2049": "width",
    "P2787": "longest_span",
    "P2044": "elevation",
    "P1101": "floors",
    "P571": "inception",
    "P1619": "opened",
    "P580": "start",
    "P582": "end",
    "P84": "architect",
    "P631": "engineer",
    "P186": "material",
    "P149": "style",
    "P625": "coord",
    "P373": "commons_cat",
    "P18": "image",
    "P402": "osm_relation",
    "P10689": "osm_way",
}
QUALIFIERS = ("P518", "P585", "P642", "P1013")


def value(snak: dict):
    dv = snak.get("datavalue")
    if not dv:
        return None
    v, t = dv["value"], dv["type"]
    if t == "quantity":
        unit = v.get("unit", "").rsplit("/", 1)[-1]
        return {"amount": float(v["amount"]), "unit": unit}
    if t == "time":
        return v["time"][1:11]
    if t == "wikibase-entityid":
        return v["id"]
    if t == "globecoordinate":
        return [v["latitude"], v["longitude"]]
    return v


def claims_of(ent: dict, props: dict, qualifiers: tuple[str, ...] = ()) -> dict:
    claims = {}
    for pid, name in props.items():
        vals = []
        for c in ent.get("claims", {}).get(pid, []):
            quals = {
                q: [value(s) for s in ss]
                for q, ss in c.get("qualifiers", {}).items()
                if q in qualifiers
            }
            vals.append({"value": value(c["mainsnak"]), **({"qual": quals} if quals else {})})
        if vals:
            claims[name] = vals
    return claims


def by_titles(
    titles: list[str],
    *,
    site: str,
    lang: str,
    props: dict,
    sitefilter: str | None = None,
    qualifiers: tuple[str, ...] = (),
    extra_links: tuple[str, ...] = (),
    redirects: bool = False,
    client: web.Client | None = None,
) -> dict:
    """Wikipédia-cím (``site``, pl. ``huwiki``) -> ``{"qid", "claims", <extra_links...>}``."""
    out = {}
    for i in range(0, len(titles), 40):
        params = dict(
            action="wbgetentities",
            sites=site,
            titles="|".join(titles[i : i + 40]),
            props="claims|sitelinks|labels",
            languages=lang,
            sitefilter=sitefilter or site,
            format="json",
        )
        if redirects:
            params["redirects"] = "yes"
        d = jget(API, client, **params)
        for qid, ent in d.get("entities", {}).items():
            if qid.startswith("-"):
                continue
            sl = ent.get("sitelinks", {})
            title = sl.get(site, {}).get("title")
            row = {"qid": qid, "claims": claims_of(ent, props, qualifiers)}
            for link in extra_links:
                row[link] = sl.get(link, {}).get("title")
            out[title] = row
    return out


def labels(qids: set[str], lang: str = "en", client: web.Client | None = None) -> dict:
    out, qs = {}, sorted(qids)
    for i in range(0, len(qs), 50):
        d = jget(
            API,
            client,
            action="wbgetentities",
            ids="|".join(qs[i : i + 50]),
            props="labels",
            languages=lang,
            format="json",
        )
        for q, ent in d.get("entities", {}).items():
            out[q] = ent.get("labels", {}).get(lang, {}).get("value", q)
    return out
