"""重置某个组合的账本并生成今日决策。

    python tools/setup_account.py                              # 重置所有启用的组合
    python tools/setup_account.py --profile aggressive         # 只重置激进模式
    python tools/setup_account.py --profile aggressive --capital 500
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant import config as cfgmod
from quant.live.engine import Engine
from quant.util import ensure_utf8_stdio

ensure_utf8_stdio()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=0.0, help="不填则用该组合在 config 里的本金")
    ap.add_argument("--profile", default="", help="只处理这个组合，默认所有启用的组合")
    ap.add_argument("--keep-history", action="store_true", help="只改现金，不清历史")
    args = ap.parse_args()

    cfg = cfgmod.load_config()
    if args.profile and args.profile not in cfg["profiles"]:
        print(f"[x] 组合不存在：{args.profile}，可选 {list(cfg['profiles'])}")
        return 1
    profiles = [args.profile] if args.profile else [p for p, d in cfg["profiles"].items()
                                                    if d.get("enabled", True)]
    if args.profile:
        cfg["profiles"][args.profile]["enabled"] = True
    if args.capital > 0:
        for p in profiles:
            cfg["profiles"].setdefault(p, {})["capital"] = float(args.capital)
        cfg["account"]["initial_capital"] = float(args.capital)
        cfgmod.save_config(cfg)

    eng = Engine(cfg)
    print(f"启用组合: {eng.profiles()}   本次处理: {profiles}")

    for p in profiles:
        cap = float(args.capital) if args.capital > 0 else eng.capital_of(p)
        if not args.keep_history:
            eng.store.reset_profile(p, cap)
            print(f"  {p} 已重置为 {cap:,.0f} 元")
        eng.settle(p)
        d = eng.decide(p, force=True)
        dec = d.get("decision") or {}
        print(f"  {p} 决策: {'通过' if dec.get('validated') else '被拒'} "
              f"source={dec.get('source')} 订单 {len(d.get('orders', []))} 笔")
        for o in d.get("orders", [])[:6]:
            print(f"    {o['side']} {o['name']} {o['shares']} 股 @ {o['price']}")
        if not d.get("orders"):
            notes = [n.get("text") for n in (d.get("notes") or []) if n.get("level") in ("WARN", "ERROR")]
            print("    无订单：", notes[0] if notes else "策略当前给 0 仓位（择时/空仓区）")

    pv = eng.portfolio(profiles[0])
    print(f"\n账户：现金 {pv['cash']:,.2f} 市值 {pv['market_value']:,.2f} 总资产 {pv['nav']:,.2f}")
    mc = eng.min_capital(profiles[0])
    print(f"该池最低本金（一手装进单只上限）: {mc['min_capital']:,.0f} 元 "
          f"（最贵 {mc['name']} 一手 {mc['lot_value']:,.0f} 元）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
