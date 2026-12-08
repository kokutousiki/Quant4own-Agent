"""记忆层与记账的单元测试（临时数据库，不触碰真实账本）。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quant.broker.base import Ledger
from quant.config import load_config
from quant.memory.store import Store

CFG = load_config()


def new_store() -> Store:
    d = Path(tempfile.mkdtemp(prefix="quant-test-"))
    return Store(d / "test.db")


def test_lesson_as_of_filter() -> None:
    st = new_store()
    st.add_lesson({"valid_from": "2026-11-20", "regime": "ALL", "scope": "ALL",
                   "condition": "过去经验", "action": "A", "evidence_n": 8, "win_rate": 0.6,
                   "confidence": 0.7, "status": "active"})
    st.add_lesson({"valid_from": "2026-12-20", "regime": "ALL", "scope": "ALL",
                   "condition": "未来经验", "action": "B", "evidence_n": 8, "win_rate": 0.6,
                   "confidence": 0.9, "status": "active"})
    got = st.retrieve_lessons("2026-11-26", "trend_up_lowvol", "steady", 8)
    assert [g["condition"] for g in got] == ["过去经验"], got
    st.close()


def test_lesson_evidence_threshold() -> None:
    st = new_store()
    st.add_lesson({"valid_from": "2026-01-01", "condition": "样本不足", "action": "X",
                   "evidence_n": 4, "confidence": 0.99, "status": "active"})
    got = st.retrieve_lessons("2026-11-26", "ALL", "ALL", 8)
    assert got == [], got
    st.close()


def test_lesson_regime_and_scope() -> None:
    st = new_store()
    st.add_lesson({"valid_from": "2026-01-01", "regime": "trend_down_highvol",
                   "scope": "aggressive_lf", "condition": "C1", "action": "A1",
                   "evidence_n": 6, "confidence": 0.5, "status": "active"})
    assert st.retrieve_lessons("2026-11-26", "trend_up_lowvol", "aggressive_lf", 8) == []
    assert len(st.retrieve_lessons("2026-11-26", "trend_down_highvol", "aggressive_lf", 8)) == 1
    assert st.retrieve_lessons("2026-11-26", "trend_down_highvol", "steady", 8) == []
    st.close()


def test_decision_idempotent() -> None:
    st = new_store()
    rec = {"as_of": "2026-11-26", "profile": "steady", "model": "m", "prompt_ver": "v",
           "snapshot_hash": "abc", "targets": [{"code": "510300", "weight": 0.3}],
           "cash": 0.7, "confidence": 0.6, "rationale": "r", "key_risks": [],
           "change_reason": "", "injected_lesson_ids": [], "validated": True,
           "source": "rules", "cost": 0.0}
    st.save_decision(rec)
    st.save_decision({**rec, "confidence": 0.9})
    rows = st.decisions("steady", 10)
    assert len(rows) == 1, rows
    assert abs(rows[0]["confidence"] - 0.9) < 1e-9
    st.close()


def test_ledger_buy_sell_math() -> None:
    st = new_store()
    st.init_account("steady", 100000.0)
    led = Ledger(CFG, st)
    r = led.apply_fill("steady", "510300", "buy", 1000, 4.0, 5.0, "2026-11-26")
    assert r["ok"], r
    assert abs(st.cash("steady") - (100000 - 4000 - 5)) < 1e-6
    pos = st.position("steady", "510300")
    assert pos["shares"] == 1000
    assert abs(pos["cost"] - 4.005) < 1e-3
    r = led.apply_fill("steady", "510300", "sell", 400, 4.5, 5.0, "2026-11-26")
    assert r["ok"], r
    assert abs(st.cash("steady") - (100000 - 4005 + 1800 - 5)) < 1e-6
    pos = st.position("steady", "510300")
    assert pos["shares"] == 600
    st.close()


def test_ledger_rejects_oversell_and_overdraft() -> None:
    st = new_store()
    st.init_account("steady", 1000.0)
    led = Ledger(CFG, st)
    r = led.apply_fill("steady", "510300", "buy", 1000, 4.0, 5.0, "2026-11-26")
    assert not r["ok"], "现金不足应拒绝"
    r = led.apply_fill("steady", "510300", "sell", 100, 4.0, 5.0, "2026-11-26")
    assert not r["ok"], "无持仓不能卖"
    st.close()


def test_order_client_id_unique() -> None:
    st = new_store()
    base = {"client_id": "2026-11-26:steady:510300:buy", "as_of": "2026-11-26",
            "profile": "steady", "code": "510300", "side": "buy", "shares": 100,
            "price": 4.0, "status": "pending"}
    st.add_order(base)
    st.add_order({**base, "shares": 200})
    rows = st.orders("steady", 10)
    assert len(rows) == 1 and rows[0]["shares"] == 200, rows
    st.close()


def test_ledger_sharing() -> None:
    """共用账本：不同组合共享同一份持仓/现金/净值。"""
    st = new_store()
    st.init_account("main", 1000)
    st.set_ledger_map({"a": "main", "b": "main"})
    st.upsert_position("a", "159869", "游戏ETF", 100, 0.9, 0.92, "2026-11-26", 0.92, 1)
    assert [p["code"] for p in st.positions("b")] == ["159869"]
    st.set_cash("a", 800)
    assert abs(st.cash("b") - 800) < 1e-9
    st.record_nav("2026-11-27", "a", 1000, 800, 200, 0.0, 1000)
    assert [r["as_of"] for r in st.nav_series("b")] == ["2026-11-27"]
    assert st.account_or_none("b")["profile"] == "main"
    # 解除共享后各自独立
    st.set_ledger_map({})
    assert st.positions("b") == []
    assert st.cash("b", default=-1) == -1
    st.close()


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"记忆层测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
