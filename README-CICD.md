# CI/CD setup (Azure DevOps), about 10 minutes

## What the pipeline does
| Trigger | Stages |
|---|---|
| Pull request to main | Test only: unit tests, secret scan, dependency audit, Bicep lint |
| Push to main | Test, Build (image and vulnerability scan), Deploy (approval, smoke test, automatic rollback) |

## One-time setup
1. **Service connection.** Project settings, Service connections, New, Azure Resource Manager,
   Workload identity federation (automatic), scope to the resource group. Note its name.
   Give its identity `Contributor` on the resource group and `AcrPush` on the registry.
2. **Pipeline variables.** Pipelines, Edit, Variables:
   `azureServiceConnection`, `acrName`, `resourceGroup`, `containerAppName`. No secrets go here.
3. **Create the pipeline.** Pipelines, New, your repo, Existing Azure Pipelines YAML, `/azure-pipelines.yml`.
4. **Approval gate.** Pipelines, Environments, `travel-agent-prod` (created on first run),
   Approvals and checks, Approvals, add yourself. Deploys now wait for a click.
5. **Branch policy.** Repos, Branches, main, Branch policies: require a PR, require the build
   validation (this pipeline), and one reviewer. Nobody can push to main without passing tests.

## Rollback
The deploy step records the running image first. If the update or the smoke test fails, it
re-deploys that image and fails the run. Manual rollback:
    az containerapp update -g $RG -n $APP --image <old image tag from the run log>

## Tighten later
- Remove `continueOnError` on pip-audit and trivy to make vulnerabilities fail the build.
- Add a golden-dataset evaluation stage that fails the build when the score drops.
