"""回归测试：取价口径、份额折算复权、订单现金约束、订单终态保护。

对应几个真实踩过的坑：
- hub.price 收到字符串日期时抛 TypeError，被吞掉后净值/浮亏/止损全部停更
- 份额折算造成 50%~80% 假断崖，污染 ret20/vol20/MA
- 现金不足的买单被留给执行环节，报单时整批失败
- 已成交订单被重复决策 upsert 回 pending，造成二次报单
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from quant.config import load_config
from quant.core.data import DataHub
from quant.guard.validator import make_orders
from quant.memory.store import Store

CFG = load_config()


def near(a: float, b: float, tol: float = 1e-9) -> bool:
    return abs(float(a) - float(b)) <= tol


def bar_frame() -> pd.DataFrame:
    idx = pd.to_datetime(["2026-11-25", "2026-11-26", "2026-11-27"])
    return pd.DataFrame({
        "open": [1.000, 1.100, 0.900],
        "high": [1.020, 1.120, 0.930],
        "low": [0.990, 1.080, 0.860],
        "close": [1.000, 1.100, 0.923],
        "volume": [1000.0, 1000.0, 1000.0],
        "amount": [1000.0, 1100.0, 923.0],
    }, index=idx)


def hub_with(frame: pd.DataFrame) -> DataHub:
    hub = DataHub(CFG)
    hub.bars = lambda code: frame   # 固定行情：不依赖缓存与网络
    return hub


def new_store() -> Store:
    d = Path(tempfile.mkdtemp(prefix="quant-test-"))
    return Store(d / "test.db")


# ---------------------------------------------------------------- 取价
def test_price_accepts_string_and_date() -> None:
    hub = hub_with(bar_frame())
    assert near(hub.price("159869", "2026-11-26"), 1.100), hub.price("159869", "2026-11-26")
    assert near(hub.price("159869", date(2026, 11, 26)), 1.100)
    assert near(hub.price("159869", "2026-11-27"), 0.923)
    assert near(hub.price("159869"), 0.923)
    # 早于最早一根 K 线：旧行为是「退回第一根」，那等于把序列另一端的价格
    # 当成今天的价（会被拿去估值、算止损）。现在显式报错，由调用方降级并留痕。
    try:
        hub.price("159869", "2026-01-01")
    except LookupError:
        pass
    else:
        raise AssertionError("as_of 早于全部历史时必须报错，不能静默返回最早一根")


def test_price_invalid_type_still_raises_not_silently_wrong() -> None:
    hub = hub_with(bar_frame())
    ok = False
    try:
        hub.price("159869", "不是日期")
    except Exception:  # noqa: BLE001
        ok = True
    assert ok, "非法日期应显式报错，而不是返回一个看似正常的旧价格"


def test_open_price() -> None:
    hub = hub_with(bar_frame())
    assert near(hub.open_price("159869", "2026-11-27"), 0.900)
    assert near(hub.open_price("159869", date(2026, 11, 26)), 1.100)
    # 该日没有 K 线 → 0，由调用方决定回退
    assert hub.open_price("159869", "2026-01-01") == 0.0


# ---------------------------------------------------------------- 复权
def test_split_adjust_makes_series_continuous() -> None:
    idx = pd.to_datetime(["2021-01-04", "2021-01-05", "2021-01-06", "2021-01-07"])
    raw = pd.DataFrame({
        "open": [5.00, 5.10, 1.02, 1.03],
        "high": [5.05, 5.15, 1.04, 1.05],
        "low": [4.95, 5.05, 1.00, 1.01],
        "close": [5.00, 5.10, 1.02, 1.03],   # 5:1 份额折算，不修就是 -80%
        "volume": [1e6, 1e6, 5e6, 5e6],
        "amount": [5e9, 5.1e9, 5.1e9, 5.15e9],
    }, index=idx)
    hub = DataHub(CFG)
    adj = hub._adjust_splits("512170", raw)
    pct = adj["close"].pct_change()
    assert abs(pct.iloc[2]) < 0.02, f"折算日仍有假断崖: {pct.tolist()}"
    assert near(adj["close"].iloc[0], 1.000, 1e-6), adj["close"].tolist()
    assert near(adj["close"].iloc[1], 1.020, 1e-6), adj["close"].tolist()
    # 最新价不能被改动
    assert near(adj["close"].iloc[-1], 1.030, 1e-9)
    assert hub._splits["512170"], "应记录折算事件"
    assert near(hub._splits["512170"][0]["ratio"], 5.0, 1e-3), hub._splits["512170"]


def test_up_gap_is_not_treated_as_split() -> None:
    idx = pd.to_datetime(["2024-09-27", "2024-09-30", "2024-10-08"])
    raw = pd.DataFrame({
        "open": [0.79, 0.95, 1.14], "high": [0.80, 0.96, 1.15],
        "low": [0.78, 0.94, 1.13], "close": [0.79, 0.95, 1.14],
        "volume": [1e6, 1e6, 1e6], "amount": [1e6, 1e6, 1e6],
    }, index=idx)
    hub = DataHub(CFG)
    adj = hub._adjust_splits("588000", raw)
    assert adj["close"].tolist() == raw["close"].tolist(), "向上跳空不应被当作折算"
    assert not hub._splits["588000"]


# ---------------------------------------------------------------- 订单
def test_make_orders_never_exceeds_cash() -> None:
    snap = {"as_of": "2026-11-27", "universe": [
        {"code": "512480", "name": "半导体ETF", "last": 1.0},
        {"code": "512880", "name": "证券ETF", "last": 1.0},
    ]}
    pv = {"nav": 10000.0, "cash": 2600.0, "positions": []}
    targets = [{"code": "512480", "weight": 0.25}, {"code": "512880", "weight": 0.25}]
    plan = make_orders(CFG, "aggressive_lf", snap, pv, targets, "2026-11-27")
    spent = 0.0
    for o in plan["orders"]:
        assert o["side"] == "buy"
        need = o["shares"] * o["price"]
        spent += need + max(5.0, need * 0.00025)
    assert spent <= pv["cash"] + 1e-6, f"订单金额 {spent} 超过现金 {pv['cash']}"
    assert plan["cash_shortfall"] == 0.0
    assert plan["dropped"], "现金只够一笔时，另一笔应被明确记为 dropped"


def test_make_orders_sell_first_then_buy() -> None:
    snap = {"as_of": "2026-11-27", "universe": [
        {"code": "512480", "name": "半导体ETF", "last": 1.0},
        {"code": "512880", "name": "证券ETF", "last": 1.0},
    ]}
    pv = {"nav": 10000.0, "cash": 100.0, "positions": [
        {"code": "512880", "name": "证券ETF", "shares": 2000, "last": 1.0, "weight": 0.20},
    ]}
    targets = [{"code": "512480", "weight": 0.25}]
    plan = make_orders(CFG, "aggressive_lf", snap, pv, targets, "2026-11-27")
    sides = [o["side"] for o in plan["orders"]]
    assert sides and sides[0] == "sell", sides
    assert "buy" in sides, sides


def test_terminal_order_not_resurrected() -> None:
    st = new_store()
    cid = "2026-11-27:aggressive_lf:512480:buy"
    rec = {"client_id": cid, "as_of": "2026-11-27", "profile": "aggressive_lf",
           "code": "512480", "name": "半导体ETF", "side": "buy", "shares": 100,
           "price": 1.0, "status": "pending", "reason": "", "note": ""}
    oid = st.add_order(rec)
    st.set_order_status(oid, "filled", filled_shares=100, filled_price=1.0, fee=5.0)
    st.add_order(dict(rec))                    # 模拟再点一次「立即决策」
    assert st.order(oid)["status"] == "filled", st.order(oid)["status"]
    st.close()


def test_pending_order_can_still_be_updated() -> None:
    st = new_store()
    cid = "2026-11-27:aggressive_lf:512480:buy"
    rec = {"client_id": cid, "as_of": "2026-11-27", "profile": "aggressive_lf",
           "code": "512480", "name": "半导体ETF", "side": "buy", "shares": 100,
           "price": 1.0, "status": "pending", "reason": "", "note": ""}
    oid = st.add_order(rec)
    st.add_order({**rec, "shares": 300})
    assert st.order(oid)["shares"] == 300
    st.close()


# ---------------------------------------------------------------- 重置
def test_reset_clears_profile_meta() -> None:
    st = new_store()
    st.set_meta("halt_until:aggressive_lf", "2099-01-01")
    st.set_meta("cooling:aggressive_lf", {"512480": "2099-01-01"})
    st.set_meta("settled_day:aggressive_lf", "2099-01-01")
    st.reset_profile("aggressive_lf", 10000)
    assert st.get_meta("halt_until:aggressive_lf") is None
    assert st.get_meta("cooling:aggressive_lf") is None
    assert st.get_meta("settled_day:aggressive_lf") is None
    assert float(st.account("aggressive_lf")["initial_capital"]) == 10000.0
    st.close()


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"取价与订单回归测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
