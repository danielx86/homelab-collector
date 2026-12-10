import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from collector import mcp_server
from collector.config import Config


@pytest.fixture
def ops(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "CLAUDE.md").write_text("guide")
    (tmp_path / "c.yaml").write_text(f"state:\n  dir: {tmp_path / 'state'}\nops_api:\n  docs_dir: {tmp_path / 'docs'}\n"
                                     "  ssh_hosts: [192.0.2.5]\n")
    (tmp_path / "s").mkdir()
    return mcp_server.Ops(Config(tmp_path / "c.yaml", tmp_path / "s"))


def rpc(ops, method, params=None, mid=1):
    return mcp_server.handle_rpc(ops, {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def test_initialize_and_list(ops):
    r = rpc(ops, "initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert r["capabilities"] == {"tools": {}} and "OPS-GUIDE" in r["instructions"]
    names = {t["name"] for t in rpc(ops, "tools/list")["result"]["tools"]}
    assert {"run_check", "ha_request", "ssh_run", "read_doc"} <= names
    assert mcp_server.handle_rpc(ops, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_read_doc_and_traversal(ops):
    assert rpc(ops, "tools/call", {"name": "read_doc", "arguments": {"path": "CLAUDE.md"}})["result"]["content"][0]["text"] == "guide"
    bad = rpc(ops, "tools/call", {"name": "read_doc", "arguments": {"path": "../c.yaml"}})["result"]
    assert bad["isError"] and "outside" in bad["content"][0]["text"]


def test_ssh_host_allowlist(ops):
    r = rpc(ops, "tools/call", {"name": "ssh_run", "arguments": {"host": "203.0.113.9", "command": "id"}})["result"]
    assert r["isError"] and "not in ops_api.ssh_hosts" in r["content"][0]["text"]


def test_http_auth(ops):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mcp_server.make_handler(ops, "s3cret"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/mcp"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(urllib.request.Request(url, body, {"Authorization": "Bearer nope"}))
    assert e.value.code == 401
    ok = urllib.request.urlopen(urllib.request.Request(url, body, {"Authorization": "Bearer s3cret",
                                                                 "Content-Type": "application/json"}))
    assert json.load(ok)["result"] == {}
    srv.shutdown()


def test_write_doc_scope(ops):
    for bad in ("nightly/x.md", "snapshot/a.json", "knowledge/../review/x.md", "review/x.md"):
        r = rpc(ops, "tools/call", {"name": "write_doc", "arguments": {"path": bad, "text": "x", "message": "m"}})["result"]
        assert r["isError"] and "only write" in r["content"][0]["text"]


def test_read_tools_are_get_only(ops, monkeypatch):
    seen = []
    monkeypatch.setattr(ops, "_ha", lambda m, p, b=None: seen.append(m) or (200, "{}"))
    rpc(ops, "tools/call", {"name": "ha_get", "arguments": {"path": "/api/states"}})
    assert seen == ["GET"]
    schema = {t["name"]: t["inputSchema"]["properties"] for t in rpc(ops, "tools/list")["result"]["tools"]}
    assert "method" not in schema["ha_get"] and "method" not in schema["frigate_get"]


def test_ha_ws_get_allowlist(ops):
    r = rpc(ops, "tools/call", {"name": "ha_ws_get", "arguments": {"message": {"type": "call_service", "domain": "x"}}})["result"]
    assert r["isError"] and "not a read-only command" in r["content"][0]["text"]


def test_write_review_rejects_old_dates(ops):
    r = rpc(ops, "tools/call", {"name": "write_review", "arguments": {"date": "2020-01-01", "text": "x"}})["result"]
    assert r["isError"] and "today or yesterday" in r["content"][0]["text"]
    r = rpc(ops, "tools/call", {"name": "write_review", "arguments": {"date": "../x", "text": "x"}})["result"]
    assert r["isError"]


def test_file_tools(ops, tmp_path, monkeypatch):
    root = tmp_path / "dash"
    root.mkdir()
    (root / "a.yaml").write_text("x: 1\n")
    orig = ops.cfg.get
    monkeypatch.setattr(ops.cfg, "get", lambda k, *d: {"dash": str(root)} if k == "ops_api.files" else orig(k, *d))
    call = lambda n, a: rpc(ops, "tools/call", {"name": n, "arguments": a})["result"]
    assert "a.yaml" in call("file_read", {"root": "dash"})["content"][0]["text"]
    r = call("file_write", {"root": "dash", "path": "a.yaml", "text": "x: 2\n"})
    assert not r["isError"] and (root / "a.yaml").read_text() == "x: 2\n"
    assert call("file_read", {"root": "dash", "path": "../x"})["isError"]
    assert call("file_write", {"root": "other", "path": "a", "text": ""})["isError"]


def test_read_only_root(ops, tmp_path, monkeypatch):
    (tmp_path / "c.yaml").write_text("a: 1\n")
    orig = ops.cfg.get
    monkeypatch.setattr(ops.cfg, "get", lambda k, *d: {"cfg": f"{tmp_path}:ro"} if k == "ops_api.files" else orig(k, *d))
    r = rpc(ops, "tools/call", {"name": "file_read", "arguments": {"root": "cfg", "path": "c.yaml"}})["result"]
    assert "a: 1" in r["content"][0]["text"]
    r = rpc(ops, "tools/call", {"name": "file_write", "arguments": {"root": "cfg", "path": "c.yaml", "text": "x"}})["result"]
    assert r["isError"] and "read-only" in r["content"][0]["text"]
