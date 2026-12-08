"""miniQMT HTTP 桥接：在装了 QMT 的机器上跑这个小服务，桌面端通过 HTTP 通道连它。

    :: 同一台机器
    python tools\\qmt_bridge.py --qmt-path "D:\\国金QMT交易端\\userdata_mini" --account 123456789

    :: 只做联调（不需要 QMT，纯内存假账户）
    python tools\\qmt_bridge.py --mock --port 8899

协议见 docs/broker-api.md。默认只监听 127.0.0.1，必须带 token。
"""
from __future__ import annotations

import argparse
import json
import secrets
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

STATE: dict = {"trader": None, "account": None, "mock": False, "token": "",
               "cash": 100000.0, "positions": {}, "orders": [], "seq": 1000}


# ------------------------------------------------------------------ QMT
def connect_qmt(qmt_path: str, account_id: str, account_type: str = "STOCK") -> str:
    from xtquant.xttrader import XtQuantTrader  # type: ignore
    from xtquant.xttype import StockAccount  # type: ignore

    session = int(time.time()) % 100000000
    trader = XtQuantTrader(qmt_path, session)
    account = StockAccount(account_id, account_type)
    trader.start()
    rc = trader.connect()
    if rc != 0:
        raise RuntimeError(f"QMT 连接失败（{rc}），请确认客户端已登录")
    rc = trader.subscribe(account)
    if rc != 0:
        raise RuntimeError(f"QMT 订阅账户失败（{rc}）")
    STATE.update({"trader": trader, "account": account})
    return "QMT 已连接"


def qmt_account() -> dict:
    trader, account = STATE["trader"], STATE["account"]
    asset = trader.query_stock_asset(account)
    rows = []
    for p in trader.query_stock_positions(account) or []:
        vol = int(getattr(p, "volume", 0) or 0)
        if vol <= 0:
            continue
        mv = float(getattr(p, "market_value", 0) or 0)
        rows.append({
            "code": str(getattr(p, "stock_code", "")).split(".")[0],
            "name": str(getattr(p, "stock_name", "")),
            "shares": vol,
            "available": int(getattr(p, "can_use_volume", vol) or 0),
            "cost": float(getattr(p, "open_price", 0) or 0),
            "last": mv / vol if vol else 0.0,
            "market_value": mv,
        })
    cash = float(getattr(asset, "cash", 0) or 0)
    frozen = float(getattr(asset, "frozen_cash", 0) or 0)
    mv = float(getattr(asset, "market_value", 0) or 0)
    return {"cash": cash, "available": cash, "market_value": mv,
            "total": cash + frozen + mv, "positions": rows, "broker": "qmt"}


def qmt_order(body: dict) -> dict:
    from xtquant import xtconstant  # type: ignore
    trader, account = STATE["trader"], STATE["account"]
    code = str(body["code"])
    stock = f"{code}.{'SH' if code[0] in '569' else 'SZ'}"
    side = xtconstant.STOCK_BUY if body["side"] == "buy" else xtconstant.STOCK_SELL
    price = float(body.get("price") or 0)
    price_type = xtconstant.FIX_PRICE if price > 0 else xtconstant.LATEST_PRICE
    oid = trader.order_stock(account, stock, side, int(body["shares"]), price_type, price,
                             "quant-dsh", str(body.get("client_id") or ""))
    if oid is None or int(oid) < 0:
        return {"ok": False, "status": "rejected", "message": f"柜台拒单（{oid}）"}
    return {"ok": True, "status": "submitted", "order_id": str(oid), "filled_shares": 0,
            "price": price, "fee": 0, "message": f"已报单 QMT#{oid}"}


def qmt_cancel(body: dict) -> dict:
    trader, account = STATE["trader"], STATE["account"]
    try:
        oid = int(str(body.get("order_id") or body.get("client_id") or "0"))
    except Exception:
        return {"ok": False, "message": "缺少 order_id"}
    rc = trader.cancel_order_stock(account, oid)
    return {"ok": rc == 0, "message": "已撤单" if rc == 0 else f"撤单失败（{rc}）"}


# ------------------------------------------------------------------ mock
def mock_order(body: dict) -> dict:
    """内存假账户：按给定价格瞬间成交，用于联调。"""
    price = float(body.get("price") or 0) or 1.0
    shares = int(body.get("shares") or 0)
    code = str(body["code"])
    value = price * shares
    fee = max(5.0, value * 0.00025)
    pos = STATE["positions"].get(code, {"shares": 0, "cost": 0.0})
    if body["side"] == "buy":
        if value + fee > STATE["cash"]:
            return {"ok": False, "status": "rejected", "message": "现金不足"}
        STATE["cash"] -= value + fee
        total = pos["shares"] + shares
        pos["cost"] = (pos["cost"] * pos["shares"] + value) / total if total else price
        pos["shares"] = total
    else:
        if pos["shares"] < shares:
            return {"ok": False, "status": "rejected", "message": "持仓不足"}
        pos["shares"] -= shares
        STATE["cash"] += value - fee
    if pos["shares"] <= 0:
        STATE["positions"].pop(code, None)
    else:
        STATE["positions"][code] = pos
    STATE["seq"] += 1
    oid = f"M{STATE['seq']}"
    STATE["orders"].append({"order_id": oid, "code": code, "side": body["side"],
                            "shares": shares, "price": price, "status": "filled",
                            "time": datetime.now().strftime("%H:%M:%S")})
    return {"ok": True, "status": "filled", "order_id": oid, "filled_shares": shares,
            "price": price, "fee": fee, "message": f"mock 成交 {shares} 股 @ {price}"}


def mock_account() -> dict:
    rows = []
    mv = 0.0
    for code, p in STATE["positions"].items():
        value = p["shares"] * p["cost"]
        mv += value
        rows.append({"code": code, "name": code, "shares": p["shares"],
                     "available": p["shares"], "cost": p["cost"],
                     "last": p["cost"], "market_value": value})
    return {"cash": STATE["cash"], "available": STATE["cash"], "market_value": mv,
            "total": STATE["cash"] + mv, "positions": rows, "broker": "mock"}


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "QuantBridge/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        print(f"{datetime.now():%H:%M:%S} {self.address_string()} {fmt % args}")

    # ---- helpers
    def _auth(self) -> bool:
        token = STATE["token"]
        if not token:
            return True
        got = (self.headers.get("Authorization") or "").replace("Bearer ", "").strip()
        return got == token

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8", "replace"))
        except Exception:
            return {}

    # ---- routes
    def do_GET(self):  # noqa: N802
        if not self._auth():
            return self._send(401, {"ok": False, "message": "token 不正确"})
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        try:
            if u.path == "/health":
                mode = "mock" if STATE["mock"] else "qmt"
                return self._send(200, {"ok": True, "broker": mode,
                                        "message": f"{mode} 桥接就绪"})
            if u.path == "/account":
                acc = mock_account() if STATE["mock"] else qmt_account()
                return self._send(200, {"ok": True, **acc})
            if u.path == "/orders":
                date = (qs.get("date") or [""])[0]
                if STATE["mock"]:
                    return self._send(200, {"ok": True, "orders": STATE["orders"][-200:]})
                trader, account = STATE["trader"], STATE["account"]
                orders = []
                for o in trader.query_stock_orders(account, False) or []:
                    orders.append({
                        "order_id": str(getattr(o, "order_id", "")),
                        "code": str(getattr(o, "stock_code", "")).split(".")[0],
                        "side": "buy" if getattr(o, "order_type", 0) == 23 else "sell",
                        "shares": int(getattr(o, "order_volume", 0) or 0),
                        "traded": int(getattr(o, "traded_volume", 0) or 0),
                        "price": float(getattr(o, "price", 0) or 0),
                        "status": str(getattr(o, "order_status", "")),
                    })
                return self._send(200, {"ok": True, "orders": orders})
            return self._send(404, {"ok": False, "message": "no such endpoint"})
        except Exception as exc:  # noqa: BLE001
            return self._send(500, {"ok": False, "message": str(exc)})

    def do_POST(self):  # noqa: N802
        if not self._auth():
            return self._send(401, {"ok": False, "message": "token 不正确"})
        u = urlparse(self.path)
        body = self._body()
        try:
            if u.path == "/order":
                if not body.get("code"):
                    return self._send(400, {"ok": False, "message": "缺少 code"})
                res = mock_order(body) if STATE["mock"] else qmt_order(body)
                return self._send(200, res)
            if u.path == "/cancel":
                if STATE["mock"]:
                    return self._send(200, {"ok": True, "message": "mock 已撤单"})
                return self._send(200, qmt_cancel(body))
            return self._send(404, {"ok": False, "message": "no such endpoint"})
        except Exception as exc:  # noqa: BLE001
            return self._send(500, {"ok": False, "message": str(exc)})


def main() -> int:
    ap = argparse.ArgumentParser(description="QUANT · miniQMT HTTP 桥接")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--token", default="", help="不填则自动生成并打印")
    ap.add_argument("--qmt-path", default="", help=r"如 D:\国金QMT交易端\userdata_mini")
    ap.add_argument("--account", default="", help="资金账号")
    ap.add_argument("--account-type", default="STOCK")
    ap.add_argument("--mock", action="store_true", help="不需要 QMT，内存假账户")
    args = ap.parse_args()

    token = args.token or secrets.token_urlsafe(12)
    STATE["token"] = token
    STATE["mock"] = args.mock

    if not args.mock:
        if not args.qmt_path or not args.account:
            print("[x] 需要 --qmt-path 与 --account；只想联调可加 --mock")
            return 2
        try:
            msg = connect_qmt(args.qmt_path, args.account, args.account_type)
            print(f"[√] {msg}")
        except Exception as exc:  # noqa: BLE001
            print(f"[x] {exc}")
            return 3
    else:
        print("[i] mock 模式：内存假账户，现金 10 万，下单立即成交")

    if args.host not in ("127.0.0.1", "localhost"):
        print(f"[!] 正在监听 {args.host}，局域网内任何人都能访问，请确认网络环境并用防火墙限制")

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[√] 监听 http://{args.host}:{args.port}")
    print(f"    token = {token}")
    print("    在「设置 → 账户与执行通道」里选 HTTP 桥接，填上面的地址和 token")
    print("    Ctrl+C 退出")
    try:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
