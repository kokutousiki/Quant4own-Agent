"""性能基线：UI 刷新链路上各环节耗时。"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["QUANT_DB"] = str(ROOT / "data" / "demo.db")

from quant.live.engine import Engine
from quant.core import features, pool


def t(label, fn, n=5):
    fn()
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    dt = (time.perf_counter() - t0) / n * 1000
    print(f"{label:<42} {dt:7.1f} ms")
    return dt


eng = Engine()
for p in eng.profiles():
    t(f"dashboard({p})", lambda p=p: eng.dashboard(p))
for p in eng.profiles():
    t(f"universe_rows({p})", lambda p=p: eng.universe_rows(p))
t("portfolio(steady)", lambda: eng.portfolio("steady"))

df = eng.hub.bars("510300")
idx = eng.hub.index_bars("steady")
t("feature_row 全历史(2600根)",
  lambda: features.feature_row(eng.cfg, "steady", "510300", df, idx, "2026-11-26"))
t("feature_row 尾部260根",
  lambda: features.feature_row(eng.cfg, "steady", "510300", df.tail(260), idx.tail(260), "2026-11-26"))
t("market_state", lambda: features.market_state(eng.cfg, "steady", idx, "2026-11-26"))
t("build_snapshot 无新闻", lambda: eng.build_snapshot("steady", save=False, with_news=False))
t("store.nav_series(260)", lambda: eng.store.nav_series("steady", 260))
t("store.decisions(80)", lambda: eng.store.decisions("steady", 80))
t("store.orders(300)", lambda: eng.store.orders("steady", 300))
