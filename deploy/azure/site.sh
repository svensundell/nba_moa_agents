#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
azd config set auth.useAzCliAuth true
azd env new nba-prod --subscription "$AZURE_SUBSCRIPTION_ID" --location swedencentral --no-prompt
azd env set AZURE_RESOURCE_GROUP rg-nba-moa
azd deploy web --from-package "${1:?archive}" --no-prompt --timeout 420
base=https://nba-moa-sven.azurewebsites.net
curl -fsS --retry 8 --retry-all-errors --max-time 40 "$base/api/health" -o /dev/null
curl -fsS "$base/nba-direct.html" -o /dev/null
for platform in foundry databricks; do
    code=$(curl -sS -o /dev/null -w '%{http_code}' -H "Origin: $base" \
      --json '{"mode":"sports","day":"2025-06-22","team":"OKC"}' "$base/api/architectures/$platform/live")
    test "$code" = 403
done
test "$(curl -sS -o /dev/null -w '%{http_code}' "$base/api/sports/schedule?day=2025-06-22")" = 403
echo "Site disponible · trois contrôles d’accès réussis"
