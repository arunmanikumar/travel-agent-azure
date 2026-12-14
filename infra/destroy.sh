#!/usr/bin/env bash
# Deletes the resource group this IaC created. Refuses any group that is not tagged managedBy=bicep,
# so it cannot delete a group you made by hand (for example the one holding your Foundry project).
set -euo pipefail

RG="${RG:-rg-travel-agent-prod}"

TAGGED=$(az group show -n "$RG" --query "tags.managedBy" -o tsv 2>/dev/null || true)
if [[ "$TAGGED" != "bicep" ]]; then
  echo "Refusing: resource group '$RG' is missing the tag managedBy=bicep." >&2
  exit 1
fi

echo "This deletes EVERYTHING in resource group '$RG':"
az resource list -g "$RG" --query "[].{name:name, type:type}" -o table
read -r -p "Type the group name to confirm: " CONFIRM
[[ "$CONFIRM" == "$RG" ]] || { echo "Cancelled."; exit 1; }

az group delete -n "$RG" --yes --no-wait
echo "Deletion started."
echo "Key Vault and Cognitive Services accounts are soft-deleted. To redeploy with the same names, purge them:"
echo "  az keyvault list-deleted -o table   then   az keyvault purge --name <vault>"
echo "  az cognitiveservices account list-deleted -o table   then   az cognitiveservices account purge ..."
