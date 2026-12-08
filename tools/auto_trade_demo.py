"""自动交易链路自证：在没有券商 QMT 的机器上，用模拟通道把整条链路跑一遍。

    python tools/auto_trade_demo.py

做三件事：
1. 证明当前机器确实没有 QMT（所以真钱自动下单现在不可能）
2. 用模拟通道 + 历史某天，把「决策 → 订单 → 成交 → 持仓 → 结算」全自动跑通
3. 打印真实接 QMT 之后要做的事
"""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["QUANT_DB"] = str(ROOT / "data" / "auto_demo.db")

from quant.config import load_config
from quant.live.engine import Engine
from quant.util import ensure_utf8_stdio, iso

ensure_utf8_stdio()


def main() -> int:
    cfg = copy.deepcopy(load_config())
    cfg["broker"]["adapter"] = "paper"          # 演示用模拟通道
    cfg["profiles"]["steady"]["enabled"] = False
    cap = float(cfg["account"]["initial_capital"])

    eng = Engine(cfg)
    profile = eng.profiles()[0]

    print("=" * 64)
    print("1) 本机自动交易条件检查")
    print("=" * 64)
    try:
        import xtquant  # noqa: F401
        print("   xtquant      : 已安装")
    except Exception:
        print("   xtquant      : 未安装  ← 没有它就无法连接 QMT")
    print(f"   当前通道     : {eng.broker.label}（{eng.broker.name}）")
    print(f"   账户本金     : {cap:,.0f} 元")
    ok, msg = eng.broker.available()
    print(f"   通道可用性   : {ok} {msg}")

    print()
    print("=" * 64)
    print("2) 模拟通道跑一遍完整自动交易（用历史某个有信号的交易日）")
    print("=" * 64)
    eng.store.reset_profile(profile, cap)
    dates = eng.hub.trade_dates()[-250:]
    hit = None
    for d in reversed(dates):
        r = eng.decide(profile, as_of=iso(d), force=True)
        if r.get("orders"):
            hit = (d, r)
            break
        eng.store.reset_profile(profile, cap)   # 无信号就回滚，接着找
    if not hit:
        print("   最近 250 个交易日里没有出现买入信号（策略一直空仓）")
        return 0

    day, res = hit
    dec = res["decision"]
    print(f"   决策日 {iso(day)}：{'通过' if dec['validated'] else '被拒'} "
          f"置信度 {float(dec['confidence']) * 100:.0f}%")
    print(f"   理由：{(dec['rationale'] or '')[:90]}")
    for o in res["orders"]:
        print(f"   → 订单 {o['side']:<4} {o['name']:<10} {o['shares']:>5} 股 @ {o['price']:.3f}")

    ex = eng.execute(profile, as_of=iso(day))
    print(f"   执行：{ex['executed']} 笔（{ex['broker']['label']}）")
    for r in ex["results"]:
        print(f"   → {r['result'][:60]}")

    st = eng.settle(profile, as_of=iso(day))
    print(f"   结算：净值 {st['nav']:,.2f}  现金 {st['cash']:,.2f}  回撤 {st['drawdown']:.2%}")

    pv = eng.portfolio(profile, as_of=iso(day))
    print(f"   持仓：{pv['positions_n']} 只，权益仓位 {pv['equity_ratio']:.1%}")
    for p in pv["positions"]:
        print(f"      {p['name']:<10} {p['shares']:>5} 股  成本 {p['cost']:.3f}  "
              f"市值 {p['market_value']:,.0f}  权重 {p['weight']:.1%}")

    print()
    print("   [√] 决策 → 校验 → 下单 → 成交 → 记账 → 结算，全链路自动完成")
    print("       （这里用的是模拟通道；换成 QMT 通道，后面的代码一行都不用改）")
    print()
    print("=" * 64)
    print("3) 接真钱之前还缺什么")
    print("=" * 64)
    print("   ① 券商开通 miniQMT 权限（长江需单独申请，有资金门槛）")
    print("   ② 装 QMT 客户端并保持登录")
    print("   ③ xtquant 进 PYTHONPATH")
    print("   ④ 运行 python tools\\qmt_selftest.py --path ... --account ... 自检")
    print("   ⑤ 设置里切「miniQMT 实盘」→ 下单 1 手验证回报")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
