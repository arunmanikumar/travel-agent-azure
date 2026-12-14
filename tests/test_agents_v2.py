"""Tests for the real agents. The model and the ReAct agents are faked: no Azure credentials, no network."""
from types import SimpleNamespace

import pytest

import agents_v2
import graph
import supervisor

GOOD_PLAN = """TRIP SUMMARY
1 traveler, Chicago to San Francisco
FLIGHTS
United $420 PASS
WEATHER
Mild
HOTEL OPTIONS
Hilton $250 PASS
BUDGET BREAKDOWN
Flight cost (recommended option): $420
Hotel cost (recommended option): $750
Meal allowance total: $225
Estimated transport: $100
Total estimated cost: $1,495
POLICY COMPLIANCE SUMMARY
all pass
ACTION ITEMS
1. approval 2. book 3. insurance"""


def tool_msg(name, content="{'ok': True}"):
    return SimpleNamespace(name=name, content=content)


class FakeAgent:
    def __init__(self, messages=None, error=None):
        self.messages, self.error, self.calls = messages or [], error, []

    def invoke(self, payload, config=None):
        self.calls.append((payload, config))
        if self.error:
            raise self.error
        return {"messages": self.messages}


def use_agent(monkeypatch, agent):
    seen = {}

    def fake_create(model, tools, prompt):
        seen.update(tools=tools, prompt=prompt)
        return agent

    monkeypatch.setattr(graph, "create_react_agent", fake_create)
    monkeypatch.setattr(graph, "get_llm", lambda: object())
    return seen


STATE = {"user_input": "Trip to SFO", "is_international": False, "tool_log": []}


# ── Pure logic ────────────────────────────────────────────────

def test_complete_plan_has_no_missing_sections_or_placeholders():
    assert agents_v2.required_sections_missing(GOOD_PLAN) == []
    assert agents_v2.find_placeholders(GOOD_PLAN) == []


def test_missing_sections_are_listed():
    assert agents_v2.required_sections_missing("TRIP SUMMARY\nFLIGHTS") == [
        "WEATHER", "HOTEL OPTIONS", "BUDGET BREAKDOWN", "POLICY COMPLIANCE SUMMARY", "ACTION ITEMS"]


def test_placeholders_are_found():
    assert agents_v2.find_placeholders("Hotel: TBD, cost $0, total $1,000") == ["TBD", "$0"]


def test_budget_math_ok_mismatch_and_unverified():
    assert agents_v2.budget_math(GOOD_PLAN)["status"] == "OK"
    bad = GOOD_PLAN.replace("$1,495", "$1,900")
    assert agents_v2.budget_math(bad) == {"status": "MISMATCH", "expected_total": 1495.0, "plan_total": 1900.0}
    assert agents_v2.budget_math("no numbers here")["status"] == "UNVERIFIED"


@pytest.mark.parametrize("total,level", [
    (999, "Direct Manager approval"), (1000, "Direct Manager approval"), (3999, "Direct Manager approval"),
    (4000, "Director approval required"), (9999, "Director approval required"),
    (10000, "VP approval required"), (24999, "VP approval required"),
    (25000, "C-Level approval required"),
])
def test_approval_ladder(total, level):
    assert agents_v2.approval_level(total)["level"] == level


def test_notice_period_differs_inside_the_manager_band():
    assert agents_v2.approval_level(500)["notice"] == "3 business days"
    assert agents_v2.approval_level(2000)["notice"] == "5 business days"


def test_tool_failure_detection():
    assert agents_v2.tool_failed("{'status': 'unavailable', 'message': 'x'}")
    assert agents_v2.tool_failed('{"status": "POLICY_CHECK_UNAVAILABLE"}')
    assert not agents_v2.tool_failed("{'status': 'success', 'flights': []}")


def test_gaps_depend_on_trip_type():
    assert agents_v2.research_gaps({"search_flights", "find_hotels"}, False) == []
    assert agents_v2.research_gaps({"search_flights", "find_hotels"}, True) == ["get_country_info"]
    assert agents_v2.research_gaps({"find_hotels"}, False) == ["search_flights"]


# ── Research agent ────────────────────────────────────────────

def test_research_agent_reports_tools_and_no_gaps(monkeypatch):
    agent = FakeAgent([tool_msg("search_flights"), tool_msg("find_hotels"), SimpleNamespace(content="summary")])
    use_agent(monkeypatch, agent)
    out = agents_v2.research_agent_node(dict(STATE))
    assert out["research_summary"] == "summary"
    assert out["research_gaps"] == []
    assert [t["tool"] for t in out["tool_log"]] == ["search_flights", "find_hotels"]


def test_research_agent_has_a_step_cap_and_a_goal_prompt(monkeypatch):
    agent = FakeAgent([SimpleNamespace(content="s")])
    seen = use_agent(monkeypatch, agent)
    agents_v2.research_agent_node(dict(STATE))
    assert agent.calls[0][1] == {"recursion_limit": agents_v2.RESEARCH_MAX_STEPS}
    assert "YOUR GOAL" in seen["prompt"]
    assert "Always call all relevant tools" not in seen["prompt"]   # the old fixed script is gone


def test_a_failed_tool_counts_as_a_gap(monkeypatch):
    agent = FakeAgent([tool_msg("search_flights", "{'status': 'unavailable'}"), tool_msg("find_hotels"),
                       SimpleNamespace(content="s")])
    use_agent(monkeypatch, agent)
    assert agents_v2.research_agent_node(dict(STATE))["research_gaps"] == ["search_flights"]


def test_step_limit_returns_a_partial_result_instead_of_crashing(monkeypatch):
    class GraphRecursionError(Exception):
        pass

    use_agent(monkeypatch, FakeAgent(error=GraphRecursionError("limit")))
    out = agents_v2.research_agent_node(dict(STATE))
    assert out["research_summary"].startswith("PARTIAL")
    assert out["research_gaps"] == ["find_hotels", "search_flights"]


def test_other_errors_still_raise(monkeypatch):
    use_agent(monkeypatch, FakeAgent(error=RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        agents_v2.research_agent_node(dict(STATE))


# ── Policy agent ──────────────────────────────────────────────

def test_policy_agent_gets_the_approval_and_search_tools(monkeypatch):
    seen = use_agent(monkeypatch, FakeAgent([tool_msg("check_travel_policy"), SimpleNamespace(content="done")]))
    out = agents_v2.policy_agent_node({**STATE, "research_summary": "data"})
    names = {getattr(t, "name", None) for t in seen["tools"]}
    assert {"approval_level", "search_policy_text"} <= names
    assert out["policy_summary"] == "done"
    assert out["tool_log"][0]["agent"] == "PolicyAgent"


def test_policy_step_limit_is_reported_as_partial(monkeypatch):
    class GraphRecursionError(Exception):
        pass

    use_agent(monkeypatch, FakeAgent(error=GraphRecursionError()))
    out = agents_v2.policy_agent_node({**STATE, "research_summary": "data"})
    assert out["policy_summary"].startswith("PARTIAL")


# ── Validation agent ──────────────────────────────────────────

def validate(monkeypatch, plan, reply, attempts=0):
    use_agent(monkeypatch, FakeAgent([SimpleNamespace(content=reply)]))
    return agents_v2.validation_agent_node({"final_plan": plan, "validation_attempts": attempts})


def test_model_pass_on_a_good_plan_passes(monkeypatch):
    out = validate(monkeypatch, GOOD_PLAN, "VALIDATION: PASS\nNOTES: fine")
    assert out["validation_passed"] is True


def test_code_overrules_a_model_pass_when_sections_are_missing(monkeypatch):
    out = validate(monkeypatch, "TRIP SUMMARY only", "VALIDATION: PASS\nNOTES: looks fine")
    assert out["validation_passed"] is False
    assert "Missing sections" in out["validation_notes"]


def test_code_overrules_a_model_pass_when_the_budget_does_not_add_up(monkeypatch):
    out = validate(monkeypatch, GOOD_PLAN.replace("$1,495", "$2,000"), "VALIDATION: PASS")
    assert out["validation_passed"] is False
    assert "Budget does not add up" in out["validation_notes"]


def test_model_fail_stays_a_fail(monkeypatch):
    out = validate(monkeypatch, GOOD_PLAN, "VALIDATION: FAIL\nISSUES: no recommended hotel")
    assert out["validation_passed"] is False


def test_third_attempt_passes_through_without_calling_the_model(monkeypatch):
    agent = FakeAgent([])
    use_agent(monkeypatch, agent)
    out = agents_v2.validation_agent_node({"final_plan": "x", "validation_attempts": 2})
    assert out["validation_passed"] is True
    assert agent.calls == []


def test_validation_tools_are_bound_to_the_plan():
    tools = {t.name: t for t in agents_v2.validation_tools("TRIP SUMMARY")}
    assert set(tools) == {"check_required_sections", "find_placeholders", "check_budget_math"}
    assert "FLIGHTS" in tools["check_required_sections"].invoke({})["missing"]


# ── Wiring into the supervisor ────────────────────────────────

def test_enable_swaps_the_nodes_inside_the_supervisor(monkeypatch):
    monkeypatch.setattr(supervisor, "_OVERRIDES", {})
    agents_v2.enable()
    assert supervisor._node("research_node") is agents_v2.research_agent_node
    assert supervisor._node("policy_node") is agents_v2.policy_agent_node
    assert supervisor._node("validation_node") is agents_v2.validation_agent_node


def test_without_enable_the_original_nodes_are_used(monkeypatch):
    monkeypatch.setattr(supervisor, "_OVERRIDES", {})
    assert supervisor._node("research_node") is graph.research_node


# ── Code check beats model guess ──────────────────────────────

def test_no_gaps_in_agents_mode_means_no_re_research(monkeypatch):
    monkeypatch.setattr(supervisor, "_OVERRIDES", {"research_node": object()})
    state = {"research_summary": "data", "research_gaps": []}
    assert supervisor.allowed_workers(state) == ["policy"]


def test_gaps_in_agents_mode_still_allow_re_research(monkeypatch):
    monkeypatch.setattr(supervisor, "_OVERRIDES", {"research_node": object()})
    state = {"research_summary": "data", "research_gaps": ["find_hotels"]}
    assert supervisor.allowed_workers(state) == ["policy", "research"]


def test_supervisor_mode_without_agents_is_unchanged(monkeypatch):
    monkeypatch.setattr(supervisor, "_OVERRIDES", {})
    state = {"research_summary": "data", "research_gaps": []}
    assert supervisor.allowed_workers(state) == ["policy", "research"]
