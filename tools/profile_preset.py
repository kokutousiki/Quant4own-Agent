"""把某个组合的参数恢复成出厂默认（DEFAULTS），并可选地共用账本。

    python tools/profile_preset.py --profile aggressive --share aggressive_lf
    python tools/profile_preset.py --profile aggressive_lf --no-share

为什么需要这个工具：config.json 里的组合块会**覆盖** quant/config.py 里的
DEFAULTS，所以改了代码默认值后，已有用户不会生效，必须显式把新默认值写进
config.json。本工具就是做这一步。

**先关闭程序再运行**：运行中的实例在关窗时会把内存里的配置写盘（旧版本还会
整份覆盖），可能把你刚写的配置冲掉。
"""
from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant import config as cfgmod
from quant.core import pool
from quant.util import ensure_utf8_stdio

ensure_utf8_stdio()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True, help="要恢复的组合名")
    ap.add_argument("--share", default="", help="共用账本名（留空=各组合独立）")
    ap.add_argument("--keep-enabled", action="store_true", help="不改变启用状态")
    args = ap.parse_args()

    if args.profile not in cfgmod.DEFAULTS["profiles"]:
        print(f"[x] 没有这个组合：{args.profile}，可选 {list(cfgmod.DEFAULTS['profiles'])}")
        return 1

    cfg = cfgmod.load_config()
    cfg["profiles"][args.profile] = copy.deepcopy(cfgmod.DEFAULTS["profiles"][args.profile])
    if not args.keep_enabled:
        for p, d in cfg["profiles"].items():
            d["enabled"] = (p == args.profile)
    cfg["account"]["primary_ledger"] = args.share.strip()
    cfgmod.save_config(cfg)

    cfg2 = cfgmod.load_config()
    d = cfg2["profiles"][args.profile]
    lim = d["limits"]
    print(f"已恢复 [{pool.label(cfg2, args.profile)}] 参数：")
    print(f"  单只上限 {lim['max_single']:.0%} · 持仓 {lim['max_positions']} 只 · "
          f"调仓带 {lim['rebalance_band']:.0%}")
    print(f"  标的池 {len(d['universe'])} 只 · 自主权 {d.get('discretion')}")
    print(f"  账本 primary_ledger = {cfg2['account'].get('primary_ledger') or '（各自独立）'}")
    print(f"  启用状态 = {[(p, x.get('enabled')) for p, x in cfg2['profiles'].items()]}")
    print("\n现在启动程序即可（配置已落盘）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
