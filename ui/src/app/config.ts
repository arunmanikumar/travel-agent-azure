// Base URL of the deployed API (no trailing slash).
// Get it with: az deployment group show -g $RG -n travel-infra-2 --query properties.outputs.appUrl.value -o tsv
export const API_URL = 'https://ca-travel-api.gentlesky-74795fe4.centralus.azurecontainerapps.io';
