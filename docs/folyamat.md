# Egy mondatból film

Ha ennyit kapsz, hogy „Szeretnék egy filmet Taljándörögdről”, először a név és a hely ellenőrzésével foglalkozz. A keresésben próbáld a Taliándörögd alakot is. A nézőnek elég annyit mondanod, melyik településsel dolgozol és mit találtál. A térképi határt, a földrajzi koordinátákat, a formátumot és a technikai lépéseket te intézed.

## A munka rendje

| Szakasz | Az AI feladata | Akkor lépj tovább, ha… |
|---|---|---|
| 1. Azonosítás | Hivatalos név, régi névalakok, terület, domborzat, mai és történeti központ. Ellenőrizd a gépen a szükséges eszközöket. | Meg tudod mutatni, hol és milyen időszakban játszódik a film. |
| 2. [Kutatás](kutatas.md) | Szövegek, térképek, fotók, helyi épületek, népesség és mai téradatok. | A fontos jelenetekhez van megnyitott forrás és hely. A hiányok látszanak. |
| 3. Történet | Válassz 3–6 felismerhető változást. Adj minden jelenetnek időt, helyet, képi cselekvést és rövid címet. | Felirat nélkül is elmondható, mi változik a képen. |
| 4. [JS-vázlat](film.md) | Előbb a terület és az idő, utána a kamera, épületek, feliratok, majd a hang. | A teljes vázlat lejátszható, a kezdés, közép és vég ténylegesen ellenőrzött. |
| 5. [Kritika és javítás](kritikusok.md) | Kérj független kritikát, reprodukáld, javítsd a fontos hibát, vesd össze az előzővel. | A változat nézhető, a nyilvánvaló hibákat már te kezelted. |
| 6. Nézői kör | Küldd a vázlatot, a rövid kutatási összefoglalót és egy konkrét kérdést. | Visszajelzésnél térj vissza az érintett szakaszhoz. Elfogadásnál készítsd el a videót. |
| 7. Átadás | MP4, forrásjegyzék, becslések és szerkeszthető terv. | Visszanézted a kész kimenetet és a hangot, megadtad a fájlokat. |

**Iterációnéző.** Minden új változat után futtasd: `uv run python tools/iteraciok.py <id>`. Az out/<id>/iteraciok.html egy oldalon mutatja az összes változatot (3D-vázlat, videó, jegyzet) és a visszajelzéseket, a legfrissebbel felül. Ezt add át a nézőnek. Ha a környezeted tud megosztható oldalt közzétenni (például Claude-artifactot), a néző kérésére ott is közzéteheted, így telefonról is látja.

**Ha kész a film**, ajánld fel, hogy felkerül a [voltegyszeregyvaros.com](https://voltegyszeregyvaros.com) oldalra: egy új sor a [site/filmek.json](../site/filmek.json)-ban (város, cím, időtáv, készítő neve, LinkedIn-profil, YouTube-azonosító), pull requestként. Csatlakozni a Facebook-csoportban lehet (a link a honlapon).

Ne kérj jóváhagyást minden részfeladathoz. Az első teljes kutatási összefoglaló és a vázlat együtt is bemutatható. A néző mondhassa például, hogy „a piac jó, a templomnál maradjunk tovább”. A dicsért részt őrizd meg. Különítsd el a helyismereti javítást az ízlésbeli kéréstől. Az előbbit ellenőrizd forrással, az utóbbit mutasd meg a következő változatban.

## Egy város, egy munkamappa

A [technikai minta](../cities/budapest/STATUS.md) csak a szükséges fájlokat mutatja. Új városnál a [létrehozó szkript](../scripts/new_city.py) minden táblát előkészít. A mappanév rövid, ékezet nélküli, kisbetűs azonosító. A képen a helyes, teljes név látszik. Az azonosító egyezzen a film.json name és a spec.json slug mezőjével.

```text
cities/<id>/
  STATUS.md               kérés, döntések, utolsó jó változat, következő feladat
  film.json               a futtatható filmterv, benne az idő és kamera
  research/
    spec.json             névalakok, keresőkifejezések és terület
    sources.csv           forrásjegyzék stabil azonosítókkal
    events.csv            idő, hely, esemény, bizonyosság
    maps.csv, growth.csv  térképek és a belőlük levezetett beépülés
    photos.csv            referencia vagy megjeleníthető kép
    landmarks.csv         épületek, alak, hely és idő
    population.csv        összehasonlítható népességadatok
    summary.md            röviden mi biztos, mi becslés, mi hiányzik
  story/plan.md           jelenetek, időzítés, hang, forráshivatkozások
  reviews/feedback.md     a néző szavai, ellenőrzés és eredmény
  reviews/v01.md          az adott változat kritikái, döntések, mérések
  custom/                 csak ha kell saját modell, adatátalakító vagy JS
data/raw/<id>/            letöltések, helyi hangok, eredeti képek
data/<id>/                előállított jelenet, textúrák és időzítés
out/<id>/v01/             megőrzött filmterv, jelenet, index.html, próbaklip
out/<id>/                 végső MP4 és a Blender kimenete
```

A kézzel írt kutatás túléli az újragenerálást. Egy adat javítását a forrásjegyzékből vezesd át a filmtervbe. A kész HTML-ben végzett kézi módosítás eltűnik a következő exportnál. A közös szabályok a citylapse könyvtárba kerüljenek, a helyi kivételeket a város mappájában tartsd. Új beszélgetéskor a STATUS.md után a legutóbbi kritikát és a nyitott nézői kéréseket olvasd el. A régi verziót csak kifejezett kérésre töröld.

A kutatást a néző visszajelzése alapján zárd le. A helyi Blender-lépéshez az elfogadás tényleges napját rögzítsd a film.json gyökerében a research_gate objektum approved mezőjében (ÉÉÉÉ-HH-NN), a by mezőben elég a „néző”, a summary mezőben a kutatási összefoglaló útvonala. Új városnál ne másolj át elfogadást. Lényegesen megváltozott történetet mutass meg újra.
