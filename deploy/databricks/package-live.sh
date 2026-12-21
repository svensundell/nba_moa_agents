#!/usr/bin/env bash
set -euo pipefail
out=${1:?Indiquer un nouveau dossier de sortie}
here=$(cd "$(dirname "$0")" && pwd)
mkdir "$out"
mkdir "$out/nba"
cp "$here/app.yaml" "$out/app.yaml"
cp "$here/requirements.txt" "$out/"
cp "$here"/../../experiments/maf/nba/{__init__,dbx_live,dbx_tools,genie_live,live,sports}.py "$out/nba/"
