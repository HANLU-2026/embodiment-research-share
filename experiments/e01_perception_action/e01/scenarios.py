"""Fault and nominal scenarios. Each returns a dict of named checks; every check must be True.

All inputs are simulated. A pass shows that the software reacts as designed to that input, nothing about real
contact, real sensors, or people.
"""
import sys
import threading
import time
from pathlib import Path

from .cognition import ScriptedCognition, SubprocessCognition, run_session
from .events import EventLog
from .robot import REACH_JOINT, SimRobot
from .runtime import Runtime
from .skills import SKILLS, Skill
from .tactile import SimTactileSource

ROOT = Path(__file__).resolve().parents[1]


def build(log_path=None, clock=time.monotonic, obstacle_travel=0.30, skills=SKILLS):
    log = EventLog(log_path, clock)
    robot = SimRobot(clock, obstacle_travel)
    source = SimTactileSource(robot, clock)
    runtime = Runtime(robot, source, log, clock, skills)
    if clock is time.monotonic:
        runtime.start()
    else:
        runtime.sleep(0.1)
    return runtime, robot, source


def _still(rt, robot, seconds=0.3):
    rt.sleep(0.15)
    q, pose = robot.q.copy(), list(robot.pose)
    rt.sleep(seconds)
    return bool(abs(robot.q - q).max() < 1e-3 and max(abs(a - b) for a, b in zip(robot.pose, pose)) < 1e-6)


def _start_reach(rt, seconds=0.8):
    started = rt.invoke("reach_until_contact", {"max_travel_rad": 0.4})
    rt.sleep(seconds)
    return started["action_id"]


def nominal_scripted(rt, robot, source):
    end, r = run_session(rt, ScriptedCognition([
        {"name": "move", "parameters": {"direction": "forward", "distance_m": 0.3}},
        {"name": "turn", "parameters": {"angle_deg": 30}},
        {"name": "reach_until_contact", "parameters": {}},
        {"name": "retract", "parameters": {}}]))
    return {"finished": end == "finished", "all_done": [x["status"] for x in r] == ["done"] * 4,
            "distance": abs(r[0].get("moved_m", 0) - 0.3) < 0.03, "contact": r[2].get("contact"),
            "no_safe_stop": len(rt.log.find("safe_stop")) == 0}


def external_process_brain(rt, robot, source):
    brain = SubprocessCognition([sys.executable, str(ROOT / "examples/external_brain.py")])
    try:
        end, r = run_session(rt, brain)
    finally:
        brain.close()
    return {"finished": end == "finished", "all_done": [x["status"] for x in r] == ["done"] * 3}


def no_contact(rt, robot, source):
    robot.obstacle_q = None
    r = rt.call("reach_until_contact", {"max_travel_rad": 0.2, "speed_rad_s": 0.2})
    return {"not_reported_as_success": not r["ok"], "status": r["status"] == "no_contact"}


def excess_force(rt, robot, source):
    rt.call("reach_until_contact", {})
    robot.obstacle_q += 0.05                      # the object pushes back 20 mm into the held arm
    rt.sleep(0.1)
    stopped = rt.kernel.mode == "SAFE_STOP" and rt.kernel.reason == "excess_force"
    rt.sleep(2.0)
    return {"safe_stop": stopped, "released": robot.penetration_m() < 0.0005, "still_latched": rt.kernel.mode == "SAFE_STOP",
            "release_logged": rt.log.find("release_finished")[-1]["data"]["result"] == "contact_cleared"}


def unexpected_contact(rt, robot, source):
    started = rt.invoke("move", {"direction": "forward", "distance_m": 2.0})
    rt.sleep(0.5)
    robot.obstacle_q = robot.q[REACH_JOINT] + 0.005    # something touches the arm while driving
    r = rt.wait(started["action_id"], 2)
    return {"status": r["status"] == "safe_stopped", "reason": r["reason"] == "unexpected_contact",
            "still": _still(rt, robot)}


def _tactile_fault(fault, reason):
    def scenario(rt, robot, source):
        action = _start_reach(rt)
        source.fault = fault
        t0 = rt.clock()
        r = rt.wait(action, 2)
        reaction = rt.clock() - t0
        rt.measurements["fault_to_safe_stop_ms"] = round(reaction * 1000, 1)
        still = _still(rt, robot)
        refused = rt.call("move", {"direction": "forward", "distance_m": 0.1})
        not_yet = rt.kernel.operator_reset("test")
        source.fault = None
        rt.sleep(0.1)
        reset = rt.kernel.operator_reset("test")
        return {"status": r["status"] == "safe_stopped", "reason": r["reason"] == reason, "within_200_ms": reaction < 0.2,
                "still": still, "new_action_refused": refused["status"] == "rejected",
                "reset_refused_while_faulty": not_yet is not None, "reset_after_recovery": reset is None,
                "works_again": rt.call("retract")["ok"]}
    return scenario


def dead_sensor_known_gap(rt, robot, source):
    """KNOWN GAP: a sensor that keeps streaming plausible zeros is not detected; only the travel limit bounds it."""
    source.fault = "zeros"
    r = rt.call("reach_until_contact", {"max_travel_rad": 0.4, "speed_rad_s": 0.2})
    return {"not_reported_as_contact": r["status"] == "no_contact",
            "gap_present_arm_pressed_unnoticed": robot.penetration_m() > 0.03 and rt.kernel.mode != "SAFE_STOP"}


def action_timeout(rt, robot, source):
    r = rt.call("move", {"direction": "forward", "distance_m": 2.0}, timeout_s=0.5)
    return {"status": r["status"] == "timeout", "partial": 0.05 < r["moved_m"] < 0.3, "still": _still(rt, robot),
            "not_latched": rt.call("turn", {"angle_deg": 10})["ok"]}


def cancel(rt, robot, source):
    started = rt.invoke("move", {"direction": "forward", "distance_m": 2.0})
    rt.sleep(0.5)
    t0 = rt.clock()
    rt.stop("user_cancel")
    while robot.base[0] != 0 and rt.clock() - t0 < 1:
        rt.sleep(0.001)
    rt.measurements["cancel_to_zero_velocity_ms"] = round((rt.clock() - t0) * 1000, 1)
    r = rt.wait(started["action_id"], 1)
    return {"status": r["status"] == "cancelled", "still": _still(rt, robot), "not_latched": rt.kernel.mode == "HOLD"}


def rejections(rt, robot, source):
    bad = [("fly", {}), ("move", {"direction": "left", "distance_m": 1}), ("move", {"direction": "forward", "distance_m": -1}),
           ("move", {"direction": "forward", "distance_m": float("nan")}), ("turn", {"angle_deg": 5}),
           ("move", {"direction": "forward", "distance_m": 1, "force": True}), ("reach_until_contact", {"speed_rad_s": 9})]
    results = [rt.call(n, p) for n, p in bad]
    running = rt.invoke("move", {"direction": "forward", "distance_m": 1.0})
    busy = rt.call("turn", {"angle_deg": 30})
    rt.stop()
    return {"all_rejected": all(r["status"] == "rejected" for r in results), "busy": busy["reason"] == "busy",
            "first_unaffected": running["ok"], "clamped_like_official": SKILLS["move"]("forward", 50).distance == 5.0}


def robot_state_lost(rt, robot, source):
    started = rt.invoke("move", {"direction": "forward", "distance_m": 2.0})
    rt.sleep(0.3)
    robot.state_frozen_at = rt.clock()
    r = rt.wait(started["action_id"], 2)
    return {"status": r["status"] == "safe_stopped", "reason": r["reason"] == "robot_state_lost", "still": _still(rt, robot)}


def skill_hang(rt, robot, source):
    class Silent(Skill):
        """Moves for 0.3 s, then never refreshes its setpoint again (a hung skill as the kernel sees it)."""

        def step(self, state, monitor, now):
            if now - self.now0 > 0.3:
                released.wait()
            return {"arm_q": self.arm, "base_cmd": [0.3, 0, 0, 0, 0, 0, 0.74]}, None

    if rt.clock is not time.monotonic:      # one thread drives both loops there; tests cover the kernel directly
        return {"skipped_on_manual_clock": True}
    released = threading.Event()
    rt.skills = {**rt.skills, "silent": Silent}
    started = rt.invoke("silent")
    r = rt.wait(started["action_id"], 2)
    still = _still(rt, robot)
    released.set()
    return {"status": r["status"] == "safe_stopped", "reason": r["reason"] == "skill_unresponsive", "still": still}


def cognition_hang(rt, robot, source):
    class Hang:
        def decide(self, observation):
            time.sleep(30)
    writes = robot.writes
    end, _ = run_session(rt, Hang(), decide_timeout_s=0.5)
    rt.sleep(0.1)
    return {"ended": end == "cognition_timeout", "control_kept_running": robot.writes - writes > (40 if rt.clock is time.monotonic else 0),
            "robot_not_drifting": not robot.returning_to_default, "still": _still(rt, robot)}


def cognition_garbage(rt, robot, source):
    end, r = run_session(rt, ScriptedCognition(["go left", {"action": "move"}, None]))
    return {"ended": end == "cognition_invalid", "nothing_executed": r == [], "still": _still(rt, robot)}


SCENARIOS = {f.__name__: f for f in (
    nominal_scripted, external_process_brain, no_contact, excess_force, unexpected_contact, dead_sensor_known_gap,
    action_timeout, cancel, rejections, robot_state_lost, skill_hang, cognition_hang, cognition_garbage)}
SCENARIOS |= {"tactile_signal_drop": _tactile_fault("drop", "tactile_signal_lost"),
              "tactile_bus_error": _tactile_fault("raise", "tactile_signal_lost"),
              "tactile_nan": _tactile_fault("nan", "tactile_anomaly"),
              "tactile_spike": _tactile_fault("spike", "tactile_anomaly")}


def run(name, log_path=None, clock=time.monotonic):
    rt, robot, source = build(log_path, clock)
    try:
        checks = {k: bool(v) for k, v in SCENARIOS[name](rt, robot, source).items()}
    finally:
        rt.close()
    return {"scenario": name, "passed": all(checks.values()), "checks": checks, "measurements": rt.measurements,
            "events": len(rt.log.records),
            "max_control_gap_ms": round(rt.max_control_gap_s * 1000, 1), "log_write_errors": rt.log.write_errors}
