"""第二轮 RSI 回归：折算 / 除权不再污染账本与信号。

对应缺陷：
- 固定 25% 阈值导致 510500 的 −12.74% 除权没被识别，被当成暴跌触发 −10% 止损
- 折算不会落到持仓：一次 2:1 分拆就显示 −50%，直接触发单标熔断 + 组合清仓
- 分红/除息完全不入账：价格缺口进指标，现金永远不增加
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from quant.config import load_config
from quant.core import pool
from quant.core.data import classify_action, detect_corporate_actions, drop_partial_bar  # noqa: F401

CFG = load_config()


def workdir() -> Path:
    import tempfile

    try:
        d = Path(tempfile.mkdtemp(prefix="quant-ca-"))
        probe = d / "probe.db"
        probe.write_bytes(b"")
        return d
    except Exception:  # noqa: BLE001
        d = Path(__file__).resolve().parent.parent / "cache" / "_test_tmp" / uuid.uuid4().hex
        d.mkdir(parents=True, exist_ok=True)
        return d


def frame(prices: list[float]) -> pd.DataFrame:
    idx = pd.date_range("2022-08-22", periods=len(prices), freq="B")
    return pd.DataFrame({"open": prices, "high": prices, "low": prices,
                         "close": prices, "volume": [1e6] * len(prices),
                         "amount": [1e6] * len(prices)}, index=idx)


# ------------------------------------------------------------------ 识别
def test_detects_gap_beyond_price_limit() -> None:
    """10% 涨跌停的 ETF 出现 −12.74% 跳空：必须识别为公司行为，不能当行情。"""
    df = frame([7.220, 6.300, 6.280, 6.310, 6.290])
    ev = detect_corporate_actions(df, pool.limit_pct("510500"))
    assert len(ev) == 1, ev
    assert ev[0]["day"] == df.index[1].date().isoformat()
    assert ev[0]["kind"] == "distribution", ev
    assert abs(ev[0]["per_share"] - 0.92) < 1e-6, ev


def test_does_not_flag_normal_20pct_day_on_star_etf() -> None:
    """科创50 ETF 涨跌停是 20%，+20% 属于正常交易日，不能被当成折算。"""
    df = frame([1.000, 1.200, 1.210, 1.190])
    assert detect_corporate_actions(df, pool.limit_pct("588000")) == []
    # 同样的走势放在 10% 涨跌停的标的上就必须被识别
    assert detect_corporate_actions(df, pool.limit_pct("512480")), "10% 标的应识别出跳空"


def test_classify_split_vs_distribution() -> None:
    """5.192→1.015 是 5:1 折算（比例接近整数）；7.220→6.300 是分红（比例 1.146）。"""
    sp = classify_action(5.192, 1.015)
    assert sp["kind"] == "split" and sp["ratio"] == 5.0, sp
    assert abs(sp["factor"] - 0.2) < 1e-9, sp          # 历史价 ×0.2 后连续

    dv = classify_action(7.220, 6.300)
    assert dv["kind"] == "distribution" and dv["ratio"] == 1.0, dv
    assert abs(dv["per_share"] - 0.92) < 1e-6, dv

    rs = classify_action(1.000, 2.000)                  # 缩股 2:1
    assert rs["kind"] == "reverse_split" and abs(rs["ratio"] - 0.5) < 1e-9, rs


# ------------------------------------------------------------------ 落账
def _engine(store, actions: dict):
    from quant.live.engine import Engine

    class _Hub:
        def corporate_actions(self, code):
            return actions.get(code, [])

    eng = Engine.__new__(Engine)
    eng.cfg = CFG
    eng.store = store
    eng.hub = _Hub()
    eng.invalidate = lambda: None
    return eng


def _seed(store, shares: int, cost: float, cash: float) -> None:
    store.account("steady", 10000.0)
    store.set_cash("steady", cash)
    store.upsert_position("steady", "512480", "半导体ETF", shares, cost, cost,
                          "2026-11-01", cost, 3)


def test_split_applied_once_and_stays_continuous() -> None:
    from quant.memory.store import Store

    db = workdir() / "split.db"
    store = Store(db)
    try:
        _seed(store, 100, 1.000, 900.0)
        eng = _engine(store, {"512480": [
            {"day": "2026-11-20", "kind": "split", "ratio": 2.0,
             "per_share": 0.0, "factor": 0.5}]})
        done = eng._apply_corporate_actions("steady", "2026-11-27")
        assert len(done) == 1 and done[0]["shares"] == 200, done
        p = store.position("steady", "512480")
        assert p["shares"] == 200 and abs(p["cost"] - 0.5) < 1e-9, p
        assert abs(p["peak_price"] - 0.5) < 1e-9, p
        assert store.cash("steady") == 900.0, "分拆不动现金"

        # 幂等：再算一次不能变成 400 股
        assert eng._apply_corporate_actions("steady", "2026-11-27") == []
        assert store.position("steady", "512480")["shares"] == 200
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def test_distribution_credits_cash_and_keeps_shares() -> None:
    from quant.memory.store import Store

    db = workdir() / "div.db"
    store = Store(db)
    try:
        _seed(store, 100, 7.220, 900.0)
        eng = _engine(store, {"512480": [
            {"day": "2026-11-20", "kind": "distribution", "ratio": 1.0,
             "per_share": 0.92, "factor": 6.30 / 7.22}]})
        done = eng._apply_corporate_actions("steady", "2026-11-27")
        assert len(done) == 1 and done[0]["kind"] == "distribution", done
        p = store.position("steady", "512480")
        assert p["shares"] == 100, "分红不能改股数（券商那边股数没变）"
        assert abs(p["cost"] - 6.30) < 1e-9, p
        assert abs(store.cash("steady") - (900.0 + 92.0)) < 1e-6, store.cash("steady")
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def test_reverse_split_halves_shares() -> None:
    from quant.memory.store import Store

    db = workdir() / "rev.db"
    store = Store(db)
    try:
        _seed(store, 100, 0.500, 900.0)
        eng = _engine(store, {"512480": [
            {"day": "2026-11-20", "kind": "reverse_split", "ratio": 0.5,
             "per_share": 0.0, "factor": 2.0}]})
        eng._apply_corporate_actions("steady", "2026-11-27")
        p = store.position("steady", "512480")
        assert p["shares"] == 50 and abs(p["cost"] - 1.0) < 1e-9, p
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def test_action_before_entry_is_ignored() -> None:
    from quant.memory.store import Store

    db = workdir() / "before.db"
    store = Store(db)
    try:
        store.account("steady", 10000.0)
        store.set_cash("steady", 900.0)
        store.upsert_position("steady", "512480", "半导体ETF", 100, 1.0, 1.0,
                              "2026-11-25", 1.0, 0)
        eng = _engine(store, {"512480": [
            {"day": "2026-11-20", "kind": "split", "ratio": 2.0,
             "per_share": 0.0, "factor": 0.5}]})
        assert eng._apply_corporate_actions("steady", "2026-11-27") == []
        assert store.position("steady", "512480")["shares"] == 100
    finally:
        store.close()
        for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            if p.exists():
                p.unlink()


def test_missing_index_blocks_new_positions() -> None:
    """指数数据不足时必须 fail-closed（权益上限 0），不能默认满仓。"""
    from quant.core.features import market_state

    empty = pd.DataFrame(columns=["close"])
    st = market_state(CFG, "aggressive_lf", empty, "2026-11-27")
    assert st["ok"] is False
    assert st["max_equity"] == 0.0, st
    assert "不新开仓" in st["timing_label"], st


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"折算/除权回归测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
