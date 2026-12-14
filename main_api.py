# main_api.py
# ─────────────────────────────────────────────────────────────
# FASTAPI HTTP LAYER
#
# WHAT THIS REPLACES:
#   The Lambda handler + API Gateway pattern. Azure App Service
#   and Container Apps expect a long-running HTTP server instead.
#
# IT IS A SECOND FRONT DOOR, NOT A SECOND IMPLEMENTATION:
#   One request does exactly what app_v2.py does for one click:
#     load_history()  →  run_graph()  →  save_turn()
#   All agent logic stays in graph.py.
#
# WHY run_in_executor:
#   run_graph() is synchronous and takes 10-30 seconds.
#   FastAPI runs on a single async event loop. Calling a slow sync
#   function directly would freeze that loop — every other request,
#   including /health, would wait behind it. run_in_executor moves
#   the work to a thread pool so the loop stays free.
#
# IN .NET TERMS:
#   Like wrapping a blocking call in Task.Run() inside an async
#   controller action so the request thread is not blocked.
#
# RUN LOCALLY:
#   uvicorn main_api:app --reload --port 8000
#   Swagger UI:  http://localhost:8000/docs
# ─────────────────────────────────────────────────────────────

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from functools import partial
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

# graph.py loads .env (through api_calls.py) and builds nothing
# until the first request, so this import needs no Azure credentials
from graph import run_graph, SECURITY_BLOCK_REASONS
from travel_memory import load_history, save_turn

logger = logging.getLogger("api")

app = FastAPI(
    title="Macrohard Travel Agent API",
    description=(
        "Multi-agent travel planning on LangGraph, Azure OpenAI, "
        "Azure AI Search and Cosmos DB"
    ),
    version="2.0.0"
)

# Browsers calling this API from another origin need CORS.
# "*" is fine for a demo; in production set ALLOWED_ORIGINS to the
# real front-end URL(s), comma separated.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    ],
    allow_methods=["GET", "POST"],
    allow_headers=["*"]
)


# ── Request and response contracts ────────────────────────────
# Pydantic validates every request before our code runs.
# Invalid input gets an automatic 422 with a field-level message.

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    # Optional — omit on the first turn, send it back on later turns.
    # The pattern keeps it a valid Cosmos DB document id.
    session_id: Optional[str] = Field(
        default=None, pattern=r"^[A-Za-z0-9_-]{1,100}$"
    )


class ChatResponse(BaseModel):
    response: str
    session_id: str
    steps: int
    tools_called: List[str]
    validation_passed: bool
    blocked: bool = False
    blocked_reason: Optional[str] = None


# ── One conversation turn ─────────────────────────────────────

def handle_turn(message: str, session_id: str) -> dict:
    """Load memory, run the graph, save the turn. Synchronous."""
    memory = load_history(session_id)

    result = run_graph(
        user_input=message,
        session_id=session_id,
        conversation_history=memory["conversation_history"],
        previous_trip_context=memory["previous_trip_context"]
    )

    # Same rule as app_v2.py: security rejections are never saved
    security_block = result.get("blocked_reason") in SECURITY_BLOCK_REASONS
    if result["status"] == "success" and not security_block:
        save_turn(
            session_id=session_id,
            user_message=message,
            assistant_message=result["result"],
            trip_context={
                "last_input": message,
                "timestamp": datetime.now(timezone.utc).isoformat()
            }
        )
    return result


# ── Endpoints ─────────────────────────────────────────────────

@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    session_id = req.session_id or f"api_{uuid.uuid4().hex}"

    loop = asyncio.get_running_loop()
    try:
        # Thread pool — does not block the event loop
        result = await loop.run_in_executor(
            None, partial(handle_turn, req.message, session_id)
        )
    except Exception:
        # Full detail goes to the log; the caller gets a generic message.
        # Stack traces can leak internal architecture details.
        logger.exception("Unhandled error for session %s", session_id)
        raise HTTPException(
            status_code=500,
            detail="The travel agent encountered an error. Please try again."
        )

    if result["status"] != "success":
        raise HTTPException(status_code=500, detail=result["result"])

    reason = result.get("blocked_reason")
    if reason == "content_safety_unavailable":
        raise HTTPException(status_code=503, detail=result["result"])
    if reason in SECURITY_BLOCK_REASONS:
        # Prompt injection or harmful content — a client error
        raise HTTPException(status_code=400, detail=result["result"])

    return ChatResponse(
        response=result["result"],
        session_id=session_id,
        steps=result.get("steps", 0),
        tools_called=[t.get("tool", "") for t in result.get("tool_log", [])],
        validation_passed=bool(result.get("validation_passed", False)),
        # True here means a "need more details" reply, not a rejection
        blocked=bool(result.get("blocked", False)),
        blocked_reason=reason
    )


@app.get("/health")
async def health():
    """Liveness probe for App Service / Container Apps. No dependencies."""
    return {"status": "ok", "version": app.version}
