"""Post-deploy smoke test. Exit code 0 = healthy, 1 = failed (the pipeline then rolls back).

Checks:
  1. GET /health returns status ok
  2. POST /chat with a complete trip request is not blocked, the plan is validated,
     the research tools ran, and the answer is not empty

Uses only the standard library, so the pipeline needs no extra install.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

TRIP = ("Book a business trip for 1 person from Chicago to San Francisco "
        "on January 12 2027 for 3 days with budget $2500")
REQUIRED_TOOLS = {"search_flights", "find_hotels"}


def call(url, payload=None, timeout=120):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


def tool_names(tools_called):
    names = set()
    for t in tools_called or []:
        names.add(t if isinstance(t, str) else (t.get("tool") or t.get("name") or ""))
    return names


def wait_for_health(base, attempts=18, delay=10):
    """A new revision needs time to start, so retry for up to ~3 minutes."""
    for i in range(attempts):
        try:
            status, body = call(base + "/health", timeout=10)
            if status == 200 and body.get("status") == "ok":
                return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        print(f"health not ready yet ({i + 1}/{attempts})")
        time.sleep(delay)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--attempts", type=int, default=18)
    ap.add_argument("--delay", type=int, default=10)
    args = ap.parse_args()
    base = args.url.rstrip("/")

    if not wait_for_health(base, args.attempts, args.delay):
        print("FAIL: /health never returned ok")
        return 1
    print("OK: /health")

    try:
        _, body = call(base + "/chat", {"message": TRIP, "session_id": f"smoke-{int(time.time())}"})
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"FAIL: /chat error: {exc}")
        return 1

    problems = []
    if body.get("blocked"):
        problems.append(f"request was blocked: {body.get('blocked_reason')}")
    if not body.get("validation_passed"):
        problems.append("plan did not pass validation")
    if not (body.get("response") or "").strip():
        problems.append("empty response")
    missing = REQUIRED_TOOLS - tool_names(body.get("tools_called"))
    if missing:
        problems.append(f"required tools not called: {sorted(missing)}")

    if problems:
        print("FAIL: " + "; ".join(problems))
        return 1
    print("OK: /chat returned a validated plan")
    return 0


if __name__ == "__main__":
    sys.exit(main())
