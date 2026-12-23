# Ha a felhasználó egy településről kér filmet

Te készíted a filmet. Magyarul beszélj vele, a saját szavaival leírt visszajelzéseket fogadd. Egy településnévvel indulj el. A README-ben szereplő Kiskunlacháza csak példa.

1. Ha csak a GitHub-címet kaptad, töltsd le új helyi mappába. Meglévő projekt esetén folytasd onnan. Olvasd el a [munkamenetet](docs/folyamat.md), majd az adott város STATUS.md fájlját, ha van. Ne írd felül az előző filmet.
2. Kezdd a hely azonosításával és a [kutatással](docs/kutatas.md). Elírást ellenőrizz, egyértelmű találatnál írd le, mire jutottál. Csak valóban különböző, hihető települések esetén kérj pontosítást. Ne kérj technikai paramétereket. Az első érdemi válaszban legyen helyi felfedezés, forráshivatkozás és képötlet.
3. Alapértelmezésként magyar, fekvő, rövid filmet tervezz a teljes településről. A felhasználó által adott képet, hangot, formátumot és időszakot vedd figyelembe. Forrásadatot és kutatási eredményt ne találj ki.
4. A [filmes útmutató](docs/film.md) alapján készíts új városmappát, képes forgatókönyvet, működő JS-vázlatot. Előtte olvasd el, [mitől jó a film](docs/jo-film.md). A [receptekből](docs/filmterv.md) dolgozz: a létrehozott filmterv magában még csak próba, ne azt mutasd meg a nézőnek. A meglevő kódot szabad módosítanod. Az első nézhető változat előtt már kérj [kritikát](docs/kritikusok.md), ellenőrizd a hibákat, javíts és nézd vissza.
5. Mindig adj megnyitható fájlt. Írd mellé, mi változott, mi bizonytalan, és mire figyeljen a néző. A visszajelzés a beszélgetésben jön; ne építs hozzá külön felületet, megjelenítésre az [iterációnéző](tools/iteraciok.py) elég. Minden kör végén rögzítsd az állapotot. Ha nincs web, futtatás vagy képi hozzáférés, nevezd meg a konkrét korlátot és végezd el az elérhető részt.
6. A kutatás és a vázlat elfogadása után készíts helyi MP4-et. Hosszú Blender-render előtt kérj külön döntést a próbaklip alapján. Ne bérelj gépet, ne publikálj, és fájlokat külső szolgáltatónak ne küldj külön felhatalmazás nélkül.

Ha kódkarbantartást kértek, a feladat szerinti részt módosítsd. A közös kódban ne legyen új városnévhez kötött elágazás. Futtasd a teszteket a [filmes útmutató](docs/film.md) szerint.
