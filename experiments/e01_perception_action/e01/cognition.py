"""Replaceable cognition. Anything with decide(observation) -> {"name", "parameters"} works.

{"name": "finish"} ends the session. Cognition sees status and results only; it has no path to the robot link
and cannot clear a latched stop.
"""
import json
import queue
import subprocess
import threading
from typing import Protocol

from .events import SELF_BUILT


class Cognition(Protocol):
    def decide(self, observation: dict) -> dict: ...


class ScriptedCognition:
    def __init__(self, actions):
        self.actions = iter(actions)

    def decide(self, observation):
        return next(self.actions, {"name": "finish"})


class SubprocessCognition:
    """Any program in any language: one JSON observation per stdin line, one JSON action per stdout line."""

    def __init__(self, argv):
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def decide(self, observation):
        self.process.stdin.write(json.dumps(observation) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise EOFError("cognition process exited")
        return json.loads(line)

    def close(self):
        self.process.kill()
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout):
            try:
                pipe.close()
            except OSError:
                pass


def run_session(runtime, cognition, goal="", decide_timeout_s=5.0, max_steps=20, max_errors=3):
    """Ask, act, report back. Returns (end_reason, results)."""
    log, results, last, errors = runtime.log, [], None, 0
    end = "max_steps"
    for _ in range(max_steps):
        observation = {"goal": goal, "skills": sorted(runtime.skills), "status": runtime.status(), "last_result": last}
        box = queue.Queue()

        def ask():
            try:
                box.put((cognition.decide(observation), None))
            except Exception as error:
                box.put((None, repr(error)))

        threading.Thread(target=ask, daemon=True).start()
        try:
            decision, error = box.get(timeout=decide_timeout_s)
        except queue.Empty:
            log.emit("cognition", "decision_timeout", SELF_BUILT, limit_s=decide_timeout_s)
            runtime.stop("cognition_timeout")
            end = "cognition_timeout"
            break
        if error is None and (not isinstance(decision, dict) or not isinstance(decision.get("name"), str)):
            error = f"not an action: {decision!r}"[:200]
        if error is None and decision["name"] == "finish":
            end = "finished"
            break
        if error:
            errors += 1
            last = {"ok": False, "status": "rejected", "reason": f"invalid_decision: {error}"}
            log.emit("cognition", "invalid_decision", SELF_BUILT, error=error, count=errors)
            if errors >= max_errors:
                runtime.stop("cognition_invalid")
                end = "cognition_invalid"
                break
            continue
        last = runtime.call(decision["name"], decision.get("parameters"))
        results.append(last)
    log.emit("cognition", "session_ended", SELF_BUILT, reason=end, actions=len(results))
    return end, results
