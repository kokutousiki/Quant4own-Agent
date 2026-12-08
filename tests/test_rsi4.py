"""第四轮 RSI 回归：账本原子性 / 订单状态机 / 回测口径 / 指标窗口 / 数据降级。

每条用例对应 docs/rsi-2026-12-01.md 里的一处真实缺陷，修复前都能复现。
"""
from __future__ import annotations

import copy
import json
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd

from quant import config as cfgmod
from quant.broker.base import Broker, Fill, Ledger
from quant.config import load_config
from quant.core import features, indicators as ta
from quant.guard import sell_rules, validator
from quant.guard.circuit import RiskDecision, RiskGuard
from quant.memory.store import Store

CFG = load_config()
AG = "aggressive_lf"
ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ helpers
def workdir() -> Path:
    d = ROOT / "cache" / "_rsi4" / "tests" / uuid.uuid4().hex
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_store(name: str = "t.db") -> Store:
    return Store(workdir() / name)


def make_frame(prices: list[float]) -> pd.DataFrame:
    idx = pd.bdate_range("2024-01-01", periods=len(prices))
    close = pd.Series(prices, index=idx, dtype=float)
    return pd.DataFrame({"open": close, "high": close * 1.005, "low": close * 0.995,
                         "close": close, "volume": 1e8, "amount": close * 1e8}, index=idx)


class FakeHub:
    def __init__(self, idx: pd.DataFrame, frames: dict[str, pd.DataFrame]) -> None:
        self._idx, self._frames = idx, frames

    def index_bars(self, profile: str = "steady") -> pd.DataFrame:
        return self._idx

    def bars(self, code: str) -> pd.DataFrame:
        return self._frames[code]


class _FakeBroker(Broker):
    name = "paper"
    label = "测试通道"

    def __init__(self, status: str = "submitted", filled: int = 0) -> None:
        self.calls: list[dict] = []
        self.status, self.filled = status, filled

    def submit(self, order: dict, profile: str, as_of: str) -> Fill:
        self.calls.append(dict(order))
        return Fill(ok=True, status=self.status, filled_shares=self.filled or int(order["shares"]),
                    price=float(order.get("price") or 1.0), fee=5.0, message="ok")

    def available(self):
        return True, ""


def light_engine(store: Store, broker) -> object:
    """只装 execute() 需要的部件，避免拉起整个 Engine（会连网抓行情）。"""
    from quant.live.engine import Engine
    eng = Engine.__new__(Engine)
    eng.cfg = CFG
    eng.store = store
    eng.broker = broker
    eng._lock = threading.RLock()
    eng.is_executor = lambda p: True      # 这里只测订单状态机，不测组合权限
    eng.risk = type("R", (), {"is_halted": staticmethod(lambda p, d: False)})()
    eng.hub = type("H", (), {"last_n_dates": staticmethod(
        lambda n: [pd.Timestamp("2026-11-27").date()] * n)})()
    eng.invalidate = lambda: None
    return eng


# ------------------------------------------------------------------ 1. 账本原子性
def test_fill_is_atomic_when_a_write_fails() -> None:
    st = new_store("atomic.db")
    st.account("p", 10000.0)
    st.set_cash("p", 10000.0)
    orig = st.set_cash

    def boom(profile, cash):
        raise RuntimeError("模拟写库失败")

    st.set_cash = boom  # type: ignore[assignment]
    try:
        Ledger(CFG, st).apply_fill("p", "512480", "buy", 100, 1.0, 5.0, "2026-11-27")
    except RuntimeError:
        pass
    else:
        raise AssertionError("写库失败必须抛出")
    st.set_cash = orig  # type: ignore[assignment]
    assert st.position("p", "512480") is None, "现金没扣成功时，持仓不能留下"
    assert abs(st.cash("p") - 10000.0) < 1e-6


def test_fill_commits_position_and_cash_together() -> None:
    st = new_store("atomic2.db")
    st.account("p", 10000.0)
    st.set_cash("p", 10000.0)
    res = Ledger(CFG, st).apply_fill("p", "512480", "buy", 100, 1.0, 5.0, "2026-11-27")
    assert res["ok"], res
    assert st.position("p", "512480")["shares"] == 100
    assert abs(st.cash("p") - (10000 - 100 - 5)) < 1e-6


# ------------------------------------------------------------------ 2. 订单状态机
def test_add_order_does_not_resurrect_a_sent_order() -> None:
    st = new_store("orders.db")
    rec = {"client_id": "2026-11-27:p:512480:buy", "as_of": "2026-11-27", "profile": "p",
           "code": "512480", "side": "buy", "shares": 100, "price": 1.0,
           "status": "pending", "reason": "t", "note": ""}
    oid = st.add_order(rec)
    st.set_order_status(oid, "sent", note="机器人已发送")
    # 重新决策会用同一个 client_id 再插一次：绝不能把它打回 pending
    st.add_order({**rec, "shares": 300})
    row = st.order(oid)
    assert row["status"] == "sent", row
    assert int(row["shares"]) == 100, f"已发出去的委托被改成了 {row['shares']} 股"


def test_execute_submits_only_the_remaining_shares() -> None:
    st = new_store("remain.db")
    st.account(AG, 100000.0)
    st.set_cash(AG, 100000.0)
    oid = st.add_order({"client_id": "c1", "as_of": "2026-11-27", "profile": AG,
                        "code": "512480", "side": "buy", "shares": 100, "price": 1.0,
                        "status": "pending", "reason": "", "note": ""})
    st.set_order_status(oid, "partial", filled_shares=40)
    broker = _FakeBroker()
    eng = light_engine(st, broker)
    eng.execute(AG, as_of="2026-11-27")
    assert broker.calls and broker.calls[0]["shares"] == 60, broker.calls


def test_partial_fill_is_not_marked_filled() -> None:
    st = new_store("partial.db")
    st.account(AG, 100000.0)
    st.set_cash(AG, 100000.0)
    oid = st.add_order({"client_id": "c2", "as_of": "2026-11-27", "profile": AG,
                        "code": "512480", "side": "buy", "shares": 100, "price": 1.0,
                        "status": "pending", "reason": "", "note": ""})
    eng = light_engine(st, _FakeBroker(status="filled", filled=40))
    eng.execute(AG, as_of="2026-11-27")
    row = st.order(oid)
    assert row["status"] == "partial", row
    assert int(row["filled_shares"]) == 40, row


def test_confirm_fill_books_actual_shares_from_ledger() -> None:
    """QMT 通道没有 confirm_fill，走账本分支：必须用「实际记账股数」而不是回填股数。"""
    st = new_store("confirm.db")
    st.account("p", 10000.0)
    st.set_cash("p", 0.0)
    st.upsert_position("p", "512480", "半导体", 500, 1.0, 1.0, "2026-11-20", 1.0, 3)
    oid = st.add_order({"client_id": "c3", "as_of": "2026-11-27", "profile": "p",
                        "code": "512480", "side": "sell", "shares": 1000, "price": 1.0,
                        "status": "pending", "reason": "", "note": ""})
    eng = light_engine(st, _FakeBroker())
    eng.ledger = Ledger(CFG, st)
    eng.broker = type("Q", (), {"name": "qmt", "label": "qmt",
                                "commission": staticmethod(lambda v: 5.0)})()
    res = eng.confirm_fill(oid, 1.0, 1000)
    assert res["ok"], res
    row = st.order(oid)
    assert int(row["filled_shares"]) == 500, f"账本只记了 500 股，订单却写成 {row['filled_shares']}"
    assert row["status"] == "partial", row


# ------------------------------------------------------------------ 3. 回测口径
def _backtest_trim_case():
    from quant.backtest.engine import BacktestEngine
    n = 130
    idx = make_frame(list(np.linspace(100, 130, n)))
    aaa = [10.0] * 60 + list(np.linspace(10, 26, 40)) + [26.0] * (n - 100)
    hub = FakeHub(idx, {"AAA": make_frame(aaa), "BBB": make_frame([10.0] * n)})
    cfg = copy.deepcopy(CFG)
    cfg["profiles"]["steady"]["universe"] = ["AAA", "BBB"]
    cfg["profiles"]["steady"]["limits"]["max_single"] = 0.2
    cfg["profiles"]["steady"]["strategy"]["use_timing"] = False
    cfg["broker"]["slippage_bp"] = 0.0
    return BacktestEngine(cfg, hub), cfg


def test_backtest_trim_under_one_lot_does_not_liquidate() -> None:
    bt, cfg = _backtest_trim_case()
    r = bt.run("steady", "2024-01-01", "2024-12-31", capital=10000)
    trims = [t for t in r["trade_list"] if t["code"] == "AAA" and t["reason"] == "调仓减仓"]
    assert not trims, f"减仓凑不足一手时不该整只卖出，实际成交：{trims}"


def test_apply_scale_is_idempotent() -> None:
    guard = RiskGuard(CFG, type("S", (), {"get_meta": lambda *a, **k: None,
                                          "set_meta": lambda *a, **k: None})())
    pv = {"nav": 100000.0, "positions": [
        {"code": "512480", "shares": 50000, "last": 1.0, "defensive": False},
        {"code": "518880", "shares": 20000, "last": 1.0, "defensive": True}]}
    # 权益 50000，已经等于 50%，不应再卖
    assert guard.apply_scale(pv, 0.5) == []
    # 权益 80000 → 目标 50000，卖 30000（37.5%），不是「每只砍一半」
    pv2 = {"nav": 100000.0, "positions": [
        {"code": "512480", "shares": 80000, "last": 1.0, "defensive": False}]}
    orders = guard.apply_scale(pv2, 0.5)
    assert len(orders) == 1 and orders[0]["shares"] == 30000, orders


def test_sell_reasons_are_shared_between_live_and_backtest() -> None:
    reasons = sell_rules.sell_reasons(above_ma20=False, peak_dd=-0.13, days_held=30,
                                      pnl_pct=-0.05, rel_strength=-0.02,
                                      stop_drawdown=0.12, time_stop_days=25,
                                      time_stop_loss=-0.03, rel_neg_days=3)
    assert sell_rules.MA_BREAK in reasons and sell_rules.PEAK_DD in reasons, reasons
    assert sell_rules.TIME_STOP in reasons and sell_rules.REL_NEG in reasons, reasons
    assert sell_rules.needs_cooling(sell_rules.HARD_STOP)
    assert not sell_rules.needs_cooling(sell_rules.MA_BREAK)


# ------------------------------------------------------------------ 4. 指标窗口
def test_moving_average_needs_full_window() -> None:
    s = pd.Series(np.linspace(1, 2, 30))
    assert pd.isna(ta.sma(s, 60).iloc[-1]), "30 个点不能算出 MA60"
    assert pd.isna(ta.sma(s, 60).iloc[59] if len(s) > 59 else float("nan"))
    assert pd.isna(ta.last_valid(pd.Series([np.nan, np.nan]))), "全 NaN 必须返回 NaN 而不是 0.0"
    assert not ta.ready(s, 60) and ta.ready(pd.Series(np.arange(60.0)), 60)


def test_feature_row_marks_warmup_instead_of_faking() -> None:
    df = make_frame([1.0] * 40)            # 只有 40 根，MA120/ret60 都算不出来
    idx = make_frame([100.0] * 200)
    row = features.feature_row(CFG, AG, "512480", df, idx)
    assert row["ok"] is False, row
    assert row["warmup"], "数据不足必须写清楚缺什么"
    assert features.entry_filters(CFG, AG, row)[0].startswith("数据不足")


def test_market_state_fails_closed_without_ma60() -> None:
    st = features.market_state(CFG, AG, make_frame([100.0] * 30))
    assert st["max_equity"] == 0.0, st
    assert "不足" in st["timing_label"]


# ------------------------------------------------------------------ 5. 风控/闸门
def test_lockout_and_degraded_block_new_entries() -> None:
    from quant.live.engine import Engine
    eng = Engine.__new__(Engine)
    snap = {"data_quality": {"degraded": ["512480"], "missing": [{"code": "588000"}]}}
    targets = [{"code": "512480", "weight": 0.2}, {"code": "588000", "weight": 0.2},
               {"code": "515030", "weight": 0.2}]
    out = eng._block_new_entries("p", targets, {"515030"}, snap,
                                 RiskDecision(lockout_buy=True), [])
    assert [t["code"] for t in out] == ["515030"], out


def test_halt_liquidation_is_not_vetoed_by_min_hold() -> None:
    """熔断清仓会遇到「最短持有」校验；实盘必须覆盖它，否则一股都卖不掉。"""
    snap = {"as_of": "2026-11-27", "universe": [{"code": "512480", "last": 1.0}],
            "holdings": [{"code": "512480", "weight": 0.5, "days_held": 1}],
            "cooling": {}, "constraints": {"max_equity": 1.0}}
    vr = validator.validate(CFG, AG, snap, [])
    assert not vr.ok and any("未满" in r for r in vr.reasons), vr.reasons
    pv = {"nav": 100000.0, "cash": 50000.0,
          "positions": [{"code": "512480", "last": 1.0, "weight": 0.5, "shares": 50000}]}
    plan = validator.make_orders(CFG, AG, snap, pv, [], "2026-11-27")
    sells = [o for o in plan["orders"] if o["side"] == "sell"]
    assert sells and sells[0]["shares"] == 50000, plan["orders"]


# ------------------------------------------------------------------ 6. 净值/配置
def test_record_nav_refreshes_created_at_on_resettle() -> None:
    st = new_store("nav.db")
    st.account("p", 10000.0)
    st.record_nav("2026-11-27", "p", 10000.0, 10000.0, 0.0, 0.0, 10000.0)
    first = st.latest_nav("p")["created_at"]
    time.sleep(1.05)
    st.record_nav("2026-11-27", "p", 10050.0, 10050.0, 0.0, 0.0, 10050.0)
    assert st.latest_nav("p")["created_at"] != first, "同日重结算必须刷新 created_at"


def test_broken_config_raises_instead_of_silently_defaulting() -> None:
    p = workdir() / "config.json"
    p.write_text("{ 坏掉的 json", encoding="utf-8")
    try:
        cfgmod.load_config(p)
    except cfgmod.ConfigError:
        pass
    else:
        raise AssertionError("配置解析失败必须报错，不能静默用 live+5万 的默认值启动")


def test_config_bom_is_accepted() -> None:
    p = workdir() / "config.json"
    p.write_text("\ufeff" + json.dumps({"mode": "paper"}), encoding="utf-8")
    assert cfgmod.load_config(p)["mode"] == "paper"


def test_full_exit_sells_every_share_not_floor() -> None:
    """清仓不能按手数向下取整。

    实盘复现（2026-12-02）：目标全清仓，512170 持仓 300 股、权重 0.205、价 0.331，
    0.205×484.3=99.28 元 → 99.28 // 33.10 = 2 手 → 只挂 200 股，剩 100 股永远清不掉。
    """
    snap = {"as_of": "2026-12-01", "universe": [{"code": "512170", "last": 0.331},
                                                 {"code": "159869", "last": 0.922}],
            "holdings": [], "cooling": {}, "constraints": {"max_equity": 1.0}}
    pv = {"nav": 484.3, "cash": 147.7, "positions": [
        {"code": "512170", "last": 0.331, "weight": 0.205, "shares": 300},
        {"code": "159869", "last": 0.922, "weight": 0.1904, "shares": 100}]}
    plan = validator.make_orders(CFG, "aggressive", snap, pv, [], "2026-12-01")
    sells = {o["code"]: o["shares"] for o in plan["orders"] if o["side"] == "sell"}
    assert sells == {"512170": 300, "159869": 100}, sells


def test_partial_trim_still_uses_whole_lots() -> None:
    """清仓要卖光，但「部分减仓」仍必须整手、不能顺手卖掉零头。"""
    snap = {"as_of": "2026-12-01", "universe": [{"code": "512480", "last": 1.0}],
            "holdings": [], "cooling": {}, "constraints": {"max_equity": 1.0}}
    pv = {"nav": 50000.0, "cash": 40000.0,
          "positions": [{"code": "512480", "last": 1.0, "weight": 0.20, "shares": 10000}]}
    plan = validator.make_orders(CFG, "aggressive_lf", snap, pv,
                                 [{"code": "512480", "weight": 0.10}], "2026-12-01")
    sells = {o["code"]: o["shares"] for o in plan["orders"] if o["side"] == "sell"}
    assert sells == {"512480": 5000}, sells


def test_inflight_sent_order_is_not_duplicated() -> None:
    """已发出去、还没人核对的委托，不能被下一份决策再发一遍。

    实盘复现（2026-12-02）：159869 持仓 100 股，账上有两笔 100 股卖单 #11(as_of 11-30)
    与 #16(as_of 12-01)，两笔都是 sent —— 券商那边就是重复委托。
    """
    st = new_store("inflight.db")
    st.account(AG, 1.0)
    st.set_cash(AG, 0.0)
    oid = st.add_order({"client_id": "2026-11-30:aggressive_lf:159869:sell",
                        "as_of": "2026-11-30", "profile": AG, "code": "159869",
                        "side": "sell", "shares": 100, "price": 0.9,
                        "status": "pending", "reason": "", "note": ""})
    st.set_order_status(oid, "sent", note="机器人已发送")
    eng = light_engine(st, _FakeBroker())
    inf = eng._inflight(AG, "2026-12-01")
    assert inf == {("159869", "sell"): 100}, inf
    notes: list[dict] = []
    out = eng._apply_inflight([{"code": "159869", "side": "sell", "shares": 100}], inf, notes)
    assert out == [] and notes, (out, notes)
    # 在途 60 股时，新单只下 40 股
    out2 = eng._apply_inflight([{"code": "512170", "side": "sell", "shares": 100}],
                               {("512170", "sell"): 60}, [])
    assert out2[0]["shares"] == 40, out2


def test_fill_dated_by_execution_day_not_decision_day() -> None:
    """成交/建仓日 = 实际成交那天，不是订单的决策日。

    实盘证据（2026-12-02 查库）：fill#4 的 as_of=2026-11-30，但 created_at 是
    2026-12-01 11:53；fill#3 甚至记成了 2026-11-28（周六，非交易日）。
    """
    from quant.util import now_cn
    st = new_store("fillday.db")
    st.account(AG, 10000.0)
    st.set_cash(AG, 10000.0)
    oid = st.add_order({"client_id": "2026-11-30:aggressive_lf:512480:buy",
                        "as_of": "2026-11-30", "profile": AG, "code": "512480",
                        "side": "buy", "shares": 100, "price": 1.0,
                        "status": "pending", "reason": "", "note": ""})
    eng = light_engine(st, _FakeBroker())
    eng.ledger = Ledger(CFG, st)
    eng.broker = type("Q", (), {"name": "qmt", "label": "qmt",
                                "commission": staticmethod(lambda v: 5.0)})()
    res = eng.confirm_fill(oid, 1.0, 100)
    assert res["ok"], res
    today = now_cn().date().isoformat()
    fill = st.fills(5)[0]
    assert fill["as_of"] == today, f"成交应记成交日 {today}，实际 {fill['as_of']}"
    assert st.position(AG, "512480")["entry_date"] == today, "建仓日不能用决策日"
    assert st.order(oid)["as_of"] == "2026-11-30", "订单本身的决策日不能被改"


# ------------------------------------------------------------------ 7. 决策时机
def _light_scheduler(store: Store, as_of: str, agent_ok: bool = True):
    from quant.live.scheduler import Scheduler
    eng = type("E", (), {})()
    eng.cfg = CFG
    eng.store = store
    eng.notifier = type("N", (), {"send": staticmethod(lambda *a, **k: None)})()
    eng.as_of = lambda: as_of
    eng.is_trading_day = lambda d=None: True
    eng.profiles = lambda: [AG]
    eng.agent = type("A", (), {"available": staticmethod(lambda: agent_ok)})()
    eng.decide = lambda p, **kw: {"ok": True, "orders": [], "cached": False}
    eng.update_market = lambda **k: {}
    return Scheduler(eng)


def test_decide_waits_for_today_bar() -> None:
    """15:35 收盘后决策：当天 K 线没到就不跑，过了重试窗口就明确放弃（不静默空转）。"""
    from datetime import datetime
    st = new_store("sched1.db")
    sch = _light_scheduler(st, "2026-11-30")     # 今天 12-01，行情只到 11-30
    ids = [j["id"] for j in sch.due(datetime(2026, 12, 1, 15, 40))]
    assert "decide_e" not in ids, ids
    ids = [j["id"] for j in sch.due(datetime(2026, 12, 1, 16, 50))]
    assert "decide_e" not in ids, ids
    mark = str(st.get_meta("job:decide_e:2026-12-01") or "")
    assert mark.startswith("skipped:"), f"超窗口应留下跳过标记，实际 {mark!r}"


def test_decide_runs_once_bar_arrives() -> None:
    from datetime import datetime
    st = new_store("sched2.db")
    sch = _light_scheduler(st, "2026-12-01")
    ids = [j["id"] for j in sch.due(datetime(2026, 12, 1, 15, 40))]
    assert "decide_e" in ids, ids


def _decision(validated: bool, source: str = "llm", as_of: str = "2026-12-01") -> dict:
    return {"as_of": as_of, "profile": AG, "model": "deepseek", "prompt_ver": "",
            "snapshot_hash": "", "targets": [{"code": "512480", "weight": 0.2}],
            "cash": 0.8, "confidence": 0.6, "rationale": "", "key_risks": [],
            "change_reason": "", "injected_lesson_ids": [], "tokens_in": 0,
            "tokens_out": 0, "cost": 0.0, "validated": validated, "reject_reason": "",
            "source": source, "raw_response": ""}


def test_decide_repair_only_when_needed() -> None:
    """18:05 只做修复：有效 LLM 决策不重跑；缺失/被拒/兜底才跑。"""
    st = new_store("sched3.db")
    sch = _light_scheduler(st, "2026-12-01")
    assert "缺失" in sch._decide_reason(AG, "repair")
    st.save_decision(_decision(validated=True))
    assert sch._decide_reason(AG, "repair") == ""
    assert sch._decide_reason(AG, "all") == ""
    st.save_decision(_decision(validated=False))
    assert "拒绝" in sch._decide_reason(AG, "repair")
    st.save_decision(_decision(validated=True, source="rules"))
    assert "兜底" in sch._decide_reason(AG, "repair")
    # 没有 API Key 时，rules 兜底就是最终结果，不该反复重跑
    off = _light_scheduler(st, "2026-12-01", agent_ok=False)
    assert off._decide_reason(AG, "repair") == ""


def test_morning_fallback_runs_decision_when_missing() -> None:
    st = new_store("sched4.db")
    sch = _light_scheduler(st, "2026-12-01")
    out = sch._decide_profiles("all")
    assert out[AG]["why"] == "决策", out


# ------------------------------------------------------------------ 8. 双口径决策
def test_live_row_uses_current_price_not_yesterday_close() -> None:
    from quant.core import features as F
    n = 200
    idx = pd.bdate_range("2025-01-01", periods=n)
    close = pd.Series([1.0] * n, index=idx)
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close,
                       "volume": 1e8, "amount": 1e8}, index=idx)
    row = F.live_row("512480", df, {"last": 1.5, "prev_close": 1.45},
                     df, {"last": 4000.0}, {})
    assert row and row["ok"], row
    assert abs(row["last"] - 1.5) < 1e-9
    assert row["last"] > row["ma60"], "现价高于均线时必须判成站上 MA60"
    assert row["above_ma60"] is True


def test_live_market_state_fails_closed_without_quote() -> None:
    from quant.core import features as F
    st = F.live_market_state(CFG, AG, make_frame([100.0] * 80), {})
    assert st["max_equity"] == 0.0 and "不可用" in st["timing_label"], st


def test_decision_mode_switch() -> None:
    from quant.live.engine import Engine
    eng = Engine.__new__(Engine)
    eng.cfg = {"decision": {"mode": "live"}}
    assert eng.decision_mode() == "live"
    eng.set_decision_mode("close")
    assert eng.decision_mode() == "close"
    eng.cfg["decision"]["mode"] = "garbage"
    assert eng.decision_mode() == "close", "非法值必须回落收盘口径"


def test_live_decide_refuses_outside_session() -> None:
    from quant.live.engine import Engine
    eng = Engine.__new__(Engine)
    eng.cfg = {"decision": {"mode": "live"}}
    eng._lock = threading.RLock()
    eng.in_trading_window = lambda: False
    r = eng.decide(AG)
    assert r["mode"] == "live" and not r["ok"], r
    assert "交易时段" in r["notes"][0]["text"], r["notes"]


def test_intraday_loop_skips_in_close_mode() -> None:
    from quant.live.intraday import IntradayLoop
    eng = type("E", (), {})()
    eng.cfg = {"decision": {"mode": "close"}}
    eng.decision_mode = lambda: "close"
    loop = IntradayLoop(eng)
    assert loop.enabled() is False
    assert "收盘决策模式" in loop.tick()["skipped"]


def test_decisions_kept_per_mode() -> None:
    """同一天可以同时有一份收盘决策和一份实时决策（主键带 mode）。"""
    st = new_store("twomode.db")
    st.save_decision({"as_of": "2026-12-02", "profile": AG, "mode": "close",
                      "targets": [{"code": "512480", "weight": 0.2}], "cash": 0.8})
    st.save_decision({"as_of": "2026-12-02", "profile": AG, "mode": "live",
                      "targets": [], "cash": 1.0})
    close = st.decision("2026-12-02", AG, "close")
    live = st.decision("2026-12-02", AG, "live")
    assert close["targets_json"].startswith('[{"code"') and close["mode"] == "close"
    assert live["targets_json"] == "[]" and live["mode"] == "live"
    assert len(st.decisions(AG, 10)) == 2


# ------------------------------------------------------------------ run
def run() -> None:
    from quant.util import ensure_utf8_stdio
    ensure_utf8_stdio()
    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in fns:
        try:
            fn()
            print(f"  ok  {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL {name}: {exc}")
    if failed:
        print(f"[x] RSI4 回归测试失败 {failed} 项")
        raise SystemExit(1)
    print(f"RSI 第四轮回归测试通过（{len(fns)} 项）")


if __name__ == "__main__":
    run()
