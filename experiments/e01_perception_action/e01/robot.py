"""Simulated robot. Command and state shapes follow unifolm-decoupled-wbt's RobotLink.

write():    {"arm_q": 14, "arm_tau": 14, "base_cmd": [vx, vy, wz, yaw, pitch, roll, height]} (topic rt/whole_body_sdk)
snapshot(): q, dq, received_at, temperature as in scripts/xr_demo/control.py RobotState, plus an ideal
            base pose, which the official LowState message does NOT provide.

Kinematics only: no dynamics, balance, or real contact mechanics.
"""
from dataclasses import dataclass
import json
import math

import numpy as np

# deploy/robots/g1_29dof/config/policy/waist/params/deploy.yaml, joints 15..28
DEFAULT_ARM = np.array([0.35, 0.18, 0, -0.4, 0, 0, 0, 0.35, -0.18, 0, -0.4, 0, 0, 0], float)
# assets/g1/g1_29dof_mode_15.urdf, rounded inwards
ARM_LOW = np.array([-3.089, -1.588, -2.618, -1.047, -1.972, -1.614, -1.614,
                    -3.089, -2.251, -2.618, -1.047, -1.972, -1.614, -1.614])
ARM_HIGH = np.array([2.670, 2.251, 2.618, 2.094, 1.972, 1.614, 1.614,
                     2.670, 1.588, 2.618, 2.094, 1.972, 1.614, 1.614])
# deploy.yaml velocity/height ranges; yaw, pitch and roll clamps in isaaclab/envs/mdp/observations.h
BASE_LOW = np.array([-1.0, -1.0, -1.0, -2.2, 0.0, -0.4, 0.30])
BASE_HIGH = np.array([1.0, 1.0, 1.0, 2.2, 1.3, 0.4, 0.74])
REACH_JOINT = 7                     # right shoulder pitch; decreasing swings the arm forward
STAND = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.74]


@dataclass
class RobotState:
    q: np.ndarray
    dq: np.ndarray
    received_at: float
    temperature: float
    base_pose: tuple


class SimRobot:
    COMMAND_TIMEOUT_S = 1.0         # Subscription.h timeout_ms_{1000}
    RETURN_S = 2.0                  # State_RLBase.h long_interpolation_duration_s_

    def __init__(self, clock, obstacle_travel=0.30, lever_m=0.40):
        self.clock = clock
        self.q, self.dq = DEFAULT_ARM.copy(), np.zeros(14)
        self.pose = [0.0, 0.0, 0.0]
        self.base = np.array(STAND)
        self.target = DEFAULT_ARM.copy()
        self.lever = lever_m
        # The obstacle sits at an arm angle; None removes it.
        self.obstacle_q = None if obstacle_travel is None else DEFAULT_ARM[REACH_JOINT] - obstacle_travel
        self.last_command_at = None
        self.return_from = None
        self.state_frozen_at = None  # fault injection: lowstate stops arriving
        self.temperature = 40.0
        self.writes = 0
        self.returning_to_default = False

    def penetration_m(self):
        if self.obstacle_q is None:
            return 0.0
        return max(0.0, self.obstacle_q - self.q[REACH_JOINT]) * self.lever

    def write(self, command):
        command = json.loads(json.dumps(command, allow_nan=False))   # same encoding as the official link
        self.target = np.array(command["arm_q"], float)
        self.base = np.array(command["base_cmd"], float)
        self.last_command_at = self.clock()
        self.writes += 1

    def snapshot(self):
        at = self.clock() if self.state_frozen_at is None else self.state_frozen_at
        return RobotState(self.q.copy(), self.dq.copy(), at, self.temperature, tuple(self.pose))

    def step(self, dt):
        now = self.clock()
        silent = self.last_command_at is None or now - self.last_command_at > self.COMMAND_TIMEOUT_S
        target, base = self.target, self.base
        if silent:
            # Official behaviour: the arms are driven back to the default pose, they do not hold.
            if self.return_from is None:
                self.return_from = (now, self.q.copy())
            a = min(1.0, (now - self.return_from[0]) / self.RETURN_S)
            target, base = (1 - a) * self.return_from[1] + a * DEFAULT_ARM, np.array(STAND)
        else:
            self.return_from = None
        self.returning_to_default = silent and self.last_command_at is not None
        step = np.clip((target - self.q) * min(1.0, dt / 0.03), -5.0 * dt, 5.0 * dt)
        self.q, self.dq = self.q + step, step / dt
        x, y, yaw = self.pose
        yaw += base[2] * dt
        self.pose = [x + (base[0] * math.cos(yaw) - base[1] * math.sin(yaw)) * dt,
                     y + (base[0] * math.sin(yaw) + base[1] * math.cos(yaw)) * dt, yaw]
