"""Credential-free integration boundary tests (stdlib unittest + httpx)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import httpx

from ambient_calendar.google_calendar import (
    GoogleCalendar, GoogleCalendarConflict, GoogleCalendarError, TOKEN_URL,
)


ITEM = {
    "id": "0123456789abcdef0123456789abcdef", "calendar_generation": 0,
    "kind": "event", "status": "active", "title": "实验室讨论",
    "start_at": "2026-11-18T15:00:00+08:00", "end_at": "2026-11-18T15:30:00+08:00",
    "source_text": "This complete transcript must remain local.",
}
EVENT_ID = "ac0123456789abcdef0123456789abcdefg0"


class CalendarIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.token_file = Path(self.temp.name) / "google_token.json"
        self.token = {
            "token": "unit-test-access-not-a-credential",
            "refresh_token": "unit-test-refresh-not-a-credential",
            "client_id": "unit-test-client", "client_secret": "unit-test-secret",
            "token_uri": TOKEN_URL,
            "expiry": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }
        self.token_file.write_text(json.dumps(self.token), encoding="utf-8")
        self.config = {"calendar_id": "unit-test@group.calendar.google.com",
                       "token_file": str(self.token_file), "timezone": "Asia/Shanghai"}
        self.calls = []

    def tearDown(self):
        self.temp.cleanup()

    def adapter(self, handler):
        def recording(request):
            self.calls.append(request)
            return handler(request)
        return GoogleCalendar(self.config, transport=httpx.MockTransport(recording))

    @staticmethod
    def resource(**overrides):
        value = {
            "id": EVENT_ID, "etag": '"v1"', "status": "confirmed",
            "summary": "Original title", "htmlLink": "https://calendar.google.com/test-event",
            "extendedProperties": {"private": {"ambient_item_id": ITEM["id"], "ambient_generation": "0"}},
        }
        value.update(overrides)
        return value

    def test_primary_calendar_and_account_email_rejected(self):
        for calendar_id in ("primary", "person@example.com", "", "x@group.calendar.google.com/escape"):
            with self.subTest(calendar_id=calendar_id), self.assertRaises(GoogleCalendarError):
                GoogleCalendar({**self.config, "calendar_id": calendar_id})

    def test_event_id_stable_and_generation_cannot_target_unrelated_event(self):
        self.assertEqual(GoogleCalendar.event_id(ITEM), EVENT_ID)
        self.assertEqual(GoogleCalendar.event_id({**ITEM, "calendar_generation": 2}), EVENT_ID[:-1] + "2")
        with self.assertRaises(GoogleCalendarConflict):
            GoogleCalendar.event_id({**ITEM, "google_event_id": "unrelated"})
        for invalid in (-1, True, "1"):
            with self.subTest(generation=invalid), self.assertRaises(GoogleCalendarError):
                GoogleCalendar.event_id({**ITEM, "calendar_generation": invalid})

    async def test_insert_keeps_transcript_local_and_sends_no_invitation(self):
        def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["Authorization"], "Bearer " + self.token["token"])
            body = json.loads(request.content)
            self.assertEqual(body["id"], EVENT_ID)
            self.assertEqual(body["summary"], ITEM["title"])
            self.assertNotIn("attendees", body)
            self.assertNotIn(ITEM["source_text"], request.content.decode())
            self.assertEqual(body["reminders"], {"useDefault": False})
            return httpx.Response(201, json=self.resource())
        result = await self.adapter(handler).sync_item(ITEM)
        self.assertEqual(result["event_id"], EVENT_ID)
        self.assertEqual(result["etag"], '"v1"')

    async def test_duplicate_insert_reads_and_conditionally_patches_same_id(self):
        def handler(request):
            if request.method == "POST":
                return httpx.Response(409, json={"error": "duplicate"})
            self.assertTrue(request.url.path.endswith(EVENT_ID))
            if request.method == "GET":
                return httpx.Response(200, json=self.resource())
            self.assertEqual(request.method, "PATCH")
            self.assertEqual(request.headers["If-Match"], '"v1"')
            return httpx.Response(200, json=self.resource(etag='"v2"'))
        result = await self.adapter(handler).sync_item(ITEM)
        self.assertEqual([x.method for x in self.calls], ["POST", "GET", "PATCH"])
        self.assertEqual(result["etag"], '"v2"')

    async def test_lost_patch_response_is_recovered_without_rewriting(self):
        adapter = self.adapter(lambda request: httpx.Response(200, json=self.resource(
            **adapter._event_body(ITEM), etag='"v2"')))
        result = await adapter.sync_item({**ITEM, "google_event_id": EVENT_ID, "google_etag": '"v1"'})
        self.assertEqual(result["etag"], '"v2"')
        self.assertEqual([x.method for x in self.calls], ["GET"])

    async def test_independent_google_edit_is_not_overwritten(self):
        adapter = self.adapter(lambda request: httpx.Response(200, json=self.resource(etag='"edited"')))
        with self.assertRaises(GoogleCalendarConflict):
            await adapter.sync_item({**ITEM, "google_event_id": EVENT_ID, "google_etag": '"old"'})
        self.assertEqual([x.method for x in self.calls], ["GET"])

    async def test_inflight_etag_conflict_is_reported(self):
        def handler(request):
            return httpx.Response(200, json=self.resource()) if request.method == "GET" else httpx.Response(412)
        with self.assertRaises(GoogleCalendarConflict):
            await self.adapter(handler).sync_item({**ITEM, "google_event_id": EVENT_ID, "google_etag": '"v1"'})

    async def test_foreign_or_invited_event_refused(self):
        for change in ({"extendedProperties": {}}, {"attendees": [{"email": "nobody@example.invalid"}]}):
            with self.subTest(change=change):
                self.calls.clear()
                with self.assertRaises(GoogleCalendarConflict):
                    await self.adapter(lambda request: httpx.Response(200, json=self.resource(**change))).sync_item(
                        {**ITEM, "google_event_id": EVENT_ID})
                self.assertEqual([x.method for x in self.calls], ["GET"])

    async def test_active_tombstone_requires_new_generation(self):
        def handler(request):
            if request.method == "POST":
                return httpx.Response(409)
            return httpx.Response(200, json={"id": EVENT_ID, "status": "cancelled"})
        with self.assertRaisesRegex(GoogleCalendarConflict, "generation"):
            await self.adapter(handler).sync_item(ITEM)

    async def test_absent_cancel_is_idempotent(self):
        for code in (404, 410):
            with self.subTest(code=code):
                result = await self.adapter(lambda request: httpx.Response(code)).sync_item({**ITEM, "status": "cancelled"})
                self.assertEqual(result, {"event_id": EVENT_ID, "event_url": None, "etag": None})

    async def test_cancel_complete_and_clarification_remove_projection(self):
        for status in ("cancelled", "completed", "needs_clarification"):
            with self.subTest(status=status):
                self.calls.clear()
                def handler(request):
                    if request.method == "GET":
                        return httpx.Response(200, json=self.resource())
                    self.assertEqual(request.method, "DELETE")
                    self.assertEqual(request.headers["If-Match"], '"v1"')
                    return httpx.Response(204)
                result = await self.adapter(handler).sync_item({**ITEM, "status": status, "start_at": None, "end_at": None})
                self.assertEqual(result["event_id"], EVENT_ID)
                self.assertIsNone(result["event_url"])
                self.assertEqual([x.method for x in self.calls], ["GET", "DELETE"])

    async def test_invalid_event_interval_does_not_reach_network(self):
        def handler(request):
            self.fail("Invalid timestamps must fail before a network call")
        for change in ({"start_at": None}, {"start_at": "2026-11-18T15:00:00"}, {"end_at": ITEM["start_at"]}):
            with self.subTest(change=change), self.assertRaises(GoogleCalendarError):
                await self.adapter(handler).sync_item({**ITEM, **change})

    async def test_refresh_saved_locally_before_calendar_write(self):
        self.token["expiry"] = "2000-01-01T00:00:00Z"
        self.token_file.write_text(json.dumps(self.token), encoding="utf-8")
        def handler(request):
            if str(request.url) == TOKEN_URL:
                self.assertNotIn("Authorization", request.headers)
                return httpx.Response(200, json={"access_token": "unit-test-refreshed", "expires_in": 3600})
            self.assertEqual(request.headers["Authorization"], "Bearer unit-test-refreshed")
            return httpx.Response(201, json=self.resource())
        await self.adapter(handler).sync_item(ITEM)
        saved = json.loads(self.token_file.read_text())
        self.assertEqual(saved["token"], "unit-test-refreshed")
        self.assertEqual(saved["refresh_token"], self.token["refresh_token"])
        if os.name == "posix":
            self.assertEqual(self.token_file.stat().st_mode & 0o777, 0o600)

    async def test_401_refreshes_once_and_retries_identical_id(self):
        posts = []
        def handler(request):
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "refreshed", "expires_in": 3600})
            posts.append(json.loads(request.content))
            return httpx.Response(401) if len(posts) == 1 else httpx.Response(201, json=self.resource())
        await self.adapter(handler).sync_item(ITEM)
        self.assertEqual(posts[0], posts[1])

    async def test_network_failure_or_auth_failure_never_returns_success(self):
        def offline(request):
            raise httpx.ConnectError("unit-test failure", request=request)
        with self.assertRaisesRegex(GoogleCalendarError, "pending"):
            await self.adapter(offline).sync_item(ITEM)
        with self.assertRaises(GoogleCalendarError) as error:
            await self.adapter(lambda request: httpx.Response(403, json={"secret": self.token["token"]})).sync_item(ITEM)
        self.assertNotIn(self.token["token"], str(error.exception))


class OpenClawClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_http_boundary_preserves_auth_provenance_and_failure_semantics(self):
        module_url = (Path(__file__).resolve().parents[1] / "integrations/openclaw/client.ts").as_uri()
        program = """
import assert from 'node:assert/strict';
const {BackendClient} = await import(process.argv[1]);
const token = 'unit-test-local-token-never-real';
const client = new BackendClient({}, {APP_TOKEN:token});
const args = {source_transcript_id:'t1',request_id:'t1:create:1',title:'test'};
globalThis.fetch = async (url, options) => {
  assert.equal(url, 'http://127.0.0.1:8000/api/tools/create_item');
  assert.equal(options.method, 'POST');
  assert.equal(options.headers.Authorization, 'Bearer '+token);
  assert.equal(options.redirect,'error');
  assert.deepEqual(JSON.parse(options.body),args);
  return new Response(JSON.stringify({id:'item',sync_state:'pending'}), {status:200});
};
assert.equal((await client.call('create_item',args)).sync_state,'pending');
globalThis.fetch = async () => new Response(JSON.stringify({detail:'queued'}), {status:202});
await assert.rejects(client.call('create_item',args), /HTTP 202/);
globalThis.fetch = async () => new Response(JSON.stringify({detail:token}), {status:403});
try { await client.call('create_item',args); assert.fail('must reject'); }
catch (error) { assert.ok(!error.message.includes(token)); }
globalThis.fetch = async () => { throw new Error('network error'); };
await assert.rejects(client.call('create_item',args), /identical request_id/);
assert.throws(() => new BackendClient({backendUrl:'http://192.168.1.2:8000'}, {APP_TOKEN:token}), /loopback/);
assert.throws(() => new BackendClient({}, {APP_TOKEN:'short'}), /24 characters/);
"""
        result = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", program, module_url],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
