# policy_store.py
# ─────────────────────────────────────────────────────────────
# TRAVEL POLICY RAG ON AZURE AI SEARCH
#
# WHAT THIS REPLACES:
#   bedrock_agent_runtime.retrieve_and_generate() in api_calls.py.
#   That one Bedrock call did two jobs. On Azure they are separate:
#
#     RETRIEVE → Azure AI Search, hybrid mode
#                BM25 keyword search (exact terms like "Section 5",
#                "$250") + vector search (meaning), fused with
#                Reciprocal Rank Fusion (RRF)
#     GENERATE → Azure OpenAI answers from the retrieved chunks only
#
# WHO USES THIS FILE:
#   api_calls.check_travel_policy() → answer_policy_question()
#   ingest_policy.py                → get_vector_store()
#   Sharing one module guarantees the index is written and queried
#   with the same embedding model and the same field layout.
# ─────────────────────────────────────────────────────────────

from __future__ import annotations

import logging
import os
import re
from functools import lru_cache

from langchain_community.vectorstores.azuresearch import AzureSearch
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import AzureOpenAIEmbeddings

from azure_llm import get_llm

logger = logging.getLogger("policy_store")

NO_POLICY_FOUND = (
    "VERDICT: UNKNOWN\n"
    "POLICY_CAP_USD: NONE\n"
    "EXPLANATION: No relevant travel policy text was found for this question."
)


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def index_name() -> str:
    return os.getenv("AZURE_SEARCH_INDEX_NAME", "travel-policy")


def semantic_config() -> str | None:
    """Name of the semantic (re-ranker) configuration, or None to skip re-ranking.

    The semantic ranker is not available on the Free search tier, so it is opt-in.
    """
    return os.getenv("AZURE_SEARCH_SEMANTIC_CONFIG") or None


# ─────────────────────────────────────────────────────────────
# RETRIEVE
# ─────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def get_embeddings() -> AzureOpenAIEmbeddings:
    return AzureOpenAIEmbeddings(
        azure_endpoint=_require("AZURE_OPENAI_ENDPOINT"),
        # A separate deployment from the chat model. Must be the same model at
        # ingestion time and query time, or the vectors are not comparable.
        azure_deployment=os.getenv(
            "AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-ada-002"
        ),
        api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
        api_key=_require("AZURE_OPENAI_API_KEY"),
    )


@lru_cache(maxsize=1)
def get_vector_store() -> AzureSearch:
    """Connect to the index, creating it with the default schema if it is missing.

    Built on first use rather than on import: the constructor makes network
    calls (one embedding call to learn the vector size, one index lookup).
    """
    return AzureSearch(
        azure_search_endpoint=_require("AZURE_SEARCH_ENDPOINT"),
        azure_search_key=_require("AZURE_SEARCH_API_KEY"),
        index_name=index_name(),
        embedding_function=get_embeddings(),
        search_type="hybrid",
        semantic_configuration_name=semantic_config(),
    )


def search_policy(query: str, k: int = 3) -> list[Document]:
    """Top-k policy chunks: hybrid search, plus semantic re-ranking if configured."""
    store = get_vector_store()
    if semantic_config():
        return store.semantic_hybrid_search(query, k=k)
    return store.hybrid_search(query, k=k)


def format_policy_context(docs: list[Document]) -> str:
    """Render chunks as a context block with page references the LLM can cite."""
    parts = []
    for doc in docs:
        source = doc.metadata.get("source", "policy")
        page = doc.metadata.get("page")
        label = f"[{source}, page {page}]" if page else f"[{source}]"
        parts.append(f"{label}\n{doc.page_content.strip()}")
    return "\n\n---\n\n".join(parts)


# ─────────────────────────────────────────────────────────────
# GENERATE
#
# The answer must start with two machine-readable lines. That lets
# api_calls.py read the verdict directly instead of guessing it from
# the wording of a free-text answer.
# ─────────────────────────────────────────────────────────────

POLICY_ANSWER_PROMPT = """You are a compliance analyst for the Macrohard corporate travel policy.
Answer ONLY from the policy excerpts in the user message.
If the excerpts do not contain the rule needed to answer, use VERDICT: UNKNOWN.
Never guess or invent a cap.

Reply in EXACTLY this format — no other text:
VERDICT: PASS or FAIL or UNKNOWN
POLICY_CAP_USD: the one cap in USD that applies to this expense, digits only, or NONE
EXPLANATION: 2-4 sentences. Quote the rule, name the policy section, and give the page.

Rules:
  Per-item expenses (flight, hotel, meal, transport):
    PASS when the proposed cost is at or below the cap, FAIL when it is above.
    Pick the cap that matches the trip (domestic vs international, city tier).
  Total trip cost:
    The policy sets approval levels, not a single cap. Use POLICY_CAP_USD: NONE.
    VERDICT is PASS when the trip may proceed with an approval the policy defines.
    State the required approval level and notice period in EXPLANATION."""


def answer_policy_question(query: str, k: int = 3) -> str:
    """Retrieve the relevant policy chunks, then answer the question from them."""
    docs = search_policy(query, k=k)
    if not docs:
        return NO_POLICY_FOUND

    response = get_llm().invoke(
        [
            SystemMessage(content=POLICY_ANSWER_PROMPT),
            HumanMessage(
                content=(
                    f"POLICY EXCERPTS:\n{format_policy_context(docs)}\n\n"
                    f"QUESTION:\n{query}"
                )
            ),
        ]
    )
    return response.content


# ─────────────────────────────────────────────────────────────
# READ THE VERDICT
# ─────────────────────────────────────────────────────────────

_VERDICT_RE = re.compile(r"^\s*VERDICT:\s*\**\s*(PASS|FAIL|UNKNOWN)\b", re.I | re.M)
_CAP_RE = re.compile(r"^\s*POLICY_CAP_USD:\s*\**\s*\$?\s*([\d,]+(?:\.\d+)?)", re.I | re.M)


def parse_answer(policy_text: str) -> tuple[str | None, float | None]:
    """Pull (verdict, cap) out of an answer. Either can be None if absent."""
    verdict_match = _VERDICT_RE.search(policy_text or "")
    cap_match = _CAP_RE.search(policy_text or "")
    verdict = verdict_match.group(1).upper() if verdict_match else None
    cap = float(cap_match.group(1).replace(",", "")) if cap_match else None
    return verdict, cap


def status_from_answer(
    policy_text: str, item_type: str, amount_usd: float
) -> str | None:
    """Turn a policy answer into PASS / FAIL, or None if it cannot be read.

    The LLM reads the policy and finds the cap; the comparison is done here in
    code, because arithmetic is exactly what an LLM should not be trusted with.
    """
    verdict, cap = parse_answer(policy_text)

    if cap is not None and item_type != "total_trip":
        status = "PASS" if float(amount_usd) <= cap else "FAIL"
        if verdict in ("PASS", "FAIL") and verdict != status:
            logger.warning(
                "Policy verdict %s contradicts the numbers (%s vs cap %s) — using %s",
                verdict, amount_usd, cap, status,
            )
        return status

    if verdict in ("PASS", "FAIL"):
        return verdict
    return None
