"""Egyetlen HTTP-motor a kutatóeszközöknek: ráta-korlát szolgáltatónként, újrapróbálás, lemezcache.

- **Ráta-korlát szolgáltatónként** (host szerint): két kérés között legalább ``min_interval``
  másodperc ugyanahhoz a hosthoz; a különböző hostok nem lassítják egymást. Az alapértékek a
  ``RATES`` táblában (host-utótag szerint), kérésenként felülírhatók.
- **Újrapróbálás**: 429/5xx esetén ``backoff * (próba + 1)`` másodperc várakozás, hálózati hibánál
  ``net_backoff * (próba + 1)``.
- **Cache** (opcionális): ha a ``Client`` kap ``cache_dir``-t (vagy az ``CITYLAPSE_HTTP_CACHE``
  környezeti változó egy mappát nevez meg), a sikeres válaszok ``sha256(URL + törzs)`` néven
  lemezre kerülnek, és ugyanaz a kérés hálózat nélkül újra kiszolgálható. Alapból kikapcsolt.

A ``Client`` hálózati rétege (``opener``), órája és alvása cserélhető, így hálózat nélkül tesztelhető.
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

UA_BOT = "citylapse-research/0.3 (historical research scripts; python-urllib)"
UA_REPO = "voltegyszeregyvaros/0.1 (+https://github.com/frkandris/voltegyszeregyvaros)"
UA_BROWSER = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36"
)
RETRY_CODES = (429, 500, 502, 503, 504)

# host-utótag -> legkisebb köz két kérés között (másodperc); az első egyező nyer
RATES: list[tuple[str, float]] = [
    ("overpass-api.de", 5.0),
    ("kumi.systems", 5.0),
    ("hungaricana.hu", 1.5),
    ("wikimedia.org", 1.0),
    ("wikipedia.org", 1.0),
    ("wikidata.org", 1.0),
]
DEFAULT_RATE = 1.0


def host_rate(url: str) -> float:
    host = urllib.parse.urlsplit(url).hostname or ""
    for suffix, rate in RATES:
        if host == suffix or host.endswith("." + suffix):
            return rate
    return DEFAULT_RATE


class Client:
    def __init__(
        self,
        cache_dir: str | os.PathLike | None = None,
        *,
        opener: Callable = urllib.request.urlopen,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ):
        env = os.environ.get("CITYLAPSE_HTTP_CACHE")
        cache_dir = cache_dir if cache_dir is not None else (env or None)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.opener, self.sleep, self.clock = opener, sleep, clock
        self._last: dict[str, float] = {}
        self.requests = 0  # a ténylegesen kimenő kérések száma (cache-találat nem számít)

    def _cache_path(self, url: str, data: bytes | None) -> Path | None:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(url.encode() + b"\0" + (data or b"")).hexdigest()
        return self.cache_dir / key[:2] / key

    def _throttle(self, url: str, min_interval: float | None) -> None:
        host = urllib.parse.urlsplit(url).hostname or ""
        gap = host_rate(url) if min_interval is None else min_interval
        wait = self._last.get(host, 0.0) + gap - self.clock()
        if wait > 0:
            self.sleep(wait)
        self._last[host] = self.clock()

    def request(
        self,
        url: str,
        *,
        data: bytes | None = None,
        ua: str = UA_BOT,
        min_interval: float | None = None,
        timeout: float = 60,
        retries: int = 4,
        backoff: float = 20,
        net_backoff: float = 5,
        retry_codes: tuple[int, ...] = RETRY_CODES,
    ) -> tuple[bytes, int, str]:
        """GET (``data`` megadásakor POST) újrapróbálással; (törzs, HTTP-kód, Content-Type)."""
        for attempt in range(retries):
            self._throttle(url, min_interval)
            self.requests += 1
            req = urllib.request.Request(url, data=data, headers={"User-Agent": ua})
            try:
                with self.opener(req, timeout=timeout) as r:
                    return r.read(), r.status, r.headers.get("Content-Type", "")
            except urllib.error.HTTPError as e:
                if e.code in retry_codes and attempt < retries - 1:
                    self.sleep(backoff * (attempt + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                if attempt < retries - 1:
                    self.sleep(net_backoff * (attempt + 1))
                    continue
                raise
        raise RuntimeError(url)

    def get(self, url: str, *, data: bytes | None = None, cache: bool = True, **kw) -> bytes:
        """A törzs bájtjai; a ``kw`` a ``request`` paraméterei. ``cache=False`` kihagyja a cache-t."""
        path = self._cache_path(url, data) if cache else None
        if path is not None and path.exists():
            return path.read_bytes()
        body = self.request(url, data=data, **kw)[0]
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        return body

    def get_json(self, url: str, **kw) -> dict:
        return json.loads(self.get(url, **kw))


DEFAULT = Client()


def get(url: str, **kw) -> bytes:
    return DEFAULT.get(url, **kw)


def get_json(url: str, **kw) -> dict:
    return DEFAULT.get_json(url, **kw)


def api_url(base: str, **params) -> str:
    return base + "?" + urllib.parse.urlencode(params)


def jget(url: str, client: Client | None = None, **params) -> dict:
    """JSON-API-hívás hosszú időkorláttal és 429/5xx-újrapróbálással (Wikidata, Commons, Wikipédia)."""
    return (client or DEFAULT).get_json(
        api_url(url, **params),
        ua=UA_REPO,
        timeout=180,
        retries=6,
        backoff=5,
        net_backoff=5,
        retry_codes=(429, 502, 503, 504),
    )
