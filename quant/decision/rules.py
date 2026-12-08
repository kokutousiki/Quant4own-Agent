"""规则决策基线（无 LLM 时的兜底，也用作回测与影子盘基准）。

严格按文档 §6 实现；权重在 §9.1 硬约束内等分——文档 6.1 的「各配 50%」
与 9.1 的「单只 ≤30%」冲突时，以硬约束为准。
"""
from __future__ import annotations

from ..core import pool
from ..guard import sell_rules


def _row_map(snapshot: dict) -> dict[str, dict]:
    return {r["code"]: r for r in snapshot.get("universe", [])}


def _hold_map(snapshot: dict) -> dict[str, dict]:
    return {h["code"]: h for h in snapshot.get("holdings", [])}


def _weights(codes: list[str], budget: float, max_single: float) -> dict[str, float]:
    if not codes:
        return {}
    w = min(max_single, budget / len(codes))
    return {c: round(w, 4) for c in codes}


def steady(cfg: dict, snapshot: dict, profile: str = "steady") -> dict:
    st = pool.strategy(cfg, profile)
    lim = pool.limits(cfg, profile)
    max_single = float(lim["max_single"])
    max_equity = float(lim["max_equity"])
    min_def = float(lim["min_defensive"])
    rows = [r for r in snapshot.get("universe", []) if r.get("ok")]
    idx = snapshot.get("index", {})
    hedge_code = st.get("hedge_code", "511010")
    equity_rows = [r for r in rows if not r.get("asset") == "defensive"]

    all_negative = all(r.get("ret20", 0) <= 0 for r in equity_rows) if equity_rows else True
    risk_off = (not idx.get("above_ma60", False)) and all_negative

    targets: list[dict] = []
    if risk_off:
        bonds = next((r for r in rows if r["code"] == hedge_code), None)
        gold = next((r for r in rows if r["code"] == "518880"), None)
        pick = bonds if bonds and bonds.get("above_ma60", False) else (gold or bonds)
        if pick:
            targets.append({"code": pick["code"], "weight": round(min(max_single, max_equity), 4)})
        rationale = (f"沪深300 收于 {idx.get('close')} 低于 MA60({idx.get('ma60')}) 且池内 20 日动量全部为负，"
                     f"按避险规则切换到防御资产 {pick['name'] if pick else '现金'}。")
    else:
        ranked = sorted(equity_rows, key=lambda r: r.get("ret20", 0.0), reverse=True)[:2]
        budget = min(max_equity, max_single * len(ranked)) if ranked else 0.0
        w = _weights([r["code"] for r in ranked], budget, max_single) if ranked else {}
        for r in ranked:
            targets.append({"code": r["code"], "weight": w[r["code"]]})
        top = ranked[0] if ranked else None
        if top:
            rationale = (f"20 日涨幅前二：{ranked[0]['name']} {ranked[0]['ret20']:+.1%}"
                         + (f"、{ranked[1]['name']} {ranked[1]['ret20']:+.1%}" if len(ranked) > 1 else "")
                         + f"；在单只 {max_single:.0%} 上限内等权，权益合计 "
                           f"{sum(w.values()):.0%}，防御 {min_def:.0%} 由国债/黄金与现金补足。")
        else:
            rationale = "无可选标的，保持现金。"

    used = sum(t["weight"] for t in targets)
    cash = round(max(0.0, 1.0 - used), 4)
    if cash + used < min_def:
        rationale += f" 防御仓位不足下限 {min_def:.0%}，已全部转为现金。"
    return {
        "as_of": snapshot["as_of"], "targets": targets, "cash": cash,
        "confidence": 0.6 if targets else 0.3,
        "rationale": rationale[:300],
        "key_risks": ["规则基线不看新闻与政策，遇到跳空事件会滞后",
                      "单只上限压缩了原始 50/50 配置，收益弹性低于文档名义值"]
        if not risk_off else ["避险切换本身可能滞后于市场反弹", "国债 ETF 同样存在久期波动"],
        "change_reason": "规则基线每日复核（20 日动量排序 + 避险条件）",
        "source": "rules",
        "model": "rule-engine/steady",
        "prompt_ver": snapshot.get("prompt_ver", "steady_v3"),
    }


def aggressive(cfg: dict, snapshot: dict, profile: str = "aggressive_lf") -> dict:
    st = pool.strategy(cfg, profile)
    lim = pool.limits(cfg, profile)
    max_single = float(lim["max_single"])
    max_pos = int(lim["max_positions"])
    rows = _row_map(snapshot)
    holds = _hold_map(snapshot)
    idx = snapshot.get("index", {})
    cap = float(snapshot.get("constraints", {}).get("max_equity", 1.0))
    top_n = int(st.get("top_n", 3))
    params = sell_rules.strategy_params(st, lim)

    keep: list[str] = []
    sells: list[str] = []
    min_hold = int(lim.get("min_hold_days", 0))
    for code, h in holds.items():
        r = rows.get(code)
        if not r or not r.get("ok", False):
            # 数据不足不是卖出理由：宁可继续持有，也不要拿"算不出来"当信号
            keep.append(code)
            continue
        if min_hold and int(h.get("days_held", 0)) < min_hold:
            # 最短持有期内不允许减仓。规则层必须自己遵守这条硬约束，否则输出
            # 一个「卖出」目标会被校验器判为越界，导致**整个决策**被拒绝，
            # 连其他正常的调仓一起丢掉。
            keep.append(code)
            continue
        # 卖出判定与回测共用 guard/sell_rules，口径不会再漂移
        reasons = sell_rules.sell_reasons(
            above_ma20=bool(r.get("above_ma20", False)),
            peak_dd=float(h.get("peak_dd", 0.0) or 0.0),
            days_held=int(h.get("days_held", 0) or 0),
            pnl_pct=float(h.get("pnl_pct", 0.0) or 0.0),
            rel_strength=float(r.get("rel_strength", 0.0) or 0.0),
            **params)
        if reasons:
            sells.append(f"{h.get('name', code)}({'、'.join(reasons)})")
        else:
            keep.append(code)

    cooling = snapshot.get("cooling", {}) or {}
    cands = []
    for code, r in rows.items():
        if code in holds or not r.get("ok"):
            continue
        if cooling.get(code) and cooling[code] >= snapshot["as_of"]:
            continue
        if not (r["last"] > r["ma20"] > r["ma60"]):
            continue
        if r.get("rel_strength", 0) <= 0:
            continue
        if r.get("vol20", 0) >= float(st.get("max_vol20", 0.40)):
            continue
        if r.get("vol_ratio", 0) <= 0.8:
            continue
        if r.get("pct_chg", 0) > float(st.get("max_day_gain", 0.05)):
            continue
        if r.get("amount20", 0) < float(st.get("min_amount", 1e8)):
            continue
        cands.append(r)
    cands.sort(key=lambda r: r.get("score", 0.0), reverse=True)
    slots = max(0, min(max_pos, top_n) - len(keep))
    picks = [r["code"] for r in cands[:slots]]
    selected = keep[:max_pos] + picks
    selected = selected[:max_pos]
    budget = min(cap, max_single * len(selected)) if selected else 0.0
    w = _weights(selected, budget, max_single)
    targets = [{"code": c, "weight": w[c]} for c in selected]
    cash = round(max(0.0, 1.0 - sum(w.values())), 4)

    parts = []
    if picks:
        names = "、".join(f"{rows[c]['name']}(score {rows[c]['score']:+.3f})" for c in picks)
        parts.append(f"新入选 {names}")
    if sells:
        parts.append("卖出 " + "、".join(sells))
    if not selected:
        parts.append("无标的满足入场条件")
    parts.append(f"市场 {idx.get('timing_label', '')}（沪深300 {idx.get('close')}，MA60 {idx.get('ma60')}），"
                 f"权益上限 {cap:.0%}，目标仓位 {sum(w.values()):.0%}")
    return {
        "as_of": snapshot["as_of"], "targets": targets, "cash": cash,
        "confidence": 0.55 if targets else 0.35,
        "rationale": "；".join(parts)[:300],
        "key_risks": ["趋势跟随在震荡市会反复止损", "行业主题 ETF 同涨同跌，分散度有限"]
        if targets else ["空仓机会成本：若市场直接反弹将跑输"],
        "change_reason": "规则基线每日复核（入场过滤 + 打分 + 卖出规则 + 择时上限）",
        "source": "rules",
        "model": f"rule-engine/{profile}",
        "prompt_ver": snapshot.get("prompt_ver", "aggressive_v4"),
    }


def decide(cfg: dict, profile: str, snapshot: dict) -> dict:
    if pool.kind(cfg, profile) == "steady":
        return steady(cfg, snapshot, profile)
    return aggressive(cfg, snapshot, profile)
