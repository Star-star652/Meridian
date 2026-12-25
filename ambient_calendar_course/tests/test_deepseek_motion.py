from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import httpx

from ambient_calendar import deepseek as ds, deepseek_link as link


POLICY = {"acquire": "orient", "follow": "orient", "reacquire": "orient"}


def response(content, finish="stop"):
    return httpx.Response(200, json={"choices": [{"finish_reason": finish, "message": {"content": content}}]})


@contextmanager
def session(motion=True):
    # Local pipes stand in for SSH. No secret file or real server is involved.
    script = ("from ambient_calendar.deepseek_link import serve;import sys,pathlib;"
              "serve(pathlib.Path(sys.argv[1]),sys.stdin.buffer,sys.stdout.buffer,motion=sys.argv[2]=='1')")
    with tempfile.TemporaryDirectory() as temp, patch.object(ds, "SOCKET", Path(temp) / "relay.sock"):
        with subprocess.Popen([sys.executable, "-B", "-c", script, str(ds.SOCKET), str(int(motion))],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                if child.stdout.readline() != link.READY:
                    raise RuntimeError("mock relay did not start")
                yield child
            finally:
                child.stdin.close()
                child.wait(timeout=3)


class MotionTests(unittest.TestCase):
    def test_model_rejects_partial_extra_duplicate_invalid_and_failed_replies(self):
        bad = [
            response(json.dumps(dict(POLICY, follow="hold"))),
            response('{"acquire":"orient","follow":"hold"}'),
            response(json.dumps(dict(POLICY, speed=5))),
            response('{"follow":"orient",' + json.dumps(POLICY)[1:]),
            response(json.dumps(dict(POLICY, acquire=["orient"]))),
            response(json.dumps(dict(POLICY, reacquire="wave"))),
            response(json.dumps(POLICY), "length"), response("not json"), response("[]"),
            httpx.Response(401), httpx.ReadTimeout("test timeout"),
        ]
        client = Mock()
        client.post.side_effect = bad
        for item in bad:
            with self.subTest(reply=item):
                self.assertEqual(ds.motion_completion(client, "fixture"), {})

    def test_missing_legacy_and_timed_out_sessions(self):
        with patch.object(ds, "session_start", return_value=None), patch.object(socket, "socket") as create:
            self.assertEqual(ds.request_motion_policy(), {})
            create.assert_not_called()
        with session(motion=False):
            self.assertEqual(ds.request_motion_policy(), {})
        with session(), patch.object(ds, "MOTION_TIMEOUT", 0.05):
            start = time.monotonic()
            self.assertEqual(ds.request_motion_policy(), {})
            self.assertLess(time.monotonic() - start, 0.5)

    def test_board_revalidates_mac_output(self):
        with session() as child, ThreadPoolExecutor(1) as pool:
            result = pool.submit(ds.request_motion_policy)
            self.assertRegex(child.stdout.readline(), rb"^MOTION_V1 start [0-9]+\n$")
            child.stdin.write(json.dumps(dict(POLICY, actions=[])).encode() + b"\n")
            child.stdin.flush()
            self.assertEqual(result.result(timeout=1), {})

    def test_slow_session_setup_does_not_repeat_the_model_request(self):
        calls = []

        def slow_model(request):
            calls.append(request)
            time.sleep(3.1)
            return response(json.dumps(POLICY))

        with httpx.Client(transport=httpx.MockTransport(slow_model)) as client, ThreadPoolExecutor(2) as pool:
            with session() as child:
                relay = pool.submit(link.relay, child, client, "fixture", False)
                result = pool.submit(ds.request_motion_policy)
                self.assertEqual(result.result(timeout=6), POLICY)
                self.assertEqual(len(calls), 1)
                self.assertGreater(calls[0].extensions["timeout"]["read"], 3.1)
            with self.assertRaisesRegex(SystemExit, "DISCONNECTED"):
                relay.result(timeout=1)

    def test_one_static_request_bypasses_memory_and_does_not_block_calendar(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        def send(request):
            calls.append(request)
            entered.set()
            release.wait(2)
            return response(json.dumps(POLICY))

        calendar = Mock(return_value={"actions": []})
        data = {"current_transcript": {"text": "private-test-calendar"}}
        with httpx.Client(transport=httpx.MockTransport(send)) as client, ThreadPoolExecutor(2) as pool:
            with session() as child:
                relay = pool.submit(link.relay, child, client, "fixture", False, calendar)
                result = pool.submit(ds.request_motion_policy)
                try:
                    self.assertTrue(entered.wait(1))
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(0.8)
                        conn.connect(str(ds.SOCKET))
                        conn.sendall(json.dumps(data).encode() + b"\n")
                        self.assertEqual(json.loads(conn.recv(512)), {"actions": []})
                    calendar.assert_called_once_with(client, "fixture", data)
                finally:
                    release.set()
                self.assertEqual(result.result(timeout=2), POLICY)
                self.assertEqual(len(calls), 1)
                body = json.loads(calls[0].content)
                self.assertEqual(body["messages"], [{"role": "system", "content": ds.MOTION_PROMPT},
                                                   {"role": "user", "content": ds.MOTION_SCENARIOS}])
                self.assertNotIn(b"private-test-calendar", calls[0].content)
                self.assertNotIn(b"fixture", calls[0].content)
                self.assertEqual(str(calls[0].url), ds.ENDPOINT)
            with self.assertRaisesRegex(SystemExit, "DISCONNECTED"):
                relay.result(timeout=1)
