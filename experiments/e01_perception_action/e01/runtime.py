"""Wires the layers together: a 100 Hz control loop (robot, tactile, safety) and a separate 50 Hz skill loop."""
import itertools
import threading
import time

from .events import SELF_BUILT, SIM_ROBOT
from .safety import SafetyKernel
from .skills import SKILLS
from .tactile import TactileMonitor

CONTROL_DT, SKILL_DT = 0.01, 0.02
OK_STATUSES = ("done",)


class ManualClock:
    """Deterministic time for tests."""

    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Runtime:
    def __init__(self, robot, source, log, clock=time.monotonic, skills=SKILLS, monitor=None):
        self.robot, self.log, self.clock, self.skills = robot, log, clock, skills
        self.monitor = monitor or TactileMonitor()
        self.kernel = SafetyKernel(robot, self.monitor, source, log, clock)
        self.results = {}
        self.max_control_gap_s = 0.0
        self.measurements = {}
        self._ids = itertools.count(1)
        self._skill_lock = threading.Lock()
        self._current = None                    # (action_id, skill)
        self._skills_by_id = {}
        self._running = threading.Event()
        self._threads = []
        self._last_control = self._last_skill = clock()

    # ---- loops ---------------------------------------------------------------
    def control_step(self):
        now = self.clock()
        gap, self._last_control = now - self._last_control, now
        self.max_control_gap_s = max(self.max_control_gap_s, gap)
        self.robot.step(max(1e-4, min(gap, 0.05)))
        self.kernel.tick()
        for action_id in list(self.kernel.outcome):
            status, reason = self.kernel.outcome.pop(action_id)
            skill = self._skills_by_id.pop(action_id)
            result = {"ok": status in OK_STATUSES, "action_id": action_id, "status": status, "reason": reason,
                      "simulated": True, **skill.metrics(self.kernel.state)}
            self.log.emit("skill", "action_finished", SIM_ROBOT, **result)
            self.results[action_id] = result

    def skill_step(self):
        current = self._current
        if not current:
            return
        action_id, skill = current
        lease = self.kernel.lease
        if not lease or lease["id"] != action_id:
            self._current = None if self._current is current else self._current
            return
        try:
            command, finished = skill.step(self.kernel.state, self.monitor, self.clock())
        except Exception as error:
            self.kernel.end(action_id, "failed", repr(error))
            return
        if finished:
            self.kernel.end(action_id, *finished)
        else:
            self.kernel.submit(action_id, command)

    def start(self):
        self._running.set()
        self._last_control = self.clock()
        for step, dt in ((self.control_step, CONTROL_DT), (self.skill_step, SKILL_DT)):
            thread = threading.Thread(target=self._loop, args=(step, dt), daemon=True)
            thread.start()
            self._threads.append(thread)
        self.sleep(0.1)
        return self

    def _loop(self, step, dt):
        due = time.monotonic()
        while self._running.is_set():
            step()
            due = max(due + dt, time.monotonic())
            time.sleep(max(0.0, due - time.monotonic()))

    def sleep(self, seconds):
        if self._threads:
            time.sleep(seconds)
            return
        for _ in range(max(1, round(seconds / CONTROL_DT))):    # manual clock: run both loops deterministically
            self.clock.t += CONTROL_DT
            self.control_step()
            if self.clock.t - self._last_skill >= SKILL_DT - 1e-9:
                self._last_skill = self.clock.t
                self.skill_step()

    def close(self):
        self.stop("shutdown")
        self.sleep(0.05)
        self._running.clear()
        for thread in self._threads:
            thread.join(timeout=1.0)
        self.log.close()

    # ---- interface for cognition ---------------------------------------------
    def invoke(self, name, parameters=None, timeout_s=None):
        """Start one skill. Returns at once with status "running" or "rejected"."""
        action_id = f"a{next(self._ids)}"
        self.log.emit("cognition", "action_requested", SELF_BUILT, action_id=action_id, name=name, parameters=parameters)
        try:
            if not isinstance(name, str) or name not in self.skills:
                raise ValueError(f"unknown skill {name!r}; available: {sorted(self.skills)}")
            if parameters is not None and not isinstance(parameters, dict):
                raise ValueError("parameters must be an object")
            skill = self.skills[name](**(parameters or {}))
            if timeout_s is not None and not 0 < timeout_s <= skill.timeout_s:
                raise ValueError(f"timeout_s must be in (0, {skill.timeout_s:.1f}]")
        except (TypeError, ValueError) as error:
            return self._refuse(action_id, f"invalid_request: {error}")
        with self._skill_lock:
            skill.start(self.kernel.state, self.clock())
            self._skills_by_id[action_id] = skill
            why = self.kernel.begin(action_id, skill.contact_policy, timeout_s or skill.timeout_s)
            if why:
                del self._skills_by_id[action_id]
                return self._refuse(action_id, why)
            self._current = (action_id, skill)
        self.log.emit("skill", "action_started", SELF_BUILT, action_id=action_id, name=name)
        return {"ok": True, "action_id": action_id, "status": "running", "simulated": True}

    def _refuse(self, action_id, reason):
        result = {"ok": False, "action_id": action_id, "status": "rejected", "reason": reason, "simulated": True}
        self.log.emit("skill", "action_rejected", SELF_BUILT, **result)
        self.results[action_id] = result
        return result

    def wait(self, action_id, timeout_s=60.0):
        end = self.clock() + timeout_s
        while action_id not in self.results and self.clock() < end:
            self.sleep(CONTROL_DT)
        return self.results.get(action_id) or {"ok": False, "action_id": action_id, "status": "running"}

    def call(self, name, parameters=None, timeout_s=None):
        started = self.invoke(name, parameters, timeout_s)
        return self.wait(started["action_id"]) if started["ok"] else started

    def stop(self, reason="stop_requested"):
        """Cancel whatever runs and hold. Not latched; takes effect without the skill's cooperation."""
        lease = self.kernel.lease
        cancelled = bool(lease) and self.kernel.end(lease["id"], "cancelled", reason)
        self.log.emit("skill", "stop", SELF_BUILT, reason=reason, cancelled=lease["id"] if cancelled else None)
        return {"ok": True, "status": "stopped", "cancelled": lease["id"] if cancelled else None, "simulated": True}

    def status(self):
        k, s = self.kernel, self.kernel.state
        return {"ok": k.mode != "SAFE_STOP", "simulated": True, "robot_connected": False, "mode": k.mode,
                "reason": k.reason, "active_action": k.lease["id"] if k.lease else None,
                "position": [round(v, 3) for v in s.base_pose[:2]], "yaw": round(s.base_pose[2], 3),
                "tactile": {"state": self.monitor.state.value, "force_counts": round(self.monitor.force, 1),
                            "finger": self.monitor.finger, "detail": self.monitor.detail}}
