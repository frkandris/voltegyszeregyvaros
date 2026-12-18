"""Render előtti ellenőrzés a kész renderelési terven (citylapse.plan_check).

Mit csinál: a scene.json-ból (prepare_scene.py kimenete) és a konfigból kiszámolja ugyanazt a
kamerapályát, idővonalat, vonatmenetrendet és hangtervet, amit a Blender és a compose.py
használ, és kilistázza a hibákat: kamerarántás, megtorpanás, túl gyors fordulás, a kamera a
tetők közt, a fejezetcímnél még mozgó kamera, a képről lelógó esemény vagy szerelvény, 12 s-nál
hosszabb üres szakasz, olvashatatlan felirat, torlódó fotó, angol szó vagy hibás „… KOR”, rövid
hangáttűnés.
Bemenet: a konfiguráció (a scene.json helyét a `name`-ből veszi: data/<name>/scene.json).
A hangsávot is lekeveri és megméri (tools/audio_check.py, kb. 15 s; `--no-audio`: kihagyja).
Futtatás (Blender nélkül, gyors):
    uv run python tools/plan_check.py cities/budapest/film.json [--max-film-s 245] [--no-audio]
    uv run python tools/plan_check.py cities/budapest/film.json --only "templom" --only "kinövő"
      (csak az illeszkedő nevű ellenőrzések, hang nélkül: gyors paraméterkereséshez; a render
      előtti kapu – scripts/render.sh – mindig az egészet futtatja). #447: --only mellett a terv
      csak a kiválasztott ellenőrzések deklarált részeiből épül fel (plan_check.NEEDS: egy
      kiadási ellenőrzéshez nem kell a terepre ültetés és a kamerapálya); a többi rész csak akkor,
      ha egy ellenőrzés mégis kéri (LazyPlan).
Kilépési kód: 0, ha minden rendben; 1, ha van hiba (a scripts/render.sh ezt render előtt futtatja).
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from citylapse.config import load_config  # noqa: E402
from citylapse.plan_check import (  # noqa: E402
    PlanContext,
    check_all,
    plan_parts_for,
    year_dim_report,
)

# A vizuális rendezésről a néző és a kritikusok döntenek. A hibás adatot javítani kell.
REQUIRED_CHECKS = {"hivatkozások", "modellek forrása", "hangterv", "időzítés kamerához és hanghoz"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("config", type=Path)
    ap.add_argument("--strict", action="store_true", help="a filmes észrevétel is hibának számít")
    ap.add_argument("--no-audio", action="store_true",
                    help="a hangsáv render előtti ellenőrzése nélkül (tools/audio_check.py)")
    ap.add_argument("--max-film-s", type=float, default=None,
                    help="a film legnagyobb hossza (a nyitás és az epilógus nélkül)")
    ap.add_argument("--only", action="append", default=None, metavar="NÉVRÉSZLET",
                    help="csak az ilyen nevű ellenőrzések (ismételhető; hang nélkül)")
    args = ap.parse_args()
    if args.only:
        args.no_audio = True
    cfg = load_config(args.config)
    ctx = PlanContext(Path("data") / cfg["name"] / "scene.json")
    if args.only:  # #447: csak a kiválasztott ellenőrzések részei (a többi lustán, ha kell)
        plan = ctx.lazy_plan()
        ctx.build(plan_parts_for(args.only))
    else:
        plan = ctx.plan()
    max_s = args.max_film_s or cfg.get("output", {}).get("max_film_s")
    results = check_all(plan, audio=cfg.get("audio"), language=cfg.get("language", "hu"),
                        max_film_s=max_s, cfg=cfg, only=args.only)
    bad = notes = 0
    for name, problems in results.items():
        required = args.strict or name in REQUIRED_CHECKS
        mark = "OK " if not problems else "HIBA" if required else "NÉZD MEG"
        print(f"[{mark}] {name}" + (f" ({len(problems)})" if problems else ""))
        for problem in problems:
            print(f"       {problem}")
        if required:
            bad += len(problems)
        else:
            notes += len(problems)
    # k21 (P2-2): a halvány évszám szakaszai, hogy a kész próbán ellenőrizhetők legyenek
    print("[INFO] halvány évszám: " + (", ".join(year_dim_report(plan)) or "nincs"))
    root = Path(__file__).resolve().parent.parent
    if not args.no_audio and (root / "data" / cfg["name"] / "audio.json").exists():
        import subprocess

        # a hang a kész hangsávon mérve (9. kör, a tulajdonos: „hangot tudsz render nélkül is
        # tesztelni”); külön folyamat: a compose.py és a check_render.py modulként töltődik
        res = subprocess.run([sys.executable, str(Path(__file__).with_name("audio_check.py")),
                              str(args.config)], capture_output=True, text=True)
        lines = [ln for ln in res.stdout.splitlines() if "HIBA" in ln]
        print(f"[{'OK ' if res.returncode == 0 else 'HIBA'}] hangsáv (lekeverve)"
              + (f" ({len(lines)})" if lines else ""))
        for ln in lines:
            print(f"       {ln.strip().removeprefix('HIBA: ')}")
        if res.returncode not in (0, 1) or (res.returncode and not lines):
            print(f"       a hangellenőrzés nem futott le: {res.stderr.strip()[-300:]}")
        bad += max(len(lines), 1 if res.returncode else 0)
    if args.only:
        print(f"[INFO] csak {len(results)} ellenőrzés futott (--only): nem render előtti kapu")
    print(f"{bad} hiba, {notes} átnézendő filmes észrevétel")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
