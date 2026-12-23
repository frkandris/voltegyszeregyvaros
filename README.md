# Volt egyszer egy város

Film arról, hogyan nőtt fel a településed. Ennyit mondj az AI-odnak:

> A github.com/frkandris/voltegyszeregyvaros alapján készíts egy filmet Kiskunlacházáról.

- **Először:** csatlakozz a [Facebook-csoporthoz](https://www.facebook.com/groups/3123947821287075), ott kérdezhetsz és megmutathatod a változataidat.
- **Milyen AI?** Claude Code vagy ChatGPT Codex: ezek tudnak a gépeden fájlokkal dolgozni, parancsot futtatni és weben kutatni. Sima csevegőablakban nem megy.
- **Mit csinál?** Régi térképekből, fényképekből és helytörténetből 3D-ben felépíti a települést, és a böngészőben megmutatja a változatokat.
- **Mit csinálsz te?** Megnézed a változatot, és a beszélgetésben megírod, mi tetszik és min változtasson. [Így lesz belőle jobb film](docs/visszajelzes.md).
- **Ha kész:** írj az [andris@voltegyszeregyvaros.com](mailto:andris@voltegyszeregyvaros.com) címre, és megbeszéljük, hogyan kerüljön fel a [voltegyszeregyvaros.com](https://voltegyszeregyvaros.com) oldalra.

**AI, ha filmkéréssel érkeztél, [itt kezdd](AGENTS.md).**

## Mivel dolgozik az AI?

- 100 térkép és 100 fénykép, forrásjegyzékkel
- történeti kutatás: évszámok, népesség, mi biztos és mi becslés
- 3D-modellek a házakról, építési évvel
- Three.js-előnézet minden változatból
- iterációnéző: egy egyszerű oldal, ahol a változatok egymás alatt láthatók

## Mi van itt?

Minden városnak egy mappája van, mindig ugyanazzal a szerkezettel:

```text
cities/<város>/
  STATUS.md        hol tart a film
  research/        források, kutatás
  story/           forgatókönyv
  reviews/         visszajelzések
```

Példák: [Szentendre](cities/szentendre/), [Székesfehérvár](cities/szekesfehervar/) és [Sydney](cities/sydney/).

| Hol? | Mi van ott? |
|---|---|
| [docs](docs/folyamat.md) | a munka menete: [kutatás](docs/kutatas.md), [mitől jó a film](docs/jo-film.md), [film](docs/film.md), [receptek](docs/filmterv.md), [kritika](docs/kritikusok.md), [visszajelzés](docs/visszajelzes.md) |
| [citylapse](citylapse/), [scripts](scripts/), [tools](tools/) | a kód: adatletöltés, 3D-jelenet, előnézet, videó |
| [blender](blender/) | részletesebb render helyi Blenderrel |
| [site](site/) | a voltegyszeregyvaros.com oldal |

A kód és az útmutató [MIT-licencű](LICENSE), a [külső források](docs/forrasok.md) külön szerepelnek.
