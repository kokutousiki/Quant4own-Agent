"""人工执行通道：生成下单清单，用户在自己券商客户端下单后回填成交。

这是没有 QMT 权限时唯一诚实的「实盘」方式：
系统负责决策、校验、清单和记账，真实报单由人在券商 App 里完成。
"""
from __future__ import annotations

from .base import Broker, Fill, Ledger


class ManualBroker(Broker):
    name = "manual"
    label = "人工执行（下单清单）"
    supports_auto_fill = False

    def __init__(self, cfg, store, hub=None) -> None:
        super().__init__(cfg, store, hub)
        self.ledger = Ledger(cfg, store)

    def submit(self, order: dict, profile: str, as_of: str) -> Fill:
        price = float(order.get("price") or 0.0)
        shares = int(order["shares"])
        return Fill(ok=True, status="submitted", filled_shares=0,
                    price=price, fee=0.0,
                    message=f"已生成下单清单：{'买入' if order['side'] == 'buy' else '卖出'} "
                            f"{order['code']} {shares} 股（约 {price * shares:,.0f} 元），请在券商客户端执行后回填")

    def confirm_fill(self, profile: str, code: str, side: str, shares: int, price: float,
                     as_of: str, order_id: int | None = None, fee: float | None = None) -> Fill:
        value = price * shares
        fee = self.commission(value) if fee is None else float(fee)
        res = self.ledger.apply_fill(profile, code, side, shares, price, fee, as_of, order_id)
        if not res.get("ok"):
            return Fill(ok=False, status="rejected", message=res.get("message", "回填失败"))
        # 账本可能把卖出股数截到实际持仓（例如持仓 40 股却回填 100 股），
        # 订单里的成交股数必须按实际记账数走，否则订单表与持仓表永久对不上
        actual = int(res.get("shares") or shares)
        return Fill(ok=True, status="filled", filled_shares=actual, price=price, fee=fee,
                    message=f"已回填成交 {actual} 股 @ {price:.3f}")

    def available(self) -> tuple[bool, str]:
        return True, "生成清单，人工在券商端执行"
