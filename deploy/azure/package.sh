#!/usr/bin/env bash
# Build an App Service ZIP for Linux x86_64. Only runtime files enter the archive.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
out=${1:?Pass an absolute output ZIP path}
[[ "$out" = /* && "$out" = *.zip ]] || exit 2
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cd "$repo"
mkdir -p "$stage/backend" "$stage/frontend"
VITE_API_BASE=/api VITE_WS_API_BASE= npm --prefix frontend run build
cp -R backend/app backend/alembic backend/alembic.ini "$stage/backend/"
cp -R mcp_servers "$stage/"
cp -R frontend/dist "$stage/frontend/"
find "$stage" -type d -name __pycache__ -prune -exec rm -rf {} +
uv export --frozen --package nba-moa-agents --no-dev --no-emit-workspace --no-hashes --no-annotate > "$stage/requirements.txt"
# Les deux processus Python isolent leurs versions de FastAPI et de MCP.
mkdir -p "$stage/experiments/maf/nba"
cp experiments/maf/nba/*.{py,json} "$stage/experiments/maf/nba/"
uv export --directory experiments/maf --frozen --no-dev --no-emit-workspace --no-hashes --no-annotate > "$stage/maf.txt"
cd "$stage"
install_libs() {
    uv pip install --python-version 3.11 --python-platform x86_64-manylinux_2_28 \
        --target "$2" -r "$1"
}
install_libs requirements.txt packages
install_libs maf.txt maf_lib
zip -qr site.zip backend mcp_servers frontend packages requirements.txt experiments maf_lib
unzip -tq site.zip
mv site.zip "$out"
