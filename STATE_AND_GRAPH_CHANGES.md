# Changes to your existing files

## 1. state.py: add these fields to TravelState
    next_worker: str
    supervisor_steps: int
    supervisor_llm_calls: int
    supervisor_trace: list
    research_runs: int
    needs_validation: bool

## 2. graph.py: first lines inside build_graph() (before "graph = StateGraph(TravelState)")
    if os.getenv("AGENT_MODE", "workflow") == "supervisor":
        from supervisor import build_supervisor_graph
        return build_supervisor_graph()

## 3. Run
    AGENT_MODE=supervisor python -m pytest -m "not live"   # tests do not need the flag
    AGENT_MODE=supervisor uvicorn main_api:app --port 8000
