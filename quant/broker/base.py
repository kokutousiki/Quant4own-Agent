"""执行层统一接口。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date

from ..core import pool
from ..util import now_cn


@dataclass
class Fill:
    ok: bool
    status: str = "rejected"          # filled / submitted / rejected / cancelled
    filled_shares: int = 0
    price: float = 0.0
    fee: float = 0.0
    message: str = ""

    def as_dict(self) -> dict:
        return {"ok": self.ok, "status": self.status, "filled_shares": self.filled_shares,
                "price": round(self.price, 4), "fee": round(self.fee, 2), "message": self.message}


class BrokerError(RuntimeError):
    pass


class BrokerUnavailable(BrokerError):
    pass


class Broker(ABC):
    name = "base"
    label = "基础通道"
    supports_auto_fill = False

    def __init__(self, cfg: dict, store, hub=None) -> None:
        self.cfg = cfg
        self.store = store
        self.hub = hub
        self.bcfg = cfg.get("broker", {})

    # ------------------------------------------------------------ fees
    def commission(self, value: float) -> float:
        rate = float(self.bcfg.get("commission_rate", 0.00025))
        floor = float(self.bcfg.get("min_commission", 5.0))
        return round(max(floor, value * rate), 2)

    def slippage(self, side: str, price: float) -> float:
        bp = float(self.bcfg.get("slippage_bp", 5.0)) / 10000.0
        return price * (1 + bp) if side == "buy" else price * (1 - bp)

    def lot(self) -> int:
        return int(self.bcfg.get("lot_size", 100))

    # ------------------------------------------------------------ api
    @abstractmethod
    def submit(self, order: dict, profile: str, as_of: str) -> Fill:
        ...

    def cancel(self, order: dict) -> Fill:
        return Fill(ok=False, status="rejected", message=f"{self.label} 不支持撤单")

    def positions(self, profile: str) -> dict:
        out = {}
        for p in self.store.positions(profile):
            out[p["code"]] = {"shares": int(p["shares"]), "cost": float(p["cost"]),
                              "name": p.get("name")}
        return out

    def cash(self, profile: str) -> float:
        return self.store.cash(profile)

    def available(self) -> tuple[bool, str]:
        return True, ""

    def account(self, profile: str) -> dict:
        """账户快照：本地账本口径。QMT / HTTP 通道会覆盖成券商真实回报。"""
        cash = self.store.cash(profile)
        rows = []
        mv = 0.0
        for p in self.store.positions(profile):
            price = float(p.get("last_price") or p.get("cost") or 0.0)
            value = price * int(p["shares"])
            mv += value
            rows.append({"code": p["code"], "name": p.get("name") or p["code"],
                         "shares": int(p["shares"]), "available": int(p["shares"]),
                         "cost": round(float(p["cost"]), 4), "last": round(price, 4),
                         "market_value": round(value, 2)})
        return {"ok": True, "cash": round(cash, 2), "available": round(cash, 2),
                "market_value": round(mv, 2), "total": round(cash + mv, 2),
                "positions": rows, "source": "ledger",
                "message": "本地账本口径（非券商回报）",
                "ts": now_cn().isoformat()}

    def describe(self) -> dict:
        """通道状态，带 20 秒缓存。

        `available()` 可能真的去探测一次远端（HTTP 桥接 /health 超时 10 秒），
        而界面在每次决策、执行、保存后都会调 describe() —— 桥接不可达时
        GUI 线程会整段卡住。
        """
        import time as _t
        now = _t.time()
        cached = getattr(self, "_describe_cache", None)
        if cached and now - cached[0] < 20.0:
            return dict(cached[1])
        ok, msg = self.available()
        out = {"name": self.name, "label": self.label, "available": ok, "message": msg,
               "auto_fill": self.supports_auto_fill}
        self._describe_cache = (now, out)
        return dict(out)


class Ledger:
    """成交记账：所有通道共用，保证现金/成本/峰值一致。"""

    def __init__(self, cfg: dict, store) -> None:
        self.cfg = cfg
        self.store = store

    def apply_fill(self, profile: str, code: str, side: str, shares: int, price: float,
                   fee: float, as_of: str, order_id: int | None = None) -> dict:
        shares = int(shares)
        if shares <= 0:
            return {"ok": False, "message": "成交股数为 0"}
        # 整笔成交（持仓 + 现金 + 成交流水）放在一个事务里：
        # 早先三条语句各自 commit，中间失败会留下「股数加了、钱没扣」的账实背离。
        with self.store.batch():
            cash = self.store.cash(profile)
            pos = self.store.position(profile, code)
            if side == "buy":
                cost_total = price * shares + fee
                if cost_total > cash + 1e-6:
                    return {"ok": False, "message": f"现金不足：需要 {cost_total:.2f}，可用 {cash:.2f}"}
                old_shares = int(pos["shares"]) if pos else 0
                old_cost = float(pos["cost"]) if pos else 0.0
                new_shares = old_shares + shares
                new_cost = (old_shares * old_cost + shares * price + fee) / new_shares
                entry = pos["entry_date"] if pos and pos.get("entry_date") else as_of
                peak = max(float(pos["peak_price"]) if pos and pos.get("peak_price") else price, price)
                days = int(pos["days_held"]) if pos else 0
                self.store.upsert_position(profile, code, pool.name(code), new_shares,
                                           round(new_cost, 4), price, entry, peak, days)
                self.store.set_cash(profile, cash - cost_total)
            else:
                old_shares = int(pos["shares"]) if pos else 0
                shares = min(shares, old_shares)
                if shares <= 0:
                    return {"ok": False, "message": "无持仓可卖"}
                proceeds = price * shares - fee
                left = old_shares - shares
                if left <= 0:
                    self.store.remove_position(profile, code)
                else:
                    self.store.upsert_position(profile, code, pool.name(code), left, float(pos["cost"]),
                                               price, pos.get("entry_date") or as_of,
                                               max(float(pos.get("peak_price") or price), price),
                                               int(pos.get("days_held") or 0))
                self.store.set_cash(profile, cash + proceeds)
            self.store.add_fill({"order_id": order_id, "as_of": as_of, "profile": profile,
                                 "code": code, "side": side, "shares": shares,
                                 "price": price, "fee": fee})
        return {"ok": True, "cash": round(self.store.cash(profile), 2), "shares": shares}
