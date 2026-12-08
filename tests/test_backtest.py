"""规则回测 + 周度复盘 + 调度冒烟。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QUANT_DB", str(ROOT / "data" / "smoke.db"))

from quant.config import load_config
from quant.core.data import DataHub
from quant.backtest.engine import BacktestEngine
from quant.memory.store import Store
from quant.review.weekly import WeeklyReview
from quant.util import ensure_utf8_stdio


def main() -> int:
    ensure_utf8_stdio()
    cfg = load_config()
    hub = DataHub(cfg)
    bt = BacktestEngine(cfg, hub)
    for profile in ("steady", "aggressive_lf"):
        try:
            r = bt.run(profile, "2019-01-01", "2026-11-26", capital=100000)
        except Exception as exc:
            print(profile, "回测失败:", exc)
            continue
        print(f"== {profile} ==")
        print(f"  区间 {r['start']} ~ {r['end']} ({r['days']} 交易日)")
        print(f"  累计 {r['total_return']:.2%}  年化 {r['cagr']:.2%}  最大回撤 {r['max_drawdown']:.2%}")
        print(f"  波动 {r['volatility']:.2%}  夏普 {r['sharpe']}  卡玛 {r['calmar']}")
        print(f"  交易 {r['trades']} 笔  胜率 {r['win_rate']:.1%}  平均持有 {r['avg_hold_days']} 日  暴露 {r['exposure']:.1%}")
    store = Store()
    print("\n== 周度复盘 ==")
    print(WeeklyReview(cfg, store).run(dry_run=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
