"""生成演示账本（data/demo.db），供截图与本地演示使用，不触碰真实账本。

    python tools/seed_demo.py
    QUANT_DB=data/demo.db python tools/screenshot.py
"""
from __future__ import annotations

import os
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

DEMO = ROOT / "data" / "demo.db"
os.environ["QUANT_DB"] = str(DEMO)

from quant import config as cfgmod
from quant.live.engine import Engine
from quant.util import ensure_utf8_stdio, iso

ensure_utf8_stdio()

live = cfgmod.DB_PATH
if live.exists():
    shutil.copyfile(live, DEMO)
    for suffix in ("-wal", "-shm"):
        src = Path(str(live) + suffix)
        if src.exists():
            shutil.copyfile(src, str(DEMO) + suffix)

eng = Engine()
profile = eng.profiles()[0]
cap = eng.capital_of(profile)
print("demo db:", eng.store.path, "profile:", profile, "capital:", cap)
eng.update_market()
eng.store.reset_profile(profile, cap)
eng.settle(profile)

# 演示用持仓（真实账本不受影响；这里是为了让界面有内容可看）
buys = [("512880", 500), ("512170", 800)]
for code, shares in buys:
    price = eng.hub.price(code)
    r = eng.manual_trade(profile, code, "buy", shares, price)
    print("  demo buy", code, shares, "->", r.get("ok"), r.get("message", "")[:40])
eng.settle(profile)

# 把建仓日期提前 10 个交易日，好让「最短持有 3 日」的校验能通过
entry = iso(eng.hub.trade_dates()[-11])
for pos in eng.store.positions(profile):
    eng.store.upsert_position(profile, pos["code"], pos["name"], pos["shares"], pos["cost"],
                              pos["last_price"], entry, pos["peak_price"], 10)
eng.settle(profile)

# 演示净值曲线（60 个交易日，收敛到当前净值）
pv = eng.portfolio(profile)
dates = eng.hub.trade_dates()[:-1][-60:]
random.seed(11)
series = [float(pv["nav"])]
for _ in range(len(dates)):
    series.append(series[-1] / (1 + random.uniform(-0.008, 0.010)))
series = list(reversed(series))[:-1]
peak = series[0]
for d, nav in zip(dates, series):
    peak = max(peak, nav)
    eng.store.record_nav(iso(d), profile, nav, nav * 0.3, nav * 0.7, nav / peak - 1, peak)

# 演示经验条目
lessons = [
    dict(valid_from="2026-09-12", regime="trend_down_highvol", scope=profile,
         condition="进攻池在沪深300 跌破 MA60 且 ret20<0 时仍满仓",
         action="把权益上限压到 30% 以内，只保留 rel_strength 最高的 1 只",
         evidence_n=9, win_rate=0.22, avg_ret=-0.031, confidence=0.72, status="active"),
    dict(valid_from="2026-10-20", regime="trend_range_midvol", scope="ALL",
         condition="进攻池单日涨幅 >4% 且当日量比 <0.9",
         action="当天不追，等回踩 MA20 再评估（追高胜率低）",
         evidence_n=6, win_rate=0.33, avg_ret=-0.018, confidence=0.58, status="active"),
    dict(valid_from="2026-11-02", regime="ALL", scope="ALL",
         condition="新闻情绪分 >0.6 但 vol20 同时抬升",
         action="情绪只用于解释、不用于加仓；仓位仍以波动与趋势为准",
         evidence_n=3, win_rate=0.5, avg_ret=0.0, confidence=0.35, status="candidate"),
]
if not eng.store.lessons():
    for l in lessons:
        eng.store.add_lesson(l)

d = eng.decide(profile, force=True)
print(profile, "decision", d["ok"], "orders", len(d.get("orders", [])))
pv = eng.portfolio(profile)
print(f"demo: 现金 {pv['cash']:.0f} 市值 {pv['market_value']:.0f} 总资产 {pv['nav']:.0f} "
      f"持仓 {pv['positions_n']}")
print("demo ready ->", DEMO)
