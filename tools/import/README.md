# Városanyagok importja

`build_sources.py` a fő (privát) projekt kutatási anyagaiból állítja össze a `cities/<id>/research/sources.csv` forráslistákat Szentendre, Székesfehérvár és Sydney számára.

- **Bemenet:** a fő projekt `docs/` mappájának kutatási jegyzetei (`szentendre-*`, `kutatas-*`), térkép-, szöveg- és fotókatalógusai (`*-terkepek.csv`, `*-szovegek.csv`, `*-foto-pontok.tsv`), valamint a Szentendre-fotók `CREDITS.md` fájlja.
- **Kimenet:** `sources.csv` városonként, oszlopai: `id, jel, tipus, cim, link, gyujtemeny_kiado, licenc, felhasznalas`. A típus: térkép, fotó, szöveg vagy adat.
- **Csak hivatkozás:** képet, térképfájlt vagy PDF-et nem másol. A fotók linkje a Wikimedia Commons fájloldalára mutat.
- **Szűrés:** a belső jelöléseket (körszámok, kérdéskövetés, fájlútvonalak) a szkript kiszedi a szövegekből.

Futtatás (a fő projekt csak olvasásra szolgál):

```bash
python3 tools/import/build_sources.py --src /út/a/fő/projekthez --dst cities
```
