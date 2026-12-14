# Infrastructure as code (Bicep)

Not compiled or deployed by the author (no Azure CLI in the authoring environment).
Validate before you deploy:

```bash
az bicep build --file infra/main.bicep          # catches syntax and type errors
DRY_RUN=1 bash infra/deploy.sh                  # what-if: shows what would be created, changes nothing
```

## What it creates (resource group `rg-travel-agent-prod`, tagged `managedBy=bicep`)

| Resource | Why |
|---|---|
| User-assigned managed identity | One identity for the app; roles are granted before the app exists |
| Container Registry (Basic) | Holds the API image; AcrPull for the identity |
| Container Apps environment + app | The FastAPI service, 1 to 3 replicas, `/health` probes |
| Azure AI Search | Policy RAG index (`travel-policy`) |
| Cosmos DB (serverless) | Database `travel-agent`, container `sessions`, key `/session_id`, TTL 7 days; Data Contributor role for the identity |
| Content Safety | Input guard |
| Key Vault (RBAC) | Search key, Content Safety key, weather and exchange keys; the app reads them through the identity |
| Log Analytics + Application Insights | Container logs and a connection string for telemetry |
| Azure OpenAI (optional) | `CREATE_OPENAI=true` creates an account with chat and embedding deployments; otherwise your existing account gets the OpenAI User role for the identity |

The app gets no OpenAI key and no Cosmos key. Without them, `azure_llm.py` and `travel_memory.py` fall back to `DefaultAzureCredential`, and `AZURE_CLIENT_ID` selects the user-assigned identity.

## Run

```bash
az login
export OPENWEATHER_API_KEY=...   EXCHANGE_API_KEY=...
# use your existing Foundry / OpenAI resource:
export OPENAI_ACCOUNT=<account name>  OPENAI_ENDPOINT=https://<it>.openai.azure.com/  OPENAI_RG=<its resource group>
export OPENAI_DEPLOYMENT=<chat deployment name>  OPENAI_EMBED_DEPLOYMENT=<embedding deployment name>
bash infra/deploy.sh
bash infra/make_env.sh                       # .env.generated for local runs
python ingest_policy.py path/to/HR-TRAV-001.pdf --verify "international hotel cap"
```

Or create a new OpenAI account instead: `export CREATE_OPENAI=true` (and skip the three OPENAI_ACCOUNT/ENDPOINT/RG lines). That uses model quota in your subscription.

Why two phases: the app cannot pull an image that is not in the registry yet. Phase 1 creates everything with a placeholder image, `az acr build` builds the real one, phase 2 rolls it out.

## Things to know

1. **One free tier each.** Search `free` and Content Safety `F0` allow one per subscription. If your company already has one, set `SEARCH_SKU=basic` or `CONTENT_SAFETY_SKU=S0`.
2. **Role propagation.** Role assignments can take a few minutes. If phase 1 fails on a Key Vault or registry permission, run `deploy.sh` again.
3. **Ingestion needs a key**, so run it from your laptop using `.env.generated`. The index is created on first use.
4. **No authentication on `/chat` yet.** Anyone with the URL can spend your quota. Add Container Apps authentication with Entra ID (needs an app registration) before sharing the URL.
5. **Application Insights** is provisioned and its connection string is in the app's environment, but the code does not send telemetry until you add `azure-monitor-opentelemetry` and call `configure_azure_monitor()` at startup.
6. **Cleanup:** `bash infra/destroy.sh` deletes only a group tagged `managedBy=bicep`. It will not touch a resource group you created by hand.

## Azure DevOps: Deploy stage for Container Apps

Replace the App Service deployment in `azure-pipelines.yml` with:

```yaml
- stage: Deploy
  dependsOn: Build
  condition: and(succeeded(), eq(variables['Build.SourceBranch'], 'refs/heads/main'))
  jobs:
  - deployment: DeployToAzure
    environment: travel-agent-prod
    strategy:
      runOnce:
        deploy:
          steps:
          - checkout: self
          - task: AzureCLI@2
            displayName: Build image and update the Container App
            inputs:
              azureSubscription: $(azureServiceConnection)
              scriptType: bash
              scriptLocation: inlineScript
              inlineScript: |
                az acr build -r $(acrName) -t travel-agent:$(Build.BuildId) .
                az containerapp update -g $(resourceGroup) -n ca-travel-api \
                  --image $(acrName).azurecr.io/travel-agent:$(Build.BuildId)
```

Define `acrName` and `resourceGroup` as pipeline variables. The service connection needs Contributor on the group (or AcrPush plus Container Apps Contributor).
