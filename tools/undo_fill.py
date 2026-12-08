"""撤销一笔「只是回填、券商并未真实成交」的订单（把账本恢复原状）。

    python tools/undo_fill.py --order 7            # 预览
    python tools/undo_fill.py --order 7 --apply     # 执行

只处理**买入**：减掉持仓、把现金（含佣金）加回去、删掉成交记录、
订单状态改回 cancelled 并写明原因。卖出的撤销另需人工核对，这里直接拒绝。

**先关闭程序再运行**，避免与运行中的实例同时写库。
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
    ap.add_argument("--order", type=int, required=True, help="订单 id")
    ap.add_argument("--apply", action="store_true", help="真正写入；不加只预览")
    args = ap.parse_args()

    st = Store()
    st.set_ledger_map({})            # 直查账本
    o = st.order(args.order) if hasattr(st, "order") else None
    if o is None:
        rows = st._q("SELECT * FROM orders WHERE id=?", (args.order,))
        o = rows[0] if rows else None
    if not o:
        print(f"[x] 没有订单 #{args.order}")
        return 1
    if o["side"] != "buy":
        print("[x] 只支持撤销买入，卖出请人工核对后手工改账")
        return 1
    if o["status"] != "filled":
        print(f"[x] 订单状态是 {o['status']}，不是 filled，无需撤销")
        return 1

    ledger = o["profile"]
    shares = int(o["filled_shares"] or o["shares"])
    price = float(o["filled_price"] or o["price"])
    fee = float(o["fee"] or 0.0)
    back = price * shares + fee
    pos = st.position(ledger, o["code"])
    if not pos or int(pos["shares"]) < shares:
        print(f"[x] 账本 {ledger} 里没有足够的 {o['code']} 可减（持仓 "
              f"{pos['shares'] if pos else 0} 股）")
        return 1

    print(f"撤销订单 #{args.order}（{o['code']} {o['name']} 买入 {shares} 股 @{price}）")
    print(f"  账本 {ledger}：现金 {st.cash(ledger, 0):.2f} → {st.cash(ledger, 0) + back:.2f}")
    print(f"                 持仓 {o['code']} {pos['shares']} 股 → "
          f"{int(pos['shares']) - shares} 股")
    if not args.apply:
        print("\n这是预览。确认后加 --apply 执行。")
        st.close()
        return 0

    with st._lock:
        ns = int(pos["shares"]) - shares
        if ns <= 0:
            st.remove_position(ledger, o["code"])
        else:
            st.upsert_position(ledger, o["code"], pos.get("name") or o["code"], ns,
                               float(pos["cost"]), float(pos["last_price"]),
                               pos.get("entry_date") or "", float(pos["peak_price"]),
                               int(pos["days_held"] or 0))
        st.set_cash(ledger, st.cash(ledger, 0) + back)
        st.conn.execute("DELETE FROM fills WHERE order_id=?", (args.order,))
        st.conn.execute(
            "UPDATE orders SET status='cancelled', filled_shares=0, filled_price=NULL, "
            "fee=0, filled_at=NULL, note=? WHERE id=?",
            ("撤销回填：券商未真实成交", args.order))
        st.conn.commit()

    print(f"\n完成：现金 {st.cash(ledger, 0):.2f}，持仓 "
          f"{[(p['code'], p['shares']) for p in st.positions_raw(ledger)]}")
    st.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
