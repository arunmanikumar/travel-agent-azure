#!/usr/bin/env bash
# Writes .env.generated (mode 600) with endpoints and keys for LOCAL runs and policy ingestion.
# Keys are read from Azure and written straight to the file; nothing is printed to the screen.
# Review it, then copy the lines you want into your .env. Never commit it.
set -euo pipefail
cd "$(dirname "$0")/.."

RG="${RG:-rg-travel-agent-prod}"
D="travel-infra-2"
out() { az deployment group show -g "$RG" -n "$D" --query "properties.outputs.$1.value" -o tsv; }

SEARCH=$(out searchName)
COSMOS=$(out cosmosName)
SAFETY=$(out contentSafetyName)
OAI=$(out openAiName)
OAI_RG=$(out openAiResourceGroup)

umask 077
{
  echo "AZURE_OPENAI_ENDPOINT=$(out openAiEndpoint)"
  echo "AZURE_OPENAI_API_KEY=$(az cognitiveservices account keys list -g "$OAI_RG" -n "$OAI" --query key1 -o tsv)"
  echo "AZURE_OPENAI_DEPLOYMENT=${OPENAI_DEPLOYMENT:-gpt-4o-mini}"
  echo "AZURE_OPENAI_EMBEDDING_DEPLOYMENT=${OPENAI_EMBED_DEPLOYMENT:-text-embedding-3-small}"
  echo "AZURE_SEARCH_ENDPOINT=$(out searchEndpoint)"
  echo "AZURE_SEARCH_API_KEY=$(az search admin-key show -g "$RG" --service-name "$SEARCH" --query primaryKey -o tsv)"
  echo "AZURE_SEARCH_INDEX_NAME=travel-policy"
  echo "COSMOS_ENDPOINT=$(out cosmosEndpoint)"
  echo "COSMOS_KEY=$(az cosmosdb keys list -g "$RG" -n "$COSMOS" --query primaryMasterKey -o tsv)"
  echo "COSMOS_DB_NAME=travel-agent"
  echo "COSMOS_CONTAINER_NAME=sessions"
  echo "CONTENT_SAFETY_ENDPOINT=$(out contentSafetyEndpoint)"
  echo "CONTENT_SAFETY_KEY=$(az cognitiveservices account keys list -g "$RG" -n "$SAFETY" --query key1 -o tsv)"
  echo "OPENWEATHER_API_KEY=${OPENWEATHER_API_KEY:-}"
  echo "EXCHANGE_API_KEY=${EXCHANGE_API_KEY:-}"
} > .env.generated

echo "Wrote .env.generated (not shown). Add it to .gitignore if it is not covered already."
