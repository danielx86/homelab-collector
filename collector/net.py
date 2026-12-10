"""HTTP helpers. pinned_request: HTTPS to a self-signed host, cert checked against a SHA-256 pin BEFORE any header
(and so any credential) is sent. get_json: plain/verified HTTP(S). docker_get: Docker Engine API over the unix socket."""
import hashlib
import http.client
import json
import socket
import ssl
import urllib.parse
import urllib.request


class PinMismatch(Exception):
    pass


def fingerprint(der):
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, 64, 2))


def pinned_raw(url, pin, headers=None, method="GET", body=None, timeout=30):
    """(status, headers, text). The cert must match `pin` before the request (and any credential) is sent."""
    u = urllib.parse.urlsplit(url)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # self-signed; verified by pin below before anything is sent
    tls = ctx.wrap_socket(socket.create_connection((u.hostname, u.port or 443), timeout=timeout))
    if fingerprint(tls.getpeercert(binary_form=True)) != (pin or "").upper():
        tls.close()
        raise PinMismatch(f"{u.hostname}:{u.port} certificate does not match the pinned fingerprint; credentials not sent")
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout)
    conn.sock = tls
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data, hdrs["Content-Type"] = json.dumps(body), "application/json"
    conn.request(method, (u.path or "/") + (f"?{u.query}" if u.query else ""), body=data, headers=hdrs)
    r = conn.getresponse()
    raw = r.read().decode()
    out = (r.status, r.getheaders(), raw)
    conn.close()
    return out


def pinned_request(url, pin, headers=None, method="GET", body=None, timeout=30):
    status, _, raw = pinned_raw(url, pin, headers, method, body, timeout)
    if status != 200:
        raise RuntimeError(f"HTTP {status} for {urllib.parse.urlsplit(url).path}")
    return json.loads(raw) if raw else None


def get_json(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def docker_get(path, sock="/var/run/docker.sock"):
    c = _UnixHTTP(sock)
    c.request("GET", path)
    r = c.getresponse()
    raw = r.read().decode()
    c.close()
    if r.status == 404:
        return None
    if r.status != 200:
        raise RuntimeError(f"docker HTTP {r.status}")
    return json.loads(raw)
