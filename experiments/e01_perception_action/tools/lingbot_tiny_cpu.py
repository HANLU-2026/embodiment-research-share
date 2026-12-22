"""Run the official LingBot-Touch-Tiny encoder offline on CPU, over the official recorded samples and in the loop.

  python tools/lingbot_tiny_cpu.py --repo PATH/lingbot-touch --bundle PATH/lingbot-touch-tiny --out result.json
  python tools/lingbot_tiny_cpu.py --repo PATH/lingbot-touch --untrained --out plumbing.json

Exit code 0: ran. 3: BLOCKED, the released weights are not available. --untrained runs the official code with
random weights in the released Tiny configuration; it checks plumbing and says nothing about the released model.
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import socket
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TINY_CONFIG = {
    "embed_dim": 192, "depth": 12, "num_heads": 3, "tubelet_size": 2, "mlp_ratio": 4.0, "output_layers": [2, 5, 8, 11],
    "group_by_source": {n: n for n in ("magnetic", "piezoresistive", "visuotactile")},
    "address_rope": {"mode": "axial_time_finger_xyz_qk_v1", "time_theta": 10000.0, "finger_theta": 10000.0,
                     "spatial_theta": 100.0, "spatial_coordinate_scale": 1.5707963267948966},
    "use_shared_projector": False}


def no_network(*args, **kwargs):
    raise RuntimeError("network use during offline inference")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--bundle", type=Path)
    group.add_argument("--untrained", action="store_true")
    parser.add_argument("--clips", type=int, default=20, help="XHand clips to encode")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    missing = [n for n in ("config.json", "encoder.pt") if args.bundle and not (args.bundle / n).is_file()]
    if missing:
        result = {"status": "BLOCKED", "official_model_inference": False, "missing": missing,
                  "reason": "released LingBot-Touch-Tiny weights are not available on this machine"}
        args.out.write_text(json.dumps(result, indent=1) + "\n")
        print(json.dumps(result, indent=1))
        return 3

    socket.socket.connect = socket.create_connection = no_network
    import numpy as np
    import torch
    torch.set_num_threads(args.threads)
    from e01 import scenarios
    from e01.robot import SimRobot
    from e01.tactile import Contact, ReplayTactileSource, TactileMonitor
    from e01.touch_encoder import EncoderWorker, LingBotTouch

    model = LingBotTouch(args.repo, args.bundle, TINY_CONFIG if args.untrained else None)
    result = {"status": "RAN", "evidence": model.evidence, "official_model_inference": not args.untrained,
              "cpu": platform.processor() or platform.machine(), "threads": args.threads, "torch": torch.__version__,
              "parameters": sum(p.numel() for p in model.encoder.parameters()), "config": model.encoder.config.to_dict()}
    if args.bundle:
        result["sha256"] = {n: hashlib.sha256((args.bundle / n).read_bytes()).hexdigest() for n in ("config.json", "encoder.pt")}

    # 1. Official recorded XHand samples (16 frames each).
    paths = sorted((args.repo / "sample_data/xhand").glob("*.pt"))[:args.clips]
    latencies, shapes, contacts = [], set(), 0
    for path in paths:
        sample = torch.load(path, map_location="cpu", weights_only=True)
        clip = sample["raw"][0].numpy()
        t0 = time.perf_counter()
        latent = model.encode(clip, sample["hand"])
        latencies.append((time.perf_counter() - t0) * 1000)
        shapes.add(latent.shape)
        assert np.isfinite(latent).all()
        clock = scenarios.time.monotonic
        source, monitor = ReplayTactileSource(clip, clock, rate_hz=1e9), TactileMonitor()
        contacts += any(monitor.update(source.read(), 0.0) is Contact.CONTACT for _ in range(16))
    repeat = np.array_equal(model.encode(clip, sample["hand"]), latent)
    result["recorded_samples"] = {
        "input_evidence": "official_recorded_sample", "clips": len(paths), "latent_shapes": sorted(map(list, shapes)),
        "latency_ms_first": round(latencies[0], 1), "latency_ms_median": round(statistics.median(latencies[1:]), 1),
        "latency_ms_max_after_first": round(max(latencies[1:]), 1), "bitwise_repeatable": repeat,
        "self_built_rule_reports_contact_in_clips": contacts, "note": "the samples carry no contact labels"}

    # 2. The same encoder fed by the simulated sensor while the control loop runs.
    runtime, robot, source = scenarios.build()
    runtime.sleep(0.5)
    worker = EncoderWorker(source, model, runtime.log)
    try:
        actions = [runtime.call("reach_until_contact", {}), runtime.call("retract")]
    finally:
        worker.close()
        runtime.close()
    result["closed_loop"] = {
        "input_evidence": "simulated_sensor", "statuses": [a["status"] for a in actions], "windows": len(worker.latency_ms),
        "latency_ms_median": round(statistics.median(worker.latency_ms), 1) if worker.latency_ms else None,
        "encoder_error": worker.error, "max_control_gap_ms": round(runtime.max_control_gap_s * 1000, 1),
        "used_by_safety": False}
    args.out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
