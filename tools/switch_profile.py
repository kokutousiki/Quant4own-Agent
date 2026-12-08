"""切换启用的策略组合（实盘只应启用一个：多个组合会共用同一个券商账户）。

    python tools/switch_profile.py --show
    python tools/switch_profile.py --enable aggressive --capital 500
    python tools/switch_profile.py --enable aggressive_lf

切换只改 config.json 的 enabled / capital，不动账本。
注意：每个组合在本地是独立账户，切换后新组合从「现金 = capital」开始，
真实券商账户里的既有持仓需要你自己在持仓页回填（或用「以券商为准」同步）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant import config as cfgmod
from quant.core import pool
from quant.util import ensure_utf8_stdio

ensure_utf8_stdio()


def show(cfg: dict) -> None:
    print(f"{'组合':<12} {'名称':<8} {'策略族':<11} {'启用':<5} {'本金':>10}  {'单只上限':<8} 标的数")
    for p, d in cfg["profiles"].items():
        lim = d.get("limits", {})
        print(f"{p:<12} {d.get('label', p):<8} {pool.kind(cfg, p):<11} "
              f"{'✅' if d.get('enabled') else '—':<5} "
              f"{pool.capital(cfg, p):>10,.0f}  "
              f"{float(lim.get('max_single', 0)):>6.0%}   {len(d.get('universe', []))}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true", help="只看当前配置")
    ap.add_argument("--enable", default="", help="要启用的组合名")
    ap.add_argument("--capital", type=float, default=0.0, help="同时设定该组合本金")
    args = ap.parse_args()

    cfg = cfgmod.load_config()
    if args.show or not args.enable:
        print("当前配置：\n")
        show(cfg)
        print("\n用法示例：python tools/switch_profile.py --enable aggressive --capital 500")
        return 0

    if args.enable not in cfg["profiles"]:
        print(f"[x] 没有这个组合：{args.enable}")
        print(f"    可选：{list(cfg['profiles'])}")
        return 1

    enabled_before = [p for p, d in cfg["profiles"].items() if d.get("enabled")]
    for p, d in cfg["profiles"].items():
        d["enabled"] = (p == args.enable)
    if args.capital > 0:
        cfg["profiles"][args.enable]["capital"] = float(args.capital)

    cfgmod.save_config(cfg)
    print(f"已启用：{args.enable}（原来启用的是 {enabled_before or '无'}），其余已停用。\n")
    show(cfg)
    print(f"\n新组合本金 {pool.capital(cfg, args.enable):,.0f} 元；"
          f"重启终端后生效。\n"
          f"该组合本地账本若还是空的，可执行：\n"
          f"    python tools\\setup_account.py --profile {args.enable} --capital "
          f"{pool.capital(cfg, args.enable):.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
