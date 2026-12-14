"""Supervisor tests. The LLM and the workers are faked, so no Azure credentials or network are needed."""
from types import SimpleNamespace

import pytest

import graph
import supervisor
from supervisor import Decision, allowed_workers, route_from_supervisor, supervisor_node


class FakeStructuredLLM:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.calls = 0

    def with_structured_output(self, schema):
        return self

    def invoke(self, messages):
        self.calls += 1
        item = self.decisions.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def use_llm(monkeypatch, *decisions):
    llm = FakeStructuredLLM(decisions)
    monkeypatch.setattr(graph, "get_llm", lambda: llm)
    return llm


def D(next_, reason="because"):
    return Decision(next=next_, reason=reason)


# ── Which workers are legal ───────────────────────────────────

def test_nothing_runs_before_research():
    assert allowed_workers({}) == ["research"]


def test_after_research_policy_is_the_forward_path_and_research_is_optional():
    assert allowed_workers({"research_summary": "data"}) == ["policy", "research"]


def test_policy_must_run_before_a_plan_is_written():
    state = {"research_summary": "data"}
    assert "write" not in allowed_workers(state)


def test_a_plan_must_be_validated_before_finishing():
    state = {"research_summary": "r", "policy_summary": "p", "final_plan": "plan", "needs_validation": True}
    assert allowed_workers(state) == ["validate"]


def test_finish_only_after_validation_passed():
    base = {"research_summary": "r", "policy_summary": "p", "final_plan": "plan", "needs_validation": False}
    assert allowed_workers({**base, "validation_passed": True}) == ["finish"]
    assert "finish" not in allowed_workers({**base, "validation_passed": False})


def test_research_reruns_are_capped():
    state = {"research_summary": "r", "policy_summary": "", "research_runs": supervisor.MAX_RESEARCH_RUNS}
    assert allowed_workers(state) == ["policy"]


# ── Decisions ─────────────────────────────────────────────────

def test_single_option_is_decided_by_rule_without_calling_the_model(monkeypatch):
    llm = use_llm(monkeypatch)
    out = supervisor_node({})
    assert out["next_worker"] == "research"
    assert out["supervisor_trace"][0]["source"] == "rule"
    assert llm.calls == 0


def test_model_choice_is_used_when_it_is_allowed(monkeypatch):
    use_llm(monkeypatch, D("research", "no hotels returned"))
    out = supervisor_node({"research_summary": "ERROR: no hotels"})
    assert out["next_worker"] == "research"
    assert out["supervisor_trace"][0]["source"] == "llm"
    assert out["supervisor_trace"][0]["reason"] == "no hotels returned"


def test_model_cannot_skip_a_required_step(monkeypatch):
    use_llm(monkeypatch, D("finish"))
    out = supervisor_node({"research_summary": "data"})
    assert out["next_worker"] == "policy"          # forward path, not what the model asked for
    assert out["supervisor_trace"][0]["source"] == "fallback"


def test_model_failure_falls_back_to_the_forward_path(monkeypatch):
    use_llm(monkeypatch, RuntimeError("boom"))
    out = supervisor_node({"research_summary": "data"})
    assert out["next_worker"] == "policy"
    assert out["supervisor_trace"][0]["source"] == "fallback"


def test_model_is_not_asked_after_the_decision_budget(monkeypatch):
    llm = use_llm(monkeypatch)
    out = supervisor_node({"research_summary": "data", "supervisor_llm_calls": supervisor.MAX_LLM_DECISIONS})
    assert out["next_worker"] == "policy"
    assert llm.calls == 0


def test_route_maps_workers_to_node_names_and_finish_to_end():
    assert route_from_supervisor({"next_worker": "policy"}) == "policy_step"
    assert route_from_supervisor({"next_worker": "finish"}) == "__end__"


# ── Whole run without LangGraph: supervisor plus fake workers ─

def run_loop(monkeypatch, validation_results, llm_decisions):
    order = []

    def research(state):
        order.append("research")
        return {"research_summary": f"data{len(order)}", "tool_log": []}

    def policy(state):
        order.append("policy")
        return {"policy_summary": "policy ok"}

    def writer(state):
        order.append("write")
        return {"final_plan": "PLAN"}

    results = list(validation_results)

    def validator(state):
        order.append("validate")
        passed = results.pop(0)
        return {"validation_passed": passed, "validation_notes": "" if passed else "fix it",
                "validation_attempts": state.get("validation_attempts", 0) + 1}

    monkeypatch.setattr(graph, "research_node", research)
    monkeypatch.setattr(graph, "policy_node", policy)
    monkeypatch.setattr(graph, "orchestrator_node", writer)
    monkeypatch.setattr(graph, "validation_node", validator)
    use_llm(monkeypatch, *llm_decisions)

    steps = {"research": supervisor.research_step, "policy": supervisor.policy_step,
             "write": supervisor.write_step, "validate": supervisor.validate_step}
    state = {}
    for _ in range(40):
        state.update(supervisor_node(state))
        if state["next_worker"] == "finish":
            return order, state
        state.update(steps[state["next_worker"]](state))
    pytest.fail("run did not finish")


def test_happy_path_runs_every_required_step_in_order(monkeypatch):
    order, _ = run_loop(monkeypatch, [True], [D("policy"), D("write")])
    assert order == ["research", "policy", "write", "validate"]


def test_model_can_ask_for_more_research_once(monkeypatch):
    order, state = run_loop(monkeypatch, [True], [D("research"), D("policy"), D("write")])
    assert order == ["research", "research", "policy", "write", "validate"]
    assert state["research_runs"] == 2


def test_failed_validation_loops_back_then_finishes(monkeypatch):
    order, state = run_loop(monkeypatch, [False, True], [D("policy"), D("write"), D("write")])
    assert order == ["research", "policy", "write", "validate", "write", "validate"]
    assert state["validation_passed"] is True


def test_a_run_always_ends_even_if_the_model_keeps_asking_for_research(monkeypatch):
    order, _ = run_loop(monkeypatch, [False, False, True],
                        [D("research")] * 3 + [D("write")] * 3)
    assert order.count("research") <= supervisor.MAX_RESEARCH_RUNS
    assert order[-1] == "validate"
