"""Supervisor mode: the MODEL chooses the next worker, CODE enforces the rules.

Where the model decides (only when there is a real choice):
  - after Research: continue to Policy, or run Research again because the data is thin
  - after Validation fails: rewrite the plan, or go back and research again

Where code decides (the model is never asked):
  - nothing runs before Research
  - Policy always runs before a plan is written
  - a plan is always validated before the run finishes
  - the run only finishes after validation passes (validation_node itself gives up after 2 tries)
  - Research can run at most MAX_RESEARCH_RUNS times, the model is asked at most MAX_LLM_DECISIONS times

Turn it on with AGENT_MODE=supervisor. Default is the original fixed graph.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

import graph  # nodes, get_llm and log_event are looked up on this module at call time

MAX_LLM_DECISIONS = 3
MAX_RESEARCH_RUNS = 2

# agents_v2.enable() puts the real-agent versions of research_node, policy_node and
# validation_node here. Empty means "use the original nodes from graph.py".
_OVERRIDES: dict = {}


def _node(name: str):
    return _OVERRIDES.get(name) or getattr(graph, name)

Worker = Literal["research", "policy", "write", "validate", "finish"]


class Decision(BaseModel):
    next: Worker
    reason: str = Field(description="One short sentence explaining the choice")


SUPERVISOR_PROMPT = """You supervise a travel-planning workflow. Pick the next worker from the allowed list.

Workers:
- research: gather flights, hotels, activities and destination data
- policy: check the research results against company travel policy
- write: write the final travel plan
- validate: check the plan quality
- finish: stop

Rules:
- Pick ONLY from the allowed list you are given.
- Pick "research" only if the research data is clearly missing, empty, or failed
  (for example no flights, no hotels, or a tool error), or if the code-found gaps list is not empty.
  If the data is usable, continue forward.
- After a failed validation, pick "write" if the problem is wording or structure,
  and "research" only if the problem is missing or wrong data.
Reply with the worker name and one short reason."""


def allowed_workers(state: dict) -> list[str]:
    """Which workers are legal right now. The first item is always the forward path."""
    if not state.get("research_summary"):
        return ["research"]
    if not state.get("policy_summary"):
        options = ["policy", "research"]
        # Agents mode: code already checked the research. No gaps means no re-research,
        # so the model cannot overrule a check that code has done.
        if _OVERRIDES and not state.get("research_gaps"):
            options = ["policy"]
    elif not state.get("final_plan"):
        options = ["write", "research"]
    elif state.get("needs_validation"):
        return ["validate"]
    elif state.get("validation_passed"):
        return ["finish"]
    else:
        options = ["write", "research"]
    if state.get("research_runs", 0) >= MAX_RESEARCH_RUNS:
        options = [o for o in options if o != "research"]
    return options


def _context(state: dict, allowed: list[str]) -> str:
    return (
        f"Allowed next workers: {allowed}\n"
        f"Trip type: {'international' if state.get('is_international') else 'domestic'}\n"
        f"Research result (start):\n{(state.get('research_summary') or '')[:700]}\n"
        f"Research gaps found by code (empty means complete): {state.get('research_gaps', [])}\n\n"
        f"Policy result (start):\n{(state.get('policy_summary') or '')[:400]}\n\n"
        f"A plan exists: {bool(state.get('final_plan'))}\n"
        f"Validation notes:\n{(state.get('validation_notes') or '')[:400]}"
    )


def _ask_model(state: dict, allowed: list[str]) -> Decision:
    from langchain_core.messages import HumanMessage, SystemMessage

    llm = graph.get_llm().with_structured_output(Decision)
    return llm.invoke([
        SystemMessage(content=SUPERVISOR_PROMPT),
        HumanMessage(content=_context(state, allowed)),
    ])


def supervisor_node(state: dict) -> dict:
    step = state.get("supervisor_steps", 0) + 1
    llm_calls = state.get("supervisor_llm_calls", 0)
    allowed = allowed_workers(state)

    choice, source, reason = allowed[0], "rule", "only one valid next step"
    if len(allowed) > 1:
        if llm_calls >= MAX_LLM_DECISIONS:
            source, reason = "fallback", "decision budget used"
        else:
            llm_calls += 1
            try:
                decision = _ask_model(state, allowed)
                if decision.next in allowed:
                    choice, source, reason = decision.next, "llm", decision.reason
                else:
                    source, reason = "fallback", f"model chose '{decision.next}', which is not allowed"
            except Exception as exc:  # model or parsing failure: take the safe forward path
                source, reason = "fallback", f"model decision failed: {type(exc).__name__}"

    entry = {"step": step, "next": choice, "source": source, "reason": reason, "allowed": allowed}
    graph.log_event("Supervisor", "decision", entry)
    return {
        "next_worker": choice,
        "supervisor_steps": step,
        "supervisor_llm_calls": llm_calls,
        "supervisor_trace": state.get("supervisor_trace", []) + [entry],
    }


# ── Workers: thin wrappers around the existing nodes ──────────

def research_step(state: dict) -> dict:
    out = _node("research_node")(state)
    out.update(
        research_runs=state.get("research_runs", 0) + 1,
        # fresh research invalidates everything built on the old research
        policy_summary="", final_plan="", needs_validation=False, validation_passed=False,
    )
    return out


def policy_step(state: dict) -> dict:
    return _node("policy_node")(state)


def write_step(state: dict) -> dict:
    out = graph.orchestrator_node(state)  # research exists, so this is the "write the plan" branch
    out.update(needs_validation=True, validation_passed=False)
    return out


def validate_step(state: dict) -> dict:
    out = _node("validation_node")(state)
    out["needs_validation"] = False
    return out


def route_from_supervisor(state: dict) -> str:
    return {
        "research": "research_step",
        "policy": "policy_step",
        "write": "write_step",
        "validate": "validate_step",
    }.get(state.get("next_worker", ""), "__end__")


def build_supervisor_graph():
    from langgraph.graph import END, START, StateGraph

    from state import TravelState

    g = StateGraph(TravelState)
    g.add_node("supervisor", supervisor_node)
    g.add_node("research_step", research_step)
    g.add_node("policy_step", policy_step)
    g.add_node("write_step", write_step)
    g.add_node("validate_step", validate_step)

    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", route_from_supervisor, {
        "research_step": "research_step",
        "policy_step": "policy_step",
        "write_step": "write_step",
        "validate_step": "validate_step",
        "__end__": END,
    })
    for worker in ("research_step", "policy_step", "write_step", "validate_step"):
        g.add_edge(worker, "supervisor")

    graph.log_event("Graph", "compiled", {"mode": "supervisor"})
    # worst case is about 24 steps (every worker twice plus one extra research round)
    return g.compile().with_config({"recursion_limit": 40})
