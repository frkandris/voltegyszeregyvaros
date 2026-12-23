# A forráskódtól az MP4-ig

Ezeket a lépéseket az AI végzi a projekt gyökeréből. Az olvasónak a város nevét kell megadnia és a filmre reagálnia. A példák macOS vagy Linux parancsai. Windows alatt külön ellenőrizd az elérhető Bash, Python, böngésző és Blender környezetet.

## 1. Előkészítés

Ellenőrizd az [uv](https://docs.astral.sh/uv/), Python 3.13 és a böngésző elérhetőségét. A videóhoz FFmpeg és ffprobe, a JS-videó exportjához helyi Chrome vagy Chromium is kell. A HTML-vázlat Blender nélkül működik. Szükség esetén a megfelelő környezetben telepítsd a hiányzó függőséget, rendszerszintű változtatás előtt egyeztess.

```bash
uv sync --locked --python 3.13
uv run pytest -q
uv run ruff check .
```

A [hálózat nélküli próba](../tests/test_offline_sketch.py) egy kitalált épületből és sík terepből állít elő HTML-t. Gyors hibakereséshez külön is futtatható. A valódi település első letöltéséhez hálózat kell.

## 2. A város saját fájljai

Nézd meg a [budapesti mintát](../cities/budapest/film.json). Új városnál előbb ellenőrizd a terület és a vízszint adatait. A következő parancs csak alakminta, a számok kitalált próbaértékek. Ne futtasd a néző városaként.

```bash
uv run python scripts/new_city.py mintavaros Mintaváros --bbox 47.00 19.00 47.02 19.03 --years 1800 2025 --core 47.01 19.012 --water 95
```

A határoló téglalap sorrendje dél, nyugat, észak, kelet, tizedes fokban. A `--core` a legrégebbi rész, többnyire a régi templom vagy a főtér: innen nő a település. A vízszint méterben értendő. Víz nélküli területen ellenőrizd, hogy a vízsík a legalacsonyabb talaj alatt marad. A segéd létrehozza az üres kutatási táblákat, az állapotfájlt és egy kezdeti filmtervet. Meglévő mappánál állj át a folytatásra.

Végezd el a [kutatást](kutatas.md). A jeleneteket a [Mitől jó a film?](jo-film.md) szerint válaszd ki. A film.json kitöltéséhez a [receptekből](filmterv.md) indulj, ezt a sorrendet követve.

- A center a vetület közepe, a core a történelmi mag. A két pont gyakran eltér. A terrain.margin_m adja a háttér ráhagyását. Nagy területnél előbb mérd fel a letöltés méretét és a gép kapacitását.
- A year_range és a timeline.captions a történetet követi. A proxy_years.stops egy távolságot méterben egy becsült évhez rendel. Térképekkel kalibráld, többközpontú településen használj helyi szabályokat. A biztos épületéveket a year_overrides mezőben rögzítsd. Egyetlen OSM-név több objektumot is jelölhet.
- Az első fejezethez adj célpontot és képkivágást. A shot lat/lon helyett egyértelmű osm_name is használható. A heading és pitch fok, a distance méter. A kamera érjen oda az esemény előtt, majd mutassa a kész állapotot is. A cím mondja meg, miért érdekes a változás.
- A timeline.labels csak a szükséges időben jelenjen meg. Álló filmhez a format értéke vertical. Ellenőrizd külön a kamera útját, a címeket és a teljes sziluettet. Ha a jelenethez saját JS kell, az eredeti mintát őrizd meg, és a reprodukálható módosítást dokumentáld.

## 3. Vázlat és javítás

A parancsokban a budapest azonosítót cseréld a sajátodra. A létező mintán rögtön próbálható az első lépés.

```bash
scripts/sketch.sh budapest v01
```

Az első futás letölti az épületeket, utakat és domborzatot, majd elmenti a teljes jelenetet és az önálló, helyben megnyitható [Three.js-sablonból](../tools/vazlat.html) készített HTML-t. Mutasd meg az out/budapest/v01/index.html fájlt. A kamera, az év és a feliratok a filmtervből jönnek. A rajz egyszerűsített, az export alapból néma.

Ha megváltozott a térképkivágás, ellenőrizd a régi lekérdezést, majd szükség esetén futtasd az `uv run python scripts/fetch_data.py cities/budapest/film.json --refresh` parancsot. Szolgáltatáshibánál a letöltő másik Overpass-kiszolgálóval is próbálkozik átmeneti hálózati hibák után. Ha mindkettő elérhetetlen, használd a megfelelő, már mentett adatokat, vagy folytasd a forráskutatást. Ne írd át kézzel a lekérdezés azonosítóját. A meglévő nyersadatokból a két lépés külön is futtatható.

```bash
uv run python scripts/prepare_scene.py cities/budapest/film.json
uv run python tools/vazlat.py data/budapest/scene.json out/budapest/proba.html
uv run python tools/plan_check.py cities/budapest/film.json
```

A hibás hivatkozás, modellforrás, hangterv és hangidőzítés javítandó. A „NÉZD MEG” soroknál vizsgáld meg a tényleges képet és jegyezd fel a döntést. A `--strict` minden észrevételt hibának vesz. A vázlatot add át a [kritikusoknak](kritikusok.md). Javítás után mindkét változat maradjon meg.

```bash
scripts/sketch.sh budapest v02
uv run python tools/vazlat.py out/budapest/v01/scene/scene.json out/budapest/osszevetes.html \
  --masodik out/budapest/v02/scene/scene.json --cimkek v01 v02
```

A néző egy kattintással válthat az azonos időpont és az azonos fejezet között. A megjegyzések másolatát a reviews mappába írd. A fájlok minden verzióval nőnek, hosszabb munka előtt ellenőrizd a szabad helyet.

## 4. Videó a böngészős változatból

Előbb rövid kivágást készíts, majd az elfogadott változat egészét. Az alábbi példa a második változatot használja. A megadott helyi böngésző indításához használható a `--chrome /út/a/böngészőhöz` kapcsoló.

```bash
uv run python tools/vazlat_video.py out/budapest/v02/index.html out/budapest/v02/proba.mp4 --szakasz 0 8 --szalak 1
uv run python tools/vazlat_video.py out/budapest/v02/index.html out/budapest/v02/film.mp4 --szalak 1
```

A kimenet hosszabb oldala 960 képpont. Ha kaptál narrációt vagy zenét, hallgasd meg, jelöld a mondatkezdéseket és hangsúlyokat a story/plan.md-ben, és már a vázlat idejét ezekhez igazítsd. Egyszerű, nulláról induló, kész hangsávot így tehetsz az azonos hosszra tervezett videó alá. Az apad csenddel egészíti ki a rövidebb hangot. A hosszabb hang végét levágná a parancs, ezért előbb ellenőrizd az időtartamot. Narrációt soha ne vágj le észrevétlenül.

```bash
ffmpeg -i out/budapest/v02/film.mp4 -i data/raw/budapest/audio/hang.wav \
  -map 0:v:0 -map 1:a:0 -c:v copy -af apad -c:a aac -shortest out/budapest/v02/hangos.mp4
```

## 5. Részletesebb változat helyi Blenderrel

A forrás Blender 5.2-re készült, a blender parancsnak elérhetőnek kell lennie. A [kutatási elfogadás](folyamat.md) után egy rövid, kis felbontású próbával kezdj. Az évszámot cseréld a fontos jelenet évére.

```bash
scripts/preview.sh cities/budapest/film.json 1849 3 25
```

Nézd meg az out/budapest/preview.mp4 fájlt. Ellenőrizd a feliratokat és a képet a JS-vázlat azonos évével összevetve. A mért képkockaidő és a szabad tárhely alapján mutasd be a teljes futás következményeit. Csak a néző beleegyezése után induljon a teljes helyi render. A három szám a felbontás százaléka, a kockalépés és a mintaszám.

```bash
scripts/render.sh cities/budapest/film.json 100 1 16
uv run python tools/check_render.py out/budapest/budapest.mp4
```

A részletes változat külön címet és zárást kaphat, ezért a hangot itt újra egyeztesd. Nézd végig a ténylegesen átadott videót, ellenőrizd az elejét, végét és minden javított részt. Add mellé a [forrásokat](forrasok.md) és mondd el, ha valamit nem tudtál visszanézni.
