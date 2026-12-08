"""规则策略回测（LLM 不参与历史回测，避免训练数据泄漏）。

时点约定与实盘一致：**t 日收盘出信号，t+1 日开盘成交**（±滑点），
佣金万 2.5 且最低 5 元，100 股整手，涨跌停不成交。

**口径与实盘统一**（第四轮 RSI 的主要改动）：
- 入场过滤：`core.features.entry_filters`（同一份代码）
- 择时上限：`core.features.timing_cap`（同一份代码）
- 策略卖出：`guard.sell_rules.sell_reasons`（同一份代码）
- 组合风控：**直接复用 `guard.circuit.RiskGuard`**，用内存版 store 供 meta/净值，
  所以 -10% 单标止损、-12% 峰值回撤、-12% 减半、-18% 清仓、35% 波动降仓、
  止损冷却期在回测里和实盘是同一套阈值、同一段代码。
"""
from __future__ import annotations

import math

import pandas as pd

from ..core import features, pool
from ..core import indicators as ta
from ..guard import sell_rules
from ..guard.circuit import RiskGuard
from ..util import add_trade_days


def _num(v, default: float = 0.0) -> float:
    try:
        x = float(v)
        if math.isnan(x) or math.isinf(x):
            return default
        return x
    except Exception:
        return default


class _MemStore:
    """RiskGuard 需要的最小 store 接口：meta + 净值序列。

    这样回测复用**实盘那一个** RiskGuard，而不是在回测里再抄一遍熔断阈值。
    """

    def __init__(self) -> None:
        self.meta: dict[str, object] = {}
        self.navs: list[dict] = []

    def get_meta(self, key: str, default=None):
        return self.meta.get(key, default)

    def set_meta(self, key: str, value) -> None:
        self.meta[key] = value

    def nav_series(self, profile: str, limit: int = 400) -> list[dict]:
        return list(self.navs[-limit:])


class _Precomputed:
    """向量化预计算，避免逐日重复滚动。"""

    def __init__(self, cfg: dict, hub, profile: str, codes: list[str]) -> None:
        self.cfg = cfg
        self.profile = profile
        self.st = cfg["profiles"][profile].get("strategy", {})
        self.frames: dict[str, pd.DataFrame] = {}
        idx = hub.index_bars(profile)
        self.idx = idx
        self.idx_close = idx["close"].astype(float)
        self.idx_pct = self.idx_close.pct_change()
        self.idx_ret20 = ta.ret(self.idx_close, 20)
        self.idx_ma60 = ta.sma(self.idx_close, 60)
        self.idx_ma120 = ta.sma(self.idx_close, 120)
        for code in codes:
            df = hub.bars(code)
            c = df["close"].astype(float)
            f = pd.DataFrame(index=df.index)
            f["open"] = df["open"].astype(float)
            f["close"] = c
            f["high"] = df["high"].astype(float)
            f["low"] = df["low"].astype(float)
            f["volume"] = df["volume"].astype(float)
            f["ma20"] = ta.sma(c, 20)
            f["ma60"] = ta.sma(c, 60)
            f["ret5"] = ta.ret(c, 5)
            f["ret20"] = ta.ret(c, 20)
            f["ret60"] = ta.ret(c, 60)
            f["vol20"] = ta.ann_vol(c, 20)
            f["amount20"] = df["amount"].astype(float).rolling(20).mean()
            f["vol_ratio"] = (df["volume"].astype(float).rolling(5).mean()
                              / df["volume"].astype(float).rolling(20).mean())
            f["pct_chg"] = c.pct_change()
            f["rel"] = f["ret20"] - self.idx_ret20.reindex(f.index)
            f["score"] = (float(self.st.get("w_ret20", 0.5)) * f["ret20"]
                          + float(self.st.get("w_ret60", 0.3)) * f["ret60"]
                          + float(self.st.get("w_rel", 0.2)) * f["rel"])
            self.frames[code] = f

    def row(self, code: str, ts) -> dict | None:
        f = self.frames.get(code)
        if f is None or ts not in f.index:
            return None
        r = f.loc[ts]
        # MA20/MA60 没满窗口就当作「没有数据」：不让半条均线产生信号
        if pd.isna(r["close"]) or pd.isna(r["ma60"]) or pd.isna(r["ma20"]):
            return None
        return {k: float(r[k]) for k in f.columns}


class BacktestEngine:
    def __init__(self, cfg: dict, hub) -> None:
        self.cfg = cfg
        self.hub = hub
        self.bcfg = cfg.get("broker", {})

    # ------------------------------------------------------------ costs
    def _fee(self, value: float) -> float:
        rate = float(self.bcfg.get("commission_rate", 0.00025))
        return max(float(self.bcfg.get("min_commission", 5.0)), value * rate)

    # ------------------------------------------------------------ run
    def run(self, profile: str, start: str, end: str, capital: float = 100000.0,
            progress=None) -> dict:
        codes = pool.universe(self.cfg, profile)
        pre = _Precomputed(self.cfg, self.hub, profile, codes)
        idx = pre.idx
        mask = (idx.index >= pd.Timestamp(start)) & (idx.index <= pd.Timestamp(end))
        dates = list(idx.index[mask])
        if len(dates) < 30:
            raise ValueError("回测区间内交易日不足 30 天，请先更新行情缓存")

        lim = pool.limits(self.cfg, profile)
        st = self.cfg["profiles"][profile].get("strategy", {})
        slip = float(self.bcfg.get("slippage_bp", 10.0)) / 10000.0
        band = float(lim.get("rebalance_band", 0.05))
        min_hold = int(lim.get("min_hold_days", 0))
        cooldown = int(lim.get("cooldown_days", 5))
        lot = 100

        mem = _MemStore()
        guard = RiskGuard(self.cfg, mem)

        cash = capital
        pos: dict[str, dict] = {}
        pending: list[dict] = []
        trades: list[dict] = []
        nav_rows: list[dict] = []
        peak_nav = capital
        last_week = None

        for i, ts in enumerate(dates):
            if progress and i % 30 == 0:
                progress(i, len(dates), ts.date().isoformat())
            day = ts.date()
            rows = {}
            for code in codes:
                r = pre.row(code, ts)
                if r:
                    rows[code] = r
            close_px = {c: r["close"] for c, r in rows.items()}
            open_px = {c: r["open"] for c, r in rows.items()}

            # ---------- 1) 执行昨日信号：今日开盘成交 ----------
            if pending:
                cash = self._execute(pending, day, rows, open_px, pos, cash, trades, guard,
                                     profile, slip, cooldown, lot, st)
                pending = []

            # ---------- 2) 收盘：推进天数与峰值 ----------
            for code, p in pos.items():
                c = close_px.get(code)
                if c:
                    p["peak"] = max(p["peak"], c)
                p["days"] += 1

            nav = cash + sum(p["shares"] * close_px.get(c, p["cost"]) for c, p in pos.items())
            peak_nav = max(peak_nav, nav)
            dd = nav / peak_nav - 1.0 if peak_nav > 0 else 0.0

            nav_rows.append({"date": day.isoformat(), "nav": round(nav, 2),
                             "cash": round(cash, 2), "positions": len(pos),
                             "drawdown": round(dd, 4)})
            mem.navs = nav_rows

            # ---------- 3) 风控（与实盘同一份 RiskGuard） ----------
            pv = self._portfolio(pos, close_px, cash, peak_nav)
            market = {"pct_chg": _num(pre.idx_pct.get(ts), 0.0)}
            risk = guard.evaluate(profile, pv, market, day)
            halted = guard.is_halted(profile, day)

            if risk.halt and pos:
                pending = [{"code": c, "side": "sell", "shares": pos[c]["shares"],
                            "reason": sell_rules.PORTFOLIO_HALT} for c in list(pos)]
                peak_nav = nav          # 清仓后重置高水位，否则 -18% 会让系统永久停摆
                continue

            # ---------- 4) 收盘出信号，挂到明日开盘 ----------
            if halted:
                continue
            do_rebalance = True
            if pool.kind(self.cfg, profile) == "steady":
                week = ts.isocalendar()[:2]
                do_rebalance = (last_week != week) and ts.weekday() == 0
                if do_rebalance:
                    last_week = week
            if not do_rebalance:
                continue
            targets, exits = self._targets(profile, rows, pos, pre, ts, guard)
            if risk.scale_to is not None:
                # 与实盘 engine._scale_targets 同一口径：防御仓不缩，其余按比例
                targets = [{"code": t["code"],
                            "weight": t["weight"] if pool.is_defensive(t["code"])
                            else round(t["weight"] * risk.scale_to, 4)}
                           for t in targets]
                targets = [t for t in targets if t["weight"] > 1e-6]
            pending = self._plan(profile, targets, exits, pos, close_px, nav, band, min_hold, lot)
            pending = self._merge_risk(pending, risk, pv, guard)

        return self._summarize(profile, capital, nav_rows, trades)

    # ------------------------------------------------------------ execution
    def _execute(self, pending: list[dict], day, rows: dict, open_px: dict,
                 pos: dict, cash: float, trades: list[dict], guard: RiskGuard,
                 profile: str, slip: float, cooldown: int, lot: int, st: dict) -> float:
        cooling = guard.cooling(profile)
        for o in pending:
            code = o["code"]
            px = open_px.get(code)
            if not px or px <= 0:
                continue
            p = pos.get(code)
            if o["side"] == "sell":
                if not p:
                    continue
                if _num(rows.get(code, {}).get("pct_chg"), 0.0) <= -0.099:
                    continue  # 跌停不成交
                price = px * (1 - slip)
                shares = min(int(o["shares"]), int(p["shares"]))
                if shares <= 0:
                    continue
                value = price * shares
                fee = self._fee(value)
                cash += value - fee
                p["shares"] -= shares
                pnl = (price - p["cost"]) * shares - fee
                trades.append({"entry": p["entry"], "exit": day.isoformat(), "code": code,
                               "reason": o.get("reason", "调仓"),
                               "ret": round(price / p["cost"] - 1.0, 4), "days": p["days"],
                               "pnl": round(pnl, 2)})
                if p["shares"] <= 0:
                    del pos[code]
                if sell_rules.needs_cooling(str(o.get("reason") or "")):
                    # 与实盘一致：止损/峰值回撤清仓后进入冷却期，期间不许买回
                    until = add_trade_days(day, cooldown).isoformat()
                    guard.set_cooling(profile, code, until)
            else:
                if guard.is_halted(profile, day):
                    continue
                if str(cooling.get(code) or "") >= day.isoformat():
                    continue      # 冷却期内不许买回（早先这段是死代码）
                if _num(rows.get(code, {}).get("pct_chg"), 0.0) >= 0.099:
                    continue  # 涨停不成交
                price = px * (1 + slip)
                budget = min(float(o.get("budget") or 0.0), cash)
                if budget <= 0:
                    continue
                shares = int(budget // (price * lot)) * lot
                if shares <= 0:
                    continue
                value = price * shares
                fee = self._fee(value)
                if value + fee > cash:
                    continue
                cash -= value + fee
                old = pos.get(code)
                if old:
                    tot = old["shares"] + shares
                    old["cost"] = (old["cost"] * old["shares"] + price * shares + fee) / tot
                    old["shares"] = tot
                else:
                    pos[code] = {"shares": shares, "cost": (value + fee) / shares, "peak": px,
                                 "days": 0, "entry": day.isoformat()}
        return cash

    # ------------------------------------------------------------ plan
    def _plan(self, profile: str, targets: list[dict], exits: dict[str, list[str]],
              pos: dict, px: dict, nav: float, band: float, min_hold: int,
              lot: int) -> list[dict]:
        tgt = {t["code"]: t["weight"] for t in targets}
        cur = ({c: p["shares"] * px.get(c, p["cost"]) / nav for c, p in pos.items()}
               if nav > 0 else {})
        orders: list[dict] = []
        for code in sorted(set(tgt) | set(cur)):
            w = tgt.get(code, 0.0)
            cw = cur.get(code, 0.0)
            delta = w - cw
            p = pos.get(code)
            # 目标 0 = 明确退出，不受调仓带限制（与实盘 make_orders 一致）
            full_exit = w <= 1e-9 < cw
            if abs(delta) < band and not full_exit:
                continue
            if delta < 0 and p:
                if p["days"] < min_hold:
                    continue      # 最短持有：与实盘校验器的硬约束一致
                if full_exit:
                    shares = int(p["shares"])
                else:
                    budget = abs(delta) * nav
                    shares = int(budget // (float(px.get(code) or p["cost"]) * lot)) * lot
                    if shares <= 0:
                        # 凑不足一手就不动。早先这里 `... * lot or p["shares"]` 会让
                        # 一次「减仓 1%」把整只清掉（回测比实盘激进，收益虚高）
                        continue
                shares = min(shares, int(p["shares"]))
                if shares <= 0:
                    continue
                default = sell_rules.REBALANCE_TRIM if not full_exit else "策略退出"
                reason = (exits.get(code) or [default])[0]
                orders.append({"code": code, "side": "sell", "shares": shares, "reason": reason})
            elif delta > 0:
                if not px.get(code):
                    continue
                orders.append({"code": code, "side": "buy", "budget": delta * nav})
        orders.sort(key=lambda o: (0 if o["side"] == "sell" else 1, -int(o.get("shares") or 0)))
        return orders

    @staticmethod
    def _merge_risk(orders: list[dict], risk, pv: dict, guard: RiskGuard) -> list[dict]:
        """把风控强平 / 降仓合并进策略单：同一只取「卖得更多」的那笔。"""
        held = {p["code"]: p for p in pv.get("positions", [])}
        sells = {o["code"]: o for o in orders if o["side"] == "sell"}
        for f in risk.force_sells:
            h = held.get(f["code"])
            if not h:
                continue
            sells[f["code"]] = {"code": f["code"], "side": "sell", "shares": int(h["shares"]),
                                "reason": sell_rules.HARD_STOP}
        if risk.scale_to is not None:
            for o in guard.apply_scale(pv, risk.scale_to):
                cur = sells.get(o["code"])
                if cur is None or int(o["shares"]) > int(cur["shares"]):
                    sells[o["code"]] = {"code": o["code"], "side": "sell",
                                        "shares": int(o["shares"]),
                                        "reason": sell_rules.REBALANCE_TRIM}
        buys = [o for o in orders if o["side"] == "buy" and o["code"] not in sells]
        return list(sells.values()) + buys

    # ------------------------------------------------------------ targets
    def _targets(self, profile: str, rows: dict, pos: dict, pre: _Precomputed, ts,
                 guard: RiskGuard) -> tuple[list[dict], dict[str, list[str]]]:
        lim = pool.limits(self.cfg, profile)
        st = pool.strategy(self.cfg, profile)
        max_single = float(lim["max_single"])
        max_pos = int(lim["max_positions"])
        cooling = guard.cooling(profile)
        exits: dict[str, list[str]] = {}

        if pool.kind(self.cfg, profile) == "steady":
            equity = [c for c in rows if not pool.is_defensive(c)]
            close_i = _num(pre.idx_close.get(ts), 0.0)
            ma60 = _num(pre.idx_ma60.get(ts), 0.0)
            all_neg = all(rows[c]["ret20"] <= 0 for c in equity) if equity else True
            if close_i < ma60 and all_neg:
                hedge = st.get("hedge_code", "511010")
                if hedge in rows:
                    return [{"code": hedge, "weight": min(max_single,
                                                           float(lim["max_equity"]))}], exits
                return [], exits
            ranked = sorted(equity, key=lambda c: rows[c]["ret20"], reverse=True)[:2]
            if not ranked:
                return [], exits
            budget = min(float(lim["max_equity"]), max_single * len(ranked))
            w = min(max_single, budget / len(ranked))
            return [{"code": c, "weight": w} for c in ranked], exits

        # aggressive：择时上限与实盘同一份判定
        cap, _label = features.timing_cap(
            _num(pre.idx_close.get(ts), 0.0), _num(pre.idx_ma60.get(ts), float("nan")),
            _num(pre.idx_ma120.get(ts), float("nan")), _num(pre.idx_ret20.get(ts), float("nan")),
            bool(st.get("use_timing", False)))
        if cap <= 0:
            return [], exits
        params = sell_rules.strategy_params(st, lim)
        keep: list[str] = []
        for code, p in pos.items():
            r = rows.get(code)
            if not r:
                keep.append(code)          # 数据缺失不是卖出理由
                continue
            reasons = sell_rules.sell_reasons(
                above_ma20=bool(r["close"] > r["ma20"]),
                peak_dd=r["close"] / p["peak"] - 1.0 if p["peak"] else 0.0,
                days_held=int(p["days"]),
                pnl_pct=r["close"] / p["cost"] - 1.0 if p["cost"] else 0.0,
                rel_strength=_num(r["rel"]),
                **params)
            if reasons:
                exits[code] = reasons
            else:
                keep.append(code)
        cands: list[tuple[float, str]] = []
        for code, r in rows.items():
            if code in keep:
                continue
            feat = {"ok": True, "last": r["close"], "ma20": r["ma20"], "ma60": r["ma60"],
                    "rel_strength": _num(r["rel"]), "vol20": _num(r["vol20"]),
                    "vol_ratio": _num(r["vol_ratio"]), "pct_chg": _num(r["pct_chg"]),
                    "amount20": _num(r["amount20"]), "warmup": ""}
            if str(cooling.get(code) or "") >= ts.date().isoformat():
                continue
            if features.entry_filters(self.cfg, profile, feat, False):
                continue
            cands.append((_num(r["score"]), code))
        cands.sort(reverse=True)
        slots = max(0, min(max_pos, int(st.get("top_n", 3))) - len(keep))
        picks = keep + [c for _, c in cands[:slots]]
        picks = picks[:max_pos]
        if not picks:
            return [], exits
        w = min(max_single, cap / len(picks))
        return [{"code": c, "weight": w} for c in picks], exits

    # ------------------------------------------------------------ portfolio
    @staticmethod
    def _portfolio(pos: dict, close_px: dict, cash: float, peak_nav: float) -> dict:
        rows = []
        mv = 0.0
        for c, p in pos.items():
            px = float(close_px.get(c, p["cost"]))
            value = px * p["shares"]
            mv += value
            rows.append({"code": c, "name": pool.name(c), "shares": int(p["shares"]),
                         "cost": float(p["cost"]), "last": px,
                         "market_value": round(value, 2),
                         "pnl_pct": round(px / p["cost"] - 1.0, 4) if p["cost"] else 0.0,
                         "peak_dd": round(px / p["peak"] - 1.0, 4) if p["peak"] else 0.0,
                         "defensive": pool.is_defensive(c)})
        nav = cash + mv
        return {"nav": round(nav, 2), "cash": round(cash, 2), "market_value": round(mv, 2),
                "peak_nav": round(peak_nav, 2),
                "drawdown": round(nav / peak_nav - 1.0, 4) if peak_nav > 0 else 0.0,
                "positions": rows, "positions_n": len(rows)}

    # ------------------------------------------------------------ summary
    def _summarize(self, profile: str, capital: float, nav_rows: list[dict],
                   trades: list[dict]) -> dict:
        if not nav_rows:
            raise ValueError("没有产生净值序列")
        df = pd.DataFrame(nav_rows)
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date")
        nav = df["nav"]
        rets = nav.pct_change().dropna()
        total_ret = float(nav.iloc[-1] / capital - 1.0)
        years = max((df.index[-1] - df.index[0]).days / 365.25, 1 / 365.25)
        cagr = float((nav.iloc[-1] / capital) ** (1 / years) - 1)
        mdd = float((nav / nav.cummax() - 1).min())
        vol = float(rets.std(ddof=0) * math.sqrt(252))
        sharpe = float(rets.mean() / rets.std(ddof=0) * math.sqrt(252)) if rets.std(ddof=0) > 0 else 0.0
        wins = [t for t in trades if t["ret"] > 0]
        return {
            "profile": profile,
            "start": df.index[0].date().isoformat(),
            "end": df.index[-1].date().isoformat(),
            "days": len(df),
            "capital": capital,
            "final_nav": round(float(nav.iloc[-1]), 2),
            "total_return": round(total_ret, 4),
            "cagr": round(cagr, 4),
            "max_drawdown": round(mdd, 4),
            "volatility": round(vol, 4),
            "sharpe": round(sharpe, 2),
            "calmar": round(cagr / abs(mdd), 2) if mdd < 0 else 0.0,
            "trades": len(trades),
            "win_rate": round(len(wins) / len(trades), 4) if trades else 0.0,
            "avg_trade_ret": round(sum(t["ret"] for t in trades) / len(trades), 4) if trades else 0.0,
            "avg_hold_days": round(sum(t["days"] for t in trades) / len(trades), 1) if trades else 0.0,
            "exposure": round(float((df["positions"] > 0).mean()), 4),
            "nav_series": [{"date": d.date().isoformat(), "nav": float(v),
                            "drawdown": float(df.loc[d, "drawdown"])}
                           for d, v in nav.items()],
            "trade_list": trades[-300:],
            "monthly": self._monthly(df),
        }

    @staticmethod
    def _monthly(df: pd.DataFrame) -> list[dict]:
        m = df["nav"].resample("ME").last()
        r = m.pct_change().dropna()
        return [{"month": d.strftime("%Y-%m"), "ret": round(float(v), 4)} for d, v in r.items()]
