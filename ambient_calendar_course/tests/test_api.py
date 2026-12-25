from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
import time
from fastapi.testclient import TestClient
from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.schemas import iso, utc_now


class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config(data_dir=Path(self.tmp.name), background_workers=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_webpage_and_local_state_render_without_external_services(self):
        with TestClient(create_app(self.config)) as client:
            self.assertEqual(client.get("/").status_code, 200)
            self.assertIn("text/html", client.get("/").headers["content-type"])
            state = client.get("/api/state").json()
            self.assertEqual(state["items"], [])
            self.assertEqual(state["settings"]["engine"], "demo")
            self.assertFalse(state["audio"]["ambient"])

    def test_auth_and_same_origin(self):
        self.config.app_token = "a-secure-test-token-with-32-chars"
        with TestClient(create_app(self.config)) as client:
            self.assertEqual(client.get("/api/state").status_code, 401)
            headers = {"Authorization": "Bearer " + self.config.app_token}
            self.assertEqual(client.get("/api/state", headers=headers).status_code, 200)
            self.assertEqual(client.post("/api/sync", headers=dict(headers, Origin="https://elsewhere.invalid")).status_code, 403)

    def test_invalid_event_and_naive_dates_rejected(self):
        with TestClient(create_app(self.config)) as client:
            self.assertEqual(client.post("/api/items", json={"title": "缺少时间"}).status_code, 422)
            self.assertEqual(client.post("/api/items", json={"title": "无时区", "start_at": "2026-11-17T15:00:00", "end_at": "2026-11-17T16:00:00"}).status_code, 422)

    def test_crud_versions_and_undo_through_http(self):
        with TestClient(create_app(self.config)) as client:
            item = client.post("/api/items", json={"kind": "task", "title": "报告", "due_at": iso(utc_now()+timedelta(days=1))}).json()
            changed = client.patch("/api/items/"+item["id"], json={"expected_version": 1, "title": "修改报告"})
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(client.post("/api/items/"+item["id"]+"/cancel", json={"expected_version": 1}).status_code, 409)
            history = client.get("/api/state").json()["history"][0]
            restored = client.post("/api/history/"+history["id"]+"/undo", json={}).json()
            self.assertEqual(restored["title"], "报告")

    def test_create_keeps_legacy_default_and_honors_explicit_reminder(self):
        due = utc_now() + timedelta(days=1)
        with TestClient(create_app(self.config)) as client:
            response = client.post("/api/items", json={"kind": "task", "title": "默认提醒", "due_at": iso(due)})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["remind_at"], iso(due))
            self.assertEqual(response.json()["reminder_offset_seconds"], 0)
            explicit = client.post("/api/items?default_reminder=false", json={
                "kind": "task", "title": "明确提醒", "due_at": iso(due),
                "remind_at": iso(due - timedelta(minutes=10)),
            })
            self.assertEqual(explicit.status_code, 201)
            self.assertEqual(explicit.json()["remind_at"], iso(due - timedelta(minutes=10)))
            self.assertEqual(explicit.json()["reminder_offset_seconds"], 600)

    def test_create_without_reminder_is_atomic_and_stays_off_after_reschedule(self):
        due = utc_now() + timedelta(days=1)
        with TestClient(create_app(self.config)) as client:
            response = client.post("/api/items?default_reminder=false", json={
                "kind": "task", "title": "无提醒事项", "due_at": iso(due),
            })
            self.assertEqual(response.status_code, 201)
            item = response.json()
            self.assertIsNone(item["remind_at"])
            self.assertIsNone(item["reminder_offset_seconds"])
            self.assertEqual(item["version"], 1)
            self.assertEqual(len(client.get("/api/state").json()["history"]), 1)
            service = client.app.state.service
            self.assertEqual(service.db.all("SELECT * FROM reminders"), [])
            changed = client.patch("/api/items/" + item["id"], json={
                "expected_version": 1, "due_at": iso(due + timedelta(hours=1)),
            })
            self.assertEqual(changed.status_code, 200)
            self.assertIsNone(changed.json()["remind_at"])
            self.assertIsNone(changed.json()["reminder_offset_seconds"])
            self.assertEqual(service.collect_due(due + timedelta(days=1)), [])

    def test_duplicate_create_with_reminder_disabled_preserves_original(self):
        due = utc_now() + timedelta(days=1)
        payload = {"kind": "task", "title": "已有提醒事项", "due_at": iso(due)}
        with TestClient(create_app(self.config)) as client:
            original = client.post("/api/items", json={**payload, "remind_at": iso(due - timedelta(minutes=10))}).json()
            repeated = client.post("/api/items?default_reminder=false", json=payload)
            self.assertEqual(repeated.status_code, 201)
            self.assertEqual(repeated.json(), original)
            state = client.get("/api/state").json()
            self.assertEqual(len(state["items"]), 1)
            self.assertEqual(len(state["history"]), 1)
            self.assertEqual(state["items"][0]["remind_at"], iso(due - timedelta(minutes=10)))
            self.assertEqual(state["items"][0]["version"], 1)

    def test_missing_hardware_is_explicit_not_fake_recording(self):
        with TestClient(create_app(self.config)) as client:
            response = client.post("/api/audio/ambient", json={"enabled": True})
            state = client.get("/api/state").json()
            self.assertFalse(state["audio"]["ambient"])
            self.assertIn(response.status_code, (200, 503))
            self.assertTrue(state["audio"].get("error") or not state["audio"]["available"])

    def test_demo_reminder_is_a_real_persisted_task(self):
        with TestClient(create_app(self.config)) as client:
            response = client.post("/api/demo/reminder", json={})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["sync_status"], "local_only")
            service = client.app.state.service
            notifications = service.collect_due(utc_now()+timedelta(seconds=21))
            self.assertEqual(len(notifications), 1)
            response = client.post("/api/notifications/"+notifications[0]["id"]+"/ack", json={})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(client.get("/api/state").json()["notifications"][0]["acknowledged"])

    def test_network_listener_requires_token(self):
        with self.assertRaises(ValueError):
            Config(host="0.0.0.0").validate()

    def test_background_worker_runs_real_wall_clock_reminder(self):
        self.config.background_workers = True
        self.config.scheduler_seconds = 0.05
        with TestClient(create_app(self.config)) as client:
            item = client.post("/api/items", json={"kind": "task", "title": "计时验证", "due_at": iso(utc_now()+timedelta(seconds=0.3))}).json()
            deadline = time.monotonic() + 3
            notifications = []
            while time.monotonic() < deadline:
                notifications = client.get("/api/state").json()["notifications"]
                if notifications:
                    break
                time.sleep(0.05)
            self.assertEqual(len(notifications), 1)
            self.assertEqual(notifications[0]["item_id"], item["id"])


if __name__ == "__main__":
    unittest.main()
