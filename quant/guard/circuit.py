"""熔断与风控（代码硬执行，与 LLM 无关）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from ..core import pool
from ..util import add_trade_days, iso


@dataclass
class RiskDecision:
    force_sells: list[dict] = field(default_factory=list)
    scale_to: float | None = None       # 目标权益比例（0.5 = 减半）
    halt: bool = False
    halt_until: str | None = None
    lockout_buy: bool = False
    notes: list[dict] = field(default_factory=list)

    def note(self, level: str, text: str, **kw) -> None:
        self.notes.append({"level": level, "text": text, **kw})


class RiskGuard:
    def __init__(self, cfg: dict, store) -> None:
        self.cfg = cfg
        self.store = store
        self.r = cfg.get("risk", {})

    # ------------------------------------------------------------ helpers
    def _halt_until(self, profile: str) -> str | None:
        return self.store.get_meta(f"halt_until:{profile}")

    def is_halted(self, profile: str, as_of: date) -> bool:
        hu = self._halt_until(profile)
        return bool(hu) and hu >= as_of.isoformat()

    def cooling(self, profile: str) -> dict:
        return self.store.get_meta(f"cooling:{profile}", {}) or {}

    def set_cooling(self, profile: str, code: str, until: str) -> None:
        data = self.cooling(profile)
        data[code] = until
        self.store.set_meta(f"cooling:{profile}", data)

    def portfolio_vol(self, profile: str) -> float:
        rows = self.store.nav_series(profile, 90)
        if len(rows) < 21:
            return 0.0
        nav = pd.Series([r["nav"] for r in rows], dtype=float)
        rets = nav.pct_change().dropna()
        if len(rets) < 15:
            return 0.0
        return float(rets.std(ddof=0) * np.sqrt(252))

    # ------------------------------------------------------------ evaluate
    def evaluate(self, profile: str, portfolio: dict, market: dict, as_of: date) -> RiskDecision:
        d = RiskDecision()
        r = self.r
        nav = float(portfolio.get("nav", 0.0))
        peak = float(portfolio.get("peak_nav", nav) or nav)
        dd = float(portfolio.get("drawdown", 0.0))
        pos = portfolio.get("positions", [])

        # --- 单标的止损 / 峰值回撤
        for p in pos:
            pnl = float(p.get("pnl_pct", 0.0))
            pdd = float(p.get("peak_dd", 0.0))
            reason = None
            if pnl <= float(r.get("single_stop_loss", -0.10)) + 1e-9:
                reason = f"单标亏损 {pnl:.1%} 触发熔断"
            elif pdd <= float(r.get("single_peak_drawdown", -0.12)) + 1e-9:
                reason = f"单标回撤 {pdd:.1%} 触发熔断"
            if reason:
                d.force_sells.append({"code": p["code"], "name": p.get("name"), "reason": reason,
                                      "shares": int(p["shares"])})
                until = add_trade_days(as_of, int(r.get("halt_days", 5))).isoformat()
                self.set_cooling(profile, p["code"], until)
                d.note("ERROR", f"{p.get('name', p['code'])} {reason}，清仓并进入冷却期至 {until}")

        # --- 组合回撤
        if dd <= float(r.get("portfolio_dd_flat", -0.18)):
            d.halt = True
            d.halt_until = add_trade_days(as_of, int(r.get("halt_days", 5))).isoformat()
            d.scale_to = 0.0
            d.note("ERROR", f"组合回撤 {dd:.1%} 触发清仓熔断，暂停交易至 {d.halt_until}")
            self.store.set_meta(f"halt_until:{profile}", d.halt_until)
            # 清仓后重置高水位，否则 -18% 的旧峰值会让系统永久停摆
            self.store.set_meta(f"peak_reset:{profile}", as_of.isoformat())
        elif dd <= float(r.get("portfolio_dd_half", -0.12)):
            d.scale_to = 0.5
            d.note("WARN", f"组合回撤 {dd:.1%} 触发权益减半")

        # --- 组合波动
        vol = self.portfolio_vol(profile)
        if vol > float(r.get("annual_vol_cap", 0.35)) and d.scale_to is None:
            d.scale_to = float(r.get("vol_reduce_ratio", 0.5))
            d.note("WARN", f"组合年化波动 {vol:.1%} 超过 {float(r.get('annual_vol_cap', 0.35)):.0%}，降至 50% 仓位")

        # --- 指数单日暴跌 → 次日不新开仓
        if float(market.get("pct_chg", 0.0)) <= float(r.get("index_crash_day", -0.05)):
            d.lockout_buy = True
            d.note("WARN", f"沪深300 单日 {market.get('pct_chg', 0):.2%}，次日不新开仓")

        return d

    def apply_scale(self, portfolio: dict, scale_to: float) -> list[dict]:
        """把**权益仓位**压到 nav 的 scale_to 倍（幂等）。

        早先的实现是「每只持仓砍掉 (1-scale) 的比例」，于是回撤区间里每天
        都会在「上一次已经砍半」的基础上再砍一半——几天之内把仓位砍光，
        那不是「权益减半」，是「按天复利清仓」。
        正确口径：目标权益 = scale_to × nav，只卖超出部分。
        """
        scale_to = max(0.0, min(1.0, float(scale_to)))
        nav = float(portfolio.get("nav") or 0.0)
        if nav <= 0:
            return []
        equity = [p for p in portfolio.get("positions", []) if not p.get("defensive")]
        cur = sum(float(p.get("last") or 0.0) * int(p.get("shares") or 0) for p in equity)
        target = scale_to * nav
        if cur <= target + 1e-6:
            return []
        ratio = max(0.0, 1.0 - target / cur)
        orders: list[dict] = []
        for p in equity:
            shares = int(p["shares"])
            sell = int(round(shares * ratio))
            if sell <= 0 and ratio >= 1.0:
                sell = shares            # 清仓时零股也要卖掉
            if sell <= 0:
                continue
            orders.append({"code": p["code"], "name": p.get("name"), "side": "sell",
                           "shares": min(sell, shares), "price": float(p.get("last", 0)),
                           "reason": f"风控降仓至 {scale_to:.0%}"})
        return orders
