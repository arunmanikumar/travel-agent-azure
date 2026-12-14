// Travel agent platform on Azure: Container Apps + Search + Cosmos DB + Content Safety
// + Key Vault + Application Insights, with one user-assigned managed identity.
// Optional: Azure OpenAI account with chat and embedding deployments (createOpenAI).
targetScope = 'resourceGroup'

@description('Short name used in resource names (letters and digits, max 8).')
@maxLength(8)
param prefix string = 'travel'

param location string = resourceGroup().location
param tags object = {}

@description('Container image. The first deployment uses a placeholder; deploy.sh passes the real image second.')
param image string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Port the container listens on: 80 for the placeholder, 8000 for the API.')
param targetPort int = 80

@allowed([ 'free', 'basic' ])
@description('Only one free Search service is allowed per subscription.')
param searchSku string = 'free'

@allowed([ 'F0', 'S0' ])
@description('Only one F0 Content Safety resource is allowed per subscription.')
param contentSafetySku string = 'F0'

// ── Azure OpenAI: create new, or use one that already exists ─────────────────
param createOpenAI bool = false
@description('Existing Azure OpenAI / Foundry account name (when createOpenAI is false).')
param openAiAccountName string = ''
@description('Resource group of the existing account. Empty = this resource group.')
param openAiResourceGroup string = ''
@description('Endpoint of the existing account, e.g. https://name.openai.azure.com/')
param openAiEndpoint string = ''
param chatDeploymentName string = 'gpt-4o-mini'
param chatModelName string = 'gpt-4o-mini'
param chatModelVersion string = '2024-07-18'
param chatCapacity int = 30
param embeddingDeploymentName string = 'text-embedding-3-small'
param embeddingCapacity int = 30

@secure()
param openWeatherApiKey string
@secure()
param exchangeApiKey string
param allowedOrigins string = 'http://localhost:8501'

var suffix = take(uniqueString(resourceGroup().id), 6)
var openAiRg = empty(openAiResourceGroup) ? resourceGroup().name : openAiResourceGroup
var isPlaceholder = startsWith(image, 'mcr.microsoft.com/')

// Built-in role definition ids
var acrPullRole = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var kvSecretsUserRole = '4633458b-17de-408a-b874-0445c86b69e6'

// ── Identity ─────────────────────────────────────────────────────────────────
// User-assigned, so it exists (and gets its roles) before the app does.
resource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${prefix}-${suffix}'
  location: location
  tags: tags
}

// ── Observability ────────────────────────────────────────────────────────────
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${prefix}-${suffix}'
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
  }
}

// ── Registry ─────────────────────────────────────────────────────────────────
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acr${prefix}${suffix}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, uami.id, acrPullRole)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRole)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ── Azure AI Search (policy RAG) ─────────────────────────────────────────────
resource search 'Microsoft.Search/searchServices@2023-11-01' = {
  name: 'srch-${prefix}-${suffix}'
  location: location
  tags: tags
  sku: { name: searchSku }
  properties: {
    replicaCount: 1
    partitionCount: 1
    hostingMode: 'default'
  }
}

// ── Content Safety (input guard) ─────────────────────────────────────────────
resource contentSafety 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: 'cs-${prefix}-${suffix}'
  location: location
  tags: tags
  kind: 'ContentSafety'
  sku: { name: contentSafetySku }
  properties: {
    customSubDomainName: 'cs-${prefix}-${suffix}'
    publicNetworkAccess: 'Enabled'
  }
}

// ── Cosmos DB (session memory), serverless ───────────────────────────────────
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: 'cosmos-${prefix}-${suffix}'
  location: location
  tags: tags
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    consistencyPolicy: { defaultConsistencyLevel: 'Session' }
    locations: [
      { locationName: location, failoverPriority: 0, isZoneRedundant: false }
    ]
    capabilities: [ { name: 'EnableServerless' } ]
  }
}

resource cosmosDb 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmos
  name: 'travel-agent'
  properties: { resource: { id: 'travel-agent' } }
}

resource cosmosSessions 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDb
  name: 'sessions'
  properties: {
    resource: {
      id: 'sessions'
      partitionKey: { paths: [ '/session_id' ], kind: 'Hash' }
      defaultTtl: 604800 // 7 days, same as travel_memory.py
    }
  }
}

// 00000000-0000-0000-0000-000000000002 = Cosmos DB Built-in Data Contributor
resource cosmosRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, uami.id, 'data-contributor')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    principalId: uami.properties.principalId
    scope: cosmos.id
  }
}

// ── Azure OpenAI (optional create) and access for the app identity ───────────
module openAiNew 'openai.bicep' = if (createOpenAI) {
  name: 'openai'
  params: {
    name: 'oai-${prefix}-${suffix}'
    location: location
    tags: tags
    chatDeploymentName: chatDeploymentName
    chatModelName: chatModelName
    chatModelVersion: chatModelVersion
    chatCapacity: chatCapacity
    embeddingDeploymentName: embeddingDeploymentName
    embeddingCapacity: embeddingCapacity
  }
}

var openAiName = createOpenAI ? openAiNew.outputs.name : openAiAccountName
var openAiUrl = createOpenAI ? openAiNew.outputs.endpoint : openAiEndpoint

// Runs in the account's resource group, which can differ from this one.
module openAiAccess 'openai-access.bicep' = {
  name: 'openai-access'
  scope: resourceGroup(openAiRg)
  params: {
    accountName: openAiName
    principalId: uami.properties.principalId
  }
}

// ── Key Vault: every secret the app needs ────────────────────────────────────
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

resource kvRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, uami.id, kvSecretsUserRole)
  scope: kv
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsUserRole)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource secretSearch 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'search-key'
  properties: { value: search.listAdminKeys().primaryKey }
}

resource secretSafety 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'content-safety-key'
  properties: { value: contentSafety.listKeys().key1 }
}

resource secretWeather 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'openweather-key'
  properties: { value: openWeatherApiKey }
}

resource secretExchange 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'exchange-key'
  properties: { value: exchangeApiKey }
}

// ── Container Apps ───────────────────────────────────────────────────────────
resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: law.properties.customerId
        sharedKey: law.listKeys().primarySharedKey
      }
    }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${prefix}-api'
  location: location
  tags: union(tags, { 'azd-service-name': 'api' })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${uami.id}': {} }
  }
  // Roles and secrets must exist before the app tries to pull and read them.
  dependsOn: [ acrPull, kvRole, cosmosRole, openAiAccess, secretSearch, secretSafety, secretWeather, secretExchange ]
  properties: {
    managedEnvironmentId: env.id
    configuration: {
      ingress: {
        external: true
        targetPort: targetPort
        transport: 'auto'
      }
      registries: [
        { server: acr.properties.loginServer, identity: uami.id }
      ]
      secrets: [
        { name: 'search-key', keyVaultUrl: '${kv.properties.vaultUri}secrets/search-key', identity: uami.id }
        { name: 'content-safety-key', keyVaultUrl: '${kv.properties.vaultUri}secrets/content-safety-key', identity: uami.id }
        { name: 'openweather-key', keyVaultUrl: '${kv.properties.vaultUri}secrets/openweather-key', identity: uami.id }
        { name: 'exchange-key', keyVaultUrl: '${kv.properties.vaultUri}secrets/exchange-key', identity: uami.id }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            // Tells DefaultAzureCredential which user-assigned identity to use.
            { name: 'AZURE_CLIENT_ID', value: uami.properties.clientId }
            // AZURE_OPENAI_API_KEY and COSMOS_KEY are deliberately absent: the code then uses the identity.
            { name: 'AZURE_OPENAI_ENDPOINT', value: openAiUrl }
            { name: 'AZURE_OPENAI_DEPLOYMENT', value: chatDeploymentName }
            { name: 'AZURE_OPENAI_EMBEDDING_DEPLOYMENT', value: embeddingDeploymentName }
            { name: 'AZURE_SEARCH_ENDPOINT', value: 'https://${search.name}.search.windows.net' }
            { name: 'AZURE_SEARCH_API_KEY', secretRef: 'search-key' }
            { name: 'AZURE_SEARCH_INDEX_NAME', value: 'travel-policy' }
            { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
            { name: 'COSMOS_DB_NAME', value: cosmosDb.name }
            { name: 'COSMOS_CONTAINER_NAME', value: cosmosSessions.name }
            { name: 'CONTENT_SAFETY_ENDPOINT', value: contentSafety.properties.endpoint }
            { name: 'CONTENT_SAFETY_KEY', secretRef: 'content-safety-key' }
            { name: 'OPENWEATHER_API_KEY', secretRef: 'openweather-key' }
            { name: 'EXCHANGE_API_KEY', secretRef: 'exchange-key' }
            { name: 'ALLOWED_ORIGINS', value: allowedOrigins }
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appi.properties.ConnectionString }
          ]
          probes: isPlaceholder ? [] : [
            {
              type: 'Liveness'
              httpGet: { path: '/health', port: targetPort }
              initialDelaySeconds: 15
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: { path: '/health', port: targetPort }
              initialDelaySeconds: 5
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 3
        rules: [
          { name: 'http-load', http: { metadata: { concurrentRequests: '20' } } }
        ]
      }
    }
  }
}

output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
output acrName string = acr.name
output acrLoginServer string = acr.properties.loginServer
output searchName string = search.name
output searchEndpoint string = 'https://${search.name}.search.windows.net'
output cosmosName string = cosmos.name
output cosmosEndpoint string = cosmos.properties.documentEndpoint
output contentSafetyName string = contentSafety.name
output contentSafetyEndpoint string = contentSafety.properties.endpoint
output keyVaultName string = kv.name
output openAiName string = openAiName
output openAiResourceGroup string = openAiRg
output openAiEndpoint string = openAiUrl
output appInsightsName string = appi.name
output identityClientId string = uami.properties.clientId
