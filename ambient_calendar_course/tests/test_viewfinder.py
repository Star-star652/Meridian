"""The viewer sees only an opted-in frame, never a phone or actuator credential."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from ambient_calendar.config import Config
from ambient_calendar.main import create_app

PHONE = "/api/web-node/finder/"
VIEW = "/viewfinder/live"
START = "/api/viewfinder/launch"


class ViewfinderTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        config = Config(data_dir=Path(temp), background_workers=False, app_token="fixture",
                        web_node={"base_follow": True})
        self.client = self.enterContext(TestClient(create_app(config)))
        self.mac = {"Authorization": "Bearer fixture"}
        self.device = str(uuid4())
        self.client.post("/api/web-node/session", json={"device_id": self.device},
                         headers=self.mac).raise_for_status()

    def claim(self):
        ticket = self.client.post(START, headers=self.mac).raise_for_status().json()
        result = self.client.post("/viewfinder/claim", json=ticket).raise_for_status()
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(self.client.post("/viewfinder/claim", json=ticket).status_code, 401)
        self.auth = {"Authorization": "Bearer " + result.json()["token"]}
        self.code = result.json()["code"]
        return self.auth

    def start(self):
        self.claim()
        consent = dict(device_id=self.device, run_id=None, code=self.code)
        self.grant = self.client.post(PHONE+"start", json=consent).raise_for_status().json()
        self.assertEqual(self.client.post(PHONE+"start", json=consent).status_code, 409)
        self.data = dict(**self.grant, presence="present", target=dict(x=.8, y=.4, size=.22),
                         captured_ms=15, image="data:image/jpeg;base64,/9j/2Q==")

    def test_separate_scopes(self):
        self.assertEqual(self.client.post(START).status_code, 401)
        self.assertEqual(self.client.get(VIEW, headers=self.mac).status_code, 401)
        self.assertIsNone(self.client.get(PHONE+"available").json()["code"])
        self.claim()
        self.assertEqual(self.client.post(START, headers=self.auth).status_code, 401)
        self.assertEqual(self.client.get(VIEW, headers=dict(self.auth, Origin="https://other")).status_code, 403)
        self.assertEqual(self.client.post(PHONE+"start", json=dict(code=self.code,
                         device_id=str(uuid4()))).status_code, 403)
        self.assertEqual(self.client.post("/viewfinder/claim", content=b"x"*257).status_code, 413)

    def test_latest_only_stop_and_replace(self):
        self.start()
        self.assertEqual(self.client.post(PHONE+"frame", json=dict(self.data, image="invalid")).status_code, 422)
        self.assertEqual(self.client.post(PHONE+"frame", json=dict(self.data, captured_ms=600)).status_code, 422)
        for x in [.2, .8]:
            self.data["target"]["x"] = x
            self.client.post(PHONE+"frame", json=self.data).raise_for_status()
        result = self.client.get(VIEW, headers=self.auth).json()
        self.assertEqual(result["frame"]["target"]["x"], .8)
        self.assertEqual(result["frame"]["base"], "off")
        self.assertTrue(self.client.get(PHONE+"available").json()["receiving"])
        self.client.post(PHONE+"stop", json=self.grant).raise_for_status()
        self.assertIsNone(self.client.get(VIEW, headers=self.auth).json()["frame"])
        self.start()
        old = self.auth
        self.claim()
        self.assertEqual(self.client.get(VIEW, headers=old).status_code, 401)
        self.assertEqual(self.client.post(PHONE+"frame", json=self.data).status_code, 409)
        self.client.delete(VIEW, headers=self.auth).raise_for_status()
        self.assertIsNone(self.client.get(PHONE+"available").json()["code"])

    def test_frame_and_viewer_expire_independently(self):
        with patch("ambient_calendar.viewfinder.VIEWER_TTL", .30), patch("ambient_calendar.viewfinder.FRAME_TTL", .08):
            self.start()
            self.client.post(PHONE+"frame", json=self.data).raise_for_status()
            time.sleep(.12)
            self.assertIsNone(self.client.get(VIEW, headers=self.auth).json()["frame"])
            time.sleep(.32)
            self.assertIsNone(self.client.get(PHONE+"available").json()["code"])
            self.assertEqual(self.client.post(PHONE+"frame", json=self.data).status_code, 409)
            self.assertIsNone(self.client.get(VIEW, headers=self.auth).json()["frame"])
