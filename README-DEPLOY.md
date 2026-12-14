# Deploy and test additions

Copy these files into your project root next to `graph.py`:

| File | Purpose |
|---|---|
| `Dockerfile`, `.dockerignore` | API image (FastAPI + uvicorn); leaves out UI, tests, ingestion |
| `deploy/deploy_containerapp.sh` | ACR build, Container Apps, managed identity roles, secrets |
| `pytest.ini` | Makes `tests/` import root modules; registers the `live` marker your pipeline uses |
| `.env.example` | Every variable the code reads (placeholders only) |
| `tests/test_data_tools.py` | Flights, hotels, country, currency, weather (HTTP faked), health check, dispatcher |
| `tests/test_graph_nodes.py` | Routing, orchestrator, validation, research and policy nodes (LLM faked) |
| `tests/test_graph_flow.py` | Real compiled graph with scripted LLM: retry loop and its stop limit |

## Local

```bash
pip install -r requirements.txt
pytest -q -m "not live"
uvicorn main_api:app --reload --port 8000      # http://localhost:8000/docs
```

## Azure order

1. `python ingest_policy.py <policy.pdf> --verify "international hotel cap"` (needs AZURE_SEARCH_* and the embedding deployment)
2. Cosmos DB database `travel-agent`, container `sessions`, partition key `/session_id`, TTL on (managed identity cannot create them).
3. Export the variables listed at the top of `deploy/deploy_containerapp.sh`, then `bash deploy/deploy_containerapp.sh`.
4. `curl https://<fqdn>/health`, then POST to `/chat`.

## Known issues found while reviewing

1. `/chat` has no authentication. Anyone with the URL can spend your Azure OpenAI quota. Add Entra ID (Container Apps built-in auth) or an API key check before sharing the URL.
2. `graph.detect_international` matches keywords as substrings ("del" in "model"). Use `re.search(rf"\b{re.escape(kw)}\b", text)`. Covered by an `xfail` test that will start failing (strictly) once you fix it, so remove the marker then.
3. `api_calls.check_travel_policy` hardcodes "international routes to India" in the flight query, so a Tokyo or London trip is checked against the India cap.
4. `orchestrator_node` first pass makes an LLM call and discards the output: one wasted call per request.
5. `AZURE_SEARCH_API_KEY` and `CONTENT_SAFETY_KEY` are keys only. OpenAI and Cosmos already fall back to managed identity; Search and Content Safety do not.
6. `print("Part N loaded")` lines run at import in `graph.py` and `app_v2.py`; remove them for production logs.
7. Application Insights is not wired. Logs go to stdout (visible in Log Analytics), but there are no traces or metrics.
8. `requirements.txt` has no upper bounds; run `pip freeze > requirements.lock` once everything passes and install from that in the Dockerfile.
