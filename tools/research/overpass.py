"""Overpass-kliens: egy lekérdezés, tükrök között váltva, a közös HTTP-motoron (ráta-korláttal)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse

from . import web

OVERPASS = "https://overpass-api.de/api/interpreter"
MIRRORS = [OVERPASS, "https://overpass.kumi.systems/api/interpreter"]


def query(
    q: str,
    *,
    client: web.Client | None = None,
    mirrors: list[str] | None = None,
    timeout: float = 180,
    attempts: int = 6,
    backoff: float = 20,
    ua: str = web.UA_BOT,
) -> dict:
    """Egy lekérdezés; 429/5xx vagy hálózati hiba esetén várakozás és a következő tükör.

    A kérések közti szünetet (overpass-api.de: 5 s) a ``web.Client`` ráta-táblája adja."""
    client = client or web.DEFAULT
    mirrors = mirrors or MIRRORS
    data = urllib.parse.urlencode({"data": q}).encode()
    last: Exception | None = None
    for attempt in range(attempts):
        url = mirrors[attempt % len(mirrors)]
        try:
            return json.loads(client.get(url, data=data, ua=ua, timeout=timeout, retries=1))
        except urllib.error.HTTPError as e:
            if e.code not in web.RETRY_CODES:
                raise
            last = e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        if attempt < attempts - 1:
            client.sleep(backoff * (attempt + 1))
    raise RuntimeError(f"Overpass: {attempts} próbálkozás után sem sikerült ({last})")


def area_selector(name: str, admin_level: int | str = 8) -> str:
    return f'rel["boundary"="administrative"]["admin_level"="{admin_level}"]["name"="{name}"]'


def area_filter(name: str, admin_level: int | str = 8, var: str = "a") -> str:
    """``area[...]->.a;`` sor a közigazgatási határra."""
    return (
        f'area["boundary"="administrative"]["admin_level"="{admin_level}"]["name"="{name}"]'
        f"->.{var};"
    )
