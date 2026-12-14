# travel_memory.py
# ─────────────────────────────────────────────────────────────────────────────
# COSMOS DB CONVERSATION MEMORY
#
# WHAT THIS FILE DOES:
#   Stores and retrieves conversation history per user session.
#   Every request loads previous turns so the agent has context.
#   Every response saves the new turn for next time.
#
# AZURE MIGRATION:
#   DynamoDB (boto3) is replaced by Azure Cosmos DB, NoSQL API.
#   The public functions are unchanged, so app_v2.py and graph.py
#   need no edits for memory:
#     load_history()  save_turn()  clear_session()
#     get_session_id()  test_connection()
#
# HOW IT FITS THE GRAPH:
#   app_v2.py / main_api.py call load_history() BEFORE run_graph()
#   app_v2.py / main_api.py call save_turn() AFTER run_graph() returns
#   graph.py receives history as part of initial_state
#   orchestrator_node reads history to understand context
#
# COSMOS DB CONTAINER STRUCTURE:
#   One document per session.
#   Partition key: /session_id
#     All data for a conversation sits in one logical partition, so
#     every read and write is a single-partition point operation —
#     the cheapest and fastest operation Cosmos DB offers
#     (about 1 RU for a 1 KB read, regardless of container size).
#   Fields stored per session:
#     id, session_id     → the session key (Cosmos requires "id")
#     history            → list of conversation turns
#     last_trip_context  → structured data from last successful plan
#     turn_count         → how many turns this session has had
#     updated_at         → timestamp of last update
#   TTL: 7 days. Old sessions delete themselves — no cleanup job.
#
# WHAT GOT SIMPLER vs DYNAMODB:
#   Cosmos stores JSON natively, so history and trip context are
#   saved as real lists and dicts — no json.dumps / json.loads.
# ─────────────────────────────────────────────────────────────────────────────

import logging
import os
from datetime import datetime, timezone
from typing import Optional

from azure.core import MatchConditions
from azure.cosmos import CosmosClient, PartitionKey, exceptions
from dotenv import load_dotenv

# Same as api_calls.py — makes the COSMOS_* settings from .env available
# no matter which module is imported first
load_dotenv()

# ── Logging ───────────────────────────────────────────────────────────────────
logger = logging.getLogger("memory")

# ── Constants ─────────────────────────────────────────────────────────────────

# Database and container names — created automatically on first use
# when connecting with an account key
DATABASE_NAME = os.getenv("COSMOS_DB_NAME", "travel-agent")
CONTAINER_NAME = os.getenv("COSMOS_CONTAINER_NAME", "sessions")

# Sessions expire 7 days after their last update
SESSION_TTL_SECONDS = 7 * 24 * 3600

# How many conversation turns to keep in memory
# Older turns are trimmed to save tokens when passed to the LLM
# 10 turns = 5 user messages + 5 assistant responses
# Enough context for a full trip refinement conversation
MAX_HISTORY_TURNS = 10

# How many characters of each assistant turn to store
# Full plans can be 3000+ characters — we truncate for storage efficiency
# The user sees the full plan in the UI — this is just for context loading
MAX_ASSISTANT_CHARS = 1000

# How many times save_turn retries when another request updated
# the same session in between (see save_turn)
MAX_WRITE_ATTEMPTS = 3


# ─────────────────────────────────────────────────────────────
# COSMOS DB CLIENT
#
# WHY A FUNCTION INSTEAD OF A GLOBAL:
#   A global client created at import time fails immediately
#   if Azure credentials are not configured.
#   A function creates the client only when first called.
#   This means the app can start and show the UI even if
#   Cosmos DB is temporarily unreachable.
#
# IN .NET TERMS:
#   Like registering CosmosClient as a singleton and resolving it
#   lazily — one client per process, created on first use.
# ─────────────────────────────────────────────────────────────

# Module-level container client — created once, reused for all calls
# None means not yet initialized
_container = None


def get_container():
    """
    Get or create the Cosmos DB container client.
    Returns None if Cosmos DB cannot be reached — callers must
    handle None. Memory failure must never crash the travel agent.
    """
    global _container

    # Return cached client if already initialized
    if _container is not None:
        return _container

    try:
        endpoint = os.getenv("COSMOS_ENDPOINT")
        if not endpoint:
            raise RuntimeError("COSMOS_ENDPOINT is not set")

        key = os.getenv("COSMOS_KEY")
        if key:
            # Local development: account key from .env.
            # A key is allowed to create the database and container.
            client = CosmosClient(url=endpoint, credential=key)
            database = client.create_database_if_not_exists(id=DATABASE_NAME)
            _container = database.create_container_if_not_exists(
                id=CONTAINER_NAME,
                partition_key=PartitionKey(path="/session_id"),
                default_ttl=SESSION_TTL_SECONDS
            )
        else:
            # Production: Managed Identity — no secret to store or rotate.
            # Data-plane RBAC cannot create databases or containers,
            # so they must already exist (portal, Bicep or Terraform).
            from azure.identity import DefaultAzureCredential

            client = CosmosClient(
                url=endpoint, credential=DefaultAzureCredential()
            )
            _container = client.get_database_client(
                DATABASE_NAME
            ).get_container_client(CONTAINER_NAME)

        logger.info(f"Cosmos DB connected — container: {CONTAINER_NAME}")
        return _container

    except Exception as e:
        logger.error(f"Cosmos DB connection failed: {e}")
        return None


def _read_session(container, session_id: str) -> Optional[dict]:
    """Point read of one session document. None if it does not exist."""
    try:
        # read_item with id + partition key is a direct lookup,
        # the Cosmos equivalent of DynamoDB get_item
        return container.read_item(item=session_id, partition_key=session_id)
    except exceptions.CosmosResourceNotFoundError:
        return None


# ─────────────────────────────────────────────────────────────
# LOAD CONVERSATION HISTORY
#
# CALLED BY: app_v2.py / main_api.py before every run_graph() call
#
# FAILURE BEHAVIOR:
#   If Cosmos DB is unreachable → returns empty history
#   The agent still runs — just without memory context
#   We never block the user because of a memory service failure
#   This is called "graceful degradation" in industry
# ─────────────────────────────────────────────────────────────

def load_history(session_id: str) -> dict:
    """
    Load conversation history for a session from Cosmos DB.

    Args:
        session_id: Unique session identifier (e.g. "user_arun_20261115")

    Returns:
        dict with keys:
          conversation_history  → list of {role, content} dicts
          previous_trip_context → dict of last trip data or None
          turn_count            → how many turns this session has had
    """
    # Default return — used when no history exists or on any error
    empty_result = {
        "conversation_history": [],
        "previous_trip_context": None,
        "turn_count": 0
    }

    container = get_container()
    if container is None:
        # Cosmos DB unavailable — continue without memory
        logger.warning("Cosmos DB unavailable — running without memory")
        return empty_result

    try:
        doc = _read_session(container, session_id)

        if not doc:
            logger.info(f"New session: {session_id}")
            return empty_result

        history = doc.get("history", [])

        # Trim to last MAX_HISTORY_TURNS to control token usage
        # We keep the most recent turns — they are most relevant
        if len(history) > MAX_HISTORY_TURNS:
            history = history[-MAX_HISTORY_TURNS:]
            logger.info(f"Trimmed history to {MAX_HISTORY_TURNS} turns")

        last_trip = doc.get("last_trip_context")
        turn_count = int(doc.get("turn_count", 0))

        logger.info(
            f"Loaded session {session_id} — "
            f"{len(history)} turns, "
            f"context: {bool(last_trip)}"
        )

        return {
            "conversation_history": history,
            "previous_trip_context": last_trip,
            "turn_count": turn_count
        }

    except exceptions.CosmosHttpResponseError as e:
        # Azure-specific error — log the status code for debugging
        logger.error(f"Cosmos DB error {e.status_code}: {e.message}")
        return empty_result

    except Exception as e:
        logger.error(f"load_history failed: {e}")
        return empty_result


# ─────────────────────────────────────────────────────────────
# SAVE CONVERSATION TURN
#
# CALLED BY: app_v2.py / main_api.py after every successful run
#
# OPTIMISTIC CONCURRENCY (new — the API can serve parallel requests):
#   save_turn reads the session, appends, and writes it back.
#   If two requests for the same session overlap, a plain upsert
#   would let the second write erase the first one's turn.
#   Every Cosmos document carries an _etag that changes on each
#   write. We send it back with the update ("only if not modified").
#   If someone else wrote first, Cosmos answers 412 and we retry
#   against the fresh document.
#
# IN .NET TERMS:
#   Same idea as a rowversion / concurrency token in EF Core.
# ─────────────────────────────────────────────────────────────

def save_turn(
    session_id: str,
    user_message: str,
    assistant_message: str,
    trip_context: Optional[dict] = None
) -> bool:
    """
    Save a conversation turn to Cosmos DB.

    Args:
        session_id:        Session identifier
        user_message:      What the user typed
        assistant_message: What the agent responded
        trip_context:      Structured trip data to save for refinement

    Returns:
        True if saved successfully, False if failed
        Caller should log but not crash on False
    """
    container = get_container()
    if container is None:
        logger.warning("Cosmos DB unavailable — turn not saved")
        return False

    # We store role/content pairs — same format LangChain uses
    new_turns = [
        {
            "role": "user",
            # Store full user message — usually short
            "content": user_message
        },
        {
            "role": "assistant",
            # Truncate long assistant responses
            # Full plan shown in UI — this is just for context
            "content": assistant_message[:MAX_ASSISTANT_CHARS]
        }
    ]

    try:
        for _ in range(MAX_WRITE_ATTEMPTS):
            doc = _read_session(container, session_id)
            is_new = doc is None
            if is_new:
                doc = {
                    "id": session_id,
                    "session_id": session_id,
                    "history": [],
                    "turn_count": 0
                }

            # Append new turns, then trim — keep most recent turns
            history = doc.get("history", []) + new_turns
            doc["history"] = history[-MAX_HISTORY_TURNS:]
            doc["turn_count"] = int(doc.get("turn_count", 0)) + 1
            doc["updated_at"] = datetime.now(timezone.utc).isoformat()

            # Save trip context if provided
            # This is the structured data the agent uses for refinement
            if trip_context:
                doc["last_trip_context"] = trip_context

            try:
                if is_new:
                    container.create_item(body=doc)
                else:
                    container.replace_item(
                        item=session_id,
                        body=doc,
                        etag=doc["_etag"],
                        match_condition=MatchConditions.IfNotModified
                    )
            except (
                exceptions.CosmosResourceExistsError,         # created meanwhile
                exceptions.CosmosAccessConditionFailedError   # updated meanwhile
            ):
                logger.info(f"Concurrent update on {session_id} — retrying")
                continue

            logger.info(
                f"Saved turn for {session_id} — "
                f"total turns: {doc['turn_count']}"
            )
            return True

        logger.error(
            f"save_turn gave up after {MAX_WRITE_ATTEMPTS} attempts "
            f"for {session_id}"
        )
        return False

    except exceptions.CosmosHttpResponseError as e:
        logger.error(f"Cosmos DB save error {e.status_code}: {e.message}")
        return False

    except Exception as e:
        logger.error(f"save_turn failed: {e}")
        return False


# ─────────────────────────────────────────────────────────────
# UTILITY FUNCTIONS
#
# clear_session   → used when user clicks "New Trip" in UI
# get_session_id  → generates consistent session IDs
# test_connection → health check on startup
# ─────────────────────────────────────────────────────────────

def clear_session(session_id: str) -> bool:
    """
    Delete all history for a session.
    Called when user clicks 'Start New Trip' in app_v2.py.
    In industry this is called a 'session reset' or 'context clear'.
    """
    container = get_container()
    if container is None:
        return False

    try:
        container.delete_item(item=session_id, partition_key=session_id)
        logger.info(f"Cleared session: {session_id}")
        return True
    except exceptions.CosmosResourceNotFoundError:
        return True   # nothing to clear — already the state we want
    except Exception as e:
        logger.error(f"clear_session failed: {e}")
        return False


def get_session_id(username: str) -> str:
    """
    Generate a session ID for a user.

    FORMAT: user_{username}_{date}
    Example: user_arun_20261115

    WHY DATE-BASED:
      A new day = a new session automatically.
      Users don't need to manually clear history.
      Yesterday's Tokyo trip doesn't confuse today's Chennai trip.
      For the demo, all runs today share one session —
      showing the multi-turn refinement capability.

    IN PRODUCTION:
      You might use a UUID per browser tab instead,
      or let users name their trips explicitly.
    """
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    # Sanitize username — remove spaces and special chars
    # (also keeps the ID valid as a Cosmos "id": no / \ ? # allowed)
    clean_username = "".join(
        c for c in username.lower() if c.isalnum()
    )
    return f"user_{clean_username}_{today}"


def test_connection() -> dict:
    """
    Test Cosmos DB connectivity on app startup.
    Called by app_v2.py to show connection status in the UI.

    Returns dict with:
      connected  → True/False
      table      → container name (key kept from the DynamoDB version)
      message    → human readable status
    """
    container = get_container()
    if container is None:
        return {
            "connected": False,
            "table": CONTAINER_NAME,
            "message": "Cosmos DB connection failed"
        }

    try:
        # read() fetches container metadata — lightweight operation
        # If this works, the container exists and we have access
        container.read()
        return {
            "connected": True,
            "table": CONTAINER_NAME,
            "message": f"Connected to {CONTAINER_NAME}"
        }
    except exceptions.CosmosHttpResponseError as e:
        return {
            "connected": False,
            "table": CONTAINER_NAME,
            "message": f"Error: {e.status_code}"
        }
    except Exception as e:
        return {
            "connected": False,
            "table": CONTAINER_NAME,
            "message": f"Error: {str(e)}"
        }


# ─────────────────────────────────────────────────────────────
# SMOKE TEST — run this file directly to verify everything works
#   python travel_memory.py
# ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    print("\n── Memory Module Smoke Test ──")

    # Test 1 — connection
    print("\nTest 1: Cosmos DB connection")
    result = test_connection()
    print(f"  Connected: {result['connected']}")
    print(f"  Message:   {result['message']}")

    if not result["connected"]:
        print("  ❌ Connection failed — check COSMOS_ENDPOINT and COSMOS_KEY")
        exit(1)

    # Test 2 — save a turn
    print("\nTest 2: Save a turn")
    test_session = get_session_id("test_user")
    print(f"  Session ID: {test_session}")

    saved = save_turn(
        session_id=test_session,
        user_message="Book a trip from Chicago to Chennai",
        assistant_message="Here is your travel plan...",
        trip_context={"origin": "Chicago", "destination": "Chennai"}
    )
    print(f"  Saved: {saved}")

    # Test 3 — load it back
    print("\nTest 3: Load history")
    loaded = load_history(test_session)
    print(f"  Turns loaded: {len(loaded['conversation_history'])}")
    print(f"  Turn count:   {loaded['turn_count']}")
    print(f"  Has context:  {bool(loaded['previous_trip_context'])}")

    # Test 4 — clear session
    print("\nTest 4: Clear session")
    cleared = clear_session(test_session)
    print(f"  Cleared: {cleared}")

    # Test 5 — verify cleared
    print("\nTest 5: Verify cleared")
    after_clear = load_history(test_session)
    print(f"  Turns after clear: {len(after_clear['conversation_history'])}")

    ok = (
        saved and cleared
        and len(loaded["conversation_history"]) == 2
        and not after_clear["conversation_history"]
    )
    print("\n── All tests passed ✅ ──" if ok else "\n── Something failed ❌ ──")
    exit(0 if ok else 1)
