#!/usr/bin/env bash
# Teljes folyamat egy városra: letöltés → scene.json → Blender-render → MP4.
set -euo pipefail
cd "$(dirname "$0")/.."

config="${1:?add meg a konfigurációt, pl. cities/budapest/film.json}"
scale="${2:-100}"
step="${3:-1}"
samples="${4:-32}"  # EEVEE-minták a világképhez: kevesebb = gyorsabb, kicsit zajosabb
[[ "$scale" =~ ^[1-9][0-9]*$ && "$scale" -le 400 ]] || { echo "hibás scale: $scale" >&2; exit 2; }
[[ "$step" =~ ^[1-9][0-9]*$ ]] || { echo "hibás step: $step" >&2; exit 2; }
[[ "$samples" =~ ^[1-9][0-9]*$ ]] || { echo "hibás samples: $samples" >&2; exit 2; }

# A név a validált konfigurációból (csak [a-z0-9_-] lehet); az fps és a kockaszámok a kész
# jelenetből, a prepare_scene.py után (scripts/render_counts.py: a konfig kulcsaiban nincs
# benne a kamera útjához nyújtott idő – 8. kör)
name=$(uv run python -c '
import sys; sys.path.insert(0, ".")
from citylapse import research_gate
from citylapse.config import load_config
cfg = load_config(sys.argv[1])
research_gate.require(cfg)  # új városnál nincs videórender a kutatás elfogadása előtt
print(cfg["name"])
' "$config")
out="out/$name"
staging="$out/frames.tmp"

# a hiányzó nyersadatot letölti, a meglévőt nem frissíti (#558: a k14-es próbarender csendben
# újratöltötte a land.json-t); eltérő OSM-lekérdezésnél hibával áll le – frissítés tudatosan:
# scripts/fetch_data.py <konfig> --refresh
uv run python scripts/fetch_data.py "$config"
uv run python scripts/prepare_scene.py "$config"
read -r fps total expected prologue < <(uv run python scripts/render_counts.py \
  "data/$name/scene.json" "$step")
[[ "$expected" =~ ^[1-9][0-9]*$ ]] || { echo "nincs kockaszám a jelenetből" >&2; exit 2; }
uv run python tools/plan_check.py "$config"

# a felbontás páros legyen (libx264; a Blender lefelé kerekít); 67%-on 1286×723 lett, és csak az összefűzés bukott el,
# a felhős render után (7. kör)
uv run python -c '
import sys; sys.path.insert(0, ".")
from citylapse.blender_contract import layout
from citylapse.config import load_config
w, h = (v * int(sys.argv[2]) // 100 for v in layout(load_config(sys.argv[1]).get("format")).resolution)
sys.exit(0 if w % 2 == 0 and h % 2 == 0 else f"páratlan felbontás: {w}×{h} (scale {sys.argv[2]}%)")
' "$config" "$scale"

# átmeneti könyvtárba renderelünk; a régi képkockák csak siker után cserélődnek
rm -rf "$staging"
blender -b --python-exit-code 1 -P blender/build_scene.py -- "data/$name/scene.json" \
  --out "$out" --scale "$scale" --samples "$samples" --step "$step" --frames-dir "$staging"
# háttér + feliratréteg összefűzése. A compose.py ellenőrzi, hogy a két réteg kockái
# párban és folytonosan megvannak; a rátát úgy választja, hogy lépésközzel is a teljes
# idővonal hossza jöjjön ki; átmeneti fájlba ír, és csak siker után cserél.
audio=()  # hangsáv, ha a konfig ad (prepare_scene.py → audio.json)
[[ -f "data/$name/audio.json" ]] && audio=(--audio "data/$name/audio.json")
# nyitócím (teaser) és záróképernyő a forrásokkal (prepare_scene.py → cards.json)
blender -b --python-exit-code 1 -P blender/render_cards.py -- "data/$name/cards.json" \
  --out "$out/cards" --scale "$scale"
uv run python scripts/compose.py video "$staging" "$out/$name.mp4" --fps "$fps" \
  --total-frames "$total" --expected-count "$expected" --rewind-seconds 4 ${audio[@]+"${audio[@]}"} \
  --cards "$out/cards" --post "data/$name/post.json" --step "$step"
count=$(find "$staging/world" -name '*.png' | wc -l | tr -d ' ')
rm -rf "$out/frames" && mv "$staging" "$out/frames"
echo "kész: $out/$name.mp4 ($count képkocka)"
