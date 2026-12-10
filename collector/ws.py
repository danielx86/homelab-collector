"""Minimal RFC 6455 websocket client (text frames, no extensions). ws:// plain, wss:// with a SHA-256 cert pin that
must match before the upgrade request (and any credential) is sent."""
import base64
import json
import os
import socket
import ssl
import struct
import urllib.parse

from collector.net import PinMismatch, fingerprint


class WebSocket:
    def __init__(self, url, pin=None, timeout=60):
        u = urllib.parse.urlsplit(url)
        port = u.port or (443 if u.scheme == "wss" else 80)
        s = socket.create_connection((u.hostname, port), timeout=timeout)
        if u.scheme == "wss":
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE  # self-signed; verified by pin below
            s = ctx.wrap_socket(s)
            if fingerprint(s.getpeercert(binary_form=True)) != (pin or "").upper():
                s.close()
                raise PinMismatch(f"{u.hostname}:{port} certificate does not match the pinned fingerprint")
        self.s = s
        key = base64.b64encode(os.urandom(16)).decode()
        target = (u.path or '/') + ('?' + u.query if u.query else '')
        s.sendall((f"GET {target} HTTP/1.1\r\nHost: {u.hostname}:{port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            ch = s.recv(1)
            if not ch:
                raise ConnectionError("closed during websocket upgrade")
            head += ch
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError("websocket upgrade failed: " + head.split(b"\r\n")[0].decode(errors="replace"))

    def send(self, obj):
        self.send_text(json.dumps(obj))

    def send_text(self, text):
        data = text.encode()
        mask = os.urandom(4)
        n = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
                               if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _exact(self, n):
        buf = b""
        while len(buf) < n:
            ch = self.s.recv(n - len(buf))
            if not ch:
                raise ConnectionError("socket closed")
            buf += ch
        return buf

    def recv(self):
        return json.loads(self.recv_text())

    def recv_text(self):
        msg = b""
        while True:
            b1, b2 = self._exact(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            payload = self._exact(n)
            op = b1 & 0x0F
            if op == 0x9:  # ping -> pong
                self.s.sendall(bytes([0x8A, 0x80 | len(payload)]) + b"\0\0\0\0" + payload)
                continue
            if op == 0x8:
                raise ConnectionError("server closed websocket")
            msg += payload
            if b1 & 0x80:
                return msg.decode()

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass
