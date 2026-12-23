"""Az oncetherewasacity.com lapjainak (site/angol.sed) fejléce és linkjei angolok."""

import re
import subprocess
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parent.parent / "site"
PAGES = [SITE / "index.html", *sorted(SITE.glob("reszletek/*/index.html"))]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(SITE)))
def test_english_page_has_english_head_and_links(page):
    en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", page], text=True)
    assert '<html lang="en">' in en
    head = en[: en.index("<style>")]
    static = head + en[en.index("<body>") : en.index("<script>\nconst")]
    static = static.replace('hreflang="hu" href="https://voltegyszeregyvaros.com', "")
    static = static.replace("github.com/frkandris/voltegyszeregyvaros", "")
    static = re.sub(r'data-i18n(?:-html)?="[^"]*">.*', "", static)
    # a magyar csatornán megjelent filmek posztjai ott maradnak
    static = re.sub(r'<ul class="list watch">.*?</ul>', "", static, flags=re.S)
    leftover = r".*(?:voltegyszeregyva|Volt egyszer|facebook\.com/groups).*"
    assert not re.findall(leftover, static)
    assert "Részletek" not in re.sub(r'<span class="hu".*?</span>', "", static)
    for host in ("youtube.com/@", "tiktok.com/@", "instagram.com/", "facebook.com/"):
        assert f"{host}oncetherewasacity" in en


def test_details_pages_have_language_paths_and_old_urls_redirect():
    """Magyarul /reszletek/, angolul /details/; a kint lévő régi linkek átirányítanak."""
    en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", SITE / "index.html"], text=True)
    assert 'href: f.reszletek.replace("reszletek/", "details/") }' in en
    for page in sorted(SITE.glob("reszletek/*/index.html")):
        en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", page], text=True)
        assert "oncetherewasacity.com/reszletek/" not in en
    assert (
        "mv /usr/share/nginx/en/reszletek /usr/share/nginx/en/details"
        in (SITE / "Dockerfile").read_text()
    )
    rules = re.findall(r"rewrite (\S+) (\S+) permanent;", (SITE / "nginx.conf").read_text())
    targets = {"/reszletek": ("forrasok", "sources", "details")}
    targets["/details"] = ("forrasok", "sources", "reszletek")
    assert len(rules) == 2
    for pattern, target in rules:
        base = target.removesuffix("$1")
        for old in targets[base]:
            m = re.match(pattern, f"/{old}/sydney/")
            assert m and base + m[1] == f"{base}/sydney/"
        assert not re.match(pattern, f"{base}/sydney/")  # nincs átirányítási kör


def test_english_details_page_keeps_links_of_hungarian_posts():
    """A csatornanév cseréje a magyar filmek saját posztjait nem írhatja át."""
    page = SITE / "reszletek" / "szentendre" / "index.html"
    en = subprocess.check_output(["sed", "-f", SITE / "angol.sed", page], text=True)
    watch = r'<ul class="list watch">.*?</ul>'
    assert re.search(watch, en, re.S)[0] == re.search(watch, page.read_text(), re.S)[0]
