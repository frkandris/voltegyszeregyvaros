#!/usr/bin/env bash
# Próbarender: egy rövid szakasz a teljes videóból, valós sebességgel, a hosszú render előtt.
# Használat: scripts/preview.sh cities/budapest/film.json ÉVSZÁM [másodperc=8] [scale%=50]
# Kimenet: out/<név>/preview.mp4 (a teljes render képkockáihoz és videójához nem nyúl)
set -euo pipefail
cd "$(dirname "$0")/.."

config="${1:?add meg a konfigurációt, pl. cities/budapest/film.json}"
year="${2:?add meg, melyik évtől induljon a próba}"
seconds="${3:-8}"
scale="${4:-50}"
[[ "$seconds" =~ ^[1-9][0-9]*$ && "$scale" =~ ^[1-9][0-9]*$ ]] || {
  echo "hibás másodperc vagy scale" >&2; exit 2; }

uv run python -c '
import sys
from citylapse.config import load_config
from citylapse.research_gate import require
require(load_config(sys.argv[1]))' "$config"
uv run python scripts/fetch_data.py "$config"
uv run python scripts/prepare_scene.py "$config"
# a név, az fps és a szakasz képkockái a validált konfigurációból és a scene.json-ból
read -r name fps first last offset < <(uv run python -c '
import json, sys; sys.path.insert(0, ".")
from citylapse.config import load_config
from citylapse.timeline import Timeline
c = load_config(sys.argv[1])
n = c["name"]
t = Timeline.from_dict(json.load(open(f"data/{n}/scene.json"))["timeline"])
first = round(t.frame_at(float(sys.argv[2])))
last = min(first + int(sys.argv[3]) * t.fps - 1, t.frame_end)
print(n, t.fps, first, last, (first - t.frame_start) / t.fps)' "$config" "$year" "$seconds")
out="out/$name"
staging="$out/preview.tmp"

rm -rf "$staging"
blender -b --python-exit-code 1 -P blender/build_scene.py -- "data/$name/scene.json" \
  --out "$out/preview-scene" --scale "$scale" --range "$first:$last" --frames-dir "$staging"
count=$((last - first + 1))
audio=()  # hangsáv, ha a konfig ad (prepare_scene.py → audio.json)
[[ -f "data/$name/audio.json" ]] && audio=(--audio "data/$name/audio.json" --audio-offset "$offset")
[[ -f "data/$name/post.json" ]] && audio+=(--post "data/$name/post.json" --audio-offset "$offset")
uv run python scripts/compose.py video "$staging" "$out/preview.mp4" --fps "$fps" \
  --total-frames "$count" --expected-count "$count" "${audio[@]}"
rm -rf "$staging"
echo "kész: $out/preview.mp4 ($count képkocka, $first–$last)"
