"""回归测试：2026-11-28 代码审计修复的 6 个缺陷。

每个用例都对应一处真实缺陷（详见 docs/audit-2026-11-28.md）：

1. 调仓带把「目标 0 的清仓」也拦掉了 → 小于调仓带的仓位永远卖不掉
2. 盘中信号只把新候选写进 targets → make_orders 把其余持仓当 0 权重整批卖出
3. settle() 补算历史日期时把 settled_day 回退 → 同一交易日被累加两次持有天数
4. QmtBroker 用 self.account 存 StockAccount → 覆盖 Broker.account()，账户查询必崩
5. QMT 撤单用 int("123，等待柜台回报") 解析委托号 → 永远撤单失败
6. build_snapshot 里 hub.bars 失败时静默丢标的 → 快照/决策无从知晓数据缺失
"""
from __future__ import annotations

import copy
import sys
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from quant.config import load_config
from quant.guard import validator
from quant.live.intraday import plan_targets

CFG = load_config()
AG = "aggressive_lf"


# ------------------------------------------------------------------ helpers
def workdir() -> Path:
    """测试用临时目录：优先系统 temp，沙箱下 mkdtemp 目录 ACL 不可写时回落到仓库内。"""
    import tempfile

    try:
        d = Path(tempfile.mkdtemp(prefix="quant-audit-"))
        probe = d / "probe.db"
        probe.write_bytes(b"")
        return d
    except Exception:  # noqa: BLE001
        d = Path(__file__).resolve().parent.parent / "cache" / "_test_tmp" / uuid.uuid4().hex
        d.mkdir(parents=True, exist_ok=True)
        return d


def snap(rows: list[dict]) -> dict:
    return {"as_of": "2026-11-27", "universe": rows, "holdings": [],
            "cooling": {}, "constraints": {"max_equity": 1.0}}


ROWS = [{"code": c, "name": c, "last": 1.0} for c in
        ("512480", "588000", "515790", "515030")]


# ------------------------------------------------------------------ 1. 清仓不受调仓带约束
def test_zero_target_exits_below_band() -> None:
    band = float(CFG["profiles"][AG]["limits"]["rebalance_band"])
    pv = {"nav": 50000.0, "cash": 47000.0, "positions": [
        {"code": "512480", "last": 1.0, "weight": 0.06, "shares": 3000}]}
    assert 0.06 < band, "用例前提：仓位小于调仓带"
    plan = validator.make_orders(CFG, AG, snap(ROWS), pv,
                                 [{"code": "588000", "weight": 0.0}], "2026-11-27")
    sells = [o for o in plan["orders"] if o["code"] == "512480" and o["side"] == "sell"]
    assert sells and sells[0]["shares"] == 3000, plan["orders"]
    assert "清仓" in sells[0]["reason"], sells[0]["reason"]


def test_partial_reduction_below_band_still_skipped() -> None:
    """小幅减仓仍应被调仓带拦住（修复不能把换手纪律一起废掉）。"""
    pv = {"nav": 50000.0, "cash": 47000.0, "positions": [
        {"code": "512480", "last": 1.0, "weight": 0.20, "shares": 10000}]}
    plan = validator.make_orders(CFG, AG, snap(ROWS), pv,
                                 [{"code": "512480", "weight": 0.17}], "2026-11-27")
    assert plan["orders"] == [], plan["orders"]


# ------------------------------------------------------------------ 2. 盘中只加仓不清仓
def test_intraday_targets_keep_existing_positions() -> None:
    positions = [{"code": "512480", "shares": 15000, "last": 1.0, "weight": 0.30},
                 {"code": "588000", "shares": 15000, "last": 1.0, "weight": 0.30}]
    targets = plan_targets(positions, [{"code": "515790", "last": 1.0}],
                           max_single=0.25, cap=1.0, max_positions=3)
    codes = {t["code"] for t in targets}
    assert codes == {"512480", "588000", "515790"}, targets
    pv = {"nav": 50000.0, "cash": 20000.0, "positions": positions}
    plan = validator.make_orders(CFG, AG, snap(ROWS), pv, targets, "2026-11-27")
    assert [o for o in plan["orders"] if o["side"] == "buy"], plan["orders"]
    assert not [o for o in plan["orders"] if o["side"] == "sell"], plan["orders"]


def test_intraday_no_room_means_no_new_position() -> None:
    positions = [{"code": "512480", "shares": 1, "last": 1.0, "weight": 0.3},
                 {"code": "588000", "shares": 1, "last": 1.0, "weight": 0.3},
                 {"code": "515030", "shares": 1, "last": 1.0, "weight": 0.4}]
    targets = plan_targets(positions, [{"code": "515790", "last": 1.0}],
                           max_single=0.25, cap=1.0, max_positions=3)
    assert all(t["code"] != "515790" for t in targets), targets


# ------------------------------------------------------------------ 3. 结算不重复累加持有天数
def test_settle_backfill_does_not_rewind_day() -> None:
    from quant.live.engine import Engine
    from quant.memory.store import Store

    db = workdir() / "settle.db"
    store = Store(db)
    try:
        store.account("steady", 50000.0)
        store.set_cash("steady", 40000.0)
        store.upsert_position("steady", "510300", "沪深300ETF", 10000, 1.0, 1.0,
                              "2026-11-20", 1.0, 5)

        hub = type("H", (), {
            "price": staticmethod(
                lambda code, as_of=None: {"2026-11-26": 1.05, "2026-11-27": 1.10}.get(str(as_of), 1.0)),
            "has_bar": staticmethod(lambda code, as_of=None: True),
            "splits": staticmethod(lambda code: []),
            "corporate_actions": staticmethod(lambda code: []),
        })()
        eng = Engine.__new__(Engine)
        eng.cfg = CFG
        eng.store = store
        eng.hub = hub
        eng.broker = type("B", (), {"name": "manual"})()
        eng.invalidate = lambda: None

        def portfolio(profile, as_of):
            px = hub.price("510300", as_of)
            return {"nav": 40000.0 + px * 10000, "cash": 40000.0, "positions_n": 1,
                    "cash_ratio": 0.5, "market_value": px * 10000, "peak_nav": 0.0,
                    "positions": [{"code": "510300", "shares": 10000, "cost": 1.0,
                                   "last": px, "name": "沪深300ETF", "weight": 0.5}]}

        eng.portfolio = portfolio

        def days() -> int:
            return int(store.position("steady", "510300")["days_held"])

        eng.settle("steady", "2026-11-27")
        assert days() == 6, days()
        eng.settle("steady", "2026-11-27")          # 同日重跑：幂等
        assert days() == 6, days()
        eng.settle("steady", "2026-11-26")          # 补算历史：不推进、不倒退标记
        assert days() == 6, days()
        assert store.get_meta("settled_day:steady") == "2026-11-27"
        eng.settle("steady", "2026-11-28")          # 新交易日：只 +1
        assert days() == 7, days()
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


# ------------------------------------------------------------------ 4/5. QMT 通道
class _FakeAsset:
    cash = 1000.0
    frozen_cash = 200.0
    market_value = 5000.0


class _FakePos:
    stock_code = "512480.SH"
    stock_name = "半导体ETF"
    volume = 300
    can_use_volume = 300
    open_price = 1.0
    market_value = 300.0


class _FakeTrader:
    def __init__(self) -> None:
        self.cancelled: list[int] = []

    def query_stock_asset(self, acc):
        return _FakeAsset()

    def query_stock_positions(self, acc):
        return [_FakePos()]

    def cancel_order_stock(self, acc, oid):
        self.cancelled.append(oid)
        return 0


def test_qmt_account_method_not_shadowed() -> None:
    from quant.broker.base import Broker
    from quant.broker.qmt import QmtBroker

    assert callable(QmtBroker.account), "account 必须仍是方法"
    q = QmtBroker.__new__(QmtBroker)
    q._lock = threading.Lock()
    q.trader = _FakeTrader()
    q.acc = "FAKE-ACC"
    assert not isinstance(getattr(q, "account"), str), "实例上不能有同名属性覆盖方法"
    out = q.account("steady")
    assert out["ok"] is True, out
    assert out["available"] == 1000.0 and out["total"] == 6200.0, out
    assert out["positions"][0]["code"] == "512480"
    assert isinstance(q, Broker)


def test_qmt_cancel_parses_order_id_from_note() -> None:
    from quant.broker.qmt import QmtBroker

    assert QmtBroker._order_id_from_note("已报单 QMT#123，等待柜台回报") == 123
    assert QmtBroker._order_id_from_note("#9") == 9
    assert QmtBroker._order_id_from_note("") is None
    q = QmtBroker.__new__(QmtBroker)
    q._lock = threading.Lock()
    q.trader = _FakeTrader()
    q.acc = "FAKE-ACC"
    fill = q.cancel({"note": "已报单 QMT#456，等待柜台回报"})
    assert fill.ok and q.trader.cancelled == [456], (fill, q.trader.cancelled)


# ------------------------------------------------------------------ 6. 缺数据必须留痕
def test_snapshot_records_missing_code() -> None:
    from quant.core.snapshot import build_snapshot

    cfg = copy.deepcopy(CFG)
    cfg["profiles"][AG]["universe"] = ["512480", "588000"]

    idx = pd.DataFrame({"close": [1.0] * 60},
                       index=pd.date_range("2026-09-01", periods=60, freq="D"))
    bars = pd.DataFrame({"open": [1.0] * 60, "high": [1.0] * 60, "low": [1.0] * 60,
                         "close": [1.0] * 60, "volume": [1e6] * 60, "amount": [1e6] * 60},
                        index=pd.date_range("2026-09-01", periods=60, freq="D"))

    class _Hub:
        degraded_codes: list[str] = []

        def index_bars(self, profile="steady"):
            return idx

        def bars(self, code):
            if code == "588000":
                raise RuntimeError("源不可达")
            return bars

        def quality_all(self, codes):
            return []

        def status(self):
            return {"sources": {}}

    class _Store:
        def cash(self, profile):
            return 10000.0

        def positions(self, profile):
            return []

        def retrieve_lessons(self, *a, **k):
            return []

        def ledger_of(self, profile):
            return profile

        def get_meta(self, key, default=None):
            return default

        def latest_nav(self, profile):
            return None

    snap_out = build_snapshot(cfg, _Store(), _Hub(), None, AG, "2026-11-26")
    missing = snap_out["data_quality"]["missing"]
    assert [m["code"] for m in missing] == ["588000"], missing
    assert [r["code"] for r in snap_out["universe"]] == ["512480"], snap_out["universe"]


def test_scheduler_honours_auto_execute_switch() -> None:
    """09:35 调度任务不能绕过 broker.auto_execute（否则关掉开关也会自动报单）。"""
    from quant.live.scheduler import Scheduler

    class _Eng:
        cfg = {"rpa": {"auto_run": True}, "profiles": {"steady": {"enabled": True}}}

        def __init__(self) -> None:
            self.calls: list[tuple] = []
            self.store = type("S", (), {"get_meta": staticmethod(lambda *a, **k: None),
                                        "set_meta": staticmethod(lambda *a, **k: None)})()
            self.notifier = type("N", (), {"send": staticmethod(lambda *a, **k: None)})()

        def profiles(self):
            return ["steady"]

        def execute(self, p, force=False, robot=False):
            self.calls.append((p, force, robot))
            return {"executed": 0, "skipped": "未开启自动执行"}

    eng = _Eng()
    Scheduler(eng)._dispatch("execute")
    assert eng.calls and eng.calls[0][1] is False, eng.calls


def test_cancel_order_keeps_status_when_broker_refuses() -> None:
    """券商没确认撤单时，本地状态不许改成「已撤销」。"""
    from quant.broker.base import Fill
    from quant.live.engine import Engine

    class _Store:
        def __init__(self) -> None:
            self.status: dict | None = None
            self.updated: list = []

        def order(self, oid):
            return {"id": oid, "code": "512480", "side": "buy", "shares": 100,
                    "status": "submitted", "profile": "steady", "as_of": "2026-11-27",
                    "client_id": "c1", "note": "已报单 QMT#1"}

        def set_order_status(self, oid, status, **kw):
            self.updated.append((oid, status, kw))

    class _Broker:
        name = "qmt"

        def cancel(self, o):
            return Fill(ok=False, status="rejected", message="柜台拒绝撤单")

    eng = Engine.__new__(Engine)
    eng._lock = threading.RLock()
    eng.store = _Store()
    eng.broker = _Broker()
    eng.invalidate = lambda: None
    res = eng.cancel_order(1)
    assert res["ok"] is False and "未改" in res["message"], res
    assert eng.store.updated == [], eng.store.updated

    class _OkBroker(_Broker):
        def cancel(self, o):
            return Fill(ok=True, status="cancelled", message="已撤单")

    eng.broker = _OkBroker()
    assert eng.cancel_order(1)["ok"] is True
    assert eng.store.updated and eng.store.updated[0][1] == "cancelled", eng.store.updated


def test_confirm_fill_records_actual_shares() -> None:
    """回填「卖出 100 股但只持有 40 股」时，订单成交股数必须是账本实际记的 40。"""
    from quant.broker.base import Fill
    from quant.live.engine import Engine

    class _Store:
        def __init__(self) -> None:
            self.kw: dict | None = None

        def order(self, oid):
            return {"id": oid, "code": "512480", "side": "sell", "shares": 100,
                    "filled_shares": 0, "status": "pending", "profile": "steady",
                    "as_of": "2026-11-27", "client_id": "c", "note": ""}

        def set_order_status(self, oid, status, **kw):
            self.kw = {"status": status, **kw}

    class _Broker:
        name = "manual"

        def confirm_fill(self, profile, code, side, shares, price, as_of, oid, fee):
            # 账本只有 40 股可卖，实际成交 40
            return Fill(ok=True, status="filled", filled_shares=40, price=price, fee=5.0)

    eng = Engine.__new__(Engine)
    eng._lock = threading.RLock()
    eng.store = _Store()
    eng.broker = _Broker()
    eng.invalidate = lambda: None
    res = eng.confirm_fill(1, 1.0, 100)
    assert res["ok"], res
    assert eng.store.kw["filled_shares"] == 40, eng.store.kw
    assert eng.store.kw["status"] == "partial", eng.store.kw


def test_drop_partial_bar_keeps_cache_clean() -> None:
    """盘中抓到的半根 K 线不能落盘，否则 15:05 结算会拿早上的价当收盘价。"""
    from datetime import date, datetime

    from quant.core.data import drop_partial_bar

    df = pd.DataFrame({"close": [1.0, 2.0]},
                      index=pd.to_datetime(["2026-11-26", "2026-11-27"]))
    intraday = drop_partial_bar(df, datetime(2026, 11, 27, 10, 47))
    assert [d.date() for d in intraday.index] == [date(2026, 11, 26)], intraday
    closed = drop_partial_bar(df, datetime(2026, 11, 27, 15, 6))
    assert len(closed) == 2, closed
    # 昨天的数据（今天还没有 bar）原样保留
    assert len(drop_partial_bar(df.iloc[:-1], datetime(2026, 11, 27, 10, 47))) == 1


def test_halt_scale_still_applies_with_single_stop() -> None:
    """单标止损与组合熔断同时触发时，降仓/清仓不能被跳过。"""
    from quant.guard.circuit import RiskDecision, RiskGuard
    from quant.live.engine import Engine

    pv = {"nav": 600.0, "cash": 0.0, "positions": [
        {"code": "512480", "shares": 100, "last": 1.0, "defensive": False},
        {"code": "512880", "shares": 200, "last": 1.0, "defensive": False},
        {"code": "511010", "shares": 300, "last": 1.0, "defensive": True}]}
    risk = RiskDecision(force_sells=[{"code": "512480", "name": "半导体ETF",
                                      "reason": "单标亏损", "shares": 100}],
                        scale_to=0.0, halt=True)
    fake = Engine.__new__(Engine)
    fake.risk = RiskGuard.__new__(RiskGuard)
    out = Engine._merge_forced_sells(fake, [], risk, "2026-11-27", "aggressive_lf", pv)
    sold = {o["code"] for o in out if o["side"] == "sell"}
    assert sold == {"512480", "512880"}, sold      # 防御标的 511010 不参与降仓


def test_sub_lot_trim_does_not_liquidate() -> None:
    """小幅减仓凑不足一手时应当不动，不能把整只仓位清掉。"""
    from quant.config import load_config as _load

    cfg = _load()
    p = "aggressive"
    pv = {"nav": 500.0, "cash": 424.0, "positions": [
        {"code": "512480", "last": 0.76, "weight": 0.152, "shares": 100}]}
    plan = validator.make_orders(cfg, p, snap([{"code": "512480", "last": 0.76}]),
                                 pv, [{"code": "512480", "weight": 0.10}], "2026-11-27")
    assert plan["orders"] == [], plan["orders"]


def test_http_fill_without_shares_is_not_booked() -> None:
    """网关回 filled 却没报成交股数时，不能按整笔委托记账。"""
    from quant.broker.http_api import HttpBroker

    class _Ledger:
        def __init__(self) -> None:
            self.calls = 0

        def apply_fill(self, *a, **k):
            self.calls += 1
            return {"ok": True}

    b = HttpBroker.__new__(HttpBroker)
    b.ledger = _Ledger()
    b.bcfg = {"commission_rate": 0.00025, "min_commission": 5.0}
    b._request = lambda *a, **k: {"ok": True, "status": "filled", "price": 1.0}
    fill = b.submit({"code": "512480", "side": "buy", "shares": 1000, "price": 1.0,
                     "client_id": "c", "id": 1}, "steady", "2026-11-27")
    assert fill.ok is False and "缺少" in fill.message, fill
    assert b.ledger.calls == 0, b.ledger.calls


def test_confirm_fill_rejects_zero_shares() -> None:
    from quant.live.engine import Engine

    class _Store:
        def __init__(self) -> None:
            self.kw = None

        def order(self, oid):
            return {"id": oid, "code": "512480", "side": "buy", "shares": 100,
                    "filled_shares": 0, "status": "pending", "profile": "steady",
                    "as_of": "2026-11-27", "client_id": "c", "note": ""}

        def set_order_status(self, oid, status, **kw):
            self.kw = kw

    eng = Engine.__new__(Engine)
    eng._lock = threading.RLock()
    eng.store = _Store()
    eng.broker = type("B", (), {"name": "manual"})()
    eng.invalidate = lambda: None
    res = eng.confirm_fill(1, 1.0, 0)
    assert res["ok"] is False and "大于 0" in res["message"], res
    assert eng.store.kw is None, eng.store.kw


def test_robot_marks_sent_only_for_orders_it_actually_sent() -> None:
    """机器人盲打证明不了成交：只把真发出去的订单标 sent，其余保持 pending。"""
    import quant.rpa as rpa_pkg
    from quant.live.engine import Engine
    from quant.memory.store import Store

    db = workdir() / "robot.db"
    store = Store(db)

    class _Robot:
        title_keyword = "X"

        def __init__(self, cfg):
            pass

        def detect(self):
            return {"found": True}

        def run(self, orders, live=False, log=None):
            return {"done": 1, "skipped": 0, "failed": 0, "live": live,
                    "results": [
                        {"code": orders[0]["code"], "side": "buy", "ok": False, "reason": "跳过"},
                        {"code": orders[1]["code"], "side": "buy", "ok": True, "reason": "已发送"}]}

    try:
        store.account("steady", 1000.0)
        store.set_cash("steady", 1000.0)
        oid1 = store.add_order({"client_id": "c1", "as_of": "2026-11-27", "profile": "steady",
                                "code": "512480", "name": "半导体ETF", "side": "buy",
                                "shares": 100, "price": 1.0, "status": "pending"})
        oid2 = store.add_order({"client_id": "c2", "as_of": "2026-11-27", "profile": "steady",
                                "code": "588000", "name": "科创50ETF", "side": "buy",
                                "shares": 100, "price": 1.5, "status": "pending"})

        old = rpa_pkg.OrderRobot
        rpa_pkg.OrderRobot = _Robot
        try:
            eng = Engine.__new__(Engine)
            eng.cfg = CFG
            eng.store = store
            eng.hub = type("H", (), {"last_n_dates": staticmethod(lambda n: [])})()
            eng.invalidate = lambda: None
            eng.executor = lambda: "steady"
            res = eng.robot_order("steady", "2026-11-27", live=True)
        finally:
            rpa_pkg.OrderRobot = old

        assert res["sent"] == 1, res
        assert store.order(oid1)["status"] == "pending", "没发出去的单必须留在待执行"
        assert store.order(oid2)["status"] == "sent", store.order(oid2)
        assert "待核对" in (store.order(oid2).get("note") or "")
        # sent 仍是「未终结」，但不会因为 open_orders 被再次发送（execute 只取 pending）
        assert oid2 in [o["id"] for o in store.open_orders("steady")]
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def test_cancel_sent_order_requires_broker_check() -> None:
    """机器人发出去的单不能一句话就本地撤销（柜台可能已成交）。"""
    from quant.live.engine import Engine

    class _Store:
        def __init__(self) -> None:
            self.updated: list = []

        def order(self, oid):
            return {"id": oid, "code": "512480", "side": "buy", "shares": 100,
                    "status": "sent", "profile": "steady", "as_of": "2026-11-27",
                    "client_id": "c", "note": "机器人已发送"}

        def set_order_status(self, oid, status, **kw):
            self.updated.append((oid, status, kw))

    eng = Engine.__new__(Engine)
    eng._lock = threading.RLock()
    eng.store = _Store()
    eng.broker = type("B", (), {"name": "manual"})()
    eng.invalidate = lambda: None

    res = eng.cancel_order(1)
    assert res["ok"] is False and "券商" in res["message"], res
    assert eng.store.updated == [], "未经核对不能改本地状态"

    res2 = eng.cancel_order(1, force=True)
    assert res2["ok"] is True
    assert eng.store.updated and eng.store.updated[0][1] == "cancelled"


def test_adopt_refuses_manual_ledger_source() -> None:
    """人工通道的 account() 只是读回本地账本：不能假装"以券商为准"成功。"""
    from quant.live.engine import Engine

    eng = Engine.__new__(Engine)
    eng.broker_account = lambda p: {"ok": True, "source": "ledger", "positions": [], "cash": 0.0}
    r = eng.adopt_broker_account("steady")
    assert r["ok"] is False and "人工通道" in r["message"], r
    r2 = eng.reconcile("steady")
    assert r2["ok"] is False and "无法对账" in r2["message"], r2


def test_upsert_position_can_fix_entry_date() -> None:
    """建仓日必须可被修正：ON CONFLICT 里漏了 entry_date，补录/纠错会永远改不动。"""
    from quant.memory.store import Store

    db = workdir() / "entry.db"
    store = Store(db)
    try:
        store.account("steady", 1000.0)
        store.upsert_position("steady", "512170", "医疗ETF", 300, 0.35, 0.34,
                              "2026-11-28", 0.35, 0)
        store.upsert_position("steady", "512170", "医疗ETF", 300, 0.35, 0.34,
                              "2026-12-01", 0.35, 0)
        p = store.position("steady", "512170")
        assert p["entry_date"] == "2026-12-01", p
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def test_day_pnl_uses_last_recorded_nav() -> None:
    """当天未结算时，「昨日净值」必须是最后一条已记录的净值，而不是倒数第二条。"""
    from quant.live.engine import Engine

    rows = [{"as_of": "2026-11-26", "nav": 495.0},
            {"as_of": "2026-11-27", "nav": 495.0},
            {"as_of": "2026-11-30", "nav": 502.9}]
    # 12-01 还没落库 → 应对比 11-30 的 502.9，而不是 11-27 的 495.0
    assert Engine._prev_nav(rows, "2026-12-01", 0.0) == 502.9
    # 12-01 已落库 → 仍对比 11-30
    rows.append({"as_of": "2026-12-01", "nav": 496.9})
    assert Engine._prev_nav(rows, "2026-12-01", 0.0) == 502.9
    # 没有任何历史 → 回退
    assert Engine._prev_nav([], "2026-12-01", 500.0) == 500.0


def test_day_pnl_base_handles_post_settle_trades() -> None:
    """结算之后又成交/改账时，今日盈亏必须拿「最后一次结算」当基准。"""
    from quant.live.engine import Engine

    rows = [{"as_of": "2026-11-27", "nav": 495.0, "created_at": "2026-11-27T15:05:00"},
            {"as_of": "2026-11-30", "nav": 502.9, "created_at": "2026-11-30T15:05:00"}]

    class _S:
        def __init__(self, t):
            self.t = t

        def last_change_at(self, p):
            return self.t

    fake = Engine.__new__(Engine)
    fake.store = _S("2026-11-30T14:00:00")          # 结算后无变动
    assert Engine._day_pnl_base(fake, "p", rows, "2026-11-30", 0.0) == 495.0

    fake.store = _S("2026-12-01T10:48:00")          # 结算后又成交
    assert Engine._day_pnl_base(fake, "p", rows, "2026-11-30", 0.0) == 502.9

    assert Engine._day_pnl_base(fake, "p", rows, "2026-12-01", 0.0) == 502.9
    assert Engine._day_pnl_base(fake, "p", [], "2026-12-01", 500.0) == 500.0


def test_superseded_orders_are_cancelled() -> None:
    """决策重算后，旧决策留下的 pending 单必须作废；手工单不能误伤。"""
    from quant.live.engine import Engine
    from quant.memory.store import Store

    db = workdir() / "supersede.db"
    store = Store(db)
    try:
        store.account("steady", 1000.0)
        base = {"as_of": "2026-11-30", "profile": "steady", "name": "x",
                "side": "buy", "shares": 100, "price": 1.0, "status": "pending"}
        o_keep = store.add_order({**base, "client_id": "2026-11-30:steady:512480:buy",
                                  "code": "512480"})
        o_old = store.add_order({**base, "client_id": "2026-11-30:steady:588000:buy",
                                 "code": "588000"})
        o_manual = store.add_order({**base, "client_id": "manual:2026-11-30:steady:159869:buy",
                                    "code": "159869", "note": "manual"})
        o_sent = store.add_order({**base, "client_id": "2026-11-30:steady:510300:buy",
                                  "code": "510300", "status": "sent"})

        eng = Engine.__new__(Engine)
        eng.store = store
        dropped = eng._drop_superseded_orders("steady", "2026-11-30",
                                              {"2026-11-30:steady:512480:buy"})
        assert dropped == [o_old], dropped
        assert store.order(o_keep)["status"] == "pending"
        assert store.order(o_old)["status"] == "cancelled"
        assert store.order(o_manual)["status"] == "pending", "手工单不能被决策重算干掉"
        assert store.order(o_sent)["status"] == "sent", "已发出去的单不在这里处理"
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"审计修复回归测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
