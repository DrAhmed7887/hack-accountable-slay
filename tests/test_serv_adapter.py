import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from downtime_guard import serv_adapter as sa
from downtime_guard.serv_adapter import NotConfigured, ServCallFailed, ServClient

GOOD = {"drug": "morphine", "dose_value": 4, "dose_unit": "mg", "route": "IV", "time_hhmm": "14:30",
        "quote": "morphine 4mg", "confidence": 0.93}


class Handler(BaseHTTPRequestHandler):
    mode = "ok"
    seen = {}

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        Handler.seen = {"auth": self.headers.get("Authorization"), "body": json.loads(self.rfile.read(n))}
        if Handler.mode == "500":
            self.send_response(500); self.end_headers(); return
        if Handler.mode == "redirect":
            self.send_response(302); self.send_header("Location", "http://127.0.0.1:1/x"); self.end_headers(); return
        if Handler.mode == "slow":
            time.sleep(2)
        reply = {"ok": GOOD, "slow": GOOD, "bad_schema": dict(GOOD, extra="x"),
                 "bad_type": dict(GOOD, confidence="high")}.get(Handler.mode, GOOD)
        body = json.dumps({"choices": [{"message": {"content": json.dumps(reply)}}]}).encode()
        if Handler.mode == "garbage":
            body = b"not json"
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d/v1/chat/completions" % srv.server_port
    srv.shutdown()


def client(url, key="k-test", timeout=1.0):
    env = {"SERV_API_KEY": key} if key else {}
    return ServClient(url, timeout=timeout, env=env, allow_insecure_loopback=True)


def test_constants_match_spec():
    assert sa.ENDPOINT == "https://inference-api.openserv.ai/v1/chat/completions" and sa.TIMEOUT_SECONDS == 20
    with pytest.raises(NotConfigured):
        ServClient("http://example.com/x", env={"SERV_API_KEY": "k"})   # plain http refused


def test_loopback_success_sends_bearer_key_and_validates_schema(server):
    Handler.mode = "ok"
    assert client(server).extract("morphine 4mg IV 14:30") == GOOD
    assert Handler.seen["auth"] == "Bearer k-test"
    assert Handler.seen["body"]["temperature"] == 0


def test_missing_key_fails_closed_before_any_request(server):
    Handler.seen = {}
    with pytest.raises(NotConfigured):
        client(server, key="").extract("morphine 4mg")
    assert Handler.seen == {}


@pytest.mark.parametrize("mode", ["500", "redirect", "garbage", "bad_schema", "bad_type"])
def test_http_error_redirect_and_schema_violations_fail_closed(server, mode):
    Handler.mode = mode
    with pytest.raises(ServCallFailed):
        client(server).extract("morphine 4mg")


def test_timeout_fails_closed(server):
    Handler.mode = "slow"
    with pytest.raises(ServCallFailed):
        client(server, timeout=0.3).extract("morphine 4mg")


def test_connection_refused_fails_closed():
    with pytest.raises(ServCallFailed):
        client("http://127.0.0.1:9/v1/chat/completions").extract("x")
