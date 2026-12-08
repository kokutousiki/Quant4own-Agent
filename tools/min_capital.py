"""算清楚「最低本金」：整手约束 + 佣金占比 + 现在的真实价格。

    python tools/min_capital.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant.core.data import DataHub
from quant.core import pool
from quant.config import load_config

cfg = load_config()
hub = DataHub(cfg)
broker = cfg["broker"]
rate = float(broker.get("commission_rate", 0.00025))
floor = float(broker.get("min_commission", 5.0))
slip = float(broker.get("slippage_bp", 5.0)) / 10000

print(f"佣金 万{rate * 10000:.1f}（最低 {floor:.0f} 元） · 滑点 {slip * 10000:.0f}bp · 100 股整手\n")

rows = []
for profile in cfg["profiles"]:
    lim = pool.limits(cfg, profile)
    ms = float(lim["max_single"])
    univ = pool.universe(cfg, profile)
    prices = {}
    for c in univ:
        try:
            prices[c] = hub.price(c)
        except Exception:
            prices[c] = 0.0
    worst = max(prices.items(), key=lambda kv: kv[1])
    per_lot = worst[1] * 100
    need = per_lot / ms
    print(f"【{pool.label(cfg, profile)}】单只上限 {ms:.0%}")
    for c, p in sorted(prices.items(), key=lambda kv: -kv[1]):
        print(f"   {pool.name(c):<12} {c}  {p:>8.3f} 元/份   一手 {p * 100:>9,.0f} 元"
              f"   占上限需本金 {p * 100 / ms:>10,.0f}")
    print(f"   → 最贵标的 {pool.name(worst[0])} 一手 {per_lot:,.0f} 元，"
          f"要装进 {ms:.0%} 的单只上限，组合至少 {need:,.0f} 元\n")
    rows.append((profile, need))

print("=" * 68)
print("不同本金下的交易成本（按年调仓 20 次、每次换 30% 仓位估算）")
print(f"{'本金':>10} {'单次换仓额':>12} {'单次成本':>10} {'年成本':>10} {'年成本率':>10}")
for capital in (2_000, 5_000, 10_000, 20_000, 50_000, 100_000, 200_000, 500_000):
    turn = capital * 0.30          # 换一只 30% 仓位
    fee = max(floor, turn * rate) * 2 + turn * slip * 2
    annual = fee * 20
    print(f"{capital:>10,} {turn:>12,.0f} {fee:>10,.0f} {annual:>10,.0f} {annual / capital:>9.2%}")

print("\n说明：单次成本 = 卖出+买入两笔佣金（各最低 5 元）+ 双边滑点；")
print("      真实调仓次数取决于策略，稳健池约 20 次/年。")
