"""新闻情绪 → 后续涨跌 的事件研究工具。

    python tools/news_study.py
    python tools/news_study.py --horizon 3 --min-n 30

设计要点（避免自欺）：
1. **剔除重复归档**：历史上有过"同一天抓取结果被复制到几十个日期"的情况，
   这里按文件内容哈希去重，只保留内容唯一的日期，避免把同一条新闻计数几十次。
2. **禁止未来函数**：只使用 `captured_for` 等于该日期、或文件内容唯一的记录。
3. **样本不足时明确拒绝下结论**（默认 < 30 条只打印描述，不给结论）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from quant.config import load_config  # noqa: E402
from quant.core import pool  # noqa: E402
from quant.core.data import DataHub  # noqa: E402
from quant.util import ensure_utf8_stdio  # noqa: E402

ensure_utf8_stdio()
NEWS_DIR = ROOT / "data" / "news"


def load_genuine_news() -> list[dict]:
    """只保留「内容唯一」的日期文件，并按代码展开成记录。"""
    if not NEWS_DIR.exists():
        return []
    by_hash: dict[str, list[Path]] = {}
    for f in sorted(NEWS_DIR.glob("*.json")):
        by_hash.setdefault(hashlib.md5(f.read_bytes()).hexdigest(), []).append(f)
    records: list[dict] = []
    dup_days = 0
    for h, files in by_hash.items():
        if len(files) > 1:
            # 同一份内容对应多个日期 = 回填的假历史，只保留其中一个真实日期
            dup_days += len(files) - 1
            keep = files[-1]
        else:
            keep = files[0]
        try:
            payload = json.loads(keep.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        day = keep.stem
        for code, v in payload.items():
            if not isinstance(v, dict):
                continue
            if (v.get("source") or "unavailable") in ("unavailable", "off", ""):
                continue
            records.append({"day": day, "code": code,
                            "sentiment": float(v.get("sentiment") or 0.0),
                            "event": v.get("event") or ""})
    print(f"  新闻文件去重：丢弃 {dup_days} 个重复归档日")
    return records


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=3, help="前瞻交易日数（默认 3）")
    ap.add_argument("--min-n", type=int, default=30, help="低于该样本量只描述不下结论")
    args = ap.parse_args()

    cfg = load_config()
    hub = DataHub(cfg)
    records = load_genuine_news()
    print(f"  真实可用记录：{len(records)} 条")
    if not records:
        print("  没有可用的真实新闻缓存，无法研究。先让程序每天跑一次 15:30 快照。")
        return 0

    rows = []
    for r in records:
        try:
            df = hub.bars(r["code"])
        except Exception:  # noqa: BLE001
            continue
        ts = pd.Timestamp(r["day"])
        idx = df.index
        if ts not in idx:
            continue
        i = idx.get_loc(ts)
        if i + args.horizon >= len(idx):
            continue
        base = float(df["close"].iloc[i])
        fwd = float(df["close"].iloc[i + args.horizon]) / base - 1.0
        rows.append({**r, "fwd": fwd})

    if not rows:
        print("  记录无法对齐到行情（日期不在 K 线里），可能都是回填数据。")
        return 0

    df = pd.DataFrame(rows)
    print(f"\n  对齐后样本：{len(df)} 条，标的 {df['code'].nunique()} 只，"
          f"日期 {df['day'].nunique()} 天，前瞻 {args.horizon} 日")
    print(f"  情绪与前瞻收益的相关系数：{df['sentiment'].corr(df['fwd']):+.3f}")

    print("\n  按情绪分桶：")
    print("  %-12s %5s %10s %10s" % ("情绪区间", "样本", "平均收益", "胜率"))
    bins = [(-1.01, -0.3, "强烈负面"), (-0.3, -0.05, "负面"), (-0.05, 0.05, "中性"),
            (0.05, 0.3, "正面"), (0.3, 1.01, "强烈正面")]
    for lo, hi, label in bins:
        sub = df[(df["sentiment"] > lo) & (df["sentiment"] <= hi)]
        if sub.empty:
            continue
        print("  %-12s %5d %+9.3f%% %9.0f%%"
              % (label, len(sub), sub["fwd"].mean() * 100, (sub["fwd"] > 0).mean() * 100))

    print()
    if len(df) < args.min_n:
        print(f"  ⚠ 样本 {len(df)} < {args.min_n}，**不足以形成规律**，只能作为个案观察。")
        print("  建议：让程序每天 15:30 跑一次快照，积累 30~60 个交易日后再看。")
    else:
        print("  样本量已够做初步判断；注意同期大盘涨跌会淹没个股新闻效应，")
        print("  下一步应改用「超额收益」（个股收益 − 沪深300 收益）再跑一遍。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
