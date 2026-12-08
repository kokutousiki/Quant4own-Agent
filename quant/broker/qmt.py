"""miniQMT（迅投 xtquant）实盘通道。

需要：Windows + 券商 QMT/miniQMT 客户端已登录 + xtquant 可用 + 已开通程序化交易权限。
未安装 xtquant 时 build 会抛 BrokerUnavailable，由 factory 回退到人工通道。
"""
from __future__ import annotations

import re
import threading
import time

from .base import Broker, BrokerUnavailable, Fill
from ..util import now_cn


class QmtBroker(Broker):
    name = "qmt"
    label = "miniQMT 实盘"
    supports_auto_fill = True

    def __init__(self, cfg, store, hub=None) -> None:
        super().__init__(cfg, store, hub)
        self._lock = threading.Lock()
        self.trader = None
        # 注意：不能叫 self.account —— 那会覆盖 Broker.account(profile) 方法，
        # 之后引擎查账户会报 "'StockAccount' object is not callable"。
        self.acc = None
        self._connect()

    # ------------------------------------------------------------ connect
    def _connect(self) -> None:
        try:
            from xtquant.xttrader import XtQuantTrader  # type: ignore
            from xtquant.xttype import StockAccount  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise BrokerUnavailable(
                "未检测到 xtquant。请安装 miniQMT 客户端并把 xtquant 目录加入 PYTHONPATH") from exc
        path = (self.bcfg.get("qmt_path") or "").strip()
        acct = (self.bcfg.get("qmt_account") or "").strip()
        if not path or not acct:
            raise BrokerUnavailable("请先在设置中填写 QMT 路径与资金账号")
        session = int(time.time()) % 100000000
        self.trader = XtQuantTrader(path, session)
        self.acc = StockAccount(acct, self.bcfg.get("qmt_account_type", "STOCK"))
        self.trader.start()
        connect = self.trader.connect()
        if connect != 0:
            raise BrokerUnavailable(f"QMT 连接失败（返回码 {connect}），请确认客户端已登录")
        sub = self.trader.subscribe(self.acc)
        if sub != 0:
            raise BrokerUnavailable(f"QMT 订阅账户失败（返回码 {sub}）")

    # ------------------------------------------------------------ submit
    def submit(self, order: dict, profile: str, as_of: str) -> Fill:
        try:
            from xtquant import xtconstant  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise BrokerUnavailable("xtconstant 不可用") from exc
        code = order["code"]
        market = "SH" if code[0] in "569" else "SZ"
        stock = f"{code}.{market}"
        side = xtconstant.STOCK_BUY if order["side"] == "buy" else xtconstant.STOCK_SELL
        price_type = xtconstant.FIX_PRICE
        price = float(order.get("price") or 0.0)
        if price <= 0:
            price_type = xtconstant.LATEST_PRICE
        with self._lock:
            oid = self.trader.order_stock(self.acc, stock, side, int(order["shares"]),
                                          price_type, price, "quant-dsh", order.get("client_id", ""))
        if oid is None or oid < 0:
            return Fill(ok=False, status="rejected", message=f"QMT 拒单（返回 {oid}）")
        return Fill(ok=True, status="submitted", filled_shares=0, price=price,
                    message=f"已报单 QMT#{oid}，等待柜台回报")

    @staticmethod
    def _order_id_from_note(note) -> int | None:
        """从订单备注里取回 QMT 委托号。

        备注是 submit() 写的人可读字符串（"已报单 QMT#123，等待柜台回报"），
        早先直接 int("123，等待柜台回报") 必失败，导致 QMT 通道永远撤不了单。
        """
        text = str(note or "")
        m = re.search(r"#\s*(\d{1,12})", text) or re.search(r"\b(\d{1,12})\b", text)
        return int(m.group(1)) if m else None

    def cancel(self, order: dict) -> Fill:
        oid_int = self._order_id_from_note(order.get("note"))
        if oid_int is None:
            return Fill(ok=False, status="rejected", message="缺少 QMT 委托号")
        with self._lock:
            ret = self.trader.cancel_order_stock(self.acc, oid_int)
        return Fill(ok=ret == 0, status="cancelled" if ret == 0 else "rejected",
                    message="已撤单" if ret == 0 else f"撤单失败（{ret}）")

    def positions(self, profile: str) -> dict:
        out: dict = {}
        try:
            for p in self.trader.query_stock_positions(self.acc) or []:
                code = str(p.stock_code).split(".")[0]
                if int(p.volume) > 0:
                    out[code] = {"shares": int(p.volume), "cost": float(p.open_price),
                                 "name": str(getattr(p, "stock_name", code))}
        except Exception:
            return super().positions(profile)
        return out

    def cash(self, profile: str) -> float:
        try:
            asset = self.trader.query_stock_asset(self.acc)
            return float(asset.cash)
        except Exception:
            return super().cash(profile)

    def account(self, profile: str) -> dict:
        try:
            asset = self.trader.query_stock_asset(self.acc)
            positions = self.trader.query_stock_positions(self.acc) or []
        except Exception as exc:  # noqa: BLE001
            out = super().account(profile)
            out.update({"ok": False, "message": f"QMT 查询失败：{exc}"})
            return out
        rows = []
        for p in positions:
            vol = int(getattr(p, "volume", 0) or 0)
            if vol <= 0:
                continue
            code = str(getattr(p, "stock_code", "")).split(".")[0]
            mv = float(getattr(p, "market_value", 0) or 0)
            rows.append({
                "code": code,
                "name": str(getattr(p, "stock_name", code)),
                "shares": vol,
                "available": int(getattr(p, "can_use_volume", vol) or 0),
                "cost": round(float(getattr(p, "open_price", 0) or 0), 4),
                "last": round(mv / vol, 4) if vol else 0.0,
                "market_value": round(mv, 2),
            })
        cash = float(getattr(asset, "cash", 0) or 0)
        frozen = float(getattr(asset, "frozen_cash", 0) or 0)
        mv = float(getattr(asset, "market_value", 0) or 0)
        # xtquant 的 cash 本来就是「可用金额」，frozen_cash 是挂单冻结，不能再减一次
        return {"ok": True, "cash": round(cash, 2), "available": round(cash, 2),
                "market_value": round(mv, 2), "total": round(cash + frozen + mv, 2),
                "positions": rows, "source": "qmt", "message": "",
                "ts": now_cn().isoformat()}

    def available(self) -> tuple[bool, str]:
        return True, "QMT 已连接"
