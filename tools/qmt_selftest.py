"""QMT 接入自检：确认券商给的是不是迅投 QMT，以及能不能真下单。

    :: 只读自检（推荐先跑这个）
    python tools\\qmt_selftest.py --path "D:\\长江证券QMT\\userdata_mini" --account 12345678

    :: 真实下 1 手并立刻撤单（验证交易链路，需要输入 YES 确认）
    python tools\\qmt_selftest.py --path ... --account ... --order 512890 --shares 100

判断依据：券商 QMT 安装目录下如果有 `xtquant` 文件夹和 `userdata_mini` 目录，
基本可以确定是迅投 QMT —— 那本程序就能直接对接，不需要改代码。
"""
from __future__ import annotations

import argparse
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser(description="QUANT · QMT 接入自检")
    ap.add_argument("--path", required=True, help=r"QMT 安装目录，如 D:\长江证券QMT\userdata_mini")
    ap.add_argument("--account", required=True, help="资金账号")
    ap.add_argument("--account-type", default="STOCK", help="STOCK / CREDIT 等")
    ap.add_argument("--order", default="", help="要试单的代码，如 512890")
    ap.add_argument("--shares", type=int, default=100)
    ap.add_argument("--price", type=float, default=0.0, help="试单价，默认取最新价的一半（确保不成交）")
    args = ap.parse_args()

    print("=" * 60)
    print("1) 检查 xtquant")
    try:
        import xtquant  # noqa: F401
        from xtquant.xttrader import XtQuantTrader  # noqa: F401
        from xtquant.xttype import StockAccount  # noqa: F401
        from xtquant import xtconstant  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        print(f"   [x] 无法导入 xtquant：{exc}")
        print("       说明：券商 QMT 安装目录里的 xtquant 需要加进 PYTHONPATH，")
        print(r'       例如：set PYTHONPATH=D:\长江证券QMT\bin.x64\..\xtquant')
        print("       如果该目录下根本没有 xtquant，那这家给的可能不是迅投 QMT。")
        return 2
    try:
        print(f"   [√] xtquant 可用（{getattr(xtquant, '__file__', '')}）")
    except Exception:
        print("   [√] xtquant 可用")

    print("2) 连接 QMT")
    from xtquant.xttrader import XtQuantTrader
    from xtquant.xttype import StockAccount

    session = int(time.time()) % 100000000
    trader = XtQuantTrader(args.path, session)
    trader.start()
    rc = trader.connect()
    if rc != 0:
        print(f"   [x] connect 返回 {rc}：客户端没登录，或路径写错（要指到 userdata_mini 那一层）")
        return 3
    account = StockAccount(args.account, args.account_type)
    rc = trader.subscribe(account)
    if rc != 0:
        print(f"   [x] subscribe 返回 {rc}：资金账号/账户类型不对")
        return 4
    print("   [√] 已连接并订阅账户")

    print("3) 读取资金与持仓")
    try:
        asset = trader.query_stock_asset(account)
        print(f"   现金 {asset.cash:,.2f}  可用 {getattr(asset, 'cash', 0):,.2f}  "
              f"市值 {asset.market_value:,.2f}  总资产 {asset.total_asset:,.2f}")
        positions = trader.query_stock_positions(account) or []
        if not positions:
            print("   （当前空仓）")
        for p in positions:
            print(f"   {p.stock_code} {getattr(p, 'stock_name', '')} "
                  f"持仓 {p.volume} 可用 {getattr(p, 'can_use_volume', 0)} "
                  f"成本 {p.open_price:.3f} 市值 {p.market_value:,.2f}")
    except Exception as exc:  # noqa: BLE001
        print(f"   [x] 查询失败：{exc}")
        return 5

    if not args.order:
        print("\n只读自检通过。要验证下单链路，加 --order 512890 --shares 100 再跑一次。")
        return 0

    print(f"4) 试单（{args.order} {args.shares} 股）")
    from xtquant import xtconstant
    code = args.order
    price = args.price
    if price <= 0:
        try:
            tick = trader.query_stock_quote([code]).get(code) or {}
            last = getattr(tick, "last_price", 0) or 0
        except Exception:
            last = 0
        price = round((last or 1.0) * 0.5, 3)
    print(f"   挂单价 {price}（远低于市价，确保不成交），提交后立即撤单")
    if input("   确认要真实报单？输入 YES 继续：").strip() != "YES":
        print("   已取消")
        return 0
    stock = f"{code}.{'SH' if code[0] in '569' else 'SZ'}"
    oid = trader.order_stock(account, stock, xtconstant.STOCK_BUY, args.shares,
                             xtconstant.FIX_PRICE, price, "quant-selftest", f"selftest-{session}")
    if oid is None or int(oid) < 0:
        print(f"   [x] 报单被拒：{oid}")
        return 6
    print(f"   [√] 报单成功 order_id={oid}，2 秒后撤单")
    time.sleep(2)
    rc = trader.cancel_order_stock(account, int(oid))
    print(f"   {'[√]' if rc == 0 else '[!]'} 撤单返回 {rc}")

    print("\n全部通过：这台机器可以直接用「miniQMT 实盘」或「HTTP 桥接」通道。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
