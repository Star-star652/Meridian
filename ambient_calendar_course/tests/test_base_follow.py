"""In-memory web tests. Never open the motor interface, network or a real model."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from ambient_calendar import base_follow as base
from ambient_calendar.config import Config
from ambient_calendar.main import create_app

POLICY = dict(acquire="orient", follow="orient", reacquire="orient")
URL = "/api/web-node/companion"


class FollowTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        config = Config(data_dir=Path(folder), app_token="fixture", background_workers=False,
                        web_node={"base_follow": True})
        self.app = create_app(config)
        self.publish = self.enterContext(patch.object(base, "publish", return_value=True))
        self.bridge = self.enterContext(patch.object(base.deepseek, "session_start", return_value=1))
        self.model = self.enterContext(patch.object(base.deepseek, "request_motion_policy", return_value=POLICY))
        self.client = self.enterContext(TestClient(self.app, headers={"Authorization": "Bearer fixture"}))
        self.device, self.run, self.seq = str(uuid4()), str(uuid4()), 0

    def send(self, event, expected=200, **more):
        self.seq += 1
        response = self.client.post(URL, json=dict({"device_id": self.device, "run_id": self.run,
                                                    "seq": self.seq, "event": event}, **more))
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def ready(self, state="ready"):
        self.send("open", base_follow=True)
        for _ in range(50):
            time.sleep(.01)
            result = self.send("keepalive")
            if result["base_state"] == state:
                self.publish.reset_mock()
                return
        self.fail("no policy update")

    def face(self, x, lag=0, **more):
        return self.send("seen", target=dict(x=x,y=.5,size=.2),
                         captured_at_ms=time.time_ns()//1_000_000-lag, **more)

    def sector(self):
        return base.PACKET.unpack(self.publish.call_args.args[0])[-1]

    def test_no_implicit_opt_in(self):
        self.send("open", base_follow=True, camera=False, expected=409)
        self.assertNotIn("follow", self.send("open"))
        self.assertNotIn("follow", self.client.get(f"{URL}/{self.device}").json())
        self.face(.1)
        self.send("seen", base_follow=True, expected=422)
        self.model.assert_not_called()
        self.publish.assert_not_called()

    def test_health_beat_only_reports_timing(self):
        self.ready()
        url = "/api/web-node/heartbeat"
        health = dict(rtt_ms=707, scan_ms=11, synced=False, detected=36, submitted=0)
        data = dict(device_id=self.device, camera=True, follow_health=health,
                    presence="present", target=dict(x=.8, y=.4, size=.2))
        before = time.time_ns() // 1_000_000
        self.assertGreaterEqual(self.client.post(url, json=data).json()["server_ms"], before)
        self.assertEqual(self.client.get("/api/web-nodes").json()["devices"][0]["follow_health"], health)
        self.assertEqual(self.client.get(f"{URL}/{self.device}").json()["follow"]["received"], 0)
        health["yaw"] = 10
        self.assertEqual(self.client.post(url, json=data).status_code, 422)
        self.publish.assert_not_called()

    def test_heartbeat_returns_policy_without_a_camera_packet_or_lease_renewal(self):
        self.ready()
        url = "/api/web-node/heartbeat"
        run = next(iter(self.app.state.web_node.companion.runs.values()))
        lease = run.base.lease
        data = dict(device_id=self.device, camera=True, follow_run=str(uuid4()))
        self.assertNotIn("base_state", self.client.post(url, json=data).json())
        data["follow_run"] = self.run
        reply = self.client.post(url, json=data).json()
        self.assertEqual((reply["base_state"], reply["base_source"]), ("ready", "deepseek"))
        self.assertGreaterEqual(reply["policy_ms"], 0)
        self.assertIsInstance(reply["receiver_online"], bool)
        self.assertIs(lease, run.base.lease)
        self.assertNotIn("follow_run", self.client.get("/api/web-nodes").json()["devices"][0])
        self.model.assert_called_once_with()
        self.publish.assert_not_called()

    def test_follow_counts_real_direction_writes_but_not_heartbeats(self):
        self.ready()
        initial = dict(received=0, accepted=0, delivered=0, age_ms=None, reason="waiting")
        self.assertEqual(self.send("keepalive")["follow"], initial)
        self.publish.return_value = False
        unavailable = self.face(.9)["follow"]
        self.assertEqual(unavailable, dict(initial, received=1, accepted=1,
                                           age_ms=unavailable["age_ms"], reason="no_receiver"))
        self.publish.return_value = True
        time.sleep(.003)
        sent = self.face(.5)["follow"]
        self.assertEqual(sent, dict(received=2, accepted=2, delivered=1,
                                    age_ms=sent["age_ms"], reason="sent"))
        self.assertEqual(self.client.get(f"{URL}/{self.device}").json()["follow"], sent)
        self.assertEqual(self.send("keepalive")["follow"], dict(sent, reason="waiting"))
        cooldown = self.face(.1)["follow"]
        self.assertEqual(cooldown, dict(sent, received=3, age_ms=cooldown["age_ms"], reason="cooldown"))
        self.assertEqual(self.send("lost")["follow"], dict(cooldown, reason="waiting"))
        self.assertEqual(self.send("close")["follow"], dict(cooldown, reason="off"))

    def test_motion_readout_is_independent_of_delivery_and_has_a_session_cutoff(self):
        self.ready()
        run = self.app.state.web_node.companion.runs[next(iter(self.app.state.web_node.companion.runs))]
        with patch("ambient_calendar.viewfinder.Receiver.snapshot",
                   return_value={"state":"moving", "j1_mdeg":1000}) as snapshot:
            frame = self.face(.85)
            snapshot.assert_called_once_with(since_ns=run.base.opened_ns)
            self.assertEqual(frame["motion"], "moving")
            self.assertNotIn("j1_mdeg", frame)
            self.assertEqual(frame["follow"]["reason"], "sent")
            self.assertNotIn("motion", self.send("keepalive"))
            self.assertEqual(snapshot.call_count, 1)
        self.assertEqual(self.sector(), base.HOLD)

    def test_reacquire_in_300ms_without_replaying_lost_target(self):
        self.ready()
        self.face(.9)
        self.send("keepalive")
        self.publish.reset_mock()
        self.assertEqual(self.face(.1)["follow"]["reason"], "cooldown")
        self.publish.assert_not_called()
        time.sleep(.32)
        self.publish.assert_not_called()
        self.assertEqual(self.face(.1)["follow"]["reason"], "sent")
        self.assertEqual(self.sector(), -1)

    def test_one_request_and_fresh_frames_only(self):
        self.ready()
        self.face(.1)
        self.assertEqual(self.sector(), -1)
        self.face(.92)
        self.assertEqual(self.sector(), 1)
        self.send("activate")
        self.send("keepalive")
        self.assertEqual(self.sector(), base.HOLD)
        self.face(.2, seq=self.seq-2, expected=409)
        self.face(.2)
        self.assertEqual(self.sector(), base.HOLD)
        time.sleep(.8)
        self.assertEqual(self.face(.45)["stage"], "listening")
        self.assertEqual(self.sector(), 0)
        self.send("multiple")
        self.assertEqual(self.sector(), base.HOLD)
        self.send("close")
        self.assertEqual(self.sector(), base.CLOSED)
        self.model.assert_called_once_with()

    def test_no_competing_phone_or_old_capture(self):
        self.ready()
        rival = self.send("open", device_id=str(uuid4()), run_id=str(uuid4()), base_follow=True)
        self.assertEqual(rival["base_state"], "busy")
        self.model.assert_called_once_with()
        self.assertEqual(rival["follow"]["delivered"], 0)
        stale = self.face(.1, lag=4000)["follow"]
        self.assertGreaterEqual(stale["age_ms"], 4000)
        self.assertEqual(stale, dict(received=1, accepted=0, delivered=0,
                                     age_ms=stale["age_ms"], reason="stale"))
        self.assertEqual(self.sector(), base.HOLD)
        self.send("seen", expected=422, yaw=2)

    def test_continuous_sweep_with_boundary_jitter_and_cooldown(self):
        self.ready()
        for x, sector in [(.5, 0), (.45, 0), (.55, 0),
                          (.56, 1), (.54, base.HOLD), (.57, 1), (.53, base.HOLD),
                          (.50, 0), (.44, -1), (.46, base.HOLD), (.50, 0), (.8, 1)]:
            time.sleep(.003)
            self.face(x)
            self.assertEqual(self.sector(), sector)
        self.send("keepalive")
        self.face(.15)
        self.assertEqual(self.sector(), base.HOLD)
        time.sleep(.8)
        self.face(.15)
        self.assertEqual(self.sector(), -1)
        self.model.assert_called_once_with()

    def test_cookie_cannot_steal_session(self):
        self.ready()
        self.client.post("/api/web-node/session", json={"device_id":str(uuid4())}).raise_for_status()
        self.face(.9, expected=403)
        self.publish.assert_not_called()

    def test_model_hold_is_not_overridden_by_repeat(self):
        self.model.return_value = dict(POLICY, acquire="hold")
        self.ready()
        held = self.face(.1)["follow"]
        self.assertEqual(held, dict(received=1, accepted=1, delivered=0,
                                    age_ms=held["age_ms"], reason="policy_hold"))
        self.face(.12)
        self.assertEqual(self.sector(), base.HOLD)
        self.face(.31)
        self.assertEqual(self.sector(), base.HOLD)
        self.face(.21)
        self.assertEqual(self.sector(), base.HOLD)
        self.face(.8)
        self.assertEqual(self.sector(), 1)

    def test_invalid_model_preserves_voice_only(self):
        self.model.return_value = dict(POLICY, yaw=2)
        self.ready("unavailable")
        self.face(.9)
        self.assertEqual(self.send("activate")["stage"], "listening")
        self.publish.assert_not_called()

    def test_waiting_camera_can_claim_on_a_new_pulse_after_release(self):
        self.ready()
        other = dict(device_id=str(uuid4()), run_id=str(uuid4()))
        self.assertEqual(self.send("open", base_follow=True, **other)["base_state"], "busy")
        self.assertEqual(self.send("keepalive", **other)["base_state"], "busy")
        self.send("close")
        self.app.state.web_node.companion.next_policy = 0
        self.publish.reset_mock()
        self.assertEqual(self.send("keepalive", **other)["base_state"], "planning")
        time.sleep(.08)
        self.assertEqual(self.send("keepalive", **other)["base_state"], "ready")
        self.assertTrue(all(base.PACKET.unpack(c.args[0])[-1] == base.HOLD for c in self.publish.call_args_list))

    def test_failed_policy_retries_only_after_bridge_changes(self):
        self.model.return_value = {}
        self.ready("unavailable")
        hub = self.app.state.web_node.companion
        run = next(iter(hub.runs.values()))
        run.base.next_check = 0
        self.assertEqual(self.face(.9)["base_state"], "unavailable")
        self.model.assert_called_once()
        self.model.return_value = POLICY
        self.bridge.return_value = 2
        hub.next_policy = run.base.next_check = 0
        self.assertEqual(self.send("keepalive")["base_state"], "planning")
        time.sleep(.08)
        self.assertEqual(self.send("keepalive")["base_source"], "deepseek")
        self.assertEqual(self.model.call_count, 2)
        self.assertTrue(all(base.PACKET.unpack(c.args[0])[-1] == base.HOLD for c in self.publish.call_args_list))

    def test_quick_reopen_waits_for_slot(self):
        self.ready()
        self.send("close")
        self.run = str(uuid4())
        self.app.state.web_node.companion.next_policy = time.monotonic() + .06
        self.assertEqual(self.send("open", base_follow=True)["base_state"], "planning")
        self.model.assert_called_once_with()
        time.sleep(.14)
        self.assertEqual(self.send("keepalive")["base_state"], "ready")
        self.assertEqual(self.model.call_count, 2)

    def test_late_model_attach_needs_new_pulse_and_fresh_face(self):
        with patch.object(base.deepseek, "session_start", return_value=None) as connected:
            self.model.return_value = {}
            self.ready("waiting")
            self.assertEqual(self.face(.17)["base_state"], "waiting")
            self.model.assert_not_called()
            self.publish.assert_not_called()
            run = next(iter(self.app.state.web_node.companion.runs.values()))
            self.app.state.web_node.companion.next_policy = run.base.next_check = 0
            connected.return_value = 42
            self.model.return_value = POLICY
            self.send("keepalive")
            time.sleep(.08)
            self.assertEqual(self.send("keepalive")["base_state"], "ready")
            self.assertEqual(self.model.call_count, 1)
            self.assertFalse(run.base.tracking)
            time.sleep(.8)  # Keepalive after the old sighting starts the ordinary cooldown.
            self.face(.80)
            self.assertEqual(self.sector(), 1)
