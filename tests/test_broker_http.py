"""HTTP 桥接通道测试：本地起一个假网关，验证 health/account/order/cancel 与鉴权。"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quant.broker.http_api import HttpBroker
from quant.config import load_config
from quant.memory.store import Store

TOKEN = "test-token"
STATE = {"orders": [], "cash": 50000.0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _auth(self) -> bool:
        return (self.headers.get("Authorization") or "") == f"Bearer {TOKEN}"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if not self._auth():
            return self._send(401, {"ok": False, "message": "token 不正确"})
        if self.path.startswith("/health"):
            return self._send(200, {"ok": True, "broker": "mock", "message": "mock 就绪"})
        if self.path.startswith("/account"):
            return self._send(200, {
                "ok": True, "cash": STATE["cash"], "available": STATE["cash"],
                "market_value": 14880.0, "total": STATE["cash"] + 14880.0,
                "positions": [{"code": "512890", "name": "红利低波ETF", "shares": 11800,
                               "available": 11800, "cost": 1.261, "last": 1.261,
                               "market_value": 14880.0}],
            })
        return self._send(404, {"ok": False})

    def do_POST(self):  # noqa: N802
        if not self._auth():
            return self._send(401, {"ok": False, "message": "token 不正确"})
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        if self.path.startswith("/order"):
            STATE["orders"].append(body)
            return self._send(200, {"ok": True, "status": "filled", "order_id": "M1",
                                    "filled_shares": body["shares"], "price": body["price"],
                                    "fee": 5.0, "message": "mock 成交"})
        if self.path.startswith("/cancel"):
            return self._send(200, {"ok": True, "message": "mock 已撤单"})
        return self._send(404, {"ok": False})


def start_server() -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def make_broker(url: str, token: str = TOKEN) -> HttpBroker:
    cfg = load_config()
    cfg["broker"]["adapter"] = "http"
    cfg["broker"]["http_base_url"] = url
    cfg["broker"]["http_token"] = token
    cfg["broker"]["http_timeout"] = 5
    store = Store(Path(tempfile.mkdtemp(prefix="quant-http-")) / "t.db")
    store.init_account("steady", 50000.0)
    return HttpBroker(cfg, store)


def test_health_and_auth() -> None:
    srv, url = start_server()
    try:
        ok, msg = make_broker(url).available()
        assert ok, msg
        bad = make_broker(url, token="wrong")
        ok2, msg2 = bad.available()
        assert not ok2, "错误 token 必须被拒绝"
        assert "token" in msg2 or "401" in msg2, msg2
    finally:
        srv.shutdown()


def test_account_mapping() -> None:
    srv, url = start_server()
    try:
        acc = make_broker(url).account("steady")
        assert acc["ok"], acc
        assert abs(acc["cash"] - 50000.0) < 1e-6
        assert len(acc["positions"]) == 1
        p = acc["positions"][0]
        assert p["code"] == "512890" and p["shares"] == 11800
        assert abs(acc["total"] - (50000.0 + 14880.0)) < 1e-6
    finally:
        srv.shutdown()


def test_submit_and_cancel() -> None:
    srv, url = start_server()
    try:
        b = make_broker(url)
        fill = b.submit({"code": "512890", "side": "buy", "shares": 1000, "price": 1.261,
                         "client_id": "x1"}, "steady", "2026-11-26")
        assert fill.ok and fill.status == "filled", fill
        assert fill.filled_shares == 1000 and abs(fill.price - 1.261) < 1e-9
        # 桥接回报「已成交」必须同步本地账本，否则现金永远不动
        expect_cash = 50000.0 - 1000 * 1.261 - 5.0
        assert abs(b.store.cash("steady") - expect_cash) < 0.01, b.store.cash("steady")
        assert b.store.position("steady", "512890")["shares"] == 1000
        assert STATE["orders"][-1]["client_id"] == "x1"
        c = b.cancel({"id": 1})
        assert c.ok, c
    finally:
        srv.shutdown()


def test_unreachable_is_graceful() -> None:
    b = make_broker("http://127.0.0.1:9")  # 关闭的端口
    ok, msg = b.available()
    assert not ok and msg
    acc = b.account("steady")
    assert not acc["ok"] and acc["message"]


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"HTTP 桥接测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
