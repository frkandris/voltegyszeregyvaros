# Receptek a filmtervhez

A [létrehozó szkript](../scripts/new_city.py) filmterve még csak próba: kitalált ütemben nő, és nincs benne egyetlen fejezet sem. A sorrend számít: előbb a növekedés legyen hihető, utána jöjjenek a jelenetek.

- Minden részlet a `film.json` egy darabja; az azonos nevű mezők alá illeszd be. Ahol szögletes zárójel van (például `captions`, `effects`, `landmarks`), ott lista áll: az új elemet a meglévők mellé írd.
- A helyek, évek és számok a kitalált Mintavároshoz tartoznak. A sajátjaidat a [kutatásból](kutatas.md) vedd, a forrást írd a `_note` mezőbe.
- A részleteket teszt futtatja végig ([test_filmterv.py](../tests/test_filmterv.py)).

## 1. Honnan és merre nő a település?

Beállítás nélkül a házak szabályos körben terjednek a térkép közepéről. Ezt állítsd át:

- A `core` a legrégebbi rész (többnyire a régi templom vagy a főtér), nem a határ közepe. Új városnál a `--core` kapcsolóval rögtön megadható.
- A `stops` párjai: ilyen messze a magtól (méter) ekkor épültek a házak (év). Minden párhoz keress egy térképet. Az utolsó pár éve után a település már nem nő tovább: ha ott 1850 áll, a film második fele üres.
- A `not_before` zóna egy később beépült rész: itt az adott év előtt nem áll ház.

```json
{
  "core": {"lat": 47.0100, "lon": 19.0120},
  "proxy_years": {
    "stops": [[0, 1800], [300, 1870], [600, 1930], [1200, 1985]],
    "jitter": 25,
    "not_before": [
      {"lat": 47.0050, "lon": 19.0200, "radius_m": 400, "year": 1960, "_note": "újtelep, F03 térkép"}
    ]
  }
}
```

## 2. Ismert évű épületek

A templomok, iskolák, középületek évét egyenként add meg. Amelyik kimarad, az a becslés szerint, akár száz évvel korábban jelenik meg.

- Az `osm_id` az épület azonosítója az openstreetmap.org oldalán. Név szerint (`osm_name`) is megy, de egy név több épületet is jelölhet.
- A `landmarks` toronnyal rajzolja ki a templomot. A `tower_m` a torony magassága méterben, a `spire` a sisak: `pyramid`, `onion` vagy `onion2`.
- A `chapter` köti a kinövést a fejezethez: a templom akkor épül, amikor a kamera ott van. Ehhez kell egy ugyanilyen évű fejezet.

```json
{
  "year_overrides": [
    {"osm_id": 1001, "year": 1820, "_note": "F05"}
  ],
  "landmarks": [
    {"osm_id": 1001, "tower_m": 35, "spire": "pyramid", "chapter": 1820}
  ]
}
```

## 3. Fejezetek és kamera

- A `lat`, `lon` az a pont, ami a kép közepére kerül. Név vagy azonosító is lehet helyette (`osm_name`, `osm_id`).
- Távolság (`distance`, méter): egy épület 300–500, egy utca vagy tűzvész 600–1000, egy városrész 1500–2500.
- Dőlés (`pitch`, fok): 20–25 egy toronynál, 30–40 utcáknál, 45–50 a teljes településnél.
- Irány (`heading`, fok): maradjon közel azonos az egész filmben, különben a néző elveszti, merre van észak.
- A `dwell_seconds` idejére az évszám szinte megáll. Pontos évhez kötött eseménynél legyen legalább a cím ideje (5 másodperc), különben a cím alatt évtizedek futnak el. Lassú növekedésnél hagyd el.
- A `desaturate_rest` a fejezet alatt szürkére váltja a környezetet, így látszik, melyik épületről van szó. A `drift` finom mozgást ad az álló képnek.

```json
{
  "timeline": {
    "captions": [
      {"year": 1820, "title": "FELÉPÜL A TEMPLOM", "subtitle": "", "dwell_seconds": 5,
       "shot": {"osm_id": 1001, "distance": 350, "heading": 10, "pitch": 22, "drift": 8, "desaturate_rest": 1}},
      {"year": 1960, "title": "ÚJ UTCÁK NYÍLNAK", "subtitle": "",
       "shot": {"lat": 47.0070, "lon": 19.0160, "distance": 2000, "heading": 0, "pitch": 38}}
    ],
    "labels": [
      {"text": "TEMPLOM", "osm_id": 1001, "from_year": 1820, "chapters": [1820]}
    ]
  }
}
```

A `chapters` miatt a helynév csak a saját fejezetében látszik. Enélkül végig a képen marad.

## 4. Korszak és lakosság

A bal alsó sarokban a korszak neve, jobb oldalt a lakosság áll. A számláló két megadott év között egyenletesen változik, ezért a visszaeséseket is vidd be: járvány, háború, elvándorlás. Ha a korai évekre nincs adat, az első sor a legkorábbi biztos szám legyen; addig a számláló nem látszik.

```json
{
  "timeline": {
    "eras": [
      {"year": 1800, "name": "Magyar Királyság", "label": "MAGYAR KIRÁLYSÁG"},
      {"year": 1946, "name": "Magyarország", "label": "MAGYARORSZÁG"}
    ],
    "population": [[1828, 900], [1910, 2400], [1949, 2100], [2022, 3100]]
  }
}
```

## 5. Látványos események

Az esemény és a hozzá tartozó fejezet éve egyezzen, a helye pedig a kép közepére essen.

**Tűzvész.** A `radius` méterben az égő rész sugara. A kép elsötétül, a házak leégnek, majd újjáépülnek.

```json
{
  "timeline": {
    "captions": [
      {"year": 1870, "title": "LEÉG A FŐUTCA", "subtitle": "", "dwell_seconds": 5,
       "shot": {"lat": 47.0095, "lon": 19.0125, "distance": 600, "heading": 0, "pitch": 30, "drift": 8}}
    ],
    "effects": [
      {"kind": "fire", "year": 1870, "years": 3, "radius": 120, "lat": 47.0095, "lon": 19.0125}
    ]
  }
}
```

**Telepesek érkeznek.** Szekerek jönnek végig a `line` pontjain, sorrendben az érkezés felé.

```json
{
  "timeline": {
    "captions": [
      {"year": 1801, "title": "MEGÉRKEZNEK AZ ELSŐ CSALÁDOK", "subtitle": "", "dwell_seconds": 5,
       "shot": {"lat": 47.0100, "lon": 19.0120, "distance": 700, "heading": 0, "pitch": 30}}
    ],
    "effects": [
      {"kind": "settlers", "year": 1801, "years": 3, "radius": 60, "lat": 47.0100, "lon": 19.0120,
       "line": [{"lat": 47.0060, "lon": 19.0060}, {"lat": 47.0080, "lon": 19.0090}, {"lat": 47.0100, "lon": 19.0120}]}
    ]
  }
}
```

**Vasút.** A `year` a megnyitás éve, a `terminus` az állomás helye. A vonal a mai térképről jön, a megszűnt pálya ezért nem látszik; a mai pálya viszont a megnyitás előtt sem jelenik meg.

```json
{
  "timeline": {
    "captions": [
      {"year": 1889, "title": "MEGÉRKEZIK A VASÚT", "subtitle": "", "dwell_seconds": 5,
       "shot": {"lat": 47.0050, "lon": 19.0060, "distance": 900, "heading": 0, "pitch": 28}}
    ],
    "networks": [
      {"kind": "rail", "year": 1889, "years": 2, "terminus": {"lat": 47.0050, "lon": 19.0060}}
    ]
  }
}
```

A többi eseményfajta (árvíz, sereg, út, falu, mocsár) neve a [timeline.py](../citylapse/timeline.py) `EFFECT_KINDS` listájában áll, a mezőiket a [config.py](../citylapse/config.py) ellenőrzi. Kész eseményt használj, mielőtt sajátot írnál.

## 6. Eleje és vége

Az új városok filmterve ezt már tartalmazza: a mai település kitartva, visszatekerés a kezdetekig, rövid szünet, a végén újra a teljes település. A `camera.wide` a nyitó és záró kép. Állítsd be úgy, hogy minden ház beleférjen, de ne legyen körülötte sok üres határ.

```json
{
  "camera": {
    "wide": {"lat": 47.0100, "lon": 19.0150, "heading": 0, "pitch": 50, "distance": 4800, "lift": 20}
  }
}
```

## 7. Hiányzó házak

Sok településen a házak egy része nincs fent az OpenStreetMapen, és a film félig üres utcákat mutat. A letöltő figyelmeztet, ha 30 ezer főnél kisebb településen 5-nél több lakos jut egy épületre. Ehhez a `population` legyen kitöltve.

- **Pótlás:** írd a `film.json` legfelső szintjére: `"extra_buildings": "microsoft"`. A `fetch_data.py` ekkor a Microsoft légifelvételekből készült épületadatából kiegészíti a hiányzó házakat. A letöltés csempénként néhány tíz MB.
- Csak akkor kapcsold be, ha tényleg hiányos a térkép. Teljes térképnél főleg hátsó épületeket ad hozzá.
- A pótolt háznak nincs neve és éve, a kora mindig becslés. Az azonosítója negatív szám.
- Nézd meg a mai települést felülről, és vesd össze egy légifelvétellel. Ha így is hiányos, a néző maga is berajzolhatja a házakat az [OpenStreetMapre](https://www.openstreetmap.org/), utána `fetch_data.py … --force`.

## Ha valami nem jó a képen

| Mit látsz? | Mi okozza? | Mit állíts? |
|---|---|---|
| Szabályos korong nő a mezőn | rossz mag, egyetlen távolság–év pár | `core`, több `stops`, `not_before` |
| A film második felében semmi nem változik | a `stops` túl korán véget ér | a külső részek éve későbbre, térkép alapján |
| Régi templom vagy lakótelep száz évvel korábban ott áll | becsült évet kapott | `year_overrides` |
| A cím alatt évtizedek futnak el | nincs megállás | `dwell_seconds` legalább 5 |
| Az esemény a kép szélén történik | a kamera másik pontra néz | a `shot` és az esemény helye egyezzen |
| A mai képen is üresek az utcák | a házak hiányoznak a térképről | `extra_buildings` |
| Sokáig üres rét látszik | kevés az első ház, vagy túl távoli a kamera | kisebb `distance`, telepesek, későbbi kezdőév |
| Köd vagy a világ széle látszik a sarokban | kicsi a letöltött környék | nagyobb `terrain.margin_m`, utána `fetch_data.py … --refresh` |
| A visszatekerés követhetetlenül gyors | kevés idő jut rá | nagyobb `prologue_seconds` |
| Víz van ott, ahol nem kellene, vagy a tó hiányzik | rossz vízszint | `terrain.water_level` a legmélyebb száraz pont alá |
| A film túl hosszú vagy kapkod | túl sok vagy túl kevés idő jut egy évre | `auto_keys.min_frames` (két fejezet közt legalább) és `max_frames` (legfeljebb); 24 kocka egy másodperc |

A [tervellenőrző](film.md) ezek nagy részét magától jelzi „NÉZD MEG” sorral. Nem kell minden jelzést megszüntetni: nézd meg a jelzett másodpercet, és ha a képen nem zavaró, hagyd.
