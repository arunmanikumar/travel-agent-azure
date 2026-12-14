"""Real agents for Research, Policy and Validation. Turn on with AGENT_MODE=agents.

What makes each one an agent (goal + tools + model-driven loop + limits):
  Research    goal-style prompt, 5 data tools, the model picks which to call and when to stop,
              step cap, and CODE checks the result for gaps (no flights, no hotels, ...).
  Policy      3 tools: check_travel_policy, search_policy_text (RAG), approval_level (pure code).
              The model decides what to check; the approval level comes from code, not the model.
  Validation  3 code tools (sections, placeholders, budget math). The model judges, then CODE
              overrules a PASS if a hard check failed.
The supervisor (supervisor.py) is the fourth agent: its tools are these workers.
The plan writer stays a plain LLM call on purpose, because it makes no decisions.

Everything LangChain/LangGraph-related is looked up on the graph module at call time, so tests
can swap in fakes without any Azure credentials.
"""
from __future__ import annotations

import re

import graph
import supervisor

RESEARCH_MAX_STEPS = 14     # LangGraph "recursion_limit" for one research run (each tool call is ~2 steps)
POLICY_MAX_STEPS = 24       # one check per flight, hotel and the total
VALIDATION_MAX_STEPS = 10

REQUIRED_SECTIONS = [
    "TRIP SUMMARY", "FLIGHTS", "WEATHER", "HOTEL OPTIONS",
    "BUDGET BREAKDOWN", "POLICY COMPLIANCE SUMMARY", "ACTION ITEMS",
]
PLACEHOLDER_PATTERNS = [r"\bTBD\b", r"\bTODO\b", r"\[\s*insert[^\]]*\]", r"\$\s*0(?:\.00)?(?!\d|\.\d|,\d)", r"\bN/A city\b"]
BUDGET_LINES = {
    "flight": r"flight cost",
    "hotel": r"hotel cost",
    "meals": r"meal allowance total",
    "transport": r"estimated transport",
    "total": r"total estimated cost",
}


# ── Pure logic (tested without any LLM) ───────────────────────

def required_sections_missing(plan: str) -> list[str]:
    upper = (plan or "").upper()
    return [s for s in REQUIRED_SECTIONS if s not in upper]


def find_placeholders(plan: str) -> list[str]:
    hits = []
    for pattern in PLACEHOLDER_PATTERNS:
        for m in re.finditer(pattern, plan or "", flags=re.IGNORECASE):
            hits.append(m.group(0))
    return hits


def _amount_after(label_regex: str, text: str):
    m = re.search(label_regex + r"[^\n$]{0,80}\$\s*([\d,]+(?:\.\d+)?)", text, flags=re.IGNORECASE)
    return float(m.group(1).replace(",", "")) if m else None


def budget_math(plan: str) -> dict:
    """Check flight + hotel + meals + transport == total, using the amounts printed in the plan."""
    found = {k: _amount_after(rx, plan or "") for k, rx in BUDGET_LINES.items()}
    missing = [k for k, v in found.items() if v is None]
    if missing:
        return {"status": "UNVERIFIED", "missing_lines": missing}
    expected = round(found["flight"] + found["hotel"] + found["meals"] + found["transport"], 2)
    ok = abs(expected - found["total"]) <= 1.0
    return {"status": "OK" if ok else "MISMATCH", "expected_total": expected, "plan_total": found["total"]}


def approval_level(total_usd: float) -> dict:
    """Company approval ladder. Lives in code so the model can never get it wrong."""
    if total_usd < 1000:
        return {"level": "Direct Manager approval", "notice": "3 business days"}
    if total_usd < 4000:
        return {"level": "Direct Manager approval", "notice": "5 business days"}
    if total_usd < 10000:
        return {"level": "Director approval required", "notice": "before booking"}
    if total_usd < 25000:
        return {"level": "VP approval required", "notice": "10 business days"}
    return {"level": "C-Level approval required", "notice": "escalate immediately"}


_FAILED = re.compile(r"status['\"]?\s*:\s*['\"]?(unavailable|error|policy_check_unavailable)", re.IGNORECASE)


def tool_failed(content) -> bool:
    return bool(_FAILED.search(str(content)))


def research_gaps(tools_ok: set[str], is_international: bool) -> list[str]:
    required = {"search_flights", "find_hotels"} | ({"get_country_info"} if is_international else set())
    return sorted(required - tools_ok)


def _tool_log(messages, agent: str) -> tuple[list[dict], set[str]]:
    log, ok = [], set()
    for msg in messages:
        name = getattr(msg, "name", None)
        if name and name in graph.TOOL_DISPLAY:
            log.append({"agent": agent, "tool": name, "output": msg.content})
            if not tool_failed(msg.content):
                ok.add(name)
    return log, ok


def _run_agent(agent, user_text: str, max_steps: int):
    """Invoke a ReAct agent with a step cap. Returns (messages, hit_limit)."""
    from langchain_core.messages import HumanMessage

    try:
        result = agent.invoke({"messages": [HumanMessage(content=user_text)]},
                              config={"recursion_limit": max_steps})
        return result["messages"], False
    except Exception as exc:
        if type(exc).__name__ == "GraphRecursionError":
            return [], True
        raise


def _make_tool(fn):
    from langchain_core.tools import tool
    return tool(fn)


# ── Research agent ────────────────────────────────────────────

_RESEARCH_GOAL = """
YOUR GOAL
Gather enough travel data for another agent to plan this trip, then stop.
You decide which tools to call, and in what order, based on what each result tells you.

MINIMUM TO FINISH
  - flight options for the route
  - hotel options for the destination
  - international trips: country information as well
Weather is useful when the dates are known. Convert currency only if the budget is not in USD.
Skip any tool that would not change the plan.

WHEN A TOOL FAILS
  Retry once with corrected arguments. If it still fails, say clearly which data is missing.
  Never invent data.

RULES
  Return raw facts only: no policy checks, no recommendations.
  Name any hotel or airline the user specifically asked for, so the policy check looks at it first.
  End with a short summary of what you found and what is missing."""


def research_prompt() -> str:
    base = graph.RESEARCH_SYSTEM_PROMPT
    marker = "TOOL CALLING ORDER"
    return (base.split(marker)[0] if marker in base else base) + _RESEARCH_GOAL


def research_agent_node(state: dict) -> dict:
    graph.log_event("ResearchAgent", "start", {"input": state["user_input"][:100]})
    history = ""
    for turn in state.get("conversation_history") or []:
        if str(turn.get("role", "")).upper() == "USER":
            history += f"PREVIOUS REQUEST: {turn['content']}\n"
    request = (
        f"Goal: gather the travel data needed to plan this trip: {state['user_input']}\n"
        f"Trip type: {'international' if state.get('is_international') else 'domestic'}\n{history}"
    )
    agent = graph.create_react_agent(model=graph.get_llm(), tools=graph.RESEARCH_TOOLS, prompt=research_prompt())
    messages, hit_limit = _run_agent(agent, request, RESEARCH_MAX_STEPS)

    log, ok = _tool_log(messages, "ResearchAgent")
    gaps = research_gaps(ok, bool(state.get("is_international")))
    if hit_limit:
        summary = "PARTIAL: research stopped at the step limit before finishing."
        gaps = research_gaps(set(), bool(state.get("is_international")))
    else:
        summary = messages[-1].content if messages else "No research result."
    graph.log_event("ResearchAgent", "complete", {"tools_called": len(log), "gaps": gaps, "hit_limit": hit_limit})
    return {
        "research_summary": summary,
        "research_gaps": gaps,
        "tool_log": state.get("tool_log", []) + log,
        "steps_completed": state.get("steps_completed", 0) + 1,
    }


# ── Policy agent ──────────────────────────────────────────────

_POLICY_GOAL = """
YOUR GOAL
Decide whether this trip complies with company policy and report every violation clearly.
You decide which items to check and in what order. Tools available to you:
  - check_travel_policy: check one flight, hotel or the total against policy
  - search_policy_text: look up the exact wording of a rule, use it when a check is unclear or unavailable
  - approval_level: ALWAYS use this for the approval level of the total trip cost, never work it out yourself
Stop when every flight option, every hotel option and the total have a result."""


def policy_prompt() -> str:
    return graph.POLICY_SYSTEM_PROMPT + _POLICY_GOAL


def policy_tools() -> list:
    def search_policy_text(query: str) -> str:
        """Search the company travel policy and return the most relevant rule text.

        Use when a policy check is unclear or unavailable, or you need the exact wording.

        Args:
            query: What to look up, for example "hotel nightly cap for international trips"
        """
        import policy_store
        return str(policy_store.answer_policy_question(query, k=3))[:2000]

    def approval_level_tool(total_usd: float) -> dict:
        """Get the required approval level and notice period for the total trip cost in USD.

        Args:
            total_usd: Total estimated trip cost in USD
        """
        return approval_level(float(total_usd))

    approval_level_tool.__name__ = "approval_level"
    return list(graph.POLICY_TOOLS) + [_make_tool(search_policy_text), _make_tool(approval_level_tool)]


def policy_agent_node(state: dict) -> dict:
    graph.log_event("PolicyAgent", "start")
    agent = graph.create_react_agent(model=graph.get_llm(), tools=policy_tools(), prompt=policy_prompt())
    request = (
        f"Goal: check this trip against company policy.\n"
        f"Research data: {state.get('research_summary', '')}\n"
        f"International: {state.get('is_international')}\n"
        f"Original request: {state['user_input']}"
    )
    messages, hit_limit = _run_agent(agent, request, POLICY_MAX_STEPS)
    log, _ = _tool_log(messages, "PolicyAgent")
    if hit_limit:
        summary = "PARTIAL: policy check stopped at the step limit. Treat unchecked items as pending."
    else:
        summary = messages[-1].content if messages else "No policy result."
    graph.log_event("PolicyAgent", "complete", {"tools_called": len(log), "hit_limit": hit_limit})
    return {
        "policy_summary": summary,
        "tool_log": state.get("tool_log", []) + log,
        "steps_completed": state.get("steps_completed", 0) + 1,
    }


# ── Validation agent ──────────────────────────────────────────

_VALIDATION_GOAL = """
YOUR GOAL
Decide whether this plan is ready to show the traveler.
You have tools that check the plan for you. Call them first and treat their results as facts:
  - check_required_sections: which required sections are missing
  - find_placeholders: leftover TBD / $0 / insert-here text
  - check_budget_math: whether flight + hotel + meals + transport equals the total
Then judge the remaining checklist items yourself and reply in the exact format above."""


def validation_prompt() -> str:
    return graph.VALIDATION_SYSTEM_PROMPT + _VALIDATION_GOAL


def validation_tools(plan: str) -> list:
    """Tools bound to this plan, so the model never has to copy the plan text into a tool call."""
    def check_required_sections() -> dict:
        """List the required plan sections that are missing."""
        return {"missing": required_sections_missing(plan)}

    def find_placeholders_tool() -> dict:
        """List placeholder text left in the plan, such as TBD or $0."""
        return {"placeholders": find_placeholders(plan)}

    def check_budget_math() -> dict:
        """Check that flight + hotel + meals + transport equals the total estimated cost."""
        return budget_math(plan)

    find_placeholders_tool.__name__ = "find_placeholders"
    return [_make_tool(check_required_sections), _make_tool(find_placeholders_tool), _make_tool(check_budget_math)]


def hard_failures(plan: str) -> list[str]:
    """Facts that must fail a plan no matter what the model says."""
    problems = []
    missing = required_sections_missing(plan)
    if missing:
        problems.append("Missing sections: " + ", ".join(missing))
    if budget_math(plan).get("status") == "MISMATCH":
        m = budget_math(plan)
        problems.append(f"Budget does not add up: lines sum to {m['expected_total']}, plan says {m['plan_total']}")
    return problems


def validation_agent_node(state: dict) -> dict:
    attempts = state.get("validation_attempts", 0) + 1
    graph.log_event("ValidationAgent", "start", {"attempt": attempts})
    if attempts > 2:  # code-enforced safety valve, same as the original node
        return {"validation_passed": True, "validation_notes": "Max attempts, passing through",
                "validation_attempts": attempts}

    plan = state.get("final_plan", "")
    agent = graph.create_react_agent(model=graph.get_llm(), tools=validation_tools(plan), prompt=validation_prompt())
    messages, hit_limit = _run_agent(agent, f"Validate this travel plan:\n\n{plan}", VALIDATION_MAX_STEPS)
    reply = "" if hit_limit or not messages else messages[-1].content
    model_pass = "VALIDATION: PASS" in reply

    problems = hard_failures(plan)
    passed = model_pass and not problems
    notes = reply or "Validation stopped at the step limit."
    if problems:
        notes += "\nCODE CHECKS FAILED:\n" + "\n".join(f"- {p}" for p in problems)
    graph.log_event("ValidationAgent", "complete", {"passed": passed, "attempt": attempts,
                                                    "model_said_pass": model_pass, "hard_failures": len(problems)})
    return {
        "validation_passed": passed,
        "validation_notes": notes,
        "validation_attempts": attempts,
        "steps_completed": state.get("steps_completed", 0) + 1,
    }


def enable() -> None:
    """Swap the three original nodes for the agent versions inside the supervisor graph."""
    supervisor._OVERRIDES.update(
        research_node=research_agent_node,
        policy_node=policy_agent_node,
        validation_node=validation_agent_node,
    )
