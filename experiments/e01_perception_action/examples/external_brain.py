"""Example of a separate cognition process (stdlib only). Replace the rules with any model or agent."""
import json
import sys

for line in sys.stdin:
    seen = json.loads(line)
    last = seen["last_result"]
    if not seen["status"]["ok"]:
        action = {"name": "finish"}
    elif last is None:
        action = {"name": "move", "parameters": {"direction": "forward", "distance_m": 0.2}}
    elif "moved_m" in last and last["ok"]:
        action = {"name": "reach_until_contact", "parameters": {"max_travel_rad": 0.4}}
    elif last.get("contact") or last["status"] == "no_contact":
        action = {"name": "retract"}
    else:
        action = {"name": "finish"}
    print(json.dumps(action), flush=True)
