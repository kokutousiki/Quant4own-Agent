"""校验器与订单转换的单元测试（无第三方测试框架，直接 python 运行）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quant.config import load_config
from quant.guard import validator

CFG = load_config()


def make_snapshot(profile: str, targets_universe: list[dict] | None = None,
                  holdings: list[dict] | None = None,
                  as_of: str = "2026-11-26") -> dict:
    uni = targets_universe or [
        {"code": "510300", "name": "沪深300ETF", "asset": "equity", "last": 4.0,
         "above_ma20": True, "above_ma60": True},
        {"code": "510500", "name": "中证500ETF", "asset": "equity", "last": 6.0,
         "above_ma20": True, "above_ma60": True},
        {"code": "512890", "name": "红利低波ETF", "asset": "equity", "last": 1.2,
         "above_ma20": True, "above_ma60": True},
        {"code": "518880", "name": "黄金ETF", "asset": "defensive", "last": 7.2,
         "above_ma20": False, "above_ma60": False},
        {"code": "511010", "name": "国债ETF", "asset": "defensive", "last": 141.0,
         "above_ma20": True, "above_ma60": True},
    ]
    lim = CFG["profiles"][profile]["limits"]
    return {
        "as_of": as_of, "profile": profile,
        "universe": uni,
        "holdings": holdings or [],
        "constraints": {"max_equity": lim.get("max_equity", 1.0)},
        "cooling": {},
    }


def test_steady_single_over_limit_rejected() -> None:
    snap = make_snapshot("steady")
    res = validator.validate(CFG, "steady", snap, [{"code": "510300", "weight": 0.5}])
    assert not res.ok, "单只 50% 超过 30% 上限，必须整单拒绝"
    assert failed(res, "单只上限")


def test_steady_valid_passes() -> None:
    snap = make_snapshot("steady")
    res = validator.validate(CFG, "steady", snap,
                             [{"code": "510300", "weight": 0.3}, {"code": "512890", "weight": 0.3},
                              {"code": "518880", "weight": 0.2}])
    assert res.ok, res.reasons
    assert abs(res.cash - 0.2) < 1e-6


def test_defensive_floor() -> None:
    import copy
    cfg = copy.deepcopy(CFG)
    cfg["profiles"]["steady"]["limits"]["min_defensive"] = 0.5
    snap = make_snapshot("steady")
    res = validator.validate(cfg, "steady", snap,
                             [{"code": "510300", "weight": 0.3}, {"code": "510500", "weight": 0.3}])
    assert not res.ok and failed(res, "防御下限"), res.reasons


def test_weight_sum_over_one() -> None:
    snap = make_snapshot("steady")
    res = validator.validate(CFG, "steady", snap,
                             [{"code": "510300", "weight": 0.3}, {"code": "510500", "weight": 0.3},
                              {"code": "512890", "weight": 0.3}, {"code": "518880", "weight": 0.3}])
    assert not res.ok and failed(res, "权重合计")


def test_unknown_code_rejected() -> None:
    snap = make_snapshot("steady")
    res = validator.validate(CFG, "steady", snap, [{"code": "999999", "weight": 0.1}])
    assert not res.ok and failed(res, "标的池")


def failed(res, name: str) -> bool:
    return any(c["name"] == name and not c["passed"] for c in res.checks)


def test_aggressive_buy_below_ma20_rejected() -> None:
    snap = make_snapshot("aggressive_lf", targets_universe=[
        {"code": "512480", "name": "半导体ETF", "asset": "equity", "last": 1.0,
         "above_ma20": False, "above_ma60": False},
    ])
    res = validator.validate(CFG, "aggressive_lf", snap, [{"code": "512480", "weight": 0.25}])
    assert not res.ok and failed(res, "趋势门槛")


def test_aggressive_min_hold_blocks_sell() -> None:
    snap = make_snapshot("aggressive_lf", holdings=[
        {"code": "512480", "weight": 0.25, "days_held": 1, "pnl_pct": 0.01, "peak_dd": -0.01}])
    res = validator.validate(CFG, "aggressive_lf", snap, [])
    assert not res.ok and failed(res, "最短持有")


def test_max_positions() -> None:
    snap = make_snapshot("aggressive_lf", targets_universe=[
        {"code": c, "name": c, "asset": "equity", "last": 1.0,
         "above_ma20": True, "above_ma60": True}
        for c in ("512480", "588000", "515030", "515790")])
    res = validator.validate(CFG, "aggressive_lf", snap,
                             [{"code": c, "weight": 0.2}
                              for c in ("512480", "588000", "515030", "515790")])
    assert not res.ok and failed(res, "持仓数")


def test_rebalance_band_skips_small_move() -> None:
    snap = make_snapshot("steady")
    portfolio = {"nav": 100000.0, "cash": 100000.0, "positions": [],
                 "positions_n": 0}
    # 目标 3% < 调仓带 5%：不产生订单
    plan = validator.make_orders(CFG, "steady", snap, portfolio,
                                 [{"code": "510300", "weight": 0.03}], "2026-11-26")
    assert plan["orders"] == [], plan["orders"]


def test_orders_sell_before_buy() -> None:
    snap = make_snapshot("steady")
    portfolio = {"nav": 100000.0, "cash": 0.0, "positions": [
        {"code": "510500", "name": "中证500ETF", "shares": 10000, "cost": 6.0,
         "last": 6.0, "weight": 0.6, "days_held": 30, "peak_dd": 0.0}]}
    plan = validator.make_orders(CFG, "steady", snap, portfolio,
                                 [{"code": "510300", "weight": 0.3}], "2026-11-26")
    sides = [o["side"] for o in plan["orders"]]
    assert sides and sides[0] == "sell", sides
    assert "buy" in sides


def test_lot_size_and_zero_after_band() -> None:
    snap = make_snapshot("steady")
    portfolio = {"nav": 50000.0, "cash": 50000.0, "positions": [], "positions_n": 0}
    plan = validator.make_orders(CFG, "steady", snap, portfolio,
                                 [{"code": "510300", "weight": 0.3}], "2026-11-26")
    for o in plan["orders"]:
        assert o["shares"] % 100 == 0, o


def test_cooling_blocks_buy() -> None:
    snap = make_snapshot("aggressive_lf")
    snap["cooling"] = {"512480": "2026-12-01"}
    res = validator.validate(CFG, "aggressive_lf", snap, [{"code": "512480", "weight": 0.2}])
    assert not res.ok and failed(res, "冷却期")


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"校验器测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
