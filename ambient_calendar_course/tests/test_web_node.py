"""Web Node contracts in an isolated DB. No OpenClaw, camera or microphone."""
import asyncio
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import wave
import httpx

from fastapi.testclient import TestClient

from ambient_calendar.audio import AudioService
from ambient_calendar.agenda_intent import resolve_day
from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.web_node import SESSION_COOKIE, WebSessionInput, agenda_for
from ambient_calendar.web_node_main import configuration


ANCHOR = "2026-11-26T23:59:00+08:00"
TOKEN = "web-node-isolated-test-token-no-real-access"


def wav(value=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1); output.setsampwidth(2); output.setframerate(16000)
        output.writeframes(bytes([value, 0]) * 8000)
    return buffer.getvalue()


class WebNodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(data_dir=Path(self.temp.name), app_token=TOKEN, engine="openclaw",
            openclaw_token="never-call-this-token", background_workers=False,
            audio={"input": "browser", "enabled": True, "whisper_backend": "server"})
        self.app = create_app(self.config)
        self.client = TestClient(self.app, headers={"Authorization": "Bearer " + TOKEN})
        self.device = str(uuid4()); self.request = str(uuid4())

    def tearDown(self):
        self.temp.cleanup()

    def upload(self, client, **changes):
        params = dict(request_id=self.request, device_id=self.device, recorded_at=ANCHOR)
        data = changes.pop("data", wav()); params.update(changes)
        return client.post("/api/web-node/transcriptions", params=params, content=data, headers={"Content-Type": "audio/wav"})

    def wait(self, client, status):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            response = client.get("/api/web-node/transcriptions/" + self.request)
            if response.json().get("status") == status:
                return response.json()
            time.sleep(.005)
        self.fail(response.text)

    def test_real_assets_and_metadata_do_not_probe_or_expose_credentials(self):
        with patch("ambient_calendar.web_node.WebNode.remote", side_effect=AssertionError("unexpected remote call")), self.client as client:
            page = client.get("/web-node")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Meridian Web Node", page.text)
            self.assertEqual(client.get("/static/web-node/vendor/facefinder").status_code, 200)
            config = client.get("/api/node")
            self.assertFalse(config.json()["assistant_enabled"])
            self.assertNotIn(TOKEN, config.text)
            self.assertNotIn(self.config.openclaw_token, config.text)

    def test_asr_only_does_not_enqueue_any_model_work_even_with_openclaw_engine(self):
        with patch.object(AudioService, "_transcribe_unlocked", AsyncMock(return_value="明天有什么安排？")), self.client as client:
            self.assertEqual(self.upload(client).status_code, 202)
            receipt = self.wait(client, "done")
            self.assertEqual(receipt["text"], "明天有什么安排？")
            self.assertEqual(client.get("/api/state").json()["transcripts"], [])
            self.assertEqual(client.app.state.service.db.all("SELECT * FROM browser_audio_requests"), [])
            self.assertEqual(self.upload(client).json()["request_id"], self.request)
            self.assertEqual(self.upload(client, data=wav(2)).status_code, 409)

    def test_report_classifier_uses_only_the_configured_model_and_question(self):
        body = {"text": "明儿个我会很忙吗", "recorded_at": ANCHOR, "processor": "calendar-node"}
        self.config.web_node = {
            "assistant_enabled": True, "defaults": {"assistant": "calendar-node"},
            "processors": [{"id": "calendar-node", "roles": ["assistant"], "url": "http://127.0.0.1:8000"}]}
        self.config.engine = "demo"  # standalone relay
        app = create_app(self.config)
        responses = [{"day": "明天"}, {"day": "非查询"}, {"day": "需确认"},
                     {"day": "明天", "tool": "create_item"}, "timeout"]
        def model(request):
            self.assertEqual(str(request.url), "http://127.0.0.1:11436/api/chat")
            data = json.loads(request.content)
            self.assertFalse(data["think"])
            self.assertNotIn("tools", data)
            self.assertNotIn("authorization", request.headers)
            self.assertEqual([m["role"] for m in data["messages"]], ["system", "user"])
            self.assertEqual(data["messages"][1]["content"], body["text"])
            answer = responses.pop(0)
            if answer == "timeout":
                raise httpx.ReadTimeout("slow")
            return httpx.Response(200, json={"message": {"content": json.dumps(answer)}})
        app.state.web_node.transport = httpx.MockTransport(model)
        url = "/api/web-node/agenda-intent"
        with patch("ambient_calendar.quick_event.configured", return_value=True), \
                TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as client:
            self.assertTrue(client.get("/api/web-node/config").json()["capabilities"]["agenda_intent"])
            self.assertEqual(client.post(url, json=dict(body, processor="unlisted")).status_code, 422)
            self.assertEqual(client.post(url, json=dict(body, recorded_at="2026-12-31")).status_code, 422)
            self.assertEqual(client.post(url, json=body, headers={"Authorization": ""}).status_code, 401)
            self.assertEqual(client.post(url, json=body).json(), {"kind": "agenda", "day": "2026-11-27"})
            body["text"] = "明天下午参加讨论"
            self.assertEqual(client.post(url, json=body).json(), {"kind": "continue"})
            body["text"] = "哪天有空"
            for kind in ("clarify", "unavailable", "unavailable"):
                self.assertEqual(client.post(url, json=body).json(), {"kind": kind})
            self.assertFalse(responses)
            body["text"] = "明天和后天都有什么"
            self.assertEqual(client.post(url, json=body).json(), {"kind": "clarify"})
            body["text"] = "明天有课"
            self.assertEqual(client.post(url, json=body).json(), {"kind": "continue"})
            body["text"] = "明晚六点到八点二十我有课吗"
            responses.append({"day": "非查询"})
            self.assertEqual(client.post(url, json=body).json(), {"kind": "clarify"})
            for table in ("transcripts", "web_request_receipts", "items"):
                self.assertFalse(app.state.service.db.all("SELECT * FROM " + table))

    def test_read_model_disabled_for_unverified_profile_or_other_processor(self):
        body = {"text": "明天忙吗", "recorded_at": ANCHOR}
        route = "/api/web-node/agenda-intent"
        with patch("ambient_calendar.agenda_intent.interpret", side_effect=AssertionError("unexpected inference")), \
                self.client as client:
            self.assertEqual(client.post(route, json=body).status_code, 503)
            node = self.app.state.web_node
            node.settings["assistant_enabled"] = True
            node.processors["another"] = {"roles": ["assistant"], "url": "http://calendar.test"}
            with patch("ambient_calendar.quick_event.configured", return_value=True):
                self.assertEqual(client.post(route, json=dict(body, processor="another")).status_code, 503)
            with patch("ambient_calendar.quick_event.configured", return_value=False):
                self.assertEqual(client.post(route, json=body).status_code, 503)

    def test_known_subtitle_hallucinations_do_not_become_wake_text(self):
        with patch.object(AudioService, "_transcribe_unlocked", AsyncMock(return_value="谢谢观看")), self.client as client:
            self.upload(client)
            self.assertEqual(self.wait(client, "done")["text"], "")

    def test_backpressure_and_explicit_cancellation(self):
        async def blocked(*args):
            await asyncio.sleep(3600)
        with patch.object(AudioService, "_transcribe_unlocked", AsyncMock(side_effect=blocked)), self.client as client:
            self.assertEqual(self.upload(client).status_code, 202)
            self.wait(client, "transcribing")
            self.assertEqual(self.upload(client, request_id=str(uuid4())).status_code, 429)
            self.assertEqual(client.delete("/api/web-node/transcriptions/" + self.request).json()["status"], "cancelled")
            self.assertEqual(self.upload(client, request_id=str(uuid4())).status_code, 202)

    def test_shared_recognizer_wait_is_reported_as_queued(self):
        async def blocked(*args):
            await asyncio.sleep(3600)
        with patch.object(AudioService, "_transcribe_unlocked", AsyncMock(side_effect=blocked)), self.client as client:
            self.upload(client); self.wait(client, "transcribing")
            second=str(uuid4())
            self.assertEqual(self.upload(client, request_id=second, device_id=str(uuid4())).status_code,202)
            time.sleep(.02)
            self.assertEqual(client.get("/api/web-node/transcriptions/"+second).json()["status"],"queued")
            client.delete("/api/web-node/transcriptions/"+self.request)
            self.request=second
            self.wait(client,"transcribing")

    def test_unknown_processor_and_malformed_input_are_rejected(self):
        with self.client as client:
            self.assertEqual(self.upload(client, processor="http://untrusted.invalid").status_code, 422)
            self.assertEqual(self.upload(client, data=b"not-wave").status_code, 422)
            self.assertEqual(self.upload(client, recorded_at="2026-11-26T23:59:00").status_code, 422)
            self.assertEqual(self.upload(client, data=b"x" * (1024*1024+1)).status_code, 413)
            self.assertEqual(client.post("/api/web-node/requests", json={"text":"明天有什么安排","recorded_at":ANCHOR,"request_id":self.request}).status_code, 503)
            self.assertEqual(client.get("/api/state").json()["transcripts"], [])

    def test_auth_origin_and_lease(self):
        with self.client as client:
            self.assertEqual(client.get("/api/node", headers={"Authorization":""}).status_code, 401)
            self.assertEqual(client.get("/api/node", headers={"Origin":"https://wrong.invalid"}).status_code, 403)
            payload = dict(device_id=self.device, name="课程 iPad", phase="wake", presence="present", camera=True, microphone=True,
                           target={"x":.5,"y":.4,"size":.2})
            self.assertEqual(client.post("/api/web-node/heartbeat", json=payload).status_code, 200)
            state = client.get("/api/state").json()["web_nodes"][0]
            self.assertEqual(state["name"], "课程 iPad")
            self.assertTrue(state["online"])
            seen = self.app.state.web_node.devices[self.device]["seen"]
            with patch("ambient_calendar.web_node.clock.monotonic", return_value=seen+30):
                device = self.app.state.web_node.device_list()[0]
                self.assertFalse(device["online"])
                self.assertIsNone(device["target"])
            payload["target"]["x"] = 4
            self.assertEqual(client.post("/api/web-node/heartbeat", json=payload).status_code, 422)

    def test_configured_processor_roles_are_an_allowlist(self):
        self.config.web_node={"processors":[{"id":"speech-board","name":"Jetson Speech","url":"http://100.100.1.2:8000","roles":["speech"],"token_env":"FAKE_WEB_TEST_TOKEN"}]}
        app=create_app(self.config)
        with TestClient(app, headers={"Authorization":"Bearer "+TOKEN}) as client:
            config=client.get("/api/web-node/config").json()
            self.assertEqual(config["processors"][1]["status"], "configured")
            self.assertEqual(client.get("/api/web-node/agenda?processor=speech-board").status_code,422)

    def test_routing_to_separate_nodes_keeps_tokens_server_side_and_model_gate_closed(self):
        self.config.web_node={"processors":[
            {"id":"speech-a","url":"http://speech.test","roles":["speech"],"token_env":"REMOTE_WEBNODE_TEST_TOKEN"},
            {"id":"calendar-a","url":"http://calendar.test","roles":["calendar","assistant"],"token_env":"REMOTE_WEBNODE_TEST_TOKEN"},
        ],"defaults":{"speech":"speech-a","calendar":"calendar-a"}}
        app=create_app(self.config); calls=[]
        def handler(request):
            calls.append(str(request.url))
            self.assertEqual(request.headers["authorization"],"Bearer server-side-token")
            if request.url.host=="speech.test":
                self.assertEqual(request.url.path,"/api/web-node/transcriptions")
                self.assertTrue(request.content.startswith(b"RIFF"))
                return httpx.Response(202,json={"status":"done","text":"明天有什么安排？"})
            self.assertEqual(request.url.path,"/api/state")
            return httpx.Response(200,json={"settings":{"timezone":"Asia/Shanghai"},"items":[
                {"id":"from-calendar-a","kind":"task","title":"远端只读测试","status":"active","due_at":"2026-11-27T08:00:00+08:00"}]})
        app.state.web_node.transport=httpx.MockTransport(handler)
        with patch.dict("os.environ",{"REMOTE_WEBNODE_TEST_TOKEN":"server-side-token"}), \
             patch.object(AudioService,"_transcribe",side_effect=AssertionError("must use the configured speech node")), \
             TestClient(app,headers={"Authorization":"Bearer "+TOKEN}) as client:
            self.assertEqual(self.upload(client,processor="speech-a").status_code,202)
            self.assertEqual(self.wait(client,"done")["text"],"明天有什么安排？")
            result=client.get("/api/web-node/agenda",params={"processor":"calendar-a","day":"tomorrow","recorded_at":ANCHOR})
            self.assertEqual(result.json()["items"][0]["id"],"from-calendar-a")
            count=len(calls)
            self.assertEqual(client.post("/api/web-node/requests",json={"text":"修改日程","recorded_at":ANCHOR,"request_id":str(uuid4()),"processor":"calendar-a"}).status_code,503)
            self.assertEqual(len(calls),count)
            self.assertNotIn("server-side-token",client.get("/api/node").text)

    def test_device_cookie_is_scoped_expires_and_can_be_revoked(self):
        with self.client as client:
            response=client.post("/api/web-node/session",json={"device_id":self.device,"name":"测试手机"})
            self.assertEqual(response.status_code,200)
            cookie=response.headers["set-cookie"]
            self.assertIn("HttpOnly",cookie)
            self.assertIn("SameSite=strict",cookie)
            self.assertIn("Path=/api/web-node/",cookie)
            token=client.cookies.get(SESSION_COOKIE)
            row=self.app.state.service.db.one("SELECT * FROM web_sessions")
            self.assertNotEqual(token,row["digest"])
            client.headers.pop("authorization")
            self.assertEqual(client.get("/api/web-node/config").status_code,200)
            # Even an explicitly supplied valid device cookie cannot authorize admin APIs.
            self.assertEqual(client.get("/api/state",headers={"Cookie":SESSION_COOKIE+"="+token}).status_code,401)
            self.assertEqual(client.post("/api/web-node/session",json={"device_id":self.device}).status_code,401)
            self.assertEqual(client.get("/api/web-node/config",headers={"Origin":"https://wrong.invalid"}).status_code,403)
            with patch("ambient_calendar.web_node.clock.time",return_value=row["expires_at"]+1):
                self.assertFalse(self.app.state.web_node.authenticate_session(token))
            self.assertEqual(client.delete("/api/web-node/session").status_code,200)
            self.assertFalse(self.app.state.web_node.authenticate_session(token))
            self.assertEqual(client.get("/api/web-node/config").status_code,401)

    def test_device_session_survives_restart_but_not_access_token_rotation(self):
        node=self.app.state.web_node
        token=node.create_session(WebSessionInput(device_id=self.device,name="测试手机"))
        restarted=create_app(self.config)
        self.assertTrue(restarted.state.web_node.authenticate_session(token))
        self.config.app_token="rotated-local-test-token-no-real-access"
        self.assertFalse(restarted.state.web_node.authenticate_session(token))
        restarted.state.service.db.close()

    def test_real_receipt_recovery_supports_existing_node_and_stable_id(self):
        self.config.web_node={"assistant_enabled":True,"processors":[
            {"id":"calendar-a","url":"http://calendar.test","roles":["calendar","assistant"],"token_env":"REMOTE_WEBNODE_TEST_TOKEN"}]}
        app=create_app(self.config);calls=[];remote_id=uuid4().hex
        body={"text":"把测试周会改到下午三点","recorded_at":ANCHOR,"request_id":self.request,"processor":"calendar-a"}
        row={"id":remote_id,"status":"processed","result":"已修改","idempotency_key":"web-node:"+self.request,
             "actions":[{"action":"update","item_id":"test-event","title":"测试周会"}],"text":"private source"}
        def handler(request):
            calls.append((request.method,request.url.path))
            self.assertEqual(request.headers["authorization"],"Bearer server-side-token")
            if request.method=="POST":return httpx.Response(202,json={"id":remote_id,"status":"queued"})
            if request.url.path=="/api/state":return httpx.Response(200,json={"transcripts":[row]})
            return httpx.Response(404,json={"detail":"Not Found"})
        app.state.web_node.transport=httpx.MockTransport(handler)
        with patch.dict("os.environ",{"REMOTE_WEBNODE_TEST_TOKEN":"server-side-token"}), TestClient(app,headers={"Authorization":"Bearer "+TOKEN}) as client:
            self.assertEqual(client.post("/api/web-node/requests",json=body).status_code,202)
            # A lost POST response is resolved by receipt, never by creating a new request ID.
            receipt=client.get("/api/web-node/receipts/"+self.request)
            self.assertEqual(receipt.json()["actions"][0]["action"],"update")
            polled=client.get("/api/web-node/requests/"+remote_id+"?processor=calendar-a")
            self.assertEqual(polled.json()["id"], remote_id)
            self.assertNotIn("text",receipt.json())
            self.assertEqual(client.post("/api/web-node/requests",json=body).status_code,202)
            self.assertEqual(sum(method=="POST" for method,_ in calls),1)
            self.assertEqual(client.post("/api/web-node/requests",json=dict(body,text="different content")).status_code,409)

    def test_local_transcript_with_compact_uuid_survives_route_parsing(self):
        with self.client as client:
            added=client.post("/api/transcripts",json={"text":"测试事项","idempotency_key":self.request})
            item=added.json()
            response=client.get("/api/transcripts/"+item["id"])
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["id"], item["id"])

    def test_receipt_finds_submission_when_upstream_response_was_lost(self):
        self.config.web_node={"assistant_enabled":True,"processors":[
            {"id":"calendar-a","url":"http://calendar.test","roles":["assistant"],"token_env":"REMOTE_WEBNODE_TEST_TOKEN"}]}
        app=create_app(self.config);remote_id=str(uuid4());submitted=[]
        def handler(request):
            if request.method=="POST":
                submitted.append(True)
                raise httpx.ReadTimeout("response lost",request=request)
            if request.url.path=="/api/state":
                return httpx.Response(200,json={"transcripts":[{"id":remote_id,"status":"processed","idempotency_key":"web-node:"+self.request,"actions":[]}]})
            return httpx.Response(404)
        app.state.web_node.transport=httpx.MockTransport(handler)
        with TestClient(app,headers={"Authorization":"Bearer "+TOKEN}) as client:
            body={"text":"测试请求","recorded_at":ANCHOR,"request_id":self.request,"processor":"calendar-a"}
            self.assertEqual(client.post("/api/web-node/requests",json=body).status_code,502)
            receipt=client.get("/api/web-node/receipts/"+self.request)
            self.assertEqual(receipt.status_code,200)
            self.assertEqual(receipt.json()["id"],remote_id)
            self.assertEqual(len(submitted),1)

    def test_phone_event_is_visible_in_the_mac_snapshot(self):
        self.app.state.web_node.settings["assistant_enabled"] = True
        async def create_event(transcript):
            self.app.state.service.apply_tool("create_item", {
                "source_transcript_id": transcript["id"], "request_id": transcript["id"]+":0",
                "kind": "event", "title": "测试会议", "start_at": "2026-11-27T14:30:00+08:00",
                "end_at": "2026-11-27T15:00:00+08:00"})
            return {"status": "processed"}
        with self.client as client, patch("ambient_calendar.semantic.OpenClawEngine.process", side_effect=create_event):
            body = dict(text="明天 14:30 到 15:00 开测试会议", recorded_at=ANCHOR, request_id=self.request)
            submitted = client.post("/api/web-node/requests", json=body)
            self.assertEqual(submitted.status_code, 202, submitted.text)
            client.portal.call(self.app.state.service.process_next)
            result = client.get("/api/web-node/receipts/"+self.request).json()
            snapshot = client.get("/api/state").json()
            self.assertEqual(result["actions"][0]["action"], "create")
            self.assertEqual(result["actions"][0]["item_id"], snapshot["items"][0]["id"])
            self.assertEqual(snapshot["transcripts"][0]["text"], body["text"])
            self.assertEqual(snapshot["items"][0]["status"], "active")
            self.assertTrue(snapshot["items"][0]["end_at"])

    def test_home_screen_assets_are_separate_from_private_api_cache(self):
        with self.client as client:
            manifest=client.get("/static/web-node/manifest.webmanifest").json()
            self.assertEqual(manifest["display"],"standalone")
            self.assertEqual(manifest["start_url"],"/web-node/")
            worker=client.get("/web-node/sw.js")
            self.assertEqual(worker.status_code,200)
            self.assertEqual(worker.headers["service-worker-allowed"],"/web-node/")
            self.assertIn("url.pathname.startsWith('/api/')",worker.text)


class AgendaTests(unittest.TestCase):
    def test_model_date_is_anchored_and_cannot_override_an_explicit_day(self):
        def resolve(label, text):
            return resolve_day(label, text, "2026-12-31T15:59:59Z", "Asia/Shanghai")
        self.assertEqual(resolve("明天", "明天怎么样"), "2027-01-01")
        self.assertEqual(resolve("下周一", "下礼拜一我下午有空吗"), "2027-01-04")
        self.assertEqual(resolve("周日", "周天我忙吗"), "2027-01-03")
        self.assertEqual(resolve("后天", "后天有什么"), "2027-01-02")
        self.assertIsNone(resolve("今天", "明天怎么样"))
        self.assertIsNone(resolve("明天", "今天和明天都有什么"))
        self.assertIsNone(resolve("明天", "大后天有什么安排"))
        self.assertIsNone(resolve("2032-01-02", "我什么时候有空"))

    def test_sidecar_cannot_start_existing_calendar_workers_or_sync(self):
        with patch("ambient_calendar.web_node_main.Config.from_env", return_value=Config(engine="openclaw",openclaw_token="unused",app_token=TOKEN)), \
             patch.dict("os.environ", {"WEB_NODE_DATA_DIR":"isolated-web-data"}):
            config=configuration()
        self.assertFalse(config.background_workers)
        self.assertEqual(config.web_node["default_output"],"simulation")
        self.assertEqual(config.engine,"demo")
        self.assertEqual(config.calendar_mode,"local")
        self.assertEqual(config.data_dir,Path("isolated-web-data"))

    def test_recording_time_timezone_overlap_and_projection(self):
        items=[
            dict(id="overnight",kind="event",title="跨午夜",status="active",start_at="2026-11-26T23:00:00+08:00",end_at="2026-11-27T01:00:00+08:00",source_text="private source"),
            dict(id="deadline",kind="task",title="报告",status="active",due_at="2026-11-27T20:00:00+08:00"),
            dict(id="ended",kind="task",title="已取消",status="cancelled",due_at="2026-11-27T20:00:00+08:00"),
            dict(id="unknown",kind="event",title="待定",status="needs_clarification",scheduled_date="2026-11-27"),
        ]
        result=agenda_for(items,"tomorrow",ANCHOR,"Asia/Shanghai")
        self.assertEqual(result["date"],"2026-11-27")
        self.assertEqual({item["id"] for item in result["items"]},{"overnight","deadline","unknown"})
        self.assertTrue(all("source_text" not in item for item in result["items"]))
        self.assertEqual(agenda_for(items,"today",ANCHOR,"America/Los_Angeles")["date"],"2026-11-26")


if __name__ == "__main__":
    unittest.main()
