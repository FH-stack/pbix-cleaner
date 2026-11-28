import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from pbicleaner.web.payload import build_payload
from pbicleaner.web.server import Handler


def test_payload(demo_result, sales_demo):
    p = build_payload(demo_result, str(sales_demo))
    ids = {o["id"]: o for o in p["objects"]}
    assert ids["measure:Sales[Margin %]"]["why"][-1]["kind"] == "DAX"
    assert ids["measure:Sales[Old KPI]"]["used"] is False
    assert "IFERROR" in ids["measure:Sales[Old KPI]"]["expression"]
    assert any(v["broken"] for v in p["visuals"])
    assert p["cleanup_supported"] is True


def test_server_endpoints(sales_demo, tmp_path, monkeypatch):
    monkeypatch.setattr("pbicleaner.web.server.STATE_DIR", tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "pbicleaner" in html
        req = urllib.request.Request(base + "/api/analyze", data=json.dumps({"path": str(sales_demo)}).encode(),
                                     headers={"Content-Type": "application/json"})
        data = json.loads(urllib.request.urlopen(req).read())
        assert data["summary"]["model"] == "SalesDemo"
        state = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert state["recent"][0]["score"] == data["summary"]["health"]["score"]
        for fmt, magic in (("xlsx", b"PK"), ("html", b"<!doctype")):
            req = urllib.request.Request(base + "/api/export", data=json.dumps({"path": str(sales_demo), "format": fmt}).encode(),
                                         headers={"Content-Type": "application/json"})
            r = urllib.request.urlopen(req)
            assert r.read().startswith(magic)
            assert "attachment" in r.headers["Content-Disposition"]
        # cross-origin POST is refused
        req = urllib.request.Request(base + "/api/analyze", data=b"{}", headers={"Origin": "http://evil.example"})
        try:
            urllib.request.urlopen(req)
            raise AssertionError("should be refused")
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        httpd.shutdown()
