"""盘中信号（方案 A）的纯函数测试：实时行计算 + 盘中过滤。"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from quant.config import load_config  # noqa: E402
from quant.live.intraday import IntradayLoop, intraday_fails, live_row  # noqa: E402

CFG = load_config()
ST = CFG["profiles"]["aggressive_lf"]["strategy"]


def hist_frame(n: int = 80, close: float = 1.0) -> pd.DataFrame:
    idx = pd.bdate_range(end=pd.Timestamp("2026-11-27"), periods=n)
    return pd.DataFrame({"open": close, "high": close, "low": close, "close": close,
                         "volume": 1_000_000.0, "amount": 1e6}, index=idx)


def test_live_row_uses_live_price() -> None:
    hist = hist_frame(80, 1.0)
    row = live_row("512480", hist, {"last": 1.10, "pct": 0.02},
                   hist, {"last": 1.0}, ST)
    assert row and row["ok"]
    # MA20 = (19 根 1.0 + 现价 1.10) / 20
    assert abs(row["ma20"] - 1.005) < 1e-6, row["ma20"]
    assert row["above_ma20"] is True and row["above_ma60"] is True
    assert abs(row["ret20"] - 0.10) < 1e-9, row["ret20"]
    assert abs(row["rel_strength"] - 0.10) < 1e-9      # 指数不动
    assert row["pct_chg"] == 0.02
    assert row["live"] is True


def test_live_row_ignores_todays_partial_bar() -> None:
    """缓存里若已有今天那半根 K 线，必须先剔除，否则会重复计入。"""
    hist = hist_frame(80, 1.0)
    extra = pd.DataFrame({"open": 0.5, "high": 0.5, "low": 0.5, "close": 0.5,
                          "volume": 1e5, "amount": 1e5},
                         index=[pd.Timestamp(date.today())])
    hist2 = pd.concat([hist, extra])
    row = live_row("512480", hist2, {"last": 1.10, "pct": 0.02},
                   hist, {"last": 1.0}, ST)
    assert abs(row["ma20"] - 1.005) < 1e-6, row["ma20"]


def test_live_row_returns_none_when_price_missing() -> None:
    hist = hist_frame(80)
    assert live_row("512480", hist, {"last": 0}, hist, {"last": 1.0}, ST) is None
    assert live_row("512480", hist_frame(10), {"last": 1.0}, hist, {"last": 1.0}, ST) is None


def test_intraday_filters() -> None:
    base = {"ok": True, "last": 1.10, "ma20": 1.05, "ma60": 1.00,
            "rel_strength": 0.05, "vol20": 0.30, "pct_chg": 0.01}
    assert intraday_fails(base, ST, False) == []

    assert "非多头排列" in intraday_fails({**base, "last": 0.9}, ST, False)
    assert "相对强度非正" in intraday_fails({**base, "rel_strength": -0.01}, ST, False)
    assert "波动超限" in intraday_fails({**base, "vol20": 0.99}, ST, False)
    assert "当日涨幅过大" in intraday_fails({**base, "pct_chg": 0.12}, ST, False)
    assert "冷却期" in intraday_fails(base, ST, True)
    assert intraday_fails({"ok": False}, ST, False) == ["数据不足"]


def test_intraday_ignores_volume_conditions() -> None:
    """盘中量比/成交额不可靠，必须不参与判断：把它们设成极端值也不影响。"""
    row = {"ok": True, "last": 1.10, "ma20": 1.05, "ma60": 1.00,
           "rel_strength": 0.05, "vol20": 0.30, "pct_chg": 0.01,
           "vol_ratio": 0.01, "amount20": 0.0}
    assert intraday_fails(row, ST, False) == []


def test_window_and_gate() -> None:
    class FakeEngine:
        cfg = CFG

        def is_trading_day(self, d):
            return d.weekday() < 5

        def decision_mode(self):
            return "close"

    from datetime import timezone

    loop = IntradayLoop(FakeEngine())
    tz = timezone(timedelta(hours=8))
    fri = datetime(2026, 11, 27, 10, 0, tzinfo=tz)      # 周五盘中
    assert loop.in_window(fri) is True
    assert loop.in_window(fri.replace(hour=9, minute=20)) is False    # 开盘前
    assert loop.in_window(fri.replace(hour=12, minute=0)) is False    # 午休
    assert loop.in_window(fri.replace(hour=15, minute=0)) is False    # 收盘后
    sat = datetime(2026, 11, 28, 10, 0, tzinfo=tz)
    assert loop.in_window(sat) is False                              # 周末
    assert loop.enabled() is False                                   # 默认关闭


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"盘中信号测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
