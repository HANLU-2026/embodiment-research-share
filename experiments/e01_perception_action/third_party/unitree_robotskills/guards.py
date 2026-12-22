"""Copied unchanged from unitreerobotics/unitree_robotskills @ 13d95d396d62ca1df440970013661214411f1860
skills/g1d-r1d-navigation/src/navi_agent/robot_tools.py (guard_move, guard_turn and their constants).
Apache License 2.0, see LICENSE next to this file. Changes: extracted into its own module."""
import math

VALID_DIRECTIONS = ("forward", "backward")   # wheeled base cannot strafe; use turn to rotate


def guard_move(direction: str, distance_m: float, max_m: float) -> dict:
    """Validate a translation: known direction, positive distance, clamped to the hard cap.

    Raises ValueError on invalid input."""
    if direction not in VALID_DIRECTIONS:
        raise ValueError(f"未知方向 {direction}，合法值: {VALID_DIRECTIONS}")
    if not math.isfinite(distance_m) or distance_m <= 0:
        raise ValueError(f"距离必须为正数，收到 {distance_m}")
    clamped = distance_m > max_m
    return {"direction": direction,
            "distance_m": min(distance_m, max_m),
            "clamped": clamped}


MIN_TURN_DEG = 10.0


def guard_turn(angle_deg: float, max_deg: float) -> dict:
    """Validate a turn: |angle| >= MIN_TURN_DEG, magnitude clamped to the hard cap (sign kept)."""
    if not math.isfinite(angle_deg):
        raise ValueError("角度必须为有限数")
    if abs(angle_deg) < MIN_TURN_DEG:
        raise ValueError(f"转向角度至少 {MIN_TURN_DEG:.0f}°（收到 {angle_deg}°）；"
                         f"微调没有意义，避障一次至少转 30°")
    clamped = abs(angle_deg) > max_deg
    return {"angle_deg": max(-max_deg, min(max_deg, angle_deg)),
            "clamped": clamped}
