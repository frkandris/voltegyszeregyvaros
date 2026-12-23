"""Az oncetherewasacity.com lapjainak (site/angol.sed) fejléce és linkjei angolok."""

import re
import subprocess
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parent.parent / "site"
PAGES = [SITE / "index.html", *sorted(SITE.glob("forrasok/*/index.html"))]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(SITE)))
def test_english_page_has_english_head_and_links(page):
    en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", page], text=True)
    assert '<html lang="en">' in en
    head = en[: en.index("<style>")]
    static = head + en[en.index("<body>") : en.index("<script>\nconst")]
    static = static.replace('hreflang="hu" href="https://voltegyszeregyvaros.com', "")
    static = static.replace("github.com/frkandris/voltegyszeregyvaros", "")
    static = re.sub(r'data-i18n(?:-html)?="[^"]*">.*', "", static)
    leftover = r".*(?:voltegyszeregyva|Volt egyszer|facebook\.com/groups).*"
    assert not re.findall(leftover, static)
    assert "Források" not in re.sub(r'<span class="hu".*?</span>', "", static)
    for host in ("youtube.com/@", "tiktok.com/@", "instagram.com/", "facebook.com/"):
        assert f"{host}oncetherewasacity" in en


def test_english_source_pages_live_under_sources():
    """Az angol oldalon a forrásoldalak útja /sources/ (Dockerfile mv, nginx-átirányítás a régi /forrasok/-ról)."""
    en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", SITE / "index.html"], text=True)
    assert 'href: f.forrasok.replace("forrasok/", "sources/") }' in en
    for page in sorted(SITE.glob("forrasok/*/index.html")):
        en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", page], text=True)
        assert "oncetherewasacity.com/forrasok/" not in en
    assert "mv /usr/share/nginx/en/forrasok /usr/share/nginx/en/sources" in (SITE / "Dockerfile").read_text()
    assert "rewrite ^/forrasok/(.*)$ /sources/$1 permanent;" in (SITE / "nginx.conf").read_text()
