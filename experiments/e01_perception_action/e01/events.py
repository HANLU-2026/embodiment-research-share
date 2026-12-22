"""Append-only JSONL event log. Every record says which layer produced it and what kind of evidence it is."""
import json
import math
import threading
import time
import uuid

# Evidence labels. They must never be merged in a report.
SIM_SENSOR = "simulated_sensor"                  # tactile values invented by the simulator
RECORDED_SENSOR = "official_recorded_sample"     # LingBot-Touch sample_data, replayed
OFFICIAL_MODEL = "official_model_inference"      # released LingBot-Touch weights
UNTRAINED_MODEL = "untrained_architecture_only"  # official code, random weights: no tactile meaning
SELF_BUILT = "self_built_logic"                  # skills, safety, contact rules of this prototype
SIM_ROBOT = "simulated_robot"


def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if hasattr(value, "tolist"):
        return _clean(value.tolist())
    if isinstance(value, float):
        return round(value, 5) if math.isfinite(value) else repr(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    return str(value)


class EventLog:
    def __init__(self, path=None, clock=time.monotonic):
        self.run_id = uuid.uuid4().hex[:12]
        self.clock = clock
        self.records = []
        self.write_errors = 0
        self._lock = threading.Lock()
        self._file = open(path, "x", encoding="utf-8") if path else None
        self.emit("log", "run_started", SELF_BUILT, physical_robot=False, physical_sensor=False,
                  note="simulation only; not evidence about real contact or household safety")

    def emit(self, layer, event, evidence, **data):
        with self._lock:
            record = {"seq": len(self.records), "run_id": self.run_id, "t_mono": round(self.clock(), 4),
                      "t_wall": round(time.time(), 4), "layer": layer, "event": event,
                      "evidence": evidence, "data": _clean(data)}
            self.records.append(record)
            if self._file:
                try:  # a full disk must not take the safety loop down
                    self._file.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
                    self._file.flush()
                except (OSError, ValueError):
                    self.write_errors += 1
            return record

    def find(self, event):
        with self._lock:
            return [r for r in self.records if r["event"] == event]

    def close(self):
        self.emit("log", "run_finished", SELF_BUILT, records=len(self.records) + 1, write_errors=self.write_errors)
        if self._file:
            self._file.close()
            self._file = None
