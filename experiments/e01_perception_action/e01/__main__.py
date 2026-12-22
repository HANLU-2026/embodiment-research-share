"""python -m e01 demo [scenario ...] | brain -- CMD ... | mcp"""
import argparse
import json
from pathlib import Path
import shlex
import sys
import time


def main():
    parser = argparse.ArgumentParser(prog="python -m e01")
    sub = parser.add_subparsers(dest="mode", required=True)
    demo = sub.add_parser("demo", help="run scenarios in real time")
    demo.add_argument("scenarios", nargs="*")
    demo.add_argument("--out", type=Path, default=Path("runs") / time.strftime("%Y%m%d-%H%M%S"))
    brain = sub.add_parser("brain", help="let an external program (JSON lines) drive the simulated robot")
    brain.add_argument("command", help='for example "python examples/external_brain.py"')
    brain.add_argument("--goal", default="")
    brain.add_argument("--decide-timeout", type=float, default=30.0)
    for p in (brain, sub.add_parser("mcp", help="serve the skills to an MCP agent host over stdio")):
        p.add_argument("--log", type=Path, default=Path("runs") / time.strftime("%Y%m%d-%H%M%S.jsonl"))
    args = parser.parse_args()

    from . import scenarios
    if args.mode == "demo":
        names = args.scenarios or list(scenarios.SCENARIOS)
        unknown = set(names) - set(scenarios.SCENARIOS)
        if unknown:
            parser.error(f"unknown scenarios {sorted(unknown)}; choose from {sorted(scenarios.SCENARIOS)}")
        args.out.mkdir(parents=True)
        results = []
        for name in names:
            result = scenarios.run(name, args.out / f"{name}.jsonl")
            results.append(result)
            failed = [k for k, v in result["checks"].items() if not v]
            print("PASS" if result["passed"] else "FAIL", name, failed or "")
        summary = {"evidence": "simulated sensor + simulated robot + self-built logic; no official model, no hardware",
                   "passed": sum(r["passed"] for r in results), "total": len(results), "results": results}
        (args.out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
        print(f"{summary['passed']}/{summary['total']} passed; logs in {args.out}")
        return 0 if summary["passed"] == summary["total"] else 1

    args.log.parent.mkdir(parents=True, exist_ok=True)
    runtime, _, _ = scenarios.build(args.log)
    try:
        if args.mode == "mcp":
            from .mcp_server import build
            build(runtime).run()
        else:
            from .cognition import SubprocessCognition, run_session
            cognition = SubprocessCognition(shlex.split(args.command))
            try:
                end, results = run_session(runtime, cognition, args.goal, args.decide_timeout)
            finally:
                cognition.close()
            print(json.dumps({"end": end, "results": results}, indent=1))
    finally:
        runtime.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
