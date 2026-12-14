# azure_llm.py
# ─────────────────────────────────────────────────────────────
# SHARED AZURE OPENAI CHAT MODEL
#
# WHAT THIS REPLACES:
#   llm = ChatBedrockConverse(model="us.anthropic.claude-haiku-4-5...")
#   in graph.py, plus the modelArn that Bedrock's retrieve_and_generate
#   used in api_calls.py.
#
# WHY ITS OWN FILE:
#   Two places need the model now: the agents in graph.py and the
#   policy RAG answer in policy_store.py. graph.py imports tools_lc,
#   which imports api_calls — so api_calls cannot import graph back.
#   A small shared module avoids that circular import.
#
# WHY A FUNCTION INSTEAD OF A GLOBAL:
#   Same reason as get_container() in travel_memory.py. Nothing is
#   created at import time, so the app (and the test suite in CI)
#   can import every module without Azure credentials present.
# ─────────────────────────────────────────────────────────────

import os
from functools import lru_cache

from langchain_openai import AzureChatOpenAI


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


@lru_cache(maxsize=1)
def get_llm() -> AzureChatOpenAI:
    """Create the chat model once and reuse it for every agent."""
    settings = {
        "azure_endpoint": _require("AZURE_OPENAI_ENDPOINT"),
        # The deployment NAME you chose in Azure AI Foundry, not a model ID
        "azure_deployment": os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4o"),
        "api_version": os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
        # Same limit as the Bedrock setup
        "max_tokens": int(os.getenv("AZURE_OPENAI_MAX_TOKENS", "4096")),
    }

    # temperature=0 → deterministic responses, as before.
    # Critical for policy checks — you want consistent PASS/FAIL.
    # Reasoning models (GPT-5 family) reject a custom temperature:
    # set AZURE_OPENAI_TEMPERATURE to an empty value to leave it out.
    temperature = os.getenv("AZURE_OPENAI_TEMPERATURE", "0")
    if temperature.strip():
        settings["temperature"] = float(temperature)

    api_key = os.getenv("AZURE_OPENAI_API_KEY")
    if api_key:
        # Local development: API key from .env
        settings["api_key"] = api_key
    else:
        # Production: Managed Identity — no secret to store or rotate.
        # The app's identity needs the "Cognitive Services OpenAI User" role.
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider

        settings["azure_ad_token_provider"] = get_bearer_token_provider(
            DefaultAzureCredential(),
            "https://cognitiveservices.azure.com/.default",
        )

    return AzureChatOpenAI(**settings)
