"""HTTP 桥接通道：把任何券商网关（本地 miniQMT 桥、券商 REST、自建撮合）接进来。

协议只有 5 个端点，见 docs/broker-api.md：

    GET  /health                       -> {"ok": true, "broker": "qmt", "message": "..."}
    GET  /account?profile=steady       -> {"cash":.., "available":.., "market_value":..,
                                           "positions":[{"code","shares","available","cost","name"}]}
    POST /order   {code, side, shares, price, client_id, profile, as_of}
                                       -> {"ok":true, "status":"submitted|filled", "order_id":"...",
                                           "filled_shares":0, "price":0, "fee":0, "message":"..."}
    POST /cancel  {order_id}           -> {"ok":true, "message":"..."}
    GET  /orders?date=YYYY-MM-DD       -> {"orders":[...]}

带 `Authorization: Bearer <token>`（配置里 token 为空则不发送）。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from ..util import BUS, now_cn
from .base import Broker, Fill, Ledger


class HttpBroker(Broker):
    name = "http"
    label = "HTTP 桥接"
    supports_auto_fill = True

    def __init__(self, cfg, store, hub=None) -> None:
        super().__init__(cfg, store, hub)
        self.base = (self.bcfg.get("http_base_url") or "http://127.0.0.1:8899").rstrip("/")
        self.token = (self.bcfg.get("http_token") or "").strip()
        self.timeout = float(self.bcfg.get("http_timeout", 10))
        self.ledger = Ledger(cfg, store)

    # ------------------------------------------------------------ http
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _request(self, method: str, path: str, payload: dict | None = None,
                 params: dict | None = None) -> dict:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if method != "GET" else None
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
            return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            raise RuntimeError(f"HTTP {exc.code} {detail or exc.reason}") from exc
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"桥接不可达（{self.base}）：{exc}") from exc

    # ------------------------------------------------------------ api
    def available(self) -> tuple[bool, str]:
        try:
            r = self._request("GET", "/health")
            if r.get("ok"):
                return True, str(r.get("message") or f"已连接 {r.get('broker', 'broker')}")
            return False, str(r.get("message") or "桥接返回未就绪")
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def account(self, profile: str) -> dict:
        try:
            r = self._request("GET", "/account", params={"profile": profile})
        except Exception as exc:  # noqa: BLE001
            out = super().account(profile)
            out.update({"ok": False, "message": str(exc)})
            return out
        pos = []
        for p in r.get("positions", []) or []:
            shares = int(p.get("shares") or 0)
            if shares <= 0:
                continue
            pos.append({
                "code": str(p.get("code", "")).split(".")[0],
                "name": p.get("name") or p.get("code"),
                "shares": shares,
                # available=0（全部冻结/不可卖）是合法状态，不能被 `or` 兜底成总持仓
                "available": int(p["available"]) if p.get("available") is not None else shares,
                "cost": float(p.get("cost") or 0),
                "last": float(p.get("last") or p.get("price") or 0),
                "market_value": float(p.get("market_value") or 0),
            })
        cash = float(r.get("cash") or 0)
        mv = float(r.get("market_value") or sum(p["market_value"] for p in pos))
        avail = r.get("available")
        avail = cash if avail is None else float(avail)
        total = r.get("total")
        total = cash + mv if total is None else float(total)
        return {"ok": True, "cash": round(cash, 2),
                "available": round(avail, 2),
                "market_value": round(mv, 2),
                "total": round(total, 2),
                "positions": pos, "source": "http",
                "message": str(r.get("message") or ""), "ts": now_cn().isoformat()}

    def submit(self, order: dict, profile: str, as_of: str) -> Fill:
        payload = {
            "code": order["code"], "side": order["side"], "shares": int(order["shares"]),
            "price": float(order.get("price") or 0), "client_id": order.get("client_id") or "",
            "profile": profile, "as_of": as_of,
        }
        try:
            r = self._request("POST", "/order", payload)
        except Exception as exc:  # noqa: BLE001
            return Fill(ok=False, status="rejected", message=str(exc))
        status = str(r.get("status") or ("filled" if r.get("ok") else "rejected"))
        fill = Fill(ok=bool(r.get("ok")), status=status,
                    filled_shares=int(r.get("filled_shares") or 0),
                    price=float(r.get("price") or 0),
                    fee=float(r.get("fee") or 0),
                    message=str(r.get("message") or ""))
        # 桥接明确回报「已成交」→ 本地账本必须同步记账。
        # 否则引擎只会改订单状态，现金/持仓永远不动，下一次决策用的是失真账户。
        if fill.ok and status == "filled":
            # 必须用网关回报的成交股数；缺字段时不能拿「委托股数」当成交股数，
            # 那会把一笔没成交/部分成交的单按全量记账（现金与持仓一起错）。
            shares = int(fill.filled_shares or 0)
            px = float(fill.price or order.get("price") or 0.0)
            if shares <= 0 or px <= 0:
                return Fill(ok=False, status="rejected",
                            message="成交回报缺少股数/价格，无法记账（订单保持待核对）")
            fee = float(fill.fee or self.commission(px * shares))
            res = self.ledger.apply_fill(profile, order["code"], order["side"],
                                         shares, px, fee, as_of, order.get("id"))
            if not res.get("ok"):
                return Fill(ok=False, status="rejected",
                            message=f"成交回报无法记账：{res.get('message')}")
            fill.filled_shares, fill.price, fill.fee = shares, px, fee
        return fill

    def cancel(self, order: dict) -> Fill:
        try:
            r = self._request("POST", "/cancel", {"order_id": str(order.get("id")),
                                                  "client_id": order.get("client_id") or ""})
        except Exception as exc:  # noqa: BLE001
            return Fill(ok=False, status="rejected", message=str(exc))
        return Fill(ok=bool(r.get("ok")), status="cancelled" if r.get("ok") else "rejected",
                    message=str(r.get("message") or ""))

    def broker_orders(self, date: str | None = None) -> list[dict]:
        try:
            r = self._request("GET", "/orders", params={"date": date} if date else None)
            return list(r.get("orders") or [])
        except Exception as exc:  # noqa: BLE001
            BUS.warn(f"读取券商委托失败：{exc}")
            return []
