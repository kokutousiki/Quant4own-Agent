"""历史新闻 → 股价：联网抓取 + LLM 研判 + 严格统计检验。

    python tools/news_llm_study.py --days 365                 # 8 只进攻池
    python tools/news_llm_study.py --no-fetch --no-score      # 复用存档只重算
    python tools/news_llm_study.py --provider tavily          # 有 key 时走真搜索 API
    python tools/news_llm_study.py --capital 5000             # 按指定本金算净效应

方法（为什么这样设计）：
1. **日期对齐**：新闻落在非交易日时映射到下一个交易日；按「交易日」去重。
2. **超额收益**：个股收益 − 沪深300 收益，避免牛市里所有新闻都显得有效。
3. **重叠修正**：h 日窗口天然重叠 → Newey-West(lag=h−1) + 循环块 bootstrap(block=h)。
4. **同日聚簇**：同一天多主题共享大盘因子 → 按日期聚簇 bootstrap。
5. **非重叠子样本**：只保留彼此间隔 ≥ h 的观测，最保守的稳健性检查。
6. **样本内外**：按日期 60/40 切分，样本外必须同向才算站得住。
7. **净成本**：扣掉「买+卖」最低佣金与滑点后再看是否还有效。
8. **多重检验**：BH（FDR）、BY（任意相关下成立）、Holm（FWER）三种都报。
9. **可下注判据**（全部满足）：n≥30；BY q<0.10；非重叠子样本同向；
   样本外同向；扣成本后仍同向。

数据源优先级：tavily/serper（需 key，可回溯更长）→ eastmoney 分页（无需 key，
但深度上限约为「条数上限/发文量」，热门主题只能回溯 2~3 个月）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import news_stats as ns  # noqa: E402

from quant import config as cfgmod  # noqa: E402
from quant.core import pool  # noqa: E402
from quant.core.data import DataHub  # noqa: E402
from quant.core.news import score_text  # noqa: E402
from quant.core.search_api import build_search  # noqa: E402
from quant.util import ensure_utf8_stdio  # noqa: E402

ensure_utf8_stdio()
OUT = ROOT / "data" / "news_hist"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0",
      "Referer": "https://so.eastmoney.com/"}


def themes_for(cfg: dict, profile: str) -> dict[str, tuple[str, str]]:
    out = {}
    for code in pool.universe(cfg, profile):
        name = pool.name(code)
        out[code] = (name, name)
    return out


# ---------------------------------------------------------------- 1) fetch
def _em_search(keyword: str, page: int, size: int = 50) -> list[dict]:
    param = {
        "uid": "", "keyword": keyword, "type": ["cmsArticleWebOld"],
        "client": "web", "clientType": "web", "clientVersion": "curr",
        "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "time",
                                       "pageIndex": page, "pageSize": size}},
    }
    url = ("https://search-api-web.eastmoney.com/search/jsonp?cb=x&param="
           + urllib.parse.quote(json.dumps(param, ensure_ascii=False, separators=(",", ":"))))
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode("utf-8", "replace").strip()
    if raw.startswith("x("):
        raw = raw[2:-1]
    return ((json.loads(raw).get("result") or {}).get("cmsArticleWebOld")) or []


def _em_fetch(keyword: str, cutoff: str, max_pages: int) -> list[dict]:
    out: list[dict] = []
    oldest = None
    for page in range(1, max_pages + 1):
        try:
            batch = _em_search(keyword, page)
        except Exception:  # noqa: BLE001
            break
        if not batch:
            break
        for it in batch:
            day = (it.get("date") or "")[:10]
            title = (it.get("title") or "").strip()
            if len(day) == 10 and title:
                out.append({"date": day, "title": title,
                            "media": it.get("mediaName") or "", "url": it.get("url") or ""})
        dates = sorted({(i.get("date") or "")[:10] for i in batch if i.get("date")})
        if dates:
            oldest = dates[0]
        if oldest and oldest <= cutoff:
            break
        time.sleep(0.15)
    return out


def fetch(cfg: dict, profile: str, days: int, provider: str, max_pages: int = 60) -> list[dict]:
    themes = themes_for(cfg, profile)
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    api, why = build_search(cfg, provider)
    print(f"  搜索 API：{why}" if api else f"  搜索 API 不可用（{why}），回退分页")

    items: list[dict] = []
    for code, (name, kw) in themes.items():
        got: list[dict] = []
        if api:
            try:
                got = api.history(kw, cutoff)
            except Exception as exc:  # noqa: BLE001
                print(f"    {name} 搜索 API 失败({exc})，回退分页")
                got = []
        if not got:
            got = _em_fetch(kw, cutoff, max_pages)
        for g in got:
            items.append({"theme": name, "code": code, "date": g["date"], "title": g["title"],
                          "media": g.get("media", ""), "url": g.get("url", ""),
                          "source": g.get("source", "eastmoney")})
        ds = [g["date"] for g in got]
        print(f"  {name:<10} {len(got):>4} 条  最早 {min(ds) if ds else '-'}")

    items.sort(key=lambda x: (x["date"], x["theme"]))
    kept, per_day = [], {}
    for it in items:
        k = (it["theme"], it["date"])
        if per_day.get(k, 0) >= 2:
            continue
        per_day[k] = per_day.get(k, 0) + 1
        kept.append(it)
    print(f"  去重 {len(items)} 条 → 按主题-日截断为 {len(kept)} 条")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "items.json").write_text(json.dumps(kept, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    return kept


# ---------------------------------------------------------------- 2) score
def _llm_json(cfg: dict, prompt: str, model: str, max_tokens: int = 4000) -> dict:
    key = cfgmod.api_key(cfg)
    if not key:
        raise RuntimeError("未配置 API Key")
    llm = cfg.get("llm", {})
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是严格的金融文本标注器。只输出合法 JSON，不要多余文字。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.0, "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    url = (llm.get("base_url") or "https://api.deepseek.com").rstrip("/") + "/chat/completions"
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {key}"}, method="POST")
    with urllib.request.urlopen(req, timeout=float(llm.get("timeout_sec", 120))) as r:
        payload = json.loads(r.read().decode("utf-8", "replace"))
    msg = (payload.get("choices") or [{}])[0].get("message") or {}
    text = ((msg.get("content") or "") or (msg.get("reasoning_content") or "")).strip()
    for fence in ("```json", "```"):
        if text.startswith(fence):
            text = text[len(fence):]
    text = text.rstrip("`").strip()
    start = text.find("{")
    if start < 0:
        raise ValueError(f"LLM 未返回 JSON（长度 {len(text)}）")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError(f"LLM JSON 未闭合（长度 {len(text)}）")


SCORE_PROMPT = """下面是一批 A 股主题新闻标题（JSON 数组，每项有 idx 和 title）。
请逐条研判，输出 {"items":[{"idx":0,"sentiment":0.0,"event":"policy|demand|earnings|flow|tech|risk|other","horizon":3}]}

判定标准：
- sentiment：-1（实质利空）到 +1（实质利多）；单纯的"涨了/跌了"行情描述记 0，
  因为它不含新信息。政策、订单、涨价、技术突破、监管处罚才算事件。
- event：policy(政策/监管)、demand(需求/订单/价格)、earnings(业绩)、flow(资金流/ETF申购)、
  tech(技术/产品)、risk(风险/处罚/减持)、other。
- horizon：该事件预计影响的交易日数，1/3/5。

标题：
%s
"""


def score(cfg: dict, items: list[dict], batch: int = 25) -> list[dict]:
    model = cfg.get("llm", {}).get("model", "deepseek-flash")
    scored: list[dict] = []
    total = (len(items) + batch - 1) // batch
    for b in range(total):
        chunk = items[b * batch:(b + 1) * batch]
        payload = [{"idx": i, "title": it["title"][:120]} for i, it in enumerate(chunk)]
        try:
            res = _llm_json(cfg, SCORE_PROMPT % json.dumps(payload, ensure_ascii=False), model)
            by_idx = {int(x["idx"]): x for x in res.get("items", []) if "idx" in x}
        except Exception:  # noqa: BLE001
            by_idx = {}
        for i, it in enumerate(chunk):
            s = by_idx.get(i)
            if s:
                scored.append({**it, "sentiment": round(float(s.get("sentiment", 0.0)), 3),
                               "event": s.get("event", "other"),
                               "horizon": int(s.get("horizon", 3)), "scorer": "llm"})
            else:
                scored.append({**it, "sentiment": score_text(it["title"]),
                               "event": "other", "horizon": 3, "scorer": "keyword"})
        print(f"    打分 {b + 1}/{total}")
    (OUT / "scored.json").write_text(json.dumps(scored, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    print(f"  完成：{len(scored)} 条，LLM 标注 {sum(1 for s in scored if s['scorer'] == 'llm')} 条")
    return scored


# ---------------------------------------------------------------- 3) study
BINS = [(-1.01, -0.2, "明显利空"), (-0.2, -0.05, "偏空"), (-0.05, 0.05, "中性"),
        (0.05, 0.2, "偏多"), (0.2, 1.01, "明显利多")]


def build_observations(cfg: dict, scored: list[dict], horizons=(1, 3, 5)):
    """把新闻映射到交易日并计算超额收益，返回 (df, meta)。"""
    import pandas as pd

    hub = DataHub(cfg)
    idx = hub.bars("000300")
    cal = idx.index

    def to_trade_day(day: str):
        ts = pd.Timestamp(day)
        i = int(cal.searchsorted(ts, side="left"))
        return cal[i] if i < len(cal) else None

    mapped = []
    for s in scored:
        td = to_trade_day(s["date"])
        if td is None:
            continue
        mapped.append({**s, "tdate": td})
    best: dict[tuple[str, object], dict] = {}
    for s in mapped:
        k = (s["theme"], s["tdate"])
        if k not in best or abs(s["sentiment"]) > abs(best[k]["sentiment"]):
            best[k] = s

    frames = {c: hub.bars(c) for c in {s["code"] for s in best.values()}}

    def excess(code: str, td, n: int):
        df = frames.get(code)
        if df is None:
            return None
        i = int(df.index.searchsorted(td, side="left"))
        if i >= len(df) or i + n >= len(df):
            return None
        j = int(cal.searchsorted(df.index[i], side="left"))
        if j >= len(cal) or j + n >= len(cal):
            return None
        r = float(df["close"].iloc[i + n] / df["close"].iloc[i] - 1)
        b = float(idx["close"].iloc[j + n] / idx["close"].iloc[j] - 1)
        return r - b

    rows = []
    for (_theme, _td), s in best.items():
        row = {"theme": s["theme"], "code": s["code"],
               "date": s["tdate"].date().isoformat(), "news_date": s["date"],
               "sentiment": s["sentiment"], "event": s["event"]}
        ok = False
        for n in horizons:
            v = excess(s["code"], s["tdate"], n)
            row[f"ex{n}"] = v
            ok = ok or (v is not None)
        if ok:
            rows.append(row)
    if not rows:
        return None, {"cal": cal}
    df = pd.DataFrame(rows)
    for n in horizons:
        df[f"dm{n}"] = df[f"ex{n}"] - df.groupby("theme")[f"ex{n}"].transform("mean")
    # 供非重叠抽样使用：该观测在交易日序列里的序号
    pos = {str(d.date()): i for i, d in enumerate(cal)}
    df["tidx"] = df["date"].map(lambda d: pos.get(d, -1))
    return df, {"cal": cal, "n_news": len(scored), "n_mapped": len(mapped),
                "n_dedup": len(best)}


def _evaluate(values, dates, tidx, horizon: int, capital: float, cfg: dict) -> dict:
    import numpy as np

    v = np.asarray(values, dtype=float)
    n = len(v)
    out = {"n": n}
    if n < 5:
        return out
    mean, t, p = ns.t_stat(v)
    _m2, tnw, pnw = ns.t_stat_nw(v, lag=max(0, horizon - 1))
    _m3, lo, hi, pboot = ns.block_bootstrap_mean(v, block=horizon, n_boot=1500)
    _m4, pclu = ns.cluster_bootstrap_mean(v, dates, n_boot=800)
    keep = ns.non_overlapping(np.asarray(tidx), horizon)
    v_no = v[keep] if keep else np.array([])
    no_n = len(v_no)
    no_mean, _t5, no_p = ns.t_stat(v_no) if no_n >= 3 else (float("nan"), 0.0, 1.0)
    is_mask, oos_mask = ns.split_by_date(dates, 0.6)
    is_mean = float(np.mean(v[is_mask])) if is_mask.any() else float("nan")
    oos_mean = float(np.mean(v[oos_mask])) if oos_mask.any() else float("nan")
    _t6, _p6 = 0.0, 1.0
    if oos_mask.sum() >= 5:
        _m7, _t6, oos_p = ns.t_stat(v[oos_mask])
    else:
        oos_p = 1.0
    bcfg = cfg.get("broker", {})
    # 只有做多信号才需要扣「买+卖」成本；负效应只能用于"回避/不买"，没有增量成本
    if mean > 0:
        net = ns.net_of_cost(float(mean), capital,
                             float(bcfg.get("commission_rate", 0.00025)),
                             float(bcfg.get("min_commission", 5.0)),
                             float(bcfg.get("slippage_bp", 5.0)))
        cost_applies = True
    else:
        net = float(mean)
        cost_applies = False
    out.update({"mean": mean, "t": t, "p": p, "t_nw": tnw, "p_nw": pnw,
                "boot_lo": lo, "boot_hi": hi, "p_boot": pboot, "p_cluster": pclu,
                "no_n": no_n, "no_mean": no_mean, "no_p": no_p,
                "is_mean": is_mean, "oos_mean": oos_mean, "oos_p": oos_p,
                "net_mean": net, "cost_applies": cost_applies})
    return out


def study(cfg: dict, scored: list[dict], horizons=(1, 3, 5), capital: float = 500.0) -> dict:
    import numpy as np

    df, meta = build_observations(cfg, scored, horizons)
    if df is None:
        print("\n  没有可对齐的观测")
        return {"n": 0}
    print(f"\n  新闻 {meta['n_news']} 条 → 映射到交易日 {meta['n_mapped']} 条 → "
          f"主题-日去重 {meta['n_dedup']} 条")
    print(f"  对齐观测 {len(df)} 条  区间 {df['date'].min()} ~ {df['date'].max()}  "
          f"标的 {df['code'].nunique()} 个  交易日 {df['date'].nunique()} 天  "
          f"（非交易日的新闻已映射到下一交易日）")

    hyps = []
    for lo_, hi_, label in BINS:
        sub = df[(df["sentiment"] > lo_) & (df["sentiment"] <= hi_)]
        if len(sub) < 5:
            continue
        for h in horizons:
            vals = sub[f"ex{h}"].dropna()
            hyps.append((f"情绪:{label}:{h}日", sub.loc[vals.index], h))
    for ev, sub in df.groupby("event"):
        if len(sub) < 5:
            continue
        for h in horizons:
            vals = sub[f"ex{h}"].dropna()
            hyps.append((f"事件:{ev}:{h}日", sub.loc[vals.index], h))

    tests = []
    for label, sub, h in hyps:
        vals = sub[f"ex{h}"].astype(float).tolist()
        if len(vals) < 5:
            continue
        r = _evaluate(vals, sub["date"].tolist(), sub["tidx"].tolist(), h, capital, cfg)
        r["label"] = label
        r["horizon"] = h
        # 去主题均值版本（控制主题层面漂移）
        dvals = sub[f"dm{h}"].astype(float).tolist()
        if len(dvals) >= 5:
            _m, _t, p_dm = ns.t_stat_nw(dvals, lag=max(0, h - 1))
            r["p_demeaned"] = p_dm
            r["mean_demeaned"] = float(np.mean(dvals))
        tests.append(r)

    pnw = [t["p_nw"] for t in tests]
    q_bh = ns.bh_fdr(pnw)
    q_by = ns.by_fdr(pnw)
    q_holm = ns.holm(pnw)
    for t, qb, qy, qh in zip(tests, q_bh, q_by, q_holm):
        t["q_bh"] = float(qb)
        t["q_by"] = float(qy)
        t["q_holm"] = float(qh)
        # 可下注判据
        t["verdict"] = _verdict(t)

    print("\n  === 稳健性总表（按 Newey-West p 排序）===")
    head = ("%-20s %4s %8s %7s %7s %7s %7s %7s %6s  %s"
            % ("假设", "n", "均值", "t_nw", "p_nw", "q_BH", "q_BY", "非重叠p", "样本外", "判定"))
    print("  " + head)
    for t in sorted(tests, key=lambda x: x["p_nw"]):
        print("  %-20s %4d %+7.3f%% %7.2f %7.3f %7.3f %7.3f %7.3f %+6.2f%%  %s"
              % (t["label"], t["n"], t["mean"] * 100, t["t_nw"], t["p_nw"], t["q_bh"],
                 t["q_by"], t["no_p"],
                 (t["oos_mean"] * 100) if t["oos_mean"] == t["oos_mean"] else 0.0,
                 t["verdict"]))

    bettable = [t for t in tests if t["verdict"] == "可下注"]
    watch = [t for t in tests if t["verdict"] == "观察"]
    print(f"\n  通过全部筛选（可下注）：{len(bettable)} 个")
    for t in bettable:
        print("    %s  n=%d 均值 %+.3f%%  q_BY=%.3f  非重叠 n=%d(%+.3f%%)  样本外 %+.3f%%  "
              "扣成本 %+.3f%%"
              % (t["label"], t["n"], t["mean"] * 100, t["q_by"], t["no_n"],
                 t["no_mean"] * 100, t["oos_mean"] * 100, t["net_mean"] * 100))
    print(f"  仅部分通过（观察）：{len(watch)} 个")
    for t in watch[:6]:
        print("    %s  n=%d 均值 %+.3f%%  q_BY=%.3f  原因：%s"
              % (t["label"], t["n"], t["mean"] * 100, t["q_by"], t.get("why", "")))

    try:
        from scipy import stats as st
        corr = {}
        for h in horizons:
            sub = df[["sentiment", f"ex{h}"]].dropna()
            r, p = st.pearsonr(sub["sentiment"], sub[f"ex{h}"])
            corr[h] = {"r": round(float(r), 3), "p": round(float(p), 4)}
        print("\n  情绪-超额收益 Pearson：", corr)
    except Exception:  # noqa: BLE001
        corr = {}

    result = {"n": len(df), "window": [str(df["date"].min()), str(df["date"].max())],
              "tests": tests, "corr": corr, "capital": capital,
              "n_news": meta["n_news"], "n_mapped": meta["n_mapped"],
              "n_dedup": meta["n_dedup"], "df": df}
    (OUT / "stats.json").write_text(json.dumps(
        {k: v for k, v in result.items() if k != "df"}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    _write_report(result)
    return result


def _verdict(t: dict) -> str:
    """可下注判据：显著性 + 非重叠稳健性 + 样本外 + 成本，缺一不可。"""
    reasons = []
    if t["n"] < 30:
        reasons.append("n<30")
    if t["q_by"] >= 0.10:
        reasons.append(f"q_BY={t['q_by']:.2f}")
    if t["no_n"] < 5:
        reasons.append("非重叠样本过少")
    elif t["no_p"] > 0.10 or t["no_mean"] * t["mean"] < 0:
        reasons.append("非重叠子样本不显著/反向")
    if t["oos_mean"] == t["oos_mean"] and t["oos_mean"] * t["mean"] < 0:
        reasons.append("样本外反向")
    if t.get("cost_applies") and t["net_mean"] <= 0:
        reasons.append("扣成本后为负")
    if not reasons:
        return "可下注"
    t["why"] = "、".join(reasons[:2])
    # 仅差「多重检验/非重叠」这一步的，归为"观察"，不是噪声
    if t["p_nw"] < 0.10 and t["oos_mean"] * t["mean"] >= 0:
        return "观察"
    return "不显著"


def _write_report(result: dict) -> None:
    tests = sorted(result["tests"], key=lambda x: x["p_nw"])
    lines = [
        "# 新闻事件研究报告（自动生成）",
        "",
        f"- 观测数：{result['n']}（新闻 {result['n_news']} 条，映射交易日 {result['n_mapped']}，"
        f"主题-日去重 {result['n_dedup']}）",
        f"- 区间：{result['window'][0]} ~ {result['window'][1]}",
        f"- 成本口径本金：{result['capital']:,.0f} 元",
        "",
        "## 方法",
        "收益为相对沪深300 的超额；h 日窗口用 Newey-West(lag=h−1) 与循环块 bootstrap；",
        "同日多主题按日期聚簇 bootstrap；非重叠子样本（间隔≥h）；按日期 60/40 样本内外；",
        "扣一轮买卖佣金与滑点；BH / BY / Holm 三种多重检验校正。",
        "",
        "## 全部假设",
        "",
        "| 假设 | n | 均值 | t_nw | p_nw | q_BY | boot_p | 非重叠n | 非重叠均值 | 样本内 | 样本外 | 扣成本 | 判定 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for t in tests:
        lines.append("| %s | %d | %+.3f%% | %.2f | %.3f | %.3f | %.3f | %d | %+.3f%% | %+.3f%% | %+.3f%% | %+.3f%% | %s |"
                     % (t["label"], t["n"], t["mean"] * 100, t["t_nw"], t["p_nw"], t["q_by"],
                        t["p_boot"], t["no_n"], t["no_mean"] * 100,
                        t["is_mean"] * 100, t["oos_mean"] * 100, t["net_mean"] * 100,
                        t["verdict"]))
    bet = [t for t in tests if t["verdict"] == "可下注"]
    lines += ["", "## 结论", ""]
    if bet:
        lines.append(f"通过全部筛选（可下注）的假设：**{len(bet)}** 个")
        for t in bet:
            lines.append(f"- {t['label']}：n={t['n']}，均值 {t['mean']*100:+.3f}%，"
                         f"q_BY={t['q_by']:.3f}，样本外 {t['oos_mean']*100:+.3f}%，"
                         f"扣成本 {t['net_mean']*100:+.3f}%")
    else:
        lines.append("**没有任何假设同时通过显著性、稳健性、样本外与成本筛选。**")
        lines.append("这意味着当前数据不足以支持「新闻 → 下注」的可执行结论，")
        lines.append("只能作为风控过滤器（少做错单），不能作为开仓信号。")
    lines += ["", "## 局限",
              "- 观测区间短、单一市场环境；5 日窗口重叠，已用 NW/boot 缓解但无法根除。",
              "- 标注由单一 LLM 完成，存在标签噪声。",
              "- 未控制风格因子（成长/价值轮动）与行业轮动。"]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")


def llm_summarize(cfg: dict, result: dict) -> str:
    if not result.get("n"):
        return "（没有可用观测）"
    bet = [t for t in result["tests"] if t["verdict"] == "可下注"]
    watch = [t for t in result["tests"] if t["verdict"] == "观察"][:5]
    body = {
        "观测数": result["n"], "区间": result["window"], "本金": result["capital"],
        "可下注": [{k: (round(v, 4) if isinstance(v, float) else v)
                 for k, v in t.items() if k in ("label", "n", "mean", "q_by", "oos_mean",
                                                "net_mean", "no_n", "no_mean")} for t in bet],
        "观察": [{k: (round(v, 4) if isinstance(v, float) else v)
               for k, v in t.items() if k in ("label", "n", "mean", "q_by", "why")} for t in watch],
    }
    prompt = ("下面是新闻事件研究的严格筛选结果（已做重叠修正、聚簇、非重叠子样本、"
              "样本内外、净成本、BY 校正）。\n"
              + json.dumps(body, ensure_ascii=False, indent=1)
              + "\n\n严格输出 JSON："
              "{\"结论\":[\"...\"],\"可执行\":[\"...\"],\"不要做\":[\"...\"],\"局限\":[\"...\"]}。"
              "结论 1~2 条（引用 q_BY 与 n）；可执行 0~2 条（只从「可下注」里取，"
              "没有就写“无”）；不要做 1~2 条；局限 1 条。每条不超过 60 字。不要输出思维过程。")
    model = cfg.get("llm", {}).get("model") or "deepseek-flash"
    try:
        res = _llm_json(cfg, prompt, model, max_tokens=1200)
    except Exception as exc:  # noqa: BLE001
        return f"（LLM 归纳失败：{exc}）"
    (OUT / "llm_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    lines = []
    for k in ("结论", "可执行", "不要做", "局限"):
        for item in (res.get(k) or []):
            lines.append(f"【{k}】{item}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="aggressive_lf")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--provider", default="auto", choices=["auto", "tavily", "serper", "eastmoney"])
    ap.add_argument("--max-pages", type=int, default=40)
    ap.add_argument("--capital", type=float, default=500.0)
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--no-score", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()

    cfg = cfgmod.load_config()
    OUT.mkdir(parents=True, exist_ok=True)
    items_path, scored_path = OUT / "items.json", OUT / "scored.json"

    if args.no_fetch and items_path.exists():
        items = json.loads(items_path.read_text(encoding="utf-8"))
        print(f"复用存档：{len(items)} 条")
    else:
        print(f"抓取最近 {args.days} 天（{args.profile}）…")
        items = fetch(cfg, args.profile, args.days, args.provider, args.max_pages)

    if args.no_score and scored_path.exists():
        scored = json.loads(scored_path.read_text(encoding="utf-8"))
        print(f"复用打分：{len(scored)} 条")
    else:
        print("LLM 逐条研判…")
        scored = score(cfg, items)

    result = study(cfg, scored, capital=args.capital)
    if not args.no_llm and result.get("n"):
        print("\n=== LLM 归纳（基于严格筛选结果）===")
        print(llm_summarize(cfg, result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
