# CI/CD setup (GitHub Actions), about 10 minutes

| Trigger | Jobs |
|---|---|
| Pull request to main | test: unit tests, secret scan, dependency audit, Bicep lint |
| Push to main | test, build (image and vulnerability scan), deploy (approval, smoke test, automatic rollback) |

See the chat message for the setup commands (OIDC app registration, roles, repo secrets and
variables, environment approval, branch protection).

Remove `continue-on-error` on pip-audit and trivy to make vulnerabilities fail the build.
Rollback by hand:
    az containerapp update -g $RG -n $APP --image <old image from the run log>
