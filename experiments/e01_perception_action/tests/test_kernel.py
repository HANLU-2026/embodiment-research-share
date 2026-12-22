"""Deterministic tests on a manual clock. Simulated input only."""
import json
import unittest

import numpy as np

from e01 import scenarios
from e01.robot import ARM_HIGH, DEFAULT_ARM, REACH_JOINT, SimRobot
from e01.runtime import ManualClock
from e01.tactile import SHAPE, Contact, TactileFrame, TactileMonitor


def frame(seq, force=0.0, raw=None):
    if raw is None:
        raw = np.zeros(SHAPE, np.float32)
        raw[1, :, 2] = force / 120
    return TactileFrame(seq, 0.0, raw, "test")


def build():
    return scenarios.build(clock=ManualClock())


class ScenarioTests(unittest.TestCase):
    def test_all_scenarios_on_manual_clock(self):
        for name in scenarios.SCENARIOS:
            with self.subTest(name):
                result = scenarios.run(name, clock=ManualClock())
                self.assertTrue(result["passed"], result["checks"])


class MonitorTests(unittest.TestCase):
    def test_thresholds_and_hysteresis(self):
        m = TactileMonitor()
        self.assertIs(m.update(None, 0), Contact.NO_DATA)
        states = [m.update(frame(i, f), i * 0.02) for i, f in enumerate([19, 21, 15, 9, 15, 401, 100])]
        N, C, X = Contact.NO_CONTACT, Contact.CONTACT, Contact.EXCESS
        self.assertEqual(states, [N, C, C, N, N, X, C])

    def test_signal_lost_when_sequence_stops_even_if_frames_keep_arriving(self):
        m = TactileMonitor()
        m.update(frame(1), 0.0)
        self.assertIs(m.update(frame(1), 0.09), Contact.NO_CONTACT)
        self.assertIs(m.update(frame(1), 0.11), Contact.LOST)
        self.assertIs(m.update(frame(2), 0.12), Contact.NO_CONTACT)

    def test_bad_frames(self):
        inf = np.zeros(SHAPE, np.float32)
        inf[0, 0, 0] = np.inf
        for raw in (inf, np.zeros((5, 96, 3), np.float32), np.full(SHAPE, -300, np.float32), "text"):
            self.assertIs(TactileMonitor().update(frame(1, raw=raw), 0), Contact.ANOMALY)


class KernelTests(unittest.TestCase):
    def good(self, **change):
        return {"arm_q": DEFAULT_ARM.tolist(), "base_cmd": [0, 0, 0, 0, 0, 0, 0.74]} | change

    def test_unsafe_setpoints_end_the_action_and_never_reach_the_robot(self):
        high = DEFAULT_ARM.copy()
        high[3] = ARM_HIGH[3] + 0.01
        for reason, change in {
            "wrong_shape": {"arm_q": [0.0] * 13}, "nonfinite_command": {"arm_q": [float("nan")] * 14},
            "joint_limit": {"arm_q": high.tolist()}, "base_limit": {"base_cmd": [0, 0, 0, 0, 0, 0, 0.1]},
            "malformed_command": {"arm_q": ["x"] * 14},
        }.items():
            with self.subTest(reason):
                rt, robot, _ = build()
                self.assertIsNone(rt.kernel.begin("x", "forbid", 5))
                rt._skills_by_id["x"] = scenarios.Skill()
                self.assertEqual(rt.kernel.submit("x", self.good(**change)), (False, reason))
                rt.sleep(0.1)
                self.assertEqual(rt.results["x"]["status"], "rejected")
                np.testing.assert_allclose(robot.q, DEFAULT_ARM, atol=1e-6)

    def test_setpoint_without_lease_is_ignored(self):
        rt, robot, _ = build()
        self.assertEqual(rt.kernel.submit("ghost", self.good(base_cmd=[1, 0, 0, 0, 0, 0, 0.74])), (False, "no_lease"))
        rt.sleep(0.2)
        self.assertEqual(robot.pose, [0, 0, 0])

    def test_arm_jump_is_rate_limited(self):
        rt, robot, _ = build()
        robot.obstacle_q = None
        rt.kernel.begin("x", "forbid", 5)
        rt._skills_by_id["x"] = scenarios.Skill()
        target = DEFAULT_ARM.copy()
        target[REACH_JOINT] -= 1.0
        previous = rt.kernel.arm_out[REACH_JOINT]
        for _ in range(30):
            rt.kernel.submit("x", self.good(arm_q=target.tolist()))
            rt.sleep(0.01)
            now = rt.kernel.arm_out[REACH_JOINT]
            self.assertLessEqual(previous - now, 0.5 * 0.01 + 1e-9)
            previous = now
        self.assertLess(previous, DEFAULT_ARM[REACH_JOINT] - 0.1)

    def test_stale_setpoint_stops(self):
        rt, robot, _ = build()
        rt.kernel.begin("x", "forbid", 5)
        rt._skills_by_id["x"] = scenarios.Skill()
        rt.kernel.submit("x", self.good(base_cmd=[0.3, 0, 0, 0, 0, 0, 0.74]))
        rt.sleep(0.3)
        self.assertEqual(rt.results["x"]["reason"], "skill_unresponsive")
        self.assertLess(robot.pose[0], 0.3 * 0.25)

    def test_overheat_and_control_fault_latch_but_keep_publishing(self):
        rt, robot, _ = build()
        robot.temperature = 111
        rt.sleep(0.02)
        self.assertEqual(rt.kernel.reason, "motor_overheat")
        rt, robot, _ = build()
        rt.monitor.update = lambda *a: 1 / 0
        rt.sleep(0.02)
        writes = robot.writes
        rt.sleep(0.1)
        self.assertEqual((rt.kernel.reason, robot.writes - writes), ("control_fault", 10))

    def test_skill_exception_ends_action(self):
        rt, robot, _ = build()

        class Broken(scenarios.Skill):
            def step(self, *args):
                raise RuntimeError("boom")
        rt.skills = {"broken": Broken}
        result = rt.call("broken")
        self.assertEqual(result["status"], "failed")
        self.assertIn("boom", result["reason"])

    def test_retract_stops_if_force_rises(self):
        rt, robot, _ = build()
        rt.call("reach_until_contact", {})
        rt.invoke("retract")
        robot.obstacle_q += 0.02
        rt.sleep(0.1)
        self.assertEqual(rt.kernel.reason, "force_rising_on_release")


class OfficialSemanticsTests(unittest.TestCase):
    def test_silence_moves_the_arm_so_the_kernel_must_keep_publishing(self):
        """Simulates the documented 1 s timeout of the official controller: silence is not a hold."""
        clock = ManualClock()
        robot = SimRobot(clock, None)
        target = DEFAULT_ARM.copy()
        target[REACH_JOINT] = 0.0
        for _ in range(300):
            robot.write({"arm_q": target.tolist(), "arm_tau": [0] * 14, "base_cmd": [0, 0, 0, 0, 0, 0, 0.74]})
            clock.t += 0.01
            robot.step(0.01)
        self.assertAlmostEqual(robot.q[REACH_JOINT], 0.0, 3)
        for _ in range(400):
            clock.t += 0.01
            robot.step(0.01)
        self.assertAlmostEqual(robot.q[REACH_JOINT], DEFAULT_ARM[REACH_JOINT], 2)

    def test_kernel_holds_long_after_the_action_ended(self):
        rt, robot, _ = build()
        rt.call("reach_until_contact", {})
        held = robot.q.copy()
        rt.sleep(5)
        self.assertFalse(robot.returning_to_default)
        np.testing.assert_allclose(robot.q, held, atol=0.01)


class LogTests(unittest.TestCase):
    def test_log_is_complete_and_labelled(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = f"{folder}/run.jsonl"
            result = scenarios.run("tactile_nan", path, ManualClock())
            with open(path) as stream:
                records = [json.loads(line) for line in stream]
        self.assertEqual([r["seq"] for r in records], list(range(result["events"])))
        self.assertEqual((records[0]["event"], records[-1]["event"]), ("run_started", "run_finished"))
        self.assertEqual({r["evidence"] for r in records}, {"self_built_logic", "simulated_sensor", "simulated_robot"})
        requested = {r["data"]["action_id"] for r in records if r["event"] == "action_requested"}
        ended = {r["data"]["action_id"] for r in records if r["event"] in ("action_finished", "action_rejected")}
        self.assertEqual(requested, ended)


if __name__ == "__main__":
    unittest.main()
