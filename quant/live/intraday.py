"""实时决策循环（盘中）。

系统的决策有两种口径（`decision.mode`）：

- **close（收盘数据）**：收盘后跑，用当日收盘数据，次日开盘执行；
- **live（实时数据）**：交易时段内每 N 分钟跑一次，用**现价当作今天的收盘价**
  重算全部特征，答案就是「如果现在收盘，该持有什么」。

两者共用同一套引擎：快照（`snapshot.build_snapshot(live_quotes=...)`）、
校验器、风控、下单、账本完全一致，唯一区别是「最后一根 bar 用实时价还是收盘价」。
差别落在三处：

1. **量能类条件先关掉**：盘中成交量只有半天，量比/成交额会系统性偏低，
   `live_row` 给中性占位，别拿它当「放量不足」。
2. **必须限频**：日内信号噪声大，靠 `intraday.min_gap_sec` + `decision.live_max_orders_per_day`
   把「手滑」的成本封顶。
3. **收盘决策永远优先**：同一天晚上 15:35 的收盘决策会用同一份数据重算一遍，
   实时决策留下的 pending 单会被它取代（同 as_of 的 `_drop_superseded_orders`）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import pandas as pd

from ..core import features, pool
from ..guard import validator
from ..util import BUS, now_cn, today_cn

# 兼容旧引用：这两个函数已经搬进 core/features（回测/快照也要用）
live_row = features.live_row
_num = features._num


def intraday_fails(row: dict, st: dict, cooling: bool) -> list[str]:
    """盘中版入场过滤：与日线一致，但去掉量能类条件。"""
    fails: list[str] = []
    if not row.get("ok"):
        return ["数据不足"]
    if not (row["last"] > row["ma20"] > row["ma60"]):
        fails.append("非多头排列")
    if row.get("rel_strength", 0) <= 0:
        fails.append("相对强度非正")
    if row.get("vol20", 0) >= float(st.get("max_vol20", 0.40)):
        fails.append("波动超限")
    if row.get("pct_chg", 0) > float(st.get("max_day_gain", 0.05)):
        fails.append("当日涨幅过大")
    if cooling:
        fails.append("冷却期")
    return fails


@dataclass
class IntradayResult:
    ok: bool = True
    skipped: str = ""
    mode: str = "live"
    checked: int = 0
    candidates: list[dict] = field(default_factory=list)
    orders: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "skipped": self.skipped, "mode": self.mode,
                "checked": self.checked,
                "candidates": [{"code": c["code"], "score": c.get("score", 0),
                                "last": c.get("last")} for c in self.candidates],
                "orders": self.orders, "notes": self.notes}


def plan_targets(positions: list[dict], picks: list[dict], max_single: float,
                 cap: float, max_positions: int) -> list[dict]:
    """老接口保留：盘中只加仓时的目标权重（既有持仓原样保留 + 新候选按剩余额度配比）。

    新版的实时决策走完整 `Engine.decide(mode="live")`，不再用它；
    保留是因为外部脚本/旧测试还在引用。
    """
    held = [{"code": p["code"], "weight": round(float(p.get("weight") or 0.0), 4)}
            for p in positions if float(p.get("weight") or 0.0) > 1e-9]
    held_codes = {h["code"] for h in held}
    slots = max(0, int(max_positions) - len(held))
    fresh = [c for c in picks if c["code"] not in held_codes][:slots]
    room = float(cap) - sum(h["weight"] for h in held)
    if not fresh or room <= 1e-9:
        return held
    per = min(float(max_single), room / len(fresh))
    if per <= 1e-9:
        return held
    return held + [{"code": c["code"], "weight": round(per, 4)} for c in fresh]


class IntradayLoop:
    """实时决策循环：一次 tick = 一次完整决策（含卖出），由 UI 定时器或命令行驱动。"""

    def __init__(self, engine) -> None:
        self.engine = engine

    # ------------------------------------------------------------ config
    @property
    def cfg(self) -> dict:
        return (self.engine.cfg.get("decision") or {})

    @property
    def icfg(self) -> dict:
        return (self.engine.cfg.get("intraday") or {})

    def enabled(self) -> bool:
        """实时模式是总开关；`intraday.enabled` 只作为额外的软开关。"""
        if self.engine.decision_mode() != "live":
            return False
        return bool(self.icfg.get("enabled", True))

    def in_window(self, now=None) -> bool:
        now = now or now_cn()
        if now.weekday() >= 5:
            return False
        try:
            if not self.engine.is_trading_day(now.date()):
                return False
        except Exception:  # noqa: BLE001
            return False
        hm = now.hour * 100 + now.minute
        return (935 <= hm <= 1125) or (1305 <= hm <= 1455)

    # ------------------------------------------------------------ helpers
    def _today_orders(self, profile: str) -> list[dict]:
        day = today_cn().isoformat()
        return [o for o in self.engine.store.orders(profile, 50)
                if o["as_of"] == day and str(o.get("mode") or "") == "live"
                and o["status"] in ("pending", "sent", "submitted", "partial", "filled")]

    def _executed_today(self, profile: str) -> int:
        """今天实时决策已经实际下出去的笔数（按 meta 计数，不受 client_id 复用影响）。"""
        try:
            return int(self.engine.store.get_meta(f"live_orders:{profile}:{today_cn().isoformat()}", 0) or 0)
        except Exception:  # noqa: BLE001
            return 0

    # ------------------------------------------------------------ tick
    def tick(self, profile: str | None = None, dry_run: bool = False) -> dict:
        eng = self.engine
        res = IntradayResult()
        if not self.enabled():
            res.skipped = "当前是收盘决策模式（decision.mode != live）"
            return res.as_dict()
        if not self.in_window():
            res.skipped = "不在交易时段（09:35-11:25 / 13:05-14:55）"
            return res.as_dict()

        prof = profile or eng.executor() or (eng.profiles() or [None])[0]
        if not prof:
            res.skipped = "没有启用的组合"
            return res.as_dict()
        if eng.risk.is_halted(prof, today_cn()):
            res.skipped = "组合处于熔断期"
            return res.as_dict()

        # 频率闸门：两次实时决策之间至少隔 min_gap_sec
        gap = int(self.icfg.get("min_gap_sec", 900))
        try:
            last = float(eng.store.get_meta(f"live_at:{prof}", 0) or 0)
        except Exception:  # noqa: BLE001
            last = 0.0
        if last and time.time() - last < gap:
            res.skipped = f"距上次实时决策不足 {gap // 60} 分钟"
            return res.as_dict()

        # 每日笔数上限
        cap = int(self.cfg.get("live_max_orders_per_day",
                               self.icfg.get("max_orders_per_day", 2)))
        used = self._executed_today(prof)
        if used >= cap:
            res.skipped = f"今日实时决策已下 {used} 笔，达到上限 {cap}"
            return res.as_dict()

        r = eng.decide(prof, force=True, mode="live")
        try:
            eng.store.set_meta(f"live_at:{prof}", time.time())
        except Exception:  # noqa: BLE001
            pass
        res.checked = 1
        pending = [o for o in (r.get("orders") or []) if o.get("status") == "pending"]
        res.orders = pending
        if r.get("notes"):
            res.notes = [n.get("text", "") for n in r["notes"] if n.get("text")][:4]
        if not r.get("ok"):
            reasons = "；".join((r.get("validation") or {}).get("reasons", [])[:2])
            res.skipped = f"实时决策未通过：{reasons or '见日志'}"
            return res.as_dict()
        if not pending:
            res.skipped = "实时决策：无交易"
            return res.as_dict()
        if dry_run:
            res.notes.append("演练模式：只记录，不报单")
            return res.as_dict()

        if bool(self.cfg.get("live_auto_execute", False)):
            robot = bool((eng.cfg.get("rpa") or {}).get("auto_run", False)) and \
                eng.broker.name == "manual"
            ex = eng.execute(prof, force=True, robot=robot)
            res.orders = ex.get("results", [])
            sent = len([o for o in res.orders if o.get("status_now") in ("filled", "submitted")])
            if sent:
                try:
                    eng.store.set_meta(
                        f"live_orders:{prof}:{today_cn().isoformat()}",
                        used + sent)
                except Exception:  # noqa: BLE001
                    pass
            res.notes.append(f"已按实时决策提交 {sent} 笔")
        else:
            res.notes.append("已生成实时订单，等待执行（设置里可开「实时决策自动下单」）")
        eng.store.log_event("INFO", "live_decide",
                            f"{prof} 实时决策：{len(pending)} 笔订单",
                            {"codes": [o["code"] for o in pending]})
        BUS.info(f"{prof} 实时决策：{len(pending)} 笔订单", codes=[o["code"] for o in pending])
        return res.as_dict()

    # ------------------------------------------------------------ status
    def status(self) -> dict:
        prof = self.engine.executor() or (self.engine.profiles() or [""])[0]
        done = self._today_orders(prof) if prof else []
        return {"enabled": self.enabled(), "mode": self.engine.decision_mode(),
                "in_window": self.in_window(),
                "interval_sec": int(self.icfg.get("interval_sec", 300)),
                "max_orders_per_day": int(self.cfg.get("live_max_orders_per_day",
                                                       self.icfg.get("max_orders_per_day", 2))),
                "orders_today": len(done)}
