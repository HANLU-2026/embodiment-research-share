"""Skill layer: named, bounded actions. Names, parameters and guards of move/turn follow the official navigation
skill; reach_until_contact and retract are this prototype's own. A skill only proposes setpoints."""
import math

import numpy as np

from third_party.unitree_robotskills.guards import guard_move, guard_turn

from .robot import ARM_LOW, DEFAULT_ARM, REACH_JOINT, STAND
from .tactile import Contact


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{name} must be a number in [{low}, {high}]")
    return float(value)


def _command(arm, vx=0.0, wz=0.0):
    return {"arm_q": np.asarray(arm).tolist(), "base_cmd": [vx, 0.0, wz, *STAND[3:]]}


class Skill:
    contact_policy = "forbid"       # forbid: any contact stops the robot | expect | release: contact may only decrease
    timeout_s = 10.0

    def start(self, state, now):
        self.first, self.now0 = state, now
        self.arm = state.q.copy()

    def step(self, state, monitor, now):
        """Return (command, None) to continue or (None, (status, reason)) to finish."""
        raise NotImplementedError

    def metrics(self, state):
        return {}


class Move(Skill):
    """Drive the base straight. direction: forward/backward; distance_m > 0, clamped to 5 m."""
    SPEED = 0.3

    def __init__(self, direction, distance_m):
        g = guard_move(direction, _number(distance_m, "distance_m", 0, 1000), 5.0)
        self.sign, self.distance, self.clamped = (1 if direction == "forward" else -1), g["distance_m"], g["clamped"]
        self.timeout_s = 2.0 + 1.5 * self.distance / self.SPEED

    def _moved(self, state):
        return math.dist(state.base_pose[:2], self.first.base_pose[:2])

    def step(self, state, monitor, now):
        if self._moved(state) >= self.distance:
            return None, ("done", "")
        return _command(self.arm, vx=self.sign * self.SPEED), None

    def metrics(self, state):
        return {"moved_m": round(self._moved(state), 3), "clamped": self.clamped}


class Turn(Skill):
    """Turn in place. angle_deg: positive is left, magnitude 10 to 360."""
    RATE = 0.5

    def __init__(self, angle_deg):
        g = guard_turn(_number(angle_deg, "angle_deg", -10000, 10000), 360.0)
        self.angle, self.clamped = math.radians(g["angle_deg"]), g["clamped"]
        self.timeout_s = 2.0 + 1.5 * abs(self.angle) / self.RATE

    def step(self, state, monitor, now):
        if abs(state.base_pose[2] - self.first.base_pose[2]) >= abs(self.angle):
            return None, ("done", "")
        return _command(self.arm, wz=math.copysign(self.RATE, self.angle)), None

    def metrics(self, state):
        return {"turned_rad": round(state.base_pose[2] - self.first.base_pose[2], 3), "clamped": self.clamped}


class ReachUntilContact(Skill):
    """Swing the right arm forward slowly until touch. max_travel_rad 0.02 to 0.6; speed_rad_s 0.02 to 0.2."""
    contact_policy = "expect"

    def __init__(self, max_travel_rad=0.4, speed_rad_s=0.1):
        self.travel = _number(max_travel_rad, "max_travel_rad", 0.02, 0.6)
        self.speed = _number(speed_rad_s, "speed_rad_s", 0.02, 0.2)
        self.timeout_s = 2.0 + 1.5 * self.travel / self.speed
        self.contact = False

    def step(self, state, monitor, now):
        if monitor.state is Contact.CONTACT:
            self.contact = True
            return None, ("done", "contact")
        progress = min(self.travel, self.speed * (now - self.now0))
        if progress >= self.travel and abs(self.first.q[REACH_JOINT] - self.travel - state.q[REACH_JOINT]) < 0.01:
            return None, ("no_contact", "travel_exhausted")
        arm = self.arm.copy()
        arm[REACH_JOINT] = max(ARM_LOW[REACH_JOINT], arm[REACH_JOINT] - progress)
        return _command(arm), None

    def metrics(self, state):
        return {"contact": self.contact, "travel_rad": round(float(self.first.q[REACH_JOINT] - state.q[REACH_JOINT]), 4)}


class Retract(Skill):
    """Return both arms to the default pose. The only skill allowed to start while touching something."""
    contact_policy = "release"

    def step(self, state, monitor, now):
        if np.abs(state.q - DEFAULT_ARM).max() < 0.01:
            return None, ("done", "")
        return _command(DEFAULT_ARM), None


SKILLS = {"move": Move, "turn": Turn, "reach_until_contact": ReachUntilContact, "retract": Retract}
