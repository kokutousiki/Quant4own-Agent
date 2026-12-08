"""切换下单机器人的按键模板。

    python tools/robot_templates.py --mode limit   # 限价单（221/223 普通买入/卖出，会输价格）
    python tools/robot_templates.py --mode fast    # 闪电买入（21/23，价格由客户端带入）

为什么单独做工具：config.json 会被运行中的实例在关窗时整份回写，
所以改模板要**在关闭程序之后**执行。

两种模式的差别：
- limit：按订单里记录的决策价挂限价单，价格可控；价格跑开就不成交。
- fast：客户端自动带价（通常现价），成交概率高但成交价不可控。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant import config as cfgmod  # noqa: E402
from quant.rpa.robot import OrderRobot  # noqa: E402
from quant.util import ensure_utf8_stdio  # noqa: E402

ensure_utf8_stdio()

LIMIT_BUY = ("{code}{ENTER}{WAIT:1200}{HOTKEY:221}{ENTER}{WAIT:1800}"
             "{price}{TAB}{shares}{ENTER}{WAIT:900}{ENTER}")
LIMIT_SELL = ("{code}{ENTER}{WAIT:1200}{HOTKEY:223}{ENTER}{WAIT:1800}"
              "{price}{TAB}{shares}{ENTER}{WAIT:900}{ENTER}")
FAST_BUY = ("{code}{ENTER}{WAIT:1200}{HOTKEY:21}{ENTER}{WAIT:1500}"
            "{shares}{ENTER}{WAIT:900}{ENTER}")
FAST_SELL = ("{code}{ENTER}{WAIT:1200}{HOTKEY:23}{ENTER}{WAIT:1500}"
             "{shares}{ENTER}{WAIT:900}{ENTER}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["limit", "fast"], required=True)
    args = ap.parse_args()

    cfg = cfgmod.load_config()
    rpa = cfg.setdefault("rpa", {})
    rpa["buy_template_fast"] = FAST_BUY
    rpa["sell_template_fast"] = FAST_SELL
    rpa["buy_template"] = LIMIT_BUY if args.mode == "limit" else FAST_BUY
    rpa["sell_template"] = LIMIT_SELL if args.mode == "limit" else FAST_SELL
    rpa["template_mode"] = args.mode
    cfgmod.save_config(cfg)

    cfg2 = cfgmod.load_config()
    robot = OrderRobot(cfg2)
    print(f"已切换到 {args.mode} 模式")
    print("  买入模板:", robot.buy_template)
    print("  卖出模板:", robot.sell_template)
    demo = {"code": "512880", "name": "证券ETF", "side": "buy",
            "shares": 100, "price": 1.006}
    print("  演练:", robot.preview([demo])[0])
    if args.mode == "limit":
        print("\n注意：221/223 是「普通买入/卖出」窗口，字段顺序（价格→Tab→数量）"
              "尚未在你这个客户端实测过。")
        print("      第一次真实执行请盯屏，若价格/数量填错立刻按 Esc 并切回 --mode fast。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
