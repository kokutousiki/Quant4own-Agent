"""端到端冒烟测试：数据 → 结算 → 决策 → 校验 → 下单 → 执行。

默认使用独立的 data/smoke.db，不会污染真实账本；想跑真实账本请手动设置 QUANT_DB。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QUANT_DB", str(ROOT / "data" / "smoke.db"))

from quant.live.engine import Engine
from quant.util import ensure_utf8_stdio


def main() -> int:
    ensure_utf8_stdio()
    eng = Engine()
    print("== 标的池 ==", eng.profiles())
    res = eng.update_market(force=(len(sys.argv) > 1 and sys.argv[1] == "--force"))
    print("更新:", len(res["updated"]), "跳过:", len(res["skipped"]), "失败:", res["failed"])
    print("最新交易日:", eng.as_of(), "是否交易日:", eng.is_trading_day())

    for profile in eng.profiles():
        print(f"\n===== {profile} =====")
        s = eng.settle(profile)
        print(f"结算 nav={s['nav']:.2f} cash={s['cash']:.2f} dd={s['drawdown']:.2%}")
        d = eng.decide(profile)
        dec = d["decision"]
        print(f"决策 source={dec['source']} model={dec['model']} validated={dec['validated']}")
        print("  targets:", dec["targets_json"])
        print("  rationale:", (dec["rationale"] or "")[:160])
        if not d["ok"]:
            print("  拒绝原因:", dec["reject_reason"])
        for o in d["orders"]:
            print(f"  订单 #{o['id']} {o['side']:4s} {o['code']} {o['shares']:>6d} @ {o['price']:.3f} [{o['status']}]")
        ex = eng.execute(profile)
        print("  执行:", ex["executed"], ex["broker"]["label"])
        for r in ex["results"]:
            print("   ->", r["code"], r["result"][:80])
        pv = eng.portfolio(profile)
        print(f"  持仓 {pv['positions_n']} 只, nav={pv['nav']:.2f}, cash={pv['cash']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
