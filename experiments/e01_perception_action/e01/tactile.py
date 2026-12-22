"""Tactile input interface, sources and contact rules.

Frame format follows LingBot-Touch's XHand contract: raw counts [5 fingers, 120 taxels, xyz], finger order
thumb, index, middle, ring, pinky. A real sensor needs only a class with `read()`.
"""
from dataclasses import dataclass
from enum import Enum
import threading
from typing import Protocol

import numpy as np

from .events import RECORDED_SENSOR, SIM_SENSOR

SHAPE = (5, 120, 3)
FINGERS = ("thumb", "index", "middle", "ring", "pinky")


@dataclass(frozen=True)
class TactileFrame:
    seq: int            # must advance with every new measurement
    t_mono: float       # local receive time
    raw: np.ndarray
    evidence: str


class TactileSource(Protocol):
    def read(self) -> TactileFrame | None:
        """Return the newest frame without blocking, or None if there never was one."""


class SimTactileSource:
    """Invents taxel counts from the simulated robot's penetration depth. `fault` injects failures."""

    FAULTS = (None, "drop", "freeze", "nan", "spike", "raise", "zeros")

    def __init__(self, robot, clock, rate_hz=50.0, counts_per_m=40000.0, seed=0):
        self.robot, self.clock, self.period, self.gain = robot, clock, 1.0 / rate_hz, counts_per_m
        self.rng = np.random.default_rng(seed)
        self.fault = None
        self.frame, self.seq, self.next_at = None, 0, 0.0
        weights = np.exp(-((np.arange(120) - 60) / 8.0) ** 2)
        self.pattern = weights / weights.sum()

    def read(self):
        now = self.clock()
        if self.fault == "raise":
            raise OSError("simulated bus error")
        if self.fault in ("drop", "freeze") or now < self.next_at:
            return self.frame       # "freeze" and "drop" look the same to a reader: seq stops advancing
        self.next_at = now + self.period
        raw = np.zeros(SHAPE, np.float32)
        raw[..., 2] = np.abs(self.rng.normal(0, 0.02, SHAPE[:2]))
        if self.fault != "zeros":
            raw[1, :, 2] += self.gain * self.robot.penetration_m() * self.pattern
        if self.fault == "nan":
            raw[1, 3, 2] = np.nan
        if self.fault == "spike":
            raw[2, 10, 2] = 5000.0
        self.seq += 1
        self.frame = TactileFrame(self.seq, now, raw, SIM_SENSOR)
        return self.frame


class ReplayTactileSource:
    """Replays one official recorded clip [T,5,120,3] in a loop. It cannot react to the simulated robot."""

    def __init__(self, clip, clock, rate_hz=50.0):
        clip = np.asarray(clip, np.float32)
        if clip.ndim != 4 or clip.shape[1:] != SHAPE:
            raise ValueError(f"clip must be [T,{SHAPE}]")
        self.clip, self.clock, self.period = clip, clock, 1.0 / rate_hz
        self.seq, self.next_at, self.frame = 0, 0.0, None

    def read(self):
        now = self.clock()
        if now >= self.next_at:
            self.next_at = now + self.period
            self.frame = TactileFrame(self.seq + 1, now, self.clip[self.seq % len(self.clip)], RECORDED_SENSOR)
            self.seq += 1
        return self.frame


class Contact(str, Enum):
    NO_DATA = "no_data"
    NO_CONTACT = "no_contact"
    CONTACT = "contact"
    EXCESS = "excess_force"
    ANOMALY = "tactile_anomaly"
    LOST = "tactile_signal_lost"


@dataclass(frozen=True)
class TactileLimits:
    contact_on: float = 20.0      # summed Z counts of the most loaded finger
    contact_off: float = 10.0
    excess: float = 400.0
    raw_abs_max: float = 255.0    # XHand full scale used by LingBot-Touch's adapter
    lost_after_s: float = 0.1


class TactileMonitor:
    """Self-built threshold rules, not a learned classifier. Thresholds are uncalibrated simulation values."""

    def __init__(self, limits=TactileLimits()):
        self.limits = limits
        self.state, self.force, self.finger = Contact.NO_DATA, 0.0, None
        self.last_seq, self.last_new_at, self.detail = None, None, ""
        self._lock = threading.Lock()

    @property
    def usable(self):
        return self.state in (Contact.NO_CONTACT, Contact.CONTACT)

    def update(self, frame, now):
        with self._lock:
            self.state = self._classify(frame, now)
            return self.state

    def _classify(self, frame, now):
        lim = self.limits
        if frame is None:
            if self.last_new_at is None:
                return Contact.NO_DATA
        elif frame.seq != self.last_seq:
            # Arrival is judged by the local clock and an advancing seq, never by the sensor's own timestamp.
            self.last_seq, self.last_new_at = frame.seq, now
            raw = frame.raw
            if getattr(raw, "shape", None) != SHAPE:
                return self._bad(f"shape {getattr(raw, 'shape', None)}")
            if not np.isfinite(raw).all():
                return self._bad("nonfinite value")
            if np.abs(raw).max() > lim.raw_abs_max:
                return self._bad(f"value {np.abs(raw).max():.0f} outside sensor range")
            sums = np.clip(raw[..., 2], 0, None).sum(axis=1)
            self.finger, self.force, self.detail = FINGERS[int(sums.argmax())], float(sums.max()), ""
            if self.force >= lim.excess:
                return Contact.EXCESS
            on = lim.contact_off if self.state in (Contact.CONTACT, Contact.EXCESS) else lim.contact_on
            return Contact.CONTACT if self.force >= on else Contact.NO_CONTACT
        if now - self.last_new_at > lim.lost_after_s:
            self.detail = f"no new frame for {now - self.last_new_at:.2f} s"
            return Contact.LOST
        return self.state

    def _bad(self, why):
        self.detail = why
        return Contact.ANOMALY
