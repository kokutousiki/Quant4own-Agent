"""用 mock 桥接跑通一遍：健康检查 → 账户 → 下单 → 账户变化 → 对账。"""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["QUANT_DB"] = str(ROOT / "data" / "http_demo.db")

from quant.broker.factory import create_broker
from quant.memory.store import Store
from quant.config import load_config

cfg = load_config()
cfg = copy.deepcopy(cfg)
cfg["broker"]["adapter"] = "http"
cfg["broker"]["http_base_url"] = "http://127.0.0.1:8899"
cfg["broker"]["http_token"] = "demo-token"
cfg["broker"]["http_timeout"] = 5

store = Store()
store.init_account("steady", 50000.0)
broker = create_broker(cfg, store, None, force="http")
print("通道:", broker.label)
print("健康:", broker.available())

acc = broker.account("steady")
print("账户:", {k: acc[k] for k in ("ok", "cash", "market_value", "total")},
      "持仓", len(acc.get("positions", [])))

fill = broker.submit({"code": "512890", "side": "buy", "shares": 1000, "price": 1.261,
                      "client_id": "demo-1"}, "steady", "2026-11-26")
print("下单:", fill.as_dict())

acc2 = broker.account("steady")
print("下单后:", {k: acc2[k] for k in ("cash", "market_value", "total")},
      "持仓", [(p["code"], p["shares"]) for p in acc2.get("positions", [])])
print("撤单:", broker.cancel({"id": 1}).as_dict())

# ---- 引擎级：执行订单 → 对账 → 以券商为准同步
print("\n== 引擎级流程 ==")
from quant.live.engine import Engine

eng = Engine(cfg)
eng.store.add_order({"client_id": "chk:1", "as_of": eng.as_of(), "profile": "steady",
                     "code": "510300", "name": "沪深300ETF", "side": "buy",
                     "shares": 100, "price": 3.9, "status": "pending"})
res = eng.execute("steady", force=True)
print("执行:", res["executed"], [r["result"] for r in res["results"]])
rec = eng.reconcile("steady")
print("对账: 现金差", rec["cash_diff"], "持仓差异", rec["diffs"])
print("同步:", eng.adopt_broker_account("steady"))
pv = eng.portfolio("steady")
print("同步后本地账本: 现金", pv["cash"], "持仓", [(p["code"], p["shares"]) for p in pv["positions"]])
