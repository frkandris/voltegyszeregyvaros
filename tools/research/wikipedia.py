"""MediaWiki (Wikipédia) API: keresés, sima szöveg, koordináta, wikitext, átirányítás-feloldás."""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import os
import re

from . import web


def endpoint(lang: str) -> str:
    return f"https://{lang}.wikipedia.org/w/api.php"


def api(lang: str, client: web.Client | None = None, ua: str = web.UA_BOT, **params) -> dict:
    """Egy API-hívás; 429 esetén ``10 s * próba`` várakozással újrapróbál (legfeljebb 6 próba)."""
    params.setdefault("format", "json")
    params.setdefault("formatversion", 2)
    return (client or web.DEFAULT).get_json(
        web.api_url(endpoint(lang), **params),
        ua=ua,
        timeout=60,
        retries=6,
        backoff=10,
        retry_codes=(429,),
    )


def search(lang: str, q: str, limit: int = 3, **kw) -> list[str]:
    d = api(lang, action="query", list="search", srsearch=q, srlimit=limit, **kw)
    return [h["title"] for h in d.get("query", {}).get("search", [])]


def extract(lang: str, title: str, **kw) -> tuple[str | None, str | None, dict | None]:
    """(valódi cím, sima szöveg, koordináta) vagy (None, None, None), ha a cikk hiányzik."""
    d = api(
        lang,
        action="query",
        prop="extracts|coordinates",
        explaintext=1,
        redirects=1,
        titles=title,
        **kw,
    )
    pages = d.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return None, None, None
    p = pages[0]
    coords = p.get("coordinates", [{}])[0] if p.get("coordinates") else {}
    return p["title"], p.get("extract", ""), coords


def wikitext(lang: str, title: str, **kw) -> tuple[str, str]:
    """(valódi cím, wikitext); hiányzó cikknél ``SystemExit``."""
    data = api(lang, action="parse", page=title, prop="wikitext", redirects=1, **kw)
    if "error" in data:
        raise SystemExit(f"{title}: {data['error'].get('info')}")
    return data["parse"]["title"], data["parse"]["wikitext"]


def safe_name(title: str) -> str:
    return title.replace(" ", "_").replace("/", "_")


def resolve_titles(lang: str, titles: list[str], client: web.Client | None = None) -> dict:
    """Wikipédia-cím -> végső cím (átirányítás és normalizálás után), hiányzónál ``None``."""
    out = {t: t for t in titles}
    for i in range(0, len(titles), 50):
        d = api(lang, client, action="query", titles="|".join(titles[i : i + 50]), redirects=1)
        q = d.get("query", {})
        step = {x["from"]: x["to"] for x in q.get("normalized", []) + q.get("redirects", [])}
        missing = {p["title"] for p in q.get("pages", []) if p.get("missing")}
        for t in out:
            cur = out[t]
            for _ in range(3):
                cur = step.get(cur, cur)
            out[t] = None if cur in missing else cur
    return out


def grep_texts(folder: str, part: str, pattern: str, limit: int = 8) -> list[str]:
    """A letöltött ``*.txt`` szövegekből a ``pattern``-re illeszkedő mondatok (``[fájl] mondat``)."""
    rx = re.compile(pattern, re.I)
    out = []
    for fn in sorted(os.listdir(folder)):
        if not fn.endswith(".txt") or part.lower() not in fn.lower():
            continue
        with open(os.path.join(folder, fn), encoding="utf-8") as f:
            text = f.read()
        sents = re.split(r"(?<=[.!?])\s+", text.replace("\n", " "))
        out += [f"[{fn[:-4]}] {s.strip()[:300]}" for s in sents if rx.search(s)][:limit]
    return out
