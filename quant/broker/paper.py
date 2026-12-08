"""模拟盘通道：SQLite 记账，次日开盘价 ±5bp 滑点，100 股整手，涨跌停不成交。"""
from __future__ import annotations

from .base import Broker, Fill, Ledger


class PaperBroker(Broker):
    name = "paper"
    label = "模拟盘"
    supports_auto_fill = True

    def __init__(self, cfg, store, hub=None) -> None:
        super().__init__(cfg, store, hub)
        self.ledger = Ledger(cfg, store)

    def _limit(self, code: str) -> tuple[bool, bool]:
        """返回 (涨停, 跌停)。ETF 涨跌幅限制 10%。"""
        if self.hub is None:
            return False, False
        try:
            df = self.hub.bars(code)
            if len(df) < 2:
                return False, False
            pct = float(df["close"].iloc[-1] / df["close"].iloc[-2] - 1)
            return pct >= 0.095, pct <= -0.095
        except Exception:
            return False, False

    def submit(self, order: dict, profile: str, as_of: str) -> Fill:
        code, side = order["code"], order["side"]
        shares = int(order["shares"])
        price = float(order.get("price") or 0.0)
        # 模拟盘按「执行日开盘价」成交（设计文档 §11），不是决策日的收盘价。
        # 决策日收盘价当成交价会系统性偏向有利方向，回测与实盘不可比。
        if self.hub is not None:
            try:
                open_px = float(self.hub.open_price(code, as_of) or 0.0)
            except Exception:  # noqa: BLE001
                open_px = 0.0
            if open_px > 0:
                price = open_px
            elif price <= 0:
                price = self.hub.price(code, as_of)
        if price <= 0:
            return Fill(ok=False, status="rejected", message="无有效价格")
        up, down = self._limit(code)
        if side == "buy" and up:
            return Fill(ok=False, status="rejected", message="涨停不成交")
        if side == "sell" and down:
            return Fill(ok=False, status="rejected", message="跌停不成交")
        fill_price = round(self.slippage(side, price), 4)
        value = fill_price * shares
        fee = self.commission(value)
        res = self.ledger.apply_fill(profile, code, side, shares, fill_price, fee, as_of,
                                     order.get("id"))
        if not res.get("ok"):
            return Fill(ok=False, status="rejected", message=res.get("message", "记账失败"))
        actual = int(res.get("shares") or shares)
        return Fill(ok=True, status="filled", filled_shares=actual, price=fill_price, fee=fee,
                    message=f"{'买入' if side == 'buy' else '卖出'} {actual} 股 @ {fill_price:.3f}")

    def available(self) -> tuple[bool, str]:
        return True, "本地记账"
