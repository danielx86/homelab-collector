import http.server
import json
import socket
import threading

from collector.checks import generic
from collector.net import fingerprint


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"cams": {"front": {"fps": 5.1}}}).encode()
        self.send_response(200 if self.path != "/missing" else 404)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def server():
    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_http_and_json_query():
    s = server()
    base = f"http://127.0.0.1:{s.server_port}"
    assert generic.check_one({"type": "http", "url": base + "/"})[0]
    assert not generic.check_one({"type": "http", "url": base + "/missing"})[0]
    ok, detail = generic.check_one({"type": "json_query", "url": base + "/", "path": "cams.front.fps", "op": ">",
                                    "value": 3})
    assert ok and "5.1" in detail
    s.shutdown()


def test_tcp_closed_and_unknown_type_and_docker_missing():
    assert not generic.check_one({"type": "tcp", "host": "127.0.0.1", "port": free_port()})[0]
    assert generic.check_one({"type": "nope"}) == (False, "unknown check type 'nope'")
    ok, detail = generic.check_one({"type": "docker_container", "container": "x"}, docker_sock="/nonexistent.sock")
    assert not ok and "Error" in detail


def test_fingerprint_format():
    fp = fingerprint(b"abc")
    assert len(fp) == 95 and fp.count(":") == 31 and fp == fp.upper()
