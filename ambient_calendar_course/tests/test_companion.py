"""Final-call simulation, including privacy and cancellation. No device drivers."""
import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from ambient_calendar.companion import CompanionEvent, PRESET, Simulation, choose_plan
from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.schemas import ItemCreate
from ambient_calendar.service import Problem

URL = "/api/web-node/companion"
FACE = {"x": .62, "y": .45, "size": .2}
DAY = "2026-12-17"


class CompanionChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Config(data_dir=Path(folder.name), background_workers=False, app_token="fixture")
        self.app = create_app(config)
        self.client = self.enterContext(TestClient(self.app, headers={"Authorization": "Bearer fixture"}))
        self.identity = dict(device_id=str(uuid4()), run_id=str(uuid4()))
        self.seq = 0
        self.service = self.app.state.service
        self.service.create_item(ItemCreate(title="实验讨论", start_at=DAY+"T09:30:00+08:00",
                                             end_at=DAY+"T10:30:00+08:00"))
        self.service.create_item(ItemCreate(title="报告", kind="task", due_at=DAY+"T20:00:00+08:00"))

    def send(self, event, expected=200, **values):
        self.seq += 1
        response = self.client.post(URL, json={**self.identity, "event": event, "seq": self.seq, **values})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def status(self):
        return self.client.get(URL+"/"+self.identity["device_id"]).json()

    def test_single_target_wake_card_and_return(self):
        caps = self.client.get("/api/web-node/config").json()["capabilities"]
        self.assertTrue(caps["companion_simulation"])
        self.assertFalse(caps["arm_control"] or caps["jetson_speaker"])
        self.send("open")
        self.send("activate", 409)
        first = self.send("seen", target=FACE)["commands"][0]
        self.assertEqual(first["action"], "attend")
        self.assertEqual((first["axis"], first["reference"]), ("J1", "session_start"))
        self.assertEqual(first["calls"], [{"method":"base_yaw","offset_mdeg":1200,"speed_percent":6}])
        self.assertFalse(self.send("seen", target=dict(FACE, x=.63))["commands"])
        follow = self.send("seen", target=dict(FACE, x=.25))["commands"][0]
        self.assertEqual(follow["action"], "follow")
        self.assertLess(follow["calls"][0]["offset_mdeg"], 0)
        self.send("report", 409, day=DAY)
        self.assertNotIn("speaker", self.status()["latest"])
        self.assertEqual(self.send("activate")["commands"][0]["action"], "nod")
        reply = self.send("report", day="tomorrow", recorded_at="2026-12-16T23:58:00+08:00")
        self.assertEqual(reply["agenda"]["date"], DAY)
        self.assertEqual(reply["commands"][-1]["calls"], [{"argv":["speaker-demo", "09:30，实验讨论。"]}])
        self.assertNotIn("实验讨论", json.dumps(self.status(), ensure_ascii=False))
        reply = self.send("card", index=1)
        self.assertEqual(reply["commands"][0]["action"], "stop")
        self.assertEqual(reply["commands"][-1]["calls"][0]["argv"][1], "20:00，报告，截止任务。")
        self.assertTrue(all(c["simulated"] and not c["executed"] for c in reply["commands"]))
        self.send("card", 422, index=2)
        self.assertEqual([c["action"] for c in self.send("finish")["commands"]], ["stop","rest"])
        self.assertFalse(self.send("seen", target=FACE)["commands"])
        self.send("report", 409, day=DAY)
        self.assertEqual(self.service.db.all("SELECT * FROM transcripts"), [])

    def test_tracking_never_targets_the_other_five_axes(self):
        self.send("open")
        self.send("seen", target=dict(FACE, y=0))
        self.assertEqual(self.send("seen", target=dict(FACE, y=1))["commands"], [])
        self.send("seen", target=dict(FACE, x=1))
        self.send("activate")
        self.send("report",day=DAY)
        self.send("card",index=1)
        self.send("finish")
        history = self.status()["history"]
        base = [c for c in history if c["device"] == "arm"]
        self.assertEqual([c["action"] for c in base], ["attend", "follow", "rest"])
        self.assertEqual([c["calls"][0]["offset_mdeg"] for c in base], [1200, 5000, 0])
        for command in base:
            self.assertEqual(command["axis"], "J1")
            self.assertTrue(command["simulated"] and not command["executed"])
            self.assertEqual(len(command["calls"]), 1)
            self.assertEqual(set(command["calls"][0]), {"method","offset_mdeg","speed_percent"})
            self.assertEqual(command["calls"][0]["method"], "base_yaw")
        self.assertNotIn("JointCtrl", json.dumps(history))

    def test_interrupt_requires_new_intent_and_rejects_stale_commands(self):
        self.send("open")
        for reason in ("multiple", "lost", "close"):
            self.send("seen", target=FACE)
            self.send("activate")
            self.send("report", day=DAY)
            stopped = self.send(reason)
            self.assertEqual([c["action"] for c in stopped["commands"]], ["stop","hold"])
            self.send("card", 409, index=1)
            self.send("report", 409, day=DAY, seq=2)
            self.assertNotIn("实验讨论", json.dumps(self.status(), ensure_ascii=False))
        self.send("seen", 409, target=FACE)

    def test_no_fresh_frame_freezes_only_the_arm(self):
        self.send("open")
        greeting = self.send("seen", target=FACE)["commands"]
        self.assertEqual([(c["device"],c["action"]) for c in greeting],
                         [("arm","attend"),("screen","nod")])
        self.send("activate")
        self.send("report", day=DAY)
        deadline = time.monotonic()+2
        while time.monotonic() < deadline and self.status()["latest"]["arm"]["action"] != "hold":
            time.sleep(.05)
        self.assertEqual(self.status()["latest"]["arm"]["action"], "hold")
        self.assertEqual(self.status()["latest"]["arm"]["calls"], [])
        self.assertEqual(self.status()["stage"], "briefing")
        self.assertEqual(self.status()["latest"]["speaker"]["action"], "say")
        self.assertEqual(self.send("keepalive")["commands"], [])
        self.assertEqual([c["action"] for c in self.send("card", index=1)["commands"]], ["stop", "say"])
        self.assertFalse(self.send("seen", target=FACE)["commands"])
        time.sleep(.8)
        second = self.send("seen", target=FACE)
        self.assertEqual(second["stage"], "briefing")
        self.assertEqual([c["action"] for c in second["commands"]], ["attend"])
        self.send("finish")
        self.send("activate", acquired=True)
        self.assertEqual(self.send("report", day=DAY)["commands"][-1]["action"], "say")

    def test_sleep_then_new_detection_can_activate_before_position_packet(self):
        self.send("open")
        self.send("seen", target=FACE)
        self.send("lost")
        self.send("activate", 409)
        self.send("activate", acquired=True)
        self.assertEqual(self.send("report", day=DAY)["agenda"]["date"], DAY)

    def test_command_is_independent_of_position_delivery(self):
        self.send("open")
        self.send("keepalive")
        self.send("activate", 409)
        self.send("activate", acquired=True)
        self.send("seen", 409, seq=2, target=FACE)
        reply = self.send("report", day=DAY)
        self.assertEqual([c["action"] for c in reply["commands"]], ["say"])
        self.send("close")
        self.send("activate", 409, acquired=True)

    def test_seen_once_then_no_face_before_activation(self):
        self.send("open")
        self.send("seen", target=FACE)
        self.assertEqual([c["action"] for c in self.send("keepalive")["commands"]], ["hold"])
        self.send("activate")
        self.send("report", day=DAY)
        self.assertEqual(self.send("keepalive")["stage"], "briefing")
        self.send("card", index=1)
        self.assertEqual(self.status()["latest"]["arm"]["action"], "hold")
        self.send("finish")

    def test_frame_arriving_early_cannot_cancel_stop(self):
        self.send("open")
        self.send("seen", target=FACE)
        self.send("activate")
        self.send("report", day=DAY)
        self.send("seen", target=FACE, seq=6)
        self.assertEqual(self.send("lost",seq=5)["commands"][0]["action"], "stop")
        self.send("card", 409)

    def test_touch_no_camera_empty_day_and_pause(self):
        self.send("open", camera=False)
        self.send("seen", 422, target=FACE)
        self.send("activate")
        self.send("keepalive")
        reply = self.send("report", day="2026-12-18")
        self.assertEqual(reply["agenda"]["items"], [])
        self.assertIn("没有安排", reply["commands"][-1]["calls"][0]["argv"][1])
        self.assertEqual(self.send("pause")["commands"][0]["action"], "stop")
        self.send("card", 409)
        self.assertEqual(self.send("report", day=DAY)["agenda"]["items"][0]["title"], "实验讨论")

    def test_auth_isolation_and_no_raw_command_endpoint(self):
        self.assertEqual(self.client.get(URL+"/"+self.identity["device_id"], headers={"Authorization":""}).status_code, 401)
        self.assertEqual(self.client.post(URL, headers={"Origin":"https://example.org"},json={}).status_code,403)
        self.send("open")
        self.send("seen", 422, target=dict(FACE, x=2))
        self.send("seen", 422, target=FACE, argv=["anything"])
        self.send("report", 422, text="arbitrary")
        self.send("seen", 409, target=FACE, device_id=str(uuid4()))
        self.send("seen", 409, target=FACE, run_id=str(uuid4()))
        self.send("seen", target=FACE)
        self.send("seen", 409, seq=self.seq, target=FACE)
        self.assertEqual([c["action"] for c in self.status()["history"]], ["attend","nod"])


class AsyncCompanionChecks(unittest.IsolatedAsyncioTestCase):
    async def test_hold_preserves_inflight_query_and_timeout_drops_it(self):
        ids = dict(device_id=uuid4(),run_id=uuid4())
        def event(seq,kind,**fields):
            return CompanionEvent(**ids, seq=seq, event=kind, **fields)
        run = Simulation(event(1,"open"), PRESET, "preset")
        future = asyncio.get_running_loop().create_future()
        async def delayed(*_):
            return await future
        await run.process(event(2,"seen",target=FACE),delayed)
        await run.process(event(3,"activate"),delayed)
        task = asyncio.create_task(run.process(event(4,"report"),delayed))
        await asyncio.sleep(0)
        await run.process(event(5,"keepalive"),delayed)
        self.assertEqual(run.stage, "reading")
        future.set_result({"items":[]})
        self.assertEqual([c["action"] for c in await task], ["say"])
        self.assertIsNone(run.motion_timer)
        self.assertGreater(run.timer.when()-asyncio.get_running_loop().time(), 15)
        run.clear("expired")
        self.assertIsNone(run.agenda)
        self.assertEqual(run.outputs.latest["speaker"]["action"],"stop")
        with self.assertRaises(Problem):
            await run.process(event(6,"card"),delayed)

    async def test_report_received_after_departure_cannot_speak(self):
        ids = dict(device_id=uuid4(),run_id=uuid4())
        def event(seq,kind,**fields):
            return CompanionEvent(**ids, seq=seq, event=kind, **fields)
        run=Simulation(event(1,"open"), PRESET, "preset")
        future = asyncio.get_running_loop().create_future()
        async def delayed(*_):
            return await future
        await run.process(event(2,"seen",target=FACE),delayed)
        await run.process(event(3,"activate"),delayed)
        request = asyncio.create_task(run.process(event(4,"report"),delayed))
        await asyncio.sleep(0)
        await run.process(event(5,"multiple"),delayed)
        future.set_result({"items":[]})
        with self.assertRaises(Problem):
            await request
        self.assertIsNone(run.agenda)
        self.assertNotIn("speaker", run.outputs.latest)

    async def test_model_only_supplies_validated_gestures(self):
        data = PRESET.model_dump() | {"gesture":"tilt","glance":"head"}
        def reply(request):
            self.assertEqual(str(request.url),"http://127.0.0.1:11436/api/chat")
            self.assertNotIn("实验讨论", request.content.decode())
            self.assertNotIn("tools",json.loads(request.content))
            return httpx.Response(200,json={"message":{"content":json.dumps(data)}})
        transport = httpx.MockTransport(reply)
        plan,source = await choose_plan(11436, transport)
        self.assertEqual((source,plan.gesture,plan.glance),("model-host","tilt","head"))
        for extra in ({"speed":100},{"command":"anything"},{"tilt":-3},{"glance":"untrusted"}):
            data=PRESET.model_dump() | extra
            self.assertEqual(await choose_plan(11436,transport),(PRESET,"fallback"))
        no_request=AsyncMock()
        self.assertEqual(await choose_plan(0,no_request),(PRESET,"preset"))
        no_request.assert_not_called()
