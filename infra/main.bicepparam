using 'main.bicep'

// Nothing secret lives in this file: values come from environment variables set by deploy.sh.

param prefix = readEnvironmentVariable('PREFIX', 'travel')
param image = readEnvironmentVariable('APP_IMAGE', 'mcr.microsoft.com/k8se/quickstart:latest')
param targetPort = int(readEnvironmentVariable('APP_PORT', '80'))

param searchSku = readEnvironmentVariable('SEARCH_SKU', 'free')
param contentSafetySku = readEnvironmentVariable('CONTENT_SAFETY_SKU', 'F0')

param createOpenAI = bool(readEnvironmentVariable('CREATE_OPENAI', 'false'))
param openAiAccountName = readEnvironmentVariable('OPENAI_ACCOUNT', '')
param openAiResourceGroup = readEnvironmentVariable('OPENAI_RG', '')
param openAiEndpoint = readEnvironmentVariable('OPENAI_ENDPOINT', '')
param chatDeploymentName = readEnvironmentVariable('OPENAI_DEPLOYMENT', 'gpt-4.1-mini')
param embeddingDeploymentName = readEnvironmentVariable('OPENAI_EMBED_DEPLOYMENT', 'text-embedding-3-small')

param allowedOrigins = readEnvironmentVariable('ALLOWED_ORIGINS', 'http://localhost:8501')
param openWeatherApiKey = readEnvironmentVariable('OPENWEATHER_API_KEY')
param exchangeApiKey = readEnvironmentVariable('EXCHANGE_API_KEY')
param chatModelName = readEnvironmentVariable('CHAT_MODEL', 'gpt-4.1-mini')
param chatModelVersion = readEnvironmentVariable('CHAT_MODEL_VERSION', '2025-04-14')
param chatCapacity = int(readEnvironmentVariable('CHAT_CAPACITY', '30'))
