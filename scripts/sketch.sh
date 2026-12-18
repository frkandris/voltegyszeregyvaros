#!/usr/bin/env bash
# Egy vázlat összes bemenetét együtt őrizzük, hogy össze lehessen vetni a következővel.
set -euo pipefail
cd "$(dirname "$0")/.."
city="${1:?városazonosító kell}"
version="${2:?változat kell, pl. v01}"
[[ "$city" =~ ^[a-z][a-z0-9_-]*$ && "$city" != raw && "$version" =~ ^v[0-9]+$ ]] || exit 2
config="cities/$city/film.json"
target="out/$city/$version"
if [[ -e "$target" ]]; then echo "Már létezik: $target. Adj új verziót." >&2; exit 2; fi
uv run python -c '
import sys
from citylapse.config import load_config
if load_config(sys.argv[1])["name"] != sys.argv[2]:
    sys.exit("A mappanév és a film.json name mezője tér el.")' "$config" "$city"
uv run python scripts/fetch_data.py "$config"
uv run python scripts/prepare_scene.py "$config"
mkdir -p "out/$city"
tmp=$(mktemp -d "out/$city/.$version.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
cp "$config" "$tmp/film.json"
cp -R "data/$city" "$tmp/scene"
uv run python tools/vazlat.py "$tmp/scene/scene.json" "$tmp/index.html" --cimkek "$version"
cp tools/vendor/three.LICENSE assets/fonts/OFL-BarlowCondensed.txt "$tmp/"
mv "$tmp" "$target"
echo "Nyisd meg: $target/index.html"
