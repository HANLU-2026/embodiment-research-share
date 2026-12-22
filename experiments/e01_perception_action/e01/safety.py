"""Local safety kernel: the only component holding the robot link.

It ticks independently of skills and cognition, publishes a command every tick (the official controller moves
the arms to a default pose after 1 s of silence, so silence is not a safe stop), and latches safe stops until
an operator resets them. Software only: not a substitute for a hardware emergency stop.
"""
from collections import deque
from dataclasses import dataclass
import threading

import numpy as np

from .events import SELF_BUILT
from .robot import ARM_HIGH, ARM_LOW, BASE_HIGH, BASE_LOW, STAND
from .tactile import Contact


@dataclass(frozen=True)
class SafetyLimits:
    arm_speed: float = 0.5            # rad/s; initial ramp value of the official XR demo
    release_speed: float = 0.2
    release_timeout_s: float = 2.0
    setpoint_timeout_s: float = 0.2   # a running skill must refresh its setpoint
    state_timeout_s: float = 0.5      # official XR demo timeout
    max_temperature: float = 110.0    # official XR demo limit
    release_margin: float = 60.0      # tactile counts allowed above the starting force while retracting


class SafetyKernel:
    def __init__(self, robot, monitor, source, log, clock, limits=SafetyLimits()):
        self._robot, self.monitor, self.source, self.log, self.clock, self.limits = \
            robot, monitor, source, log, clock, limits
        self._lock = threading.RLock()
        self.mode, self.reason = "HOLD", "startup"        # RUN | HOLD | SAFE_STOP
        self.lease = None                                 # the single action allowed to move
        self.outcome = {}                                 # action_id -> (status, reason) decided here
        state = robot.snapshot()
        self.state = state
        self.arm_out = state.q.copy()
        self.base_out = list(STAND)
        self.free_path = deque(maxlen=11)                 # recent contact-free arm poses, about 0.02 rad apart
        self.releasing_since = None
        self.last_tick = None
        self._contact = None

    # ---- used by the runtime -------------------------------------------------
    def begin(self, action_id, contact_policy, timeout_s):
        """Grant motion to one action, or return the reason for refusing it."""
        with self._lock:
            now = self.clock()
            if self.mode == "SAFE_STOP":
                why = f"safe_stop_latched:{self.reason}"
            elif self.lease:
                why = "busy"
            elif not self.monitor.usable:
                why = f"tactile_not_ready:{self.monitor.state.value}"
            elif self._state_problem():
                why = self._state_problem()
            elif contact_policy != "release" and self.monitor.state is Contact.CONTACT:
                why = "already_in_contact"
            else:
                self.lease = {"id": action_id, "policy": contact_policy, "deadline": now + timeout_s,
                              "fresh": now, "target": self.arm_out.copy(), "force0": self.monitor.force}
                self.base_out = list(STAND)
                self.mode, self.reason = "RUN", ""
                return None
            return why

    def submit(self, action_id, command):
        """Accept a setpoint from the action holding the lease. Returns (accepted, reason)."""
        with self._lock:
            if not self.lease or self.lease["id"] != action_id or self.mode != "RUN":
                return False, "no_lease"
            try:
                arm = np.asarray(command["arm_q"], float)
                base = np.asarray(command["base_cmd"], float)
            except (KeyError, TypeError, ValueError):
                return self._reject(action_id, "malformed_command")
            if arm.shape != (14,) or base.shape != (7,):
                return self._reject(action_id, "wrong_shape")
            if not (np.isfinite(arm).all() and np.isfinite(base).all()):
                return self._reject(action_id, "nonfinite_command")
            if (arm < ARM_LOW).any() or (arm > ARM_HIGH).any():
                return self._reject(action_id, "joint_limit")
            if (base < BASE_LOW).any() or (base > BASE_HIGH).any():
                return self._reject(action_id, "base_limit")
            self.lease["target"], self.lease["fresh"] = arm, self.clock()
            self.base_out = base.tolist()
            return True, ""

    def end(self, action_id, status, reason=""):
        """Finish an action (skill completion, cancel or timeout) and hold still. False if it is not running."""
        with self._lock:
            if not self.lease or self.lease["id"] != action_id:
                return False
            self.outcome[action_id] = (status, reason)
            self._freeze()
            self.lease = None
            if self.mode == "RUN":
                self.mode, self.reason = "HOLD", status
            self.log.emit("safety", "hold", SELF_BUILT, action_id=action_id, status=status, reason=reason)
            return True

    def safe_stop(self, reason, release=False, **detail):
        with self._lock:
            if self.mode == "SAFE_STOP":
                return
            self._freeze()
            self.mode, self.reason = "SAFE_STOP", reason
            action_id = self.lease["id"] if self.lease else None
            if self.lease:
                self.outcome[action_id] = ("safe_stopped", reason)
                self.lease = None
            self.releasing_since = self.clock() if release and self.free_path else None
            self.log.emit("safety", "safe_stop", SELF_BUILT, reason=reason, action_id=action_id,
                          bounded_release=self.releasing_since is not None, tactile=self.monitor.state.value,
                          force_counts=self.monitor.force, **detail)

    def operator_reset(self, operator):
        """Clear a latched stop. Never reachable from cognition or the MCP tools."""
        with self._lock:
            why = None
            if self.mode != "SAFE_STOP":
                why = "not_stopped"
            elif self.releasing_since is not None:
                why = "release_in_progress"
            elif not self.monitor.usable:
                why = f"tactile_not_ready:{self.monitor.state.value}"
            else:
                why = self._state_problem()
            self.log.emit("safety", "reset_refused" if why else "reset", SELF_BUILT, operator=operator, reason=why)
            if why is None:
                self.mode, self.reason = "HOLD", "operator_reset"
            return why

    # ---- control loop --------------------------------------------------------
    def tick(self):
        with self._lock:
            now = self.clock()
            dt = 0.0 if self.last_tick is None else min(0.05, max(0.0, now - self.last_tick))
            self.last_tick = now
            try:
                self._supervise(now)
            except Exception as error:      # a bug here must still end in a stop that keeps publishing
                self.safe_stop("control_fault", error=repr(error))
            self._advance(now, dt)
            self._robot.write({"arm_q": self.arm_out.tolist(), "arm_tau": [0.0] * 14, "base_cmd": self.base_out})

    def _supervise(self, now):
        self.state = self._robot.snapshot()
        try:
            frame = self.source.read()
        except Exception as error:
            frame = None
            if self.monitor.state is not Contact.LOST:
                self.log.emit("tactile", "read_error", SELF_BUILT, error=repr(error))
        contact = self.monitor.update(frame, now)
        if contact is not self._contact:
            self.log.emit("tactile", "contact_state", frame.evidence if frame else SELF_BUILT,
                          previous=self._contact.value if self._contact else None, state=contact.value,
                          force_counts=self.monitor.force, finger=self.monitor.finger, detail=self.monitor.detail)
            self._contact = contact
        if contact is Contact.NO_CONTACT and self.monitor.force < self.monitor.limits.contact_off:
            q = self.state.q
            if not self.free_path or np.abs(q - self.free_path[-1]).max() >= 0.02:
                self.free_path.append(q.copy())

        problem = self._state_problem()
        if problem:
            self.safe_stop(problem)
        elif contact is Contact.EXCESS:
            self.safe_stop("excess_force", release=True)
        elif self.lease:
            lease = self.lease
            if not self.monitor.usable:
                self.safe_stop(contact.value, detail=self.monitor.detail)      # no feedback: hold, never move blind
            elif lease["policy"] == "forbid" and contact is Contact.CONTACT:
                self.safe_stop("unexpected_contact", release=True)
            elif lease["policy"] == "release" and self.monitor.force > lease["force0"] + self.limits.release_margin:
                self.safe_stop("force_rising_on_release")
            elif now - lease["fresh"] > self.limits.setpoint_timeout_s:
                self.safe_stop("skill_unresponsive")
            elif now >= lease["deadline"]:
                self.end(lease["id"], "timeout", "action_deadline")

    def _advance(self, now, dt):
        if self.mode == "RUN" and self.lease:
            self._slew(self.lease["target"], self.limits.arm_speed * dt)
        elif self.releasing_since is not None:
            if self.monitor.state is Contact.NO_CONTACT:
                done = "contact_cleared"
            elif self.monitor.state not in (Contact.CONTACT, Contact.EXCESS):
                done = "tactile_unusable"
            elif now - self.releasing_since > self.limits.release_timeout_s:
                done = "release_timeout"
            elif self._state_problem():
                done = self._state_problem()
            else:
                # Retrace only poses that were measured contact-free, at most about 0.2 rad back.
                if np.abs(self.arm_out - self.free_path[-1]).max() < 1e-6:
                    self.free_path.pop()
                if self.free_path:
                    self._slew(self.free_path[-1], self.limits.release_speed * dt)
                    return
                done = "path_exhausted"
            self.releasing_since = None
            self.log.emit("safety", "release_finished", SELF_BUILT, result=done, force_counts=self.monitor.force)

    def _slew(self, target, step):
        self.arm_out = self.arm_out + np.clip(target - self.arm_out, -step, step)

    def _freeze(self):
        # Hold the measured pose, not the commanded one, so tracking lag is not driven further into a contact.
        self.arm_out = np.clip(self.state.q, ARM_LOW, ARM_HIGH)
        self.base_out = [0.0, 0.0, 0.0, *self.base_out[3:]]

    def _state_problem(self):
        s = self.state
        # Read the clock here: a tick's own start time is older than the snapshot taken during that tick.
        if not 0 <= self.clock() - s.received_at < self.limits.state_timeout_s:
            return "robot_state_lost"
        if not (np.isfinite(s.q).all() and np.isfinite(s.dq).all()):
            return "robot_state_invalid"
        if s.temperature > self.limits.max_temperature:
            return "motor_overheat"
        return None

    def _reject(self, action_id, reason):
        self.log.emit("safety", "command_rejected", SELF_BUILT, action_id=action_id, reason=reason)
        self.end(action_id, "rejected", reason)
        return False, reason
