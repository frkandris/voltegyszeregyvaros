# Így nőtt fel a városod

> A github.com/frkandris/voltegyszeregyvaros repó alapján készíts egy filmet Kiskunlacházáról.

**Ennyit mondj az AI-odnak**, Kiskunlacháza helyett a saját településed nevével. Ha már letöltötted a repót, elég annyi, hogy „Ebből a repóból készíts egy filmet Kiskunlacházáról.”

Használj olyan Claude- vagy ChatGPT-munkamenetet, amely tud weben kutatni, a gépeden fájlokkal dolgozni és parancsokat futtatni. Egy csak szöveges csevegésben az AI nem fogja tudni helyetted elkészíteni és lejátszani a filmet.

## Mit fogsz látni?

Az AI régi térképekből, fényképekből és szövegekből rakja össze, hogyan nőtt a település. Megmutatja, hol biztos az évszám és hol becsül. Aztán kapsz egy böngészőben lejátszható 3D-s filmvázlatot. Megállíthatod, visszatekerheted, és közvetlenül a képhez írhatsz megjegyzést.

> A templomot csak akkor veszem észre, amikor már elrepültünk fölötte. Maradjunk ott kicsit tovább. Azt a házsort pedig gyerekkoromban még nem láttam.

A **Másolás** gombbal add át a megjegyzéseket az AI-nak, vagy írd le őket a beszélgetésben. Az AI utánanéz a házsornak, újravágja a jelenetet, kritikát kér és összehasonlítja a változatokat. Te döntöd el, melyik tetszik. A megjegyzések maguktól nem jutnak el a beszélgetésbe.

Ha van saját fotód vagy hangfelvételed, már az első mondathoz mellékelheted. A film elkészülhet helyben, bérelt gép nélkül. A gyors változat JavaScriptből készül, a részletesebb képhez helyi Blender is használható.

**AI, ha filmkéréssel érkeztél, [itt kezdd](AGENTS.md).** A felhasználó egy településnevet ad. A kutatás, a kód módosítása, az ellenőrzés és a változatok elkészítése a te dolgod.

## Mi kerül egy filmbe?

- **100 térkép és 100 fénykép** a település különböző korszakaiból, forrásjegyzékkel
- **történeti kutatás**: helytörténeti szövegek, évszámok, népesség, és hogy mi biztos és mi becslés
- **3D-modellek**: a mai épületek visszafelé becsült építési évvel, a jellegzetes épületek külön modellel
- **Three.js-előnézetek**: minden változat böngészőben lejátszható és videóba menthető
- **iterációnéző**: egy oldal, ahol a változatokat egymás után megnézheted és összevetheted

Minden városnak egy mappája van a [cities](cities/) alatt, mint egy Rails-projektben: ugyanaz a szerkezet, és benne gyűlik az anyag. Kész példák: [Szentendre](cities/szentendre/), [Székesfehérvár](cities/szekesfehervar/), [Sydney](cities/sydney/).

A kész filmek a [voltegyszeregyvaros.com](https://voltegyszeregyvaros.com) oldalon láthatók, a készítő nevével.

## Mi van a repóban?

A [budapesti Lánchíd környéke](cities/budapest/) működő technikai példa. A mai épületkörvonalakból visszafelé becsült kép történelmi illusztráció. Egy ma álló ház helyén régen más épület is lehetett.

| Hol? | Mi tartozik oda? |
|---|---|
| [cities](cities/) | Városonként minden kézzel szerkesztett adat, kutatás, forgatókönyv és kritika |
| [docs](docs/folyamat.md) | [Kutatás](docs/kutatas.md), [filmkészítés](docs/film.md), [kritikusi feladatok](docs/kritikusok.md) |
| [citylapse](citylapse/) | A közös Python-kód a térképtől a kameráig és az idővonalig |
| [tools](tools/) | Kutatóeszközök, [JS-vázlat](tools/vazlat.html), [iterációnéző](tools/iteraciok.py), videóexport és ellenőrzések |
| [site](site/) | A [voltegyszeregyvaros.com](https://voltegyszeregyvaros.com) oldala; új film a [filmek.json](site/filmek.json)-ba |
| [scripts](scripts/) | Új város, adatletöltés, jelenetépítés, helyi render és összefűzés |
| [blender](blender/) | A részletes 3D-jelenet és a feliratok |
| [assets](assets/) és [tests](tests/) | Betűk, modellek és automatizált próbák |
| `data/`, `out/` | Helyben keletkező adatok, vázlatok és videók. Ezek kimaradnak a Gitből. |

A saját kód és útmutató [MIT-licencű](LICENSE). A [külső források és közreműködők](docs/forrasok.md) külön szerepelnek.
