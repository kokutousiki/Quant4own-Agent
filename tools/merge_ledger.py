"""把两个账本合并成一个（解决「同一笔真钱被记两遍」）。

    python tools/merge_ledger.py --into aggressive_lf --from aggressive          # 预览
    python tools/merge_ledger.py --into aggressive_lf --from aggressive --apply  # 执行

规则：
- 持仓：同代码合并股数，成本按股数加权；入场日取更早、持有天数取更大、峰值取更高。
- 现金：默认 `into 现金 + (from 现金 - from 初始本金)`，即把 from 那本账"花掉/赚到"的
  净额带过来；这样不会把两本账的现金简单相加（那是同一笔钱记两遍）。
  想手动指定就用 --cash。
- 合并后删掉 from 账本（持仓/净值/账户行）；订单与决策保留作审计。

**先关闭程序再运行**：运行中的实例会持有自己的内存配置，且可能覆盖配置文件。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant.memory.store import Store  # noqa: E402
from quant.util import ensure_utf8_stdio  # noqa: E402

ensure_utf8_stdio()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--into", required=True, help="保留的账本名")
    ap.add_argument("--from", dest="src", required=True, help="被合并掉的账本名")
    ap.add_argument("--cash", type=float, default=None, help="合并后的现金（默认按净额推算）")
    ap.add_argument("--apply", action="store_true", help="真正写入；不加只预览")
    args = ap.parse_args()

    if args.into == args.src:
        print("[x] --into 与 --from 不能相同")
        return 1

    st = Store()
    st.set_ledger_map({})            # 直查账本，不做 profile→ledger 映射
    acc_in = st.account_or_none(args.into)
    acc_src = st.account_or_none(args.src)
    if not acc_in:
        print(f"[x] 目标账本不存在：{args.into}")
        return 1
    if not acc_src:
        print(f"[x] 源账本不存在：{args.src}")
        return 1

    pos_in = {p["code"]: p for p in st.positions_raw(args.into)}
    pos_src = st.positions_raw(args.src)
    cash = (args.cash if args.cash is not None
            else float(acc_in["cash"]) + (float(acc_src["cash"]) - float(acc_src["initial_capital"])))

    print(f"合并 {args.src} → {args.into}")
    print(f"  现金：{args.into} {acc_in['cash']:.2f} + 净额 "
          f"({acc_src['cash']:.2f} - {acc_src['initial_capital']:.2f}) = {cash:.2f}")
    print("  持仓：")
    for p in pos_src:
        o = pos_in.get(p["code"])
        if o:
            sh = int(o["shares"]) + int(p["shares"])
            cost = (int(o["shares"]) * float(o["cost"]) + int(p["shares"]) * float(p["cost"])) / sh
            print(f"    {p['code']} {p['name']}: {o['shares']}+{p['shares']} → {sh} 股，"
                  f"加权成本 {cost:.4f}")
        else:
            print(f"    {p['code']} {p['name']}: 搬入 {p['shares']} 股（成本 {p['cost']:.4f}）")
    if not pos_src:
        print("    （源账本没有持仓，只搬现金净额）")

    if not args.apply:
        print("\n这是预览。确认无误后加 --apply 执行。")
        return 0

    for p in pos_src:
        o = pos_in.get(p["code"])
        if o:
            sh = int(o["shares"]) + int(p["shares"])
            cost = (int(o["shares"]) * float(o["cost"]) + int(p["shares"]) * float(p["cost"])) / sh
            entry = min(str(o.get("entry_date") or ""), str(p.get("entry_date") or "")) or None
            days = max(int(o.get("days_held") or 0), int(p.get("days_held") or 0))
            peak = max(float(o.get("peak_price") or 0), float(p.get("peak_price") or 0))
            last = float(o.get("last_price") or p.get("last_price") or cost)
        else:
            sh, cost = int(p["shares"]), float(p["cost"])
            entry = p.get("entry_date")
            days = int(p.get("days_held") or 0)
            peak = float(p.get("peak_price") or 0)
            last = float(p.get("last_price") or cost)
        st.upsert_position(args.into, p["code"], p.get("name") or p["code"], sh, cost, last,
                           entry or "", peak, days)
    st.set_cash(args.into, cash)
    st.drop_ledger(args.src)
    st.init_account(args.into, float(acc_in["initial_capital"]))

    acc2 = st.account_or_none(args.into)
    print(f"\n完成：{args.into} 现金 {acc2['cash']:.2f}，持仓 "
          f"{[(p['code'], p['shares']) for p in st.positions_raw(args.into)]}")
    print(f"      {args.src} 账本已删除（订单/决策保留作审计）")
    st.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
