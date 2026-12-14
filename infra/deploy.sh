#!/usr/bin/env bash
# Deploy the whole platform and the API image. Run from anywhere; it works from the project root.
#
#   az login
#   export OPENWEATHER_API_KEY=... EXCHANGE_API_KEY=...        # never written to disk
#   export OPENAI_ACCOUNT=<existing account> OPENAI_ENDPOINT=https://<it>.openai.azure.com/
#   # (or: export CREATE_OPENAI=true   to create a new account and both model deployments)
#   bash infra/deploy.sh
#
# Optional: RG (default rg-travel-agent-prod), LOCATION (default eastus2), PREFIX (default travel),
#           OPENAI_RG (resource group of the existing account if it is not $RG),
#           SEARCH_SKU (free|basic), CONTENT_SAFETY_SKU (F0|S0), DRY_RUN=1 (what-if only).
set -euo pipefail
cd "$(dirname "$0")/.."

RG="${RG:-rg-travel-agent-prod}"
LOCATION="${LOCATION:-eastus2}"
TAG="${TAG:-$(date +%Y%m%d%H%M%S)}"
export OPENWEATHER_API_KEY="${OPENWEATHER_API_KEY:?Set OPENWEATHER_API_KEY}"
export EXCHANGE_API_KEY="${EXCHANGE_API_KEY:?Set EXCHANGE_API_KEY}"

if [[ "${CREATE_OPENAI:-false}" != "true" ]]; then
  : "${OPENAI_ACCOUNT:?Set OPENAI_ACCOUNT (existing account) or CREATE_OPENAI=true}"
  : "${OPENAI_ENDPOINT:?Set OPENAI_ENDPOINT (existing account endpoint)}"
fi

az account show --query "{subscription:name, user:user.name}" -o table

echo "Resource group $RG ($LOCATION)"
az group create -n "$RG" -l "$LOCATION" --tags managedBy=bicep -o none

if [[ "${DRY_RUN:-0}" == "1" ]]; then
  az deployment group what-if -g "$RG" -f infra/main.bicep -p infra/main.bicepparam
  exit 0
fi

echo "Phase 1/2: infrastructure with a placeholder image"
APP_IMAGE="mcr.microsoft.com/k8se/quickstart:latest" APP_PORT=80 \
  az deployment group create -g "$RG" -n "travel-infra-1" \
    -f infra/main.bicep -p infra/main.bicepparam -o none

out() { az deployment group show -g "$RG" -n "$1" --query "properties.outputs.$2.value" -o tsv; }
ACR_NAME=$(out travel-infra-1 acrName)
ACR_SERVER=$(out travel-infra-1 acrLoginServer)

echo "Building the API image in Azure Container Registry (no local Docker needed)"
az acr build -r "$ACR_NAME" -t "travel-agent:${TAG}" .

echo "Phase 2/2: roll the app out with the real image"
APP_IMAGE="${ACR_SERVER}/travel-agent:${TAG}" APP_PORT=8000 \
  az deployment group create -g "$RG" -n "travel-infra-2" \
    -f infra/main.bicep -p infra/main.bicepparam -o none

URL=$(out travel-infra-2 appUrl)
echo
echo "Deployed: $URL"
echo "Health:   curl $URL/health"
echo "Docs:     $URL/docs"
echo
echo "Next:"
echo "  1. bash infra/make_env.sh        # writes .env.generated for local runs and ingestion"
echo "  2. python ingest_policy.py path/to/HR-TRAV-001.pdf --verify \"international hotel cap\""
echo "  3. Turn on authentication before sharing the URL (see README-INFRA.md)"
