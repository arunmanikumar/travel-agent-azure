#!/usr/bin/env bash
# One-time setup: lets GitHub Actions log in to Azure with OIDC (no password stored)
# and sets the repo secrets and variables the workflow needs.
#
# Usage:
#   az login
#   gh auth login                      # optional; without it the script prints the values to set by hand
#   GH_REPO=OWNER/REPO bash scripts/setup_github_oidc.sh
#
# Optional: RG (default rg-travel-agent-prod4), ENV_NAME (default travel-agent-prod)
set -euo pipefail

: "${GH_REPO:?Set GH_REPO=OWNER/REPO, for example GH_REPO=arun/travel-agent-azure}"
RG="${RG:-rg-travel-agent-prod4}"
ENV_NAME="${ENV_NAME:-travel-agent-prod}"
APP_NAME="github-travel-agent"

SUB=$(az account show --query id -o tsv)
TENANT=$(az account show --query tenantId -o tsv)
ACR=$(az acr list -g "$RG" --query "[0].name" -o tsv)
CAPP=$(az containerapp list -g "$RG" --query "[0].name" -o tsv)
[ -n "$ACR" ]  || { echo "No container registry found in $RG"; exit 1; }
[ -n "$CAPP" ] || { echo "No container app found in $RG"; exit 1; }
echo "Subscription: $SUB | RG: $RG | ACR: $ACR | App: $CAPP | Repo: $GH_REPO"

# 1. App registration + service principal (reuse if it already exists)
APP_ID=$(az ad app list --display-name "$APP_NAME" --query "[0].appId" -o tsv)
if [ -z "$APP_ID" ]; then
  APP_ID=$(az ad app create --display-name "$APP_NAME" --query appId -o tsv)
  echo "Created app registration $APP_ID"
else
  echo "Reusing app registration $APP_ID"
fi
az ad sp show --id "$APP_ID" >/dev/null 2>&1 || az ad sp create --id "$APP_ID" >/dev/null

# 2. Federated credentials: which GitHub runs may log in as this identity
add_cred() {  # name subject
  local name="$1" subject="$2"
  if az ad app federated-credential list --id "$APP_ID" --query "[?name=='$name'].name" -o tsv | grep -q .; then
    echo "Federated credential $name exists"; return
  fi
  local f; f=$(mktemp)
  cat > "$f" <<JSON
{"name":"$name","issuer":"https://token.actions.githubusercontent.com","subject":"$subject","audiences":["api://AzureADTokenExchange"]}
JSON
  az ad app federated-credential create --id "$APP_ID" --parameters "$f" >/dev/null
  rm -f "$f"
  echo "Created federated credential $name"
}
add_cred gh-main     "repo:${GH_REPO}:ref:refs/heads/main"
add_cred gh-env-prod "repo:${GH_REPO}:environment:${ENV_NAME}"

# 3. Roles: deploy to the resource group, push images to the registry
RG_ID=$(az group show -n "$RG" --query id -o tsv)
ACR_ID=$(az acr show -n "$ACR" --query id -o tsv)
az role assignment create --assignee "$APP_ID" --role Contributor --scope "$RG_ID" >/dev/null 2>&1 || true
az role assignment create --assignee "$APP_ID" --role AcrPush     --scope "$ACR_ID" >/dev/null 2>&1 || true
echo "Roles assigned (Contributor on $RG, AcrPush on $ACR). They can take a minute to take effect."

# 4. GitHub secrets, variables and the environment
if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  gh secret set AZURE_CLIENT_ID       -R "$GH_REPO" --body "$APP_ID"
  gh secret set AZURE_TENANT_ID       -R "$GH_REPO" --body "$TENANT"
  gh secret set AZURE_SUBSCRIPTION_ID -R "$GH_REPO" --body "$SUB"
  gh variable set ACR_NAME           -R "$GH_REPO" --body "$ACR"
  gh variable set RESOURCE_GROUP     -R "$GH_REPO" --body "$RG"
  gh variable set CONTAINER_APP_NAME -R "$GH_REPO" --body "$CAPP"
  gh api -X PUT "repos/${GH_REPO}/environments/${ENV_NAME}" >/dev/null \
    && echo "Environment $ENV_NAME created"
  echo "GitHub secrets and variables set."
else
  cat <<TXT

gh CLI not available or not logged in. Add these by hand in GitHub:
  Settings > Secrets and variables > Actions
  Secrets:   AZURE_CLIENT_ID=$APP_ID
             AZURE_TENANT_ID=$TENANT
             AZURE_SUBSCRIPTION_ID=$SUB
  Variables: ACR_NAME=$ACR
             RESOURCE_GROUP=$RG
             CONTAINER_APP_NAME=$CAPP
  Settings > Environments > New environment: $ENV_NAME
TXT
fi

cat <<TXT

Still to do in the GitHub web UI:
  Settings > Environments > $ENV_NAME > Required reviewers > add yourself
TXT
