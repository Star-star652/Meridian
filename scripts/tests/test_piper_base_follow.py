"""Offline tests. A virtual clock drives both the phone and synthetic feedback."""
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


SCRIPT = Path(__file__).resolve().parents[1] / "piper_base_follow.py"
spec = spec_from_file_location("piper_base_follow", SCRIPT)
follow = module_from_spec(spec)
spec.loader.exec_module(follow)
manual_spec = spec_from_file_location("piper_manual_demo", SCRIPT.with_name("piper_manual_demo.py"))
manual_demo = module_from_spec(manual_spec)
manual_spec.loader.exec_module(manual_demo)
KEY = b"a" * 16
POSE = (-500, 100, -100, 52000, 1000, -63000)


class Clock:
    ms = 100_000

    def monotonic_ns(self):
        return self.ms * 1_000_000

    def monotonic(self):
        return self.ms / 1000

    def time(self):
        return self.monotonic() + 1_800_000_000


def receive(queue):
    if not queue:
        raise BlockingIOError
    return queue.popleft()


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enterContext(patch.object(follow, "time", self.clock))
        self.enterContext(patch.object(follow, "packet", receive))
        self.enterContext(patch.object(follow, "select", SimpleNamespace(select=lambda *_: ([], [], []))))
        self.intent = follow.Intent()
        self.queue = deque()

    def sample(self, side, age=0, key=KEY):
        self.clock.ms += 250
        self.queue.append((key, self.clock.monotonic_ns() - age, side))
        return self.intent.latest(self.queue)

    def test_fresh_pair_hold_discard_and_session_boundary(self):
        self.assertIsNone(self.sample(1))
        self.assertEqual(self.sample(1), 1)
        self.assertIsNone(self.sample(follow.HOLD))
        self.assertIsNone(self.sample(1))
        self.intent.discard()
        self.assertIsNone(self.sample(1))
        self.assertEqual(self.sample(1), 1)
        self.assertIsNone(self.sample(1, key=b"b" * 16))
        self.assertTrue(self.intent.closed)

    def test_fast_pair_requires_new_matching_evidence_and_tolerates_jitter(self):
        def add(ms, *sides):
            self.clock.ms += ms
            now = self.clock.monotonic_ns()
            for offset, side in enumerate(reversed(sides)):
                self.queue.appendleft((KEY, now - offset, side))
            return self.intent.latest(self.queue)

        self.assertIsNone(add(100, 1))
        self.assertIsNone(add(99, 1))
        self.assertEqual(add(1, 1), 1)
        self.assertIsNone(add(100, -1, 1))  # Coalesced reversal breaks the pair.
        self.assertEqual(add(100, 1), 1)
        self.assertIsNone(add(100, follow.HOLD))
        self.assertIsNone(add(100, -1))
        self.assertIsNone(add(551, -1))
        self.assertEqual(add(101, -1), -1)

    def test_wait_skips_in_flight_frame_and_never_uses_a_changed_session(self):
        self.sample(0)
        def readable(*args):
            self.clock.ms += 250
            age = next(ages)
            self.queue.append((KEY, self.clock.monotonic_ns() - age, 1))
            return ([self.queue], [], [])
        ages = iter([300_000_000, 30_000_000])
        with patch.object(follow.select, "select", readable):
            self.assertTrue(self.intent.wait_fresh(self.queue, 4))
        self.queue.append((b"b"*16, self.clock.monotonic_ns(), 1))
        with patch.object(follow.select, "select", return_value=([self.queue], [], [])):
            self.assertFalse(self.intent.wait_fresh(self.queue, 4))

    def test_keepalives_cannot_pass_entry_check_but_centre_can(self):
        def readable(*args):
            self.clock.ms += 250
            self.queue.append((KEY, self.clock.monotonic_ns(), side))
            return ([self.queue], [], [])
        with patch.object(follow.select, "select", readable):
            side = follow.HOLD
            self.assertFalse(self.intent.wait_fresh(self.queue, 1))
            side = 0
            self.assertTrue(self.intent.wait_fresh(self.queue, 1))

    def test_stale_future_duplicate_and_queued_frames_cannot_confirm(self):
        self.clock.ms += 2000
        stamp = self.clock.monotonic_ns()
        self.queue.extend((KEY, stamp - age, -1) for age in (400_000_000, 0))
        self.assertIsNone(self.intent.latest(self.queue))
        self.assertIsNone(self.sample(-1, age=250_000_000))  # duplicate
        self.assertIsNone(self.sample(-1, age=-1))
        self.assertIsNone(self.sample(-1, age=follow.AGE_NS + 1))
        self.assertIsNone(self.sample(-1))  # previous confirmation expired
        self.assertIsNone(self.sample(follow.CLOSED))
        self.assertTrue(self.intent.closed)

    def test_only_j1_changes_and_crossing_requires_centre(self):
        centre = (0, *POSE[1:])
        for sign in (-1, 1):
            current = centre
            for endpoint in (15000, 30000, 45000):
                step = follow.target_for(centre, current, 1, sign)
                self.assertEqual(step[1:], centre[1:])
                self.assertLessEqual(abs(step[0]-current[0]), 15000)
                self.assertEqual(step[0], sign*endpoint)
                current = step
            self.assertEqual(current[0], sign*45000)
            self.assertIsNone(follow.target_for(centre, current, 1, sign))
            for endpoint in (30000, 15000, 0):
                current = follow.target_for(centre, current, -1, sign)
                self.assertEqual(current[0], sign*endpoint)
            self.assertEqual(current, centre)
        with self.assertRaises(RuntimeError):
            follow.target_for(POSE, POSE, follow.HOLD, 1)

    def test_start_and_end_boundaries(self):
        anchor = (282, 0, 0, 89783, 1025, -58091)
        self.assertTrue(follow.held_pose(anchor))
        self.assertIsNone(follow.target_for(anchor, anchor, 0, -1))
        self.assertEqual(follow.target_for(anchor, anchor, 1, -1), (-14718, *anchor[1:]))
        for sign in (-1, 1):
            edge = (sign*45000, *anchor[1:])
            self.assertTrue(follow.held_pose(edge))
            self.assertIsNone(follow.target_for(edge, edge, sign, 1))
            self.assertEqual(follow.target_for(edge, edge, 0, 1)[0], sign*30000)
            self.assertFalse(follow.held_pose((sign*45301, *anchor[1:])))

    def test_old_capture_and_queued_hold_cannot_dispatch(self):
        self.assertIsNone(self.sample(1))
        self.assertIsNone(self.sample(1, age=301_000_000))
        self.assertIsNone(self.sample(1))
        self.clock.ms += 250
        stamp = self.clock.monotonic_ns()
        self.queue.extend([(KEY, stamp-1, 1), (KEY, stamp, follow.HOLD)])
        self.assertIsNone(self.intent.latest(self.queue))
        self.assertIsNone(self.sample(1))

    def test_operator_launch_waits_for_new_matching_pair_after_switch(self):
        samples = iter([(1, 0), (0, 0), (0, 400_000_000), (0, 0), (follow.HOLD, 0),
                        (0, 0), (0, 0)])

        def ready(*args):
            side, age = next(samples)
            self.clock.ms += 250
            self.queue.append((KEY, self.clock.monotonic_ns() - age, side))
            return ([self.queue], [], [])

        with patch.object(follow.select, "select", ready):
            self.assertTrue(self.intent.wait_direction(self.queue, 45))
        self.assertEqual(list(samples), [])

    def test_foreground_start_accepts_both_sides_without_center(self):
        for side in (-1, 1):
            self.intent = follow.Intent()
            def ready(*args):
                self.clock.ms += 250
                self.queue.append((KEY, self.clock.monotonic_ns(), side))
                return [self.queue], [], []
            with patch.object(follow.select, 'select', side_effect=ready) as poll:
                self.assertTrue(self.intent.wait_direction(self.queue, 45))
                self.assertEqual(poll.call_count, 2)

    def prepare(self, *, held=False, fault=None, dip=0, maximum=70, held_pose=None, init_only=False,
                from_standby=False, lift_path=None, resume=False, offset=0, manual_demo=False):
        # Actual disabled pose from the board, with virtual CAN/SDK only.
        start = ((2844, -2297, 2115, 56122, 4967, -49056) if lift_path else
                 (3324, -1928, 2003, 53784, 1084, -58003))
        home = (start[0], 20000, -20000, *start[3:])
        arm = self.arm = Mock(spec_set=["EnableArm", "GetArmEnableStatus", "ModeCtrl",
                                        "ArmParamEnquiryAndConfig", "GetGripperTeachingPendantParamFeedback",
                                        "GetArmGripperMsgs", "GripperCtrl",
                                        "JointCtrl", "EmergencyStop"])
        arm.GetArmEnableStatus.side_effect = lambda: [held or arm.EnableArm.called] * 6
        arm.GetGripperTeachingPendantParamFeedback.side_effect = lambda: SimpleNamespace(
            time_stamp=self.clock.time() - int(fault=="old range"),
            arm_gripper_teaching_param_feedback=SimpleNamespace(max_range_config=maximum))

        def gripper():
            last = arm.GripperCtrl.call_args.args if arm.GripperCtrl.called else None
            enabled = bool(last and last[2]) if last else fault=="open enabled"
            enabled |= fault=="disable failed" and last is not None
            width = maximum*1000 + offset
            if (init_only and fault not in ("already open","open enabled") and not last
                    or fault in ("closed", "stuck")):
                width = -2300
            if fault=="open enabled":
                width -= 100
            if fault=="drift" and last and not last[2]:
                width -= 3000
            return SimpleNamespace(time_stamp=self.clock.time() - int(fault=="stale gripper"),
                gripper_state=SimpleNamespace(grippers_angle=width,
                                              status_code=65 if fault=="gripper error" else 64*enabled))
        arm.GetArmGripperMsgs.side_effect = gripper

        def count():
            return (41 + arm.EnableArm.call_count + arm.ModeCtrl.call_count + 3*arm.JointCtrl.call_count
                    + arm.ArmParamEnquiryAndConfig.call_count + arm.GripperCtrl.call_count)

        def samples(bus):
            self.assertIsNone(bus)
            after_command = 0
            for _ in range(1600):
                self.clock.ms += 10
                mode = int(held or arm.ModeCtrl.called)
                flags = (64,)*6 if held or arm.EnableArm.called else (0,)*6
                if fault == "partial":
                    flags = (64,) + (0,)*5
                status = bytes((mode, int(fault == "estop"), mode, 0, 0, 0, 0, 0))
                pose = (held_pose or home) if held else (home if arm.JointCtrl.called else start)
                if arm.JointCtrl.called:
                    pose = arm.JointCtrl.call_args.args
                    after_command += 1
                    if lift_path:
                        self.lift_ms = after_command * 10
                        j2, j3 = lift_path(self.lift_ms)
                        pose = (start[0], j2, j3, *start[3:])
                        status = status[:4] + bytes([int(pose != home)]) + status[5:]
                    if after_command <= 4 and dip:
                        pose = (start[0], start[1]-dip, *start[2:])
                if fault == "tilted":
                    pose = start
                yield pose, status, flags
            self.fail("preparation never finished")

        demo = SimpleNamespace(samples=samples, TX=SimpleNamespace(read_text=count),
                               delta=lambda a,b: max(abs(i-j) for i,j in zip(a,b)))
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            count, pose, opening = follow.prepare_hold(arm, None, demo, 41, init_only=init_only,
                                                        allow_standby=(not init_only and not resume) or from_standby,
                                                        resume=resume, manual_demo=manual_demo)
            self.assertEqual(opening, maximum*1000)
            return count, pose

    def test_lift_continues_through_old_cutoff_before_opening_gripper(self):
        # Interpolate to the reported 4.35 s sample. Continued motion after
        # that point is synthetic, not a recording of a completed lift.
        def path(ms):
            if ms < 6800:
                self.arm.GripperCtrl.assert_not_called()
            return min(20000, -2297 + round(ms*14697/4350)), max(-20000, 2115 - round(ms*14368/4350))

        for init in (False, True):
            log = deque()
            with patch.object(follow, "_trace", log):
                _, pose = self.prepare(init_only=init, from_standby=init, lift_path=path)
            self.assertIn(9919, [row[2] for row in log if row[1] == "hold_budget_ms"])
            self.assertTrue(any(row[1] == "lift_sample" and row[2] > 4350 for row in log))
            self.assertTrue(any(row[1] == "lift_settled" and row[2] >= 7400 for row in log))
            self.assertEqual(pose, (2844, 20000, -20000, 56122, 4967, -49056))
            self.arm.JointCtrl.assert_called_once_with(*pose)
            self.arm.ModeCtrl.assert_called_once_with(1, 1, 2, 0)
            self.arm.EmergencyStop.assert_not_called()
            self.assertEqual(self.arm.GripperCtrl.call_count, 2 if init else 0)

    def test_lift_one_stationary_joint_cannot_borrow_progress_from_other(self):
        def stalled(ms):
            return min(20000, -2297+round(ms*3.3)), max(-12253, 2115-round(ms*3.3))
        with self.assertRaisesRegex(RuntimeError, "J3"):
            self.prepare(init_only=True, from_standby=True, lift_path=stalled)
        self.assertLess(self.lift_ms, 5500)
        self.arm.EmergencyStop.assert_called_once_with(1)
        self.arm.GripperCtrl.assert_not_called()

    def test_lift_slow_progress_still_has_absolute_deadline(self):
        with self.assertRaisesRegex(RuntimeError, "arrival timeout"):
            self.prepare(init_only=True, from_standby=True, lift_path=lambda ms: (ms-2297, 2115-ms))
        self.assertGreaterEqual(self.lift_ms, 9919)
        self.assertLessEqual(self.lift_ms, 10000)
        self.arm.EmergencyStop.assert_called_once_with(1)
        self.arm.GripperCtrl.assert_not_called()

    def test_resume_queries_only_in_existing_hold(self):
        pose = (-30048, 19987, -20000, 56173, 4093, -49087)
        self.assertEqual(self.prepare(held=True, held_pose=pose, resume=True,
                                      maximum=100, offset=1100), (42, pose))
        commands = [c for c in self.arm.method_calls if not c[0].startswith("Get")]
        self.assertEqual(commands, [call.ArmParamEnquiryAndConfig(param_enquiry=4)])
        for opts in (dict(held=False), dict(held_pose=POSE), dict(offset=1101),
                     dict(offset=-103001), dict(maximum=70, offset=1100), dict(fault="partial"),
                     dict(fault="estop"), dict(fault="open enabled"), dict(fault="stale gripper"),
                     dict(fault="gripper error"), dict(fault="closed", manual_demo=True)):
            with self.subTest(opts=opts), self.assertRaises(RuntimeError):
                self.prepare(resume=True, **dict({"held": True, "maximum": 100}, **opts))
            for name in ("ModeCtrl","JointCtrl","GripperCtrl","EnableArm","EmergencyStop"):
                getattr(self.arm, name).assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "行程"):
            self.prepare(held=True, init_only=True, maximum=100, offset=1100, fault="already open")
        self.arm.GripperCtrl.assert_not_called()

    def test_init_only_from_enabled_zero_preserves_heading_and_wrist(self):
        start = (-1456, 0, 0, 57733, 424, -67031)
        goal = (-1456, 20000, -20000, 57733, 424, -67031)
        self.assertEqual(self.prepare(held=True, held_pose=start, init_only=True), (48, goal))
        changes = [c[0] for c in self.arm.method_calls if not c[0].startswith("Get")]
        self.assertEqual(changes, ["ArmParamEnquiryAndConfig", "ModeCtrl", "JointCtrl", "GripperCtrl", "GripperCtrl"])
        self.arm.ModeCtrl.assert_called_once_with(1, 1, 2, 0)
        self.arm.JointCtrl.assert_called_once_with(*goal)
        self.assertEqual(self.arm.GripperCtrl.call_args_list, [call(70000,500,1,0),call(70000,0,0,0)])

    def test_init_only_from_old_lift_advances_to_new_absolute_pose(self):
        goal = (36124, 20000, -20000, *POSE[3:])
        for previous in (2000, 4000, 10000, 15000):
            with self.subTest(previous=previous):
                start = (36124, previous - 42, -previous - 1, *POSE[3:])
                _, actual = self.prepare(held=True, held_pose=start, init_only=True, fault="already open")
                self.assertEqual(actual, goal)
                self.arm.EnableArm.assert_not_called()
                self.arm.JointCtrl.assert_called_once_with(*goal)
                self.arm.GripperCtrl.assert_not_called()

    def test_init_only_never_stacks_lift_or_cycles_gripper(self):
        goal = (36124, 19958, -20001, *POSE[3:])
        for ready in (False, True):
            with self.subTest(already_open=ready):
                _, actual = self.prepare(held=True, held_pose=goal, init_only=True,
                                         fault="already open" if ready else None)
                self.assertEqual(actual, goal)
                self.arm.EnableArm.assert_not_called()
                self.arm.ModeCtrl.assert_not_called()
                self.arm.JointCtrl.assert_not_called()
                self.assertEqual(self.arm.GripperCtrl.call_count, 2*int(not ready))
                self.arm.EmergencyStop.assert_not_called()

    def test_init_only_rejects_other_start_states(self):
        for held, fault in [(False, None), (True, "partial"), (True, "estop"),
                            (True, "tilted"), (True, "old range"), (True, "gripper error")]:
            with self.subTest(held=held, fault=fault):
                with self.assertRaises(RuntimeError):
                    self.prepare(held=held, fault=fault, init_only=True)
                self.arm.EnableArm.assert_not_called()
                self.arm.ModeCtrl.assert_not_called()
                self.arm.JointCtrl.assert_not_called()
                self.arm.GripperCtrl.assert_not_called()
                self.arm.EmergencyStop.assert_not_called()

    def test_init_only_cannot_be_combined_with_follow(self):
        with (patch("sys.argv", [str(SCRIPT), "--init-only", "--follow", "negative"]),
              patch("socket.socket") as constructor, redirect_stderr(StringIO()),
              self.assertRaises(SystemExit) as outcome):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual(outcome.exception.code, 2)
        constructor.assert_not_called()

    def test_prepare_once_at_current_heading_without_demo_turn(self):
        expected, pose = self.prepare(dip=1000)
        self.assertEqual((expected, pose), (47, (3324, 20000, -20000, 53784, 1084, -58003)))
        self.arm.ArmParamEnquiryAndConfig.assert_called_once_with(param_enquiry=4)
        self.arm.EnableArm.assert_called_once_with(7)
        self.arm.ModeCtrl.assert_called_once_with(1, 1, 2, 0)
        self.arm.JointCtrl.assert_called_once_with(*pose)
        self.arm.GripperCtrl.assert_not_called()
        changes = [call[0] for call in self.arm.method_calls if not call[0].startswith("Get")]
        self.assertEqual(changes, ["ArmParamEnquiryAndConfig", "EnableArm", "ModeCtrl",
                                   "JointCtrl"])
        self.arm.EmergencyStop.assert_not_called()

    def test_gripper_uses_controller_travel_and_never_closes_first(self):
        self.prepare(maximum=100, init_only=True, from_standby=True)
        self.arm.EnableArm.assert_called_once_with(7)
        self.assertEqual(self.arm.GripperCtrl.call_args_list,
                         [call(100_000, 500, 1, 0), call(100_000, 0, 0, 0)])
        self.prepare(held=True, init_only=True, fault="already open")
        self.arm.GripperCtrl.assert_not_called()

    def test_existing_open_enabled_only_disables_at_measured_width(self):
        start = (-29914, 4005, -4032, 57736, 424, -67031)
        self.prepare(held=True, init_only=True, maximum=100, held_pose=start, fault="open enabled")
        self.arm.GripperCtrl.assert_called_once_with(99900, 0, 0, 0)
        self.arm.JointCtrl.assert_called_once_with(-29914, 20000, -20000, *start[3:])
        self.arm.EnableArm.assert_not_called()

    def test_disabled_gripper_can_resume_at_any_valid_width_without_actuation(self):
        for maximum in (70, 100):
            for width in (-2300, 0, 35000, maximum*1000-1001):
                with self.subTest(maximum=maximum, width=width):
                    self.prepare(held=True, resume=True, maximum=maximum, offset=width-maximum*1000)
                    self.assertEqual([c for c in self.arm.method_calls if not c[0].startswith("Get")],
                                     [call.ArmParamEnquiryAndConfig(param_enquiry=4)])
        for held in (True, False):
            self.prepare(held=held, fault="closed")
            self.arm.GripperCtrl.assert_not_called()

    def test_no_follow_when_gripper_energised(self):
        for held in (True, False):
            with self.subTest(held=held):
                with self.assertRaisesRegex(RuntimeError, "夹爪仍使能"):
                    self.prepare(held=held, fault="open enabled")
                self.arm.GripperCtrl.assert_not_called()
                self.arm.EnableArm.assert_not_called()
                self.arm.JointCtrl.assert_not_called()

    def test_no_gripper_retries_on_failed_release_or_drift(self):
        for fault in ("disable failed","drift"):
            with self.subTest(fault=fault):
                with self.assertRaisesRegex(RuntimeError, "失能"):
                    self.prepare(held=True, init_only=True, fault=fault)
                self.assertEqual(self.arm.GripperCtrl.call_args_list,
                                 [call(70000,500,1,0), call(70000,0,0,0)])

    def test_invalid_gripper_feedback_prevents_motion(self):
        for fault in ("old range", "stale gripper", "gripper error", "invalid range"):
            with self.subTest(fault=fault), self.assertRaisesRegex(RuntimeError, "夹爪"):
                self.prepare(fault=fault, maximum=0 if fault=="invalid range" else 70)
            self.arm.EnableArm.assert_not_called()
            self.arm.JointCtrl.assert_not_called()
            self.arm.GripperCtrl.assert_not_called()
            self.arm.EmergencyStop.assert_not_called()

    def test_stuck_gripper_does_not_start_following_or_retry(self):
        with self.assertRaisesRegex(RuntimeError, "夹爪未到位"):
            self.prepare(fault="stuck",held=True,init_only=True)
        self.arm.GripperCtrl.assert_called_once()
        self.arm.EmergencyStop.assert_called_once_with(1)

    def test_prepare_skips_enabled_hold_and_rejects_unsafe_start(self):
        for pose in (POSE, (45000, 2000, -2000, *POSE[3:]), (45000, 4000, -4000, *POSE[3:]),
                     (45000, 10000, -10000, *POSE[3:]), (45000, 15000, -15000, *POSE[3:]),
                     (45000, 20000, -20000, *POSE[3:])):
            self.assertEqual(self.prepare(held=True, held_pose=pose), (42, pose))
            self.arm.ArmParamEnquiryAndConfig.assert_called_once_with(param_enquiry=4)
            self.arm.GripperCtrl.assert_not_called()
            self.arm.EnableArm.assert_not_called()
            self.arm.ModeCtrl.assert_not_called()
            self.arm.JointCtrl.assert_not_called()
        for fault in ("partial", "estop", "tilted"):
            with self.subTest(fault=fault):
                with self.assertRaises(RuntimeError):
                    self.prepare(held=fault=="tilted", fault=fault)
                self.arm.EnableArm.assert_not_called()
                self.arm.ModeCtrl.assert_not_called()
                self.arm.JointCtrl.assert_not_called()
                self.arm.EmergencyStop.assert_not_called()

    def test_prepare_stops_once_on_shoulder_excursion(self):
        with self.assertRaisesRegex(RuntimeError, "shoulder/elbow excursion"):
            self.prepare(dip=1051)
        self.arm.EmergencyStop.assert_called_once_with(1)
        self.assertEqual(self.arm.EnableArm.call_count, 1)
        self.assertEqual(self.arm.JointCtrl.call_count, 1)
        self.arm.GripperCtrl.assert_not_called()

    def test_operator_launch_does_not_cross_session_or_ignore_cancel(self):
        with patch.object(follow.select, "select", return_value=([follow.sys.stdin], [], [])):
            self.assertFalse(self.intent.wait_direction(self.queue, 45))
        with self.assertRaisesRegex(RuntimeError, "未收到"):
            self.intent.wait_direction(self.queue, 45)
        for key, side in [(KEY, follow.CLOSED), (b"B"*16, 0)]:
            self.intent = follow.Intent()
            self.sample(0)
            self.queue.append((key, self.clock.monotonic_ns(), side))
            with patch.object(follow.select, "select", return_value=([self.queue], [], [])):
                with self.assertRaisesRegex(RuntimeError, "关闭或更换"):
                    self.intent.wait_direction(self.queue, 45)

    def test_j1_stationary_window_with_brief_speed_pulses(self):
        base = follow.BaseStillness()
        # 100 Hz drive reports, no change in either position readout.
        pulses = {2: 10, 17: -16, 25: -1, 26: -11}
        for i in range(38):
            base.observe(i / 100, pulses.get(i, 0), 57, 3230)
            if i < 36:
                self.assertFalse(base.quiet())
        self.assertTrue(base.quiet())
        base.observe(.38, 0, 56, 3230)
        self.assertFalse(base.quiet(), "one motor tick requires another full dwell")

    def test_j1_drift_oscillation_and_sustained_speed_are_not_stationary(self):
        for fault in ("drift", "oscillation", "travel", "slow", "missing"):
            with self.subTest(fault=fault):
                base = follow.BaseStillness()
                for i in range(42):
                    if fault == "missing" and 11 <= i <= 20:
                        continue
                    speed = {"drift": 0, "oscillation": 25 if i % 2 else -25,
                             "travel": 60 if i == 25 else -60 if i == 26 else 0,
                             "slow": 1, "missing": int(i == 28)}[fault]
                    base.observe(i / 100, speed, 57, 3230 + int(fault == "drift" and i >= 21))
                self.assertFalse(base.quiet())

    def test_arrived_does_not_imply_dispatch_ready(self):
        base = follow.BaseStillness()
        for i in range(42):
            base.observe(i/100, 0 if i%2 else 17, 310 + i%2, 17850)
        self.assertTrue(base.at_position())
        self.assertFalse(base.quiet())
        for i in range(42, 82):
            base.observe(i/100, 0, 311, 17850)
        self.assertTrue(base.quiet())
        base.observe(.82, 0, 313, 17850)
        self.assertFalse(base.at_position())
        base.observe(.83, 0, 313, 17851)
        self.assertFalse(base.at_position())

    def test_zero_speed_feedback_gap_restarts_dwell(self):
        base = follow.BaseStillness()
        for t in (0, .01, .37, .38):
            base.observe(t, 0, 311, 17850)
        self.assertFalse(base.at_position())
        self.assertFalse(base.quiet())

    def test_resident_hold_near_zero_requires_fixed_joint_and_bounded_pulses(self):
        for fault in ("none", "gap", "travel", "creep", "two ticks", "drift", "end speed",
                      "chatter", "same direction"):
            with self.subTest(fault=fault):
                base = follow.BaseStillness()
                for i in range(71):
                    if fault == "gap" and 30 <= i <= 33:
                        continue
                    speed = (-26, 1, 21, -15, 2, 29, -2, -39, 27, -6, 0, 0, 0, 0)[i % 14]
                    if fault == "travel" and 39 <= i <= 43:
                        speed = 32
                    if fault == "creep":
                        speed = 1
                    if fault == "same direction":
                        speed = abs(speed)
                    ticks = 0 if i % 14 in (1, 2, 4, 5) else -1
                    if fault == "chatter":
                        ticks = -(i % 2)
                    if fault == "two ticks" and i == 35:
                        ticks = -2
                    if i == 70:
                        speed = int(fault == "end speed")
                    joint = -83 + int(fault == "drift" and i > 40)
                    base.observe(i/100, speed, ticks, joint)
                self.assertFalse(base.quiet())
                self.assertEqual(base.confirmed_hold(), fault == "none")

    def test_held_joints_speed_pulse_requires_unchanged_pose_and_encoder(self):
        fixed = follow.HeldJoints()
        raw = (0, 348, -356, 979, 65, -856)
        for i in range(65):
            stable = fixed.observe(i/100, POSE, raw, (0,)*6)
        self.assertTrue(stable)
        self.assertTrue(fixed.observe(.65, POSE, raw, (0, 0, -20, 0, 0, 0)))
        self.assertFalse(fixed.observe(.66, POSE, (*raw[:2], -355, *raw[3:]), (0,)*6))
        self.assertFalse(fixed.observe(.67, (*POSE[:5], -63001), raw, (0,)*6))

    def test_fixed_hold_j5_adjacent_ticks_and_small_readback_changes(self):
        fixed = follow.HeldJoints()
        for i in range(100):
            raw = (0, 348, -356, 979, 65 + i % 2, -856)
            pose = (*POSE[:4], 4117 + (i % 2) * 120, POSE[5])
            stable = fixed.observe(i/100, pose, raw, (0,)*6)
        self.assertTrue(stable)
        self.assertFalse(fixed.observe(1., (*POSE[:4], 4268, POSE[5]), raw, (0,)*6))
        self.assertFalse(follow.same_wrist((pose[3:], raw[3:]), pose, (*raw[:4], 68, raw[5])))

    def test_camera_alignment_is_one_shot_and_never_survives_stale_or_changed_input(self):
        for action in ("zero", "expired", "old", "close", "hold", "reverse", "pause", "new"):
            with self.subTest(action=action):
                rx = follow.Receiver((0, 70000, *POSE))
                rx.notify = Mock()
                rx.ready = rx.active = True
                intent = follow.Intent()
                self.clock.ms += 350
                stamp = self.clock.monotonic_ns() - (290_000_000 if action == "old" else 0)
                intent.last, intent.side = stamp, -1
                self.assertIsNone(rx.align_camera(intent, -1, self.clock.monotonic(), False, True))
                self.clock.ms += 45 if action == "expired" else 20
                if action in ("close", "hold", "reverse", "new"):
                    value = dict(close=follow.CLOSED, hold=follow.HOLD, reverse=1, new=-1)[action]
                    self.queue.append((b'b'*16 if action == "new" else KEY, self.clock.monotonic_ns(), value))
                    intent.key = KEY
                intent, side = rx.read_camera(intent, self.queue)
                result = rx.align_camera(intent, side, self.clock.monotonic(), True, action != "pause")
                self.assertEqual(result, -1 if action == "zero" else None)
                self.assertIsNone(rx.align_camera(intent, None, self.clock.monotonic(), True, True))

    def simulate(self, events, *, fault=None, center_start=False, start=POSE, resident_ms=None, manual=None):
        # No SDK import, CAN socket, or fallback to the real arm.
        self.intent = follow.Intent()
        self.queue.clear()
        self.arm = Mock(spec_set=["GetArmEnableStatus", "ModeCtrl", "JointCtrl", "EmergencyStop",
                                  "GetArmGripperMsgs"])
        self.arm.GetArmGripperMsgs.side_effect = lambda: SimpleNamespace(
            time_stamp=self.clock.time(), gripper_state=SimpleNamespace(
                grippers_angle=35000 if fault=="half open" else 70000,
                status_code=64 if fault=="energised" and self.arm.ModeCtrl.called else 0))
        self.arm.GetArmEnableStatus.return_value = [fault != "sdk disabled"] * 6
        receiver = None
        if resident_ms:
            receiver = self.receiver = follow.Receiver((0, 70000, *start))
            receiver.notify = Mock()
            center_start = True
        else:
            self.sample(0)
        self.intent.discard()
        ids = tuple(range(0x251, 0x257))

        def count():
            return self.arm.ModeCtrl.call_count + 3 * self.arm.JointCtrl.call_count

        def samples(bus, motors):
            self.assertIsNone(bus)
            for elapsed in range(125, (resident_ms + 5_000 if resident_ms else 22_000) + 1, 125):
                self.clock.ms += 125
                if receiver and elapsed >= resident_ms:
                    receiver.stop()
                if elapsed in events:
                    age = follow.AGE_NS + 1 if fault == "stale camera" else 0
                    event = events[elapsed]
                    key, side = event if isinstance(event, tuple) else (KEY, event)
                    self.queue.append((key, self.clock.monotonic_ns() - age, side))
                if fault == "estop" and elapsed >= 3250:
                    raise RuntimeError("controller reports emergency stop")
                pose = self.arm.JointCtrl.call_args.args if self.arm.JointCtrl.called else start
                if fault == "no motion":
                    pose = start
                if fault == "idle blip" and 2125 <= elapsed <= 2375:
                    pose = (pose[0]+95, *pose[1:])
                if fault == "wrist blip" and 2125 <= elapsed <= 2375:
                    pose = (*pose[:4], pose[4]+110, pose[5])
                if fault in ("wrist tick", "not arrived") and elapsed >= 2125:
                    pose = (*pose[:4], start[4]+120+(elapsed//125)%2, pose[5])
                if fault == "wrist settled" and elapsed >= 2125 and not self.arm.JointCtrl.called:
                    pose = (*pose[:3], pose[3]-132, pose[4]-115, pose[5]-152)
                if isinstance(fault, dict):
                    shifts = [t for t in fault if t <= elapsed]
                    if shifts:
                        pose = (*pose[:4], start[4]+fault[max(shifts)], pose[5])
                if fault == "idle drift" and elapsed >= 2125:
                    pose = (pose[0]+95, *pose[1:])
                if fault == "large shift" and elapsed >= 2125:
                    pose = (pose[0]+500, *pose[1:])
                if fault == "encoder jitter" and self.arm.JointCtrl.called:
                    pose = (17850, *pose[1:])
                stamp = self.clock.time() - (.2 if fault == "stale drives" else 0)
                for ident, angle in zip(ids, pose):
                    if fault != "missing drive" or ident != ids[-1]:
                        speed = int(fault == "transient" and elapsed == 1000)
                        if ident == ids[0]:  # supply the intermediate drive reports between virtual ticks
                            for offset in range(120, 0, -10):
                                ticks = round(angle / follow.TICK)
                                if fault == "encoder jitter" and self.arm.JointCtrl.called:
                                    ticks = 311 + (offset//10) % 2
                                pulse = 0
                                if fault == "zero pulses" and self.arm.JointCtrl.call_count == 1:
                                    pulse = {100: -26, 90: 1, 80: 21, 70: -15, 60: 2, 50: 29}.get(offset, 0)
                                    ticks += int(offset in (90, 80))
                                motors.append((stamp-offset/1000, ident, pulse, 0, ticks))
                        motors.append((stamp, ident, speed, 0, round(angle / follow.TICK)))
                flags = (0,)*6 if fault == "disabled" else (64,)*6
                moving = int(fault in ("idle status", "wrist blip") and 2125 <= elapsed <= 2375)
                if fault in ("wrist tick", "not arrived") and elapsed >= 2125:
                    moving = int(fault == "not arrived" or elapsed <= 2375)
                yield pose, bytes((1, 0, 1, 0, moving, 0, 0, 0)), flags
            self.fail("loop did not exit on close or loss of the phone")

        demo = SimpleNamespace(samples=samples, MOTORS=ids, TX=SimpleNamespace(read_text=count),
                               delta=lambda a, b: max(abs(x-y) for x, y in zip(a, b)))
        with redirect_stdout(StringIO()):
            follow.follow(self.arm, None, demo, 0, None if manual else self.queue, self.intent, 1,
                          opening=70000, center_start=center_start, receiver=receiver,
                          prepared_pose=start if manual else None, manual=manual)

    def test_manual_stage_edges_and_cycle_wrap(self):
        for start in range(-45000, 45001, 50):
            lead, cycle = manual_demo.sequence(start)
            previous = start
            for target in lead + cycle * 2:
                self.assertLessEqual(abs(target), follow.LIMIT)
                self.assertGreater(abs(target - previous), 0)
                self.assertLessEqual(abs(target - previous)+280, follow.STEP)
                previous = target
        with self.assertRaises(RuntimeError):
            manual_demo.sequence(45001)

    def test_manual_cues_no_replay_and_no_tty_backlog(self):
        cues = manual_demo.Cues(self.clock.monotonic_ns)
        cues.emit = Mock()
        cues.take(POSE, POSE)
        stale = cues.tickets[-1]
        self.clock.ms += 1200
        cues.key = stale
        self.assertIsNone(cues.take(POSE, POSE))
        cues.key = cues.tickets[-1]
        self.assertTrue(cues.fresh())
        cues.invalidate()
        self.assertFalse(cues.fresh())
        keys = manual_demo.Keyboard()
        with redirect_stdout(StringIO()):
            self.assertIsNone(keys.press(b' ', 0))
            keys.notice('@R 123 1 0 -11000', 1)
            self.assertEqual(keys.press(b' ', 1.1), b'123\n')
            keys.notice('@R 124 1 0 -11000', 1.2)
            self.assertIsNone(keys.press(b' ', 1.8))
            keys.notice('@R 125 2 -11000 -20000', 2)
            self.assertIsNone(keys.press(b' ', 2.1))
            self.assertIsNone(keys.press(b' ', 3))
            self.assertEqual(keys.press(b'q', 3.1), b'q\n')

    def test_manual_uses_one_fresh_key_and_ignores_all_camera_events(self):
        start = (0, *follow.LIFT, *POSE[3:])
        cues = manual_demo.Cues(self.clock.monotonic_ns)
        cues.emit = Mock()
        def drain():
            cues.key = cues.tickets[-1] if cues.number == 1 and cues.tickets else None
            if self.clock.ms >= 105000:
                cues.stop()
        cues.drain = drain
        self.simulate({ms:1 for ms in range(125, 5000, 125)}, start=start, manual=cues)
        self.arm.JointCtrl.assert_called_once_with(-11000, *start[1:])
        self.arm.EmergencyStop.assert_not_called()
        self.assertEqual(cues.number, 2)

    def test_receiver_can_start_on_either_side_without_ever_centering(self):
        start = (0, *follow.LIFT, *POSE[3:])
        for side in (-1, 1):
            with self.subTest(side=side):
                self.simulate({750:side, 1000:side, 1750:side, 2000:side},
                              start=start, resident_ms=3500)
                self.arm.ModeCtrl.assert_called_once_with(1, 1, 8, 0)
                self.arm.JointCtrl.assert_called_once_with(side*15000, *start[1:])
                self.assertTrue(self.receiver.active)
                self.arm.EmergencyStop.assert_not_called()

    def test_receiver_survives_close_and_three_minutes_then_accepts_new_side(self):
        other = b"b" * 16
        events = {750:0, 1000:0, 1250:0, 1500:0, 2000:-1, 2250:-1,
                  2500:follow.CLOSED, 190000:(other, -1), 190250:(other, -1),
                  193000:(other, follow.CLOSED)}
        with patch.object(follow.select, "select", side_effect=AssertionError("no SSH stdin")):
            self.simulate(events, resident_ms=194000)
        self.assertEqual([c.args[0] for c in self.arm.JointCtrl.call_args_list], [-15500, -30500])
        self.arm.ModeCtrl.assert_called_once()
        self.assertFalse(self.receiver.active)
        self.assertEqual(self.receiver.notify.call_count, 5)
        self.assertEqual(sum("READY=1" in c.args[0] for c in self.receiver.notify.call_args_list), 1)
        self.arm.EmergencyStop.assert_not_called()

    def test_receiver_silence_session_switch_and_hold_never_replay(self):
        new = b"c"*16
        for boundary in ("timeout", "switch", "close", "hold", "reversal", "stale"):
            with self.subTest(boundary=boundary):
                events = {750:0, 1000:0, 1250:0, 1500:0, 2000:-1}
                events.update({
                    "timeout": {23000:-1},
                    "switch": {2125:(new,-1), 2250:(new,-1)},
                    "close": {2125:follow.CLOSED, 2250:-1},
                    "hold": {2125:follow.HOLD, 2250:-1},
                    "reversal": {2125:1, 2250:-1},
                    "stale": {2250:-1, 2500:-1, 2750:-1},
                }[boundary])
                self.simulate(events, resident_ms=25000,
                              fault="stale camera" if boundary=="stale" else None)
                self.assertFalse(self.receiver.active)
                self.arm.JointCtrl.assert_not_called()
                self.arm.EmergencyStop.assert_not_called()

    def test_receiver_center_only_never_homes_on_open_or_reopen(self):
        start = (-15050, *follow.LIFT, *POSE[3:])
        self.simulate({750:0, 1000:0, 1250:0, 1500:0, 2250:0, 2500:0, 2750:follow.CLOSED,
                       3750:0, 4000:0, 4250:0, 4500:0}, resident_ms=5000, start=start)
        self.arm.JointCtrl.assert_not_called()

    def test_receiver_idle_no_mode_command_and_stop_during_motion(self):
        self.simulate({1000:-1, 1500:1}, resident_ms=3000)
        self.arm.ModeCtrl.assert_not_called()
        self.arm.JointCtrl.assert_not_called()
        self.simulate({750:0, 1000:0, 1250:0, 1500:0, 2000:-1, 2250:-1,
                       3000:-1, 3250:-1}, resident_ms=2375)
        self.arm.JointCtrl.assert_called_once()
        self.arm.EmergencyStop.assert_not_called()

    def test_next_fresh_pair_moves_from_zero_despite_drive_pulses(self):
        start = (-15083, *follow.LIFT, *POSE[3:])
        events = {750:0, 1000:0, 1250:0, 1500:0, 2000:1, 2250:1, 3500:1, 3750:1}
        self.simulate(events, start=start, resident_ms=5200, fault="zero pulses")
        self.assertEqual([c.args[0] for c in self.arm.JointCtrl.call_args_list], [-83, 14917])
        self.arm.EmergencyStop.assert_not_called()

    def test_idle_wrist_settles_without_a_correction_back_to_old_angles(self):
        self.simulate({2250:1, 2500:1, 3750:1, 4000:1, 4750:1, 5000:1},
                      resident_ms=6500, fault="wrist settled")
        self.arm.JointCtrl.assert_called_once_with(0, *POSE[1:3], 51868, 885, -63152)

    def test_pause_recovers_from_wrist_tick_only_after_controller_arrives(self):
        events = {750:0, 1000:0, 1250:0, 1500:0, 2250:-1, 2500:-1, 3750:-1, 4000:-1}
        self.simulate(events, resident_ms=5000, fault="not arrived")
        self.assertTrue(self.receiver.paused)
        self.arm.JointCtrl.assert_not_called()
        self.simulate(events, resident_ms=5000, fault="wrist tick")
        self.assertFalse(self.receiver.paused)
        self.arm.JointCtrl.assert_called_once_with(-15500, *POSE[1:])

    def test_receiver_idle_pause_keeps_center_but_requires_new_turn(self):
        events = {750:0, 1000:0, 2000:1, 2250:1, 2500:1, 2750:1, 3750:1, 4000:1}
        for kind in ("idle blip", "idle status", "wrist blip", "idle drift"):
            with self.subTest(kind=kind):
                self.simulate(events, resident_ms=4250, fault=kind)
                self.assertTrue(self.receiver.active)
                self.assertEqual(self.receiver.paused, kind == "idle drift")
                self.arm.JointCtrl.assert_not_called()
                self.arm.EmergencyStop.assert_not_called()
                self.simulate({**events, 4750:1, 5000:1},
                              resident_ms=7500, fault=kind)
                self.assertEqual(self.arm.JointCtrl.call_count, int(kind != "idle drift"))
        with self.assertRaisesRegex(RuntimeError, "not stationary"):
            self.simulate(events, resident_ms=4250, fault="large shift")
        self.arm.JointCtrl.assert_not_called()

    def test_receiver_confirm_center_even_when_speed_check_is_settling(self):
        # A speed sample on the second centre frame must block commands, not
        # consume the only valid centre pair for this phone session.
        inputs = {750:0, 1000:0, 1250:1, 1500:1}
        self.simulate(inputs, resident_ms=3000, fault="transient")
        self.assertTrue(self.receiver.active)
        self.arm.ModeCtrl.assert_not_called()
        self.arm.JointCtrl.assert_not_called()
        self.simulate({**inputs, 2000:1, 2250:1, 3000:1, 3250:1},
                      resident_ms=4500, fault="transient")
        self.arm.JointCtrl.assert_called_once_with(0, *POSE[1:])

    def test_idle_wrist_drift_does_not_require_return_to_first_reading(self):
        start = (0, 19987, -20006, 56102, 4173, -49080)
        # Actual sequence: idle J5 -102 mdeg before the first centre pair.
        inputs = {2250:0, 2750:0, 3250:1, 3750:1, 4250:1, 4750:1}
        for offset in (-102, -1000, 1000):
            with self.subTest(offset=offset):
                self.simulate(inputs, resident_ms=6000, start=start, fault={1125:offset})
                self.assertTrue(self.receiver.active)
                self.assertFalse(self.receiver.paused)
                self.arm.JointCtrl.assert_called_once_with(
                    15000, 19987, -20006, 56102, 4173+offset, -49080)
                self.arm.EmergencyStop.assert_not_called()

    def test_wrist_never_ratchets_or_turns_on_unsettled_or_old_input(self):
        inputs = {750:0,1000:0,1375:1,1625:1}
        self.simulate(inputs, resident_ms=5000, fault={1125:-102})
        self.arm.JointCtrl.assert_not_called()
        self.assertFalse(self.receiver.paused)
        with self.assertRaisesRegex(RuntimeError, "J5 outside original"):
            self.simulate({}, resident_ms=5000, fault={1125:600,3000:1001})
        self.arm.JointCtrl.assert_not_called()
        self.simulate({**inputs, **{t:1 for t in range(2000,5000,250)}}, resident_ms=5000,
                      fault={t:150+(t//250)%2*100 for t in range(1125,5000,250)})
        self.assertTrue(self.receiver.paused)
        self.arm.JointCtrl.assert_not_called()

    def test_in_motion_wrist_shift_still_blocks(self):
        inputs = {750:0,1000:0,1250:0,1500:0,2000:1,2250:1}
        with redirect_stderr(StringIO()), self.assertRaisesRegex(RuntimeError, "hold changed"):
            self.simulate(inputs, resident_ms=4500, fault={2375:500})
        self.arm.EmergencyStop.assert_called_once_with(1)

    def test_receiver_discards_direction_pairs_during_pause(self):
        inputs = {2125:0, 2375:0, 2625:-1, 2875:-1, 3125:-1}
        self.simulate({**inputs, 3375:-1}, resident_ms=4500, fault="wrist blip")
        self.assertFalse(self.receiver.active)
        self.assertFalse(self.receiver.paused)
        self.arm.ModeCtrl.assert_not_called()
        self.arm.JointCtrl.assert_not_called()
        self.simulate({**inputs, 3750:-1, 4000:-1, 4750:-1, 5000:-1},
                      resident_ms=6250, fault="wrist blip")
        self.arm.JointCtrl.assert_called_once_with(-15500, *POSE[1:])

    def test_receiver_never_transfers_first_frame_between_sessions_while_paused(self):
        for event in (follow.CLOSED, (b'b'*16, -1)):
            with self.subTest(event=event):
                self.simulate({750:0, 1000:0, 2250:event, 3125:-1, 3500:-1},
                              resident_ms=6250, fault="wrist blip")
                self.assertFalse(self.receiver.active)
                self.arm.ModeCtrl.assert_not_called()
                self.arm.JointCtrl.assert_not_called()

    def test_receiver_does_not_reuse_center_after_idle_timeout_in_pause(self):
        self.simulate({750:0, 1000:0, 22500:1, 22750:1}, resident_ms=25000, fault="idle drift")
        self.assertFalse(self.receiver.active)
        self.arm.JointCtrl.assert_not_called()

    def test_receiver_fault_exits_and_real_failure_still_times_out(self):
        with self.assertRaisesRegex(RuntimeError, "emergency stop"):
            self.simulate({}, resident_ms=6000, fault="estop")
        self.arm.JointCtrl.assert_not_called()
        with redirect_stderr(StringIO()), self.assertRaisesRegex(RuntimeError, "base arrival timeout"):
            self.simulate({750:0, 1000:0, 1250:0, 1500:0, 2000:-1, 2250:-1},
                          resident_ms=9000, fault="no motion")
        self.arm.JointCtrl.assert_called_once()
        self.arm.EmergencyStop.assert_called_once_with(1)

    def test_17850_over_17846_arrives_but_continual_jitter_blocks_next_step(self):
        start = (2846, *follow.LIFT, *POSE[3:])
        events = {750:0, 1000:0, 1250:0, 1500:0, 2000:1, 2250:1}
        events.update({i:1 for i in range(3000, 8500, 250)})
        self.simulate(events, resident_ms=9000, start=start, fault="encoder jitter")
        self.arm.JointCtrl.assert_called_once_with(17846, *start[1:])
        self.arm.EmergencyStop.assert_not_called()

    def test_transient_handoff_requires_original_hold_and_tx(self):
        raised = (2846, *follow.LIFT, *POSE[3:])
        handoff = (21, 100000, *raised)
        receiver = follow.Receiver(handoff)
        arm = Mock(spec_set=["GetArmEnableStatus","GetArmGripperMsgs"])
        arm.GetArmEnableStatus.return_value = [True]*6
        arm.GetArmGripperMsgs.side_effect = lambda: SimpleNamespace(
            time_stamp=self.clock.time(), gripper_state=SimpleNamespace(
                grippers_angle=35000 + self.clock.ms % 1000, status_code=0))
        def samples(bus):
            for i in range(10):
                self.clock.ms += 100
                yield raised, bytes((1,0,1,0,0,0,0,0)), (64,)*6
        demo = SimpleNamespace(samples=samples, TX=Mock(),
                               delta=lambda a, b: max(abs(x-y) for x,y in zip(a,b)))
        demo.TX.read_text.return_value = "21"
        receiver.check_hold(arm, None, demo)
        demo.TX.read_text.return_value = "22"
        with self.assertRaisesRegex(RuntimeError, "控制端"):
            receiver.check_hold(arm, None, demo)
        with patch.object(follow.subprocess, "run") as start, redirect_stdout(StringIO()):
            start.return_value.returncode = 0
            follow.start_receiver(21, raised, 100000)
            cmd = start.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--receiver")+1:], list(map(str, handoff)))
            self.assertIn("--service-type=notify", cmd)
            self.assertIn("--property=Restart=no", cmd)
            self.assertIn("--collect", cmd)
            self.assertNotIn("--from-standby", cmd)
            self.assertNotIn("--init-only", cmd)
            start.return_value.returncode = 1
            with self.assertRaisesRegex(RuntimeError, "--status"):
                follow.start_receiver(21, raised, 100000)

    def test_center_start_holds_until_side_then_allows_center_return(self):
        center = {750: 0, 1250: 0, 1750: 0, 2000: 0, 2250: 0}
        self.simulate({**center, 2500: -1, 2750: follow.CLOSED}, center_start=True)
        self.arm.JointCtrl.assert_not_called()
        self.simulate({**center, 2500: -1, 2750: -1, 4000: 0, 4250: 0,
                       5500: follow.CLOSED}, center_start=True)
        self.assertEqual([call.args[0] for call in self.arm.JointCtrl.call_args_list], [-15500, -500])

    def test_restart_at_raised_endpoint_waits_for_side_and_keeps_lift_on_return(self):
        start = (45000, 20000, -20000, *POSE[3:])
        self.simulate({750: 0, 1250: 0, 1750: 0, 2000: 0, 2250: 0,
                       2500: 1, 2750: 1, 4000: 0, 4250: 0, 5500: follow.CLOSED},
                      center_start=True, start=start)
        self.arm.JointCtrl.assert_called_once_with(30000, *start[1:])

    def test_live_loop_never_enables_or_resets_and_holds_between_sides(self):
        self.simulate({750: 1, 1250: 1,  # confirm before mode selection
                       1750: 1, 2250: 1, 3500: -1, 4000: -1, 5250: -1, 5750: -1,
                       7000: -1, 7500: -1, 8000: follow.HOLD, 8500: 1,
                       9000: follow.HOLD, 9500: follow.CLOSED})
        self.arm.ModeCtrl.assert_called_once_with(1, 1, 8, 0)
        self.arm.EmergencyStop.assert_not_called()
        self.assertEqual([call.args for call in self.arm.JointCtrl.call_args_list],
                         [(base, *POSE[1:]) for base in (0, -15000, -30000, -45000)])

    def test_follow_checks_gripper_before_each_step_without_a_control_api(self):
        with self.assertRaisesRegex(RuntimeError, "夹爪仍使能"):
            self.simulate({750:1, 1250:1, 1750:1, 2250:1}, fault="energised")
        self.arm.JointCtrl.assert_not_called()

    def test_only_manual_demo_requires_full_open_during_tracking(self):
        self.simulate({750:-1, 1250:-1, 1750:-1, 2250:-1, 3500:follow.CLOSED}, fault="half open")
        self.arm.JointCtrl.assert_called_once_with(-15500, *POSE[1:])
        cues = manual_demo.Cues(self.clock.monotonic_ns)
        with self.assertRaisesRegex(RuntimeError, "未保持全开"):
            self.simulate({}, fault="half open", manual=cues)
        self.arm.JointCtrl.assert_not_called()

    def test_next_step_can_follow_a_fresh_pair_before_old_half_second_pause(self):
        # First sent at 2250, settled at 2750. The 2875/3125 pair is all new.
        self.simulate({750:-1, 1250:-1, 1750:-1, 2250:-1, 2875:-1, 3125:-1, 4250:follow.CLOSED})
        self.assertEqual([c.args[0] for c in self.arm.JointCtrl.call_args_list], [-15500, -30500])

    def test_arrival_overlap_always_needs_post_dwell_confirmation(self):
        # First step at 2250, simulated physical feedback at 2375 and arrival at 2750.
        events = {750:0, 1000:0, 1250:0, 1500:0, 2000:-1, 2250:-1, 2500:-1, 2625:-1}
        for extra in ({}, {2875:1}, {2750:follow.HOLD, 2875:-1},
                      {2750:follow.CLOSED, 2875:-1}, {2875:(b'b'*16, -1)}):
            self.simulate({**events, **extra}, resident_ms=4000)
            self.arm.JointCtrl.assert_called_once_with(-15500, *POSE[1:])
        with patch.object(follow, "_trace", deque()) as trace:
            self.simulate({**events, 2875:-1}, resident_ms=4000)
        self.assertEqual([c.args[0] for c in self.arm.JointCtrl.call_args_list], [-15500, -30500])
        self.assertEqual([e[1] for e in trace if e[1] in ("sent","moving","settled")],
                         ["sent", "moving", "settled"] * 2)
        sent = [e[0] for e in trace if e[1] == "sent"]
        self.assertEqual(sent[1] - sent[0], 625_000_000)

    def test_no_continuation_after_one_step_without_new_frames(self):
        self.simulate({750:-1, 1250:-1, 1750:-1, 2250:-1, 2500:-1, 2750:-1, 3000:follow.HOLD,
                       9000:follow.CLOSED})
        self.arm.JointCtrl.assert_called_once_with(-15500, *POSE[1:])

    def test_lost_or_stale_camera_never_starts_a_move(self):
        self.simulate({1250: 1})  # one live frame, then silence
        self.arm.ModeCtrl.assert_not_called()
        self.arm.JointCtrl.assert_not_called()
        self.simulate({1250: 1, 1500: 1, 1750: 1}, fault="stale camera")
        self.arm.ModeCtrl.assert_not_called()
        self.arm.JointCtrl.assert_not_called()
        self.simulate({1250: 1, 1500: 1, 2000: follow.CLOSED})
        self.arm.ModeCtrl.assert_called_once()
        self.arm.JointCtrl.assert_not_called()

    def test_idle_velocity_requires_new_detection_after_settling(self):
        self.simulate({750: 1, 1250: 1, 2500: follow.CLOSED}, fault="transient")
        self.arm.ModeCtrl.assert_not_called()
        self.arm.EmergencyStop.assert_not_called()
        self.simulate({750: 1, 1250: 1, 2000: 1, 2500: 1, 3000: 1, 3500: 1,
                       4500: follow.CLOSED}, fault="transient")
        self.arm.JointCtrl.assert_called_once_with(0, *POSE[1:])
        self.arm.EmergencyStop.assert_not_called()

    def test_settling_collects_evidence_but_cannot_start_from_it_alone(self):
        # A speed sample at 1000 ms invalidates earlier sightings. The 600 ms
        # stillness window may collect evidence, never send a pending target.
        self.simulate({1125: 1, 1500: 1, 2250: follow.CLOSED}, fault="transient")
        self.arm.ModeCtrl.assert_not_called()
        self.arm.JointCtrl.assert_not_called()
        self.simulate({1375: 1, 1750: 1, 2500: follow.CLOSED}, fault="transient")
        self.arm.ModeCtrl.assert_called_once()
        self.arm.JointCtrl.assert_not_called()

    def test_status_delivery_is_optional_and_contains_no_image_or_control_input(self):
        sink = Mock()
        sink.sendto.side_effect = BlockingIOError()
        display = follow.Display(sink)
        display.update(follow.READY, 1771)
        display.update(follow.READY, 1771)
        sink.sendto.assert_called_once()
        display.update(follow.ARRIVED, 282)
        message, address = sink.sendto.call_args.args
        self.assertEqual(address, follow.DISPLAY)
        self.assertEqual(follow.DISPLAY_PACKET.unpack(message)[1:], (follow.ARRIVED, 282))

    def test_disabled_or_missing_feedback_never_starts(self):
        for fault, message in (("disabled", "requires enabled"), ("sdk disabled", "SDK enable"),
                               ("stale drives", "stale drive"), ("missing drive", "missing drive")):
            with self.subTest(fault=fault):
                with self.assertRaisesRegex(RuntimeError, message):
                    self.simulate({1250: 1, 1500: 1}, fault=fault)
                self.arm.ModeCtrl.assert_not_called()
                self.arm.JointCtrl.assert_not_called()
                self.arm.EmergencyStop.assert_not_called()

    def test_default_preview_uses_only_local_intent_socket(self):
        # Simulate Linux credentials on macOS too. The real socket constructor
        # and SDK are inaccessible, including when running the CLI entry point.
        with (patch("sys.argv", [str(SCRIPT)]),
              patch.dict("sys.modules", {"piper_sdk": None, "piper_base_demo": None}),
              patch("socket.SO_PASSCRED", 16, create=True),
              patch("socket.socket") as constructor,
              patch("select.select", return_value=([], [], [])),
              redirect_stdout(StringIO()) as output):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        constructor.assert_called_once_with(follow.socket.AF_UNIX, follow.socket.SOCK_DGRAM)
        self.assertIn("Preview only", output.getvalue())


if __name__ == "__main__":
    unittest.main()
