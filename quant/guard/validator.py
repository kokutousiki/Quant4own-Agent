"""硬约束校验器。

LLM 输出必须逐条通过检查；任何越界 → 整单拒绝（不做隐式裁剪），
拒绝后维持当前持仓，并记录原因与告警。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

from ..core import pool

TOL = 1e-6


@dataclass
class ValidationResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    targets: list[dict] = field(default_factory=list)
    cash: float = 0.0

    def add(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed and detail:
            self.reasons.append(detail)


def validate(cfg: dict, profile: str, snapshot: dict, targets: list[dict],
             cash: float | None = None) -> ValidationResult:
    lim = pool.limits(cfg, profile)
    constr = snapshot.get("constraints", {})
    uni = {r["code"]: r for r in snapshot.get("universe", [])}
    holdings = {h["code"]: h for h in snapshot.get("holdings", [])}
    res = ValidationResult(ok=True)

    max_single = float(lim.get("max_single", 0.25))
    max_pos = int(lim.get("max_positions", 3))
    max_equity = float(constr.get("max_equity", lim.get("max_equity", 1.0)))
    min_def = float(lim.get("min_defensive", 0.0))
    min_hold = int(lim.get("min_hold_days", 0))

    # ---- 结构检查
    clean: list[dict] = []
    bad_structure = False
    if not isinstance(targets, list):
        res.add("结构", False, "targets 必须是数组")
        bad_structure = True
        targets = []
    seen = set()
    for t in targets:
        if not isinstance(t, dict) or "code" not in t or "weight" not in t:
            res.add("结构", False, f"targets 元素缺少 code/weight: {t!r}")
            bad_structure = True
            continue
        code = str(t["code"]).split(".")[0].zfill(6)
        try:
            w = float(t["weight"])
        except Exception:
            res.add("结构", False, f"{code} 权重不是数字: {t['weight']!r}")
            bad_structure = True
            continue
        if math.isnan(w) or math.isinf(w):
            res.add("结构", False, f"{code} 权重非法(NaN/Inf)")
            bad_structure = True
            continue
        if w < 0:
            res.add("结构", False, f"{code} 权重为负: {w}")
            bad_structure = True
            continue
        if code in seen:
            res.add("结构", False, f"{code} 重复出现")
            bad_structure = True
            continue
        seen.add(code)
        clean.append({"code": code, "weight": round(w, 6)})
    res.add("结构", not bad_structure,
            "" if not bad_structure else "输出结构不合法，整单拒绝")
    if bad_structure:
        res.ok = False
        return res

    # ---- 单只上限
    over = [t for t in clean if t["weight"] > max_single + TOL]
    res.add("单只上限", not over,
            "" if not over else
            "；".join(f"{t['code']} 权重 {t['weight']:.1%} > 上限 {max_single:.0%}" for t in over))

    # ---- 标的池
    unknown = [t["code"] for t in clean if t["code"] not in uni]
    res.add("标的池", not unknown, "" if not unknown else f"不在池内: {','.join(unknown)}")

    # ---- 权重合计
    wsum = sum(t["weight"] for t in clean)
    res.add("权重合计", wsum <= 1.0 + 1e-4, "" if wsum <= 1.0 + 1e-4 else f"权重合计 {wsum:.4f} > 1")

    # ---- 持仓数
    res.add("持仓数", len(clean) <= max_pos,
            "" if len(clean) <= max_pos else f"持仓 {len(clean)} 只 > 上限 {max_pos}")

    # ---- 权益上限（LLM 自主权可在常规上限之上再加一个绝对比例）
    disc = pool.discretion(cfg, profile)
    cap_override = float(disc.get("equity_override", 0.0) or 0.0)
    max_equity_hard = min(1.0, max_equity + max(0.0, cap_override))
    equity_w = sum(t["weight"] for t in clean if not pool.is_defensive(t["code"]))
    res.add("权益上限", equity_w <= max_equity_hard + 1e-4,
            "" if equity_w <= max_equity_hard + 1e-4 else
            f"权益仓位 {equity_w:.1%} > 硬上限 {max_equity_hard:.0%}"
            f"（常规上限 {max_equity:.0%}，LLM 自主权 +{max(0.0, cap_override):.0%}）")

    # ---- 防御下限（黄金+国债+现金）
    def_w = sum(t["weight"] for t in clean if pool.is_defensive(t["code"]))
    cash_ratio = max(0.0, 1.0 - wsum)
    res.add("防御下限", def_w + cash_ratio >= min_def - 1e-4,
            "" if def_w + cash_ratio >= min_def - 1e-4 else
            f"防御(黄金+国债+现金) {def_w + cash_ratio:.1%} < 下限 {min_def:.0%}")

    # ---- 进攻族：禁止买 MA20 之下（按策略族判断，不按 profile 名字写死）
    # 开了 LLM 自主权的组合可以由模型判断"超跌/事件驱动"，跳过这条
    if pool.kind(cfg, profile) == "aggressive" and not disc.get("allow_below_ma20"):
        bad_buy = []
        for t in clean:
            row = uni.get(t["code"], {})
            cur_w = float(holdings.get(t["code"], {}).get("weight", 0.0))
            if t["weight"] > cur_w + 1e-6 and not row.get("above_ma20", False):
                bad_buy.append(t["code"])
        res.add("趋势门槛", not bad_buy,
                "" if not bad_buy else f"禁止买入 MA20 之下标的: {','.join(bad_buy)}")

    # ---- 最短持有（减仓与清仓都要检查）
    if min_hold > 0:
        tgt = {t["code"]: t["weight"] for t in clean}
        too_early = []
        for code, h in holdings.items():
            cur_w = float(h.get("weight", 0.0))
            new_w = float(tgt.get(code, 0.0))
            if new_w < cur_w - 1e-6 and int(h.get("days_held", 0)) < min_hold:
                too_early.append(f"{code}({h.get('days_held', 0)}日)")
        res.add("最短持有", not too_early,
                "" if not too_early else f"未满 {min_hold} 个交易日禁止减仓: {','.join(too_early)}")

    # ---- 冷却期
    cooling = snapshot.get("cooling", {}) or {}
    in_cool = [t["code"] for t in clean
               if float(holdings.get(t["code"], {}).get("weight", 0.0)) <= 1e-6
               and cooling.get(t["code"]) and str(cooling[t["code"]]) >= snapshot.get("as_of", "")]
    res.add("冷却期", not in_cool,
            "" if not in_cool else f"止损冷却期内禁止买入: {','.join(in_cool)}")

    res.targets = sorted(clean, key=lambda x: -x["weight"])
    res.cash = round(max(0.0, cash_ratio), 6)
    res.ok = all(c["passed"] for c in res.checks)
    return res


def make_orders(cfg: dict, profile: str, snapshot: dict, portfolio: dict,
                targets: list[dict], as_of: str) -> dict:
    """目标权重 → 订单（100 股整手、调仓带、先卖后买）。"""
    lim = pool.limits(cfg, profile)
    bcfg = cfg.get("broker", {})
    lot = int(bcfg.get("lot_size", 100))
    band = float(lim.get("rebalance_band", 0.05))
    nav = float(portfolio.get("nav", 0.0))
    cash = float(portfolio.get("cash", 0.0))
    max_single = float(lim.get("max_single", 0.25))
    prices = {r["code"]: float(r.get("last", 0.0)) for r in snapshot.get("universe", [])}
    cur = {p["code"]: p for p in portfolio.get("positions", [])}
    tgt = {t["code"]: t["weight"] for t in targets}

    plan: list[dict] = []
    too_small: list[dict] = []
    for code in sorted(set(cur) | set(tgt)):
        price = prices.get(code) or float(cur.get(code, {}).get("last") or 0.0)
        if price <= 0:
            continue
        cur_w = float(cur.get(code, {}).get("weight", 0.0))
        new_w = float(tgt.get(code, 0.0))
        delta_w = new_w - cur_w
        # 目标权重 0 = 策略明确要求退出。调仓带只该拦「小幅增减仓」，
        # 不能拿来拦清仓：否则仓位小于调仓带时，策略喊了卖出也永远卖不掉。
        full_exit = new_w <= 1e-9 < cur_w
        if abs(delta_w) < band and not full_exit:
            continue
        delta_value = delta_w * nav
        remaining = float(cur.get(code, {}).get("shares", 0))
        rounded = False
        if full_exit and remaining > 0:
            # 清仓必须卖光。早先是 int(差额 // (价×手)) × 手，而权重只保留 4 位小数：
            # 0.205 × 484.3 = 99.28，99.28 // 33.10 = 2 手 → 持仓 300 股只挂 200 股，
            # 留下一条永远清不掉的零头（2026-12-02 实盘：512170 目标 0%，只卖了 200）。
            shares = int(remaining)
        else:
            shares = int(abs(delta_value) // (price * lot)) * lot
            if shares <= 0:
                if delta_w > 0 and price * lot <= max_single * nav + 1e-6:
                    # 小资金：目标额度不足一手（但一手仍在单只上限内）→ 买 1 手。
                    # 否则 20%×500=100 元 < 一手 101 元，会被判「买不进一手」而丢弃，
                    # 结果是永远 0 单。这属于「取整到可执行」，不是放宽风控。
                    shares = lot
                    rounded = True
                else:
                    if delta_w > 0 and delta_value > 0:
                        too_small.append({"code": code, "need": round(price * lot, 0),
                                          "budget": round(delta_value, 0),
                                          "message": f"{pool.name(code)} 一手 {price * lot:,.0f} 元，"
                                                     f"本次额度仅 {delta_value:,.0f} 元"})
                    continue
        side = "buy" if delta_w > 0 else "sell"
        if side == "sell":
            shares = min(shares, int(cur.get(code, {}).get("shares", 0)))
            if shares <= 0:
                continue
        plan.append({
            "code": code, "name": pool.name(code), "side": side, "shares": int(shares),
            "price": round(price, 4), "target_weight": round(new_w, 4),
            "current_weight": round(cur_w, 4),
            "reason": (f"目标 {new_w:.0%} vs 当前 {cur_w:.0%}，清仓（目标为 0，不受调仓带限制）"
                       if full_exit else
                       f"目标 {new_w:.0%} vs 当前 {cur_w:.0%}，偏差 {delta_w:+.1%} 超过调仓带 {band:.0%}")
                      + ("（额度不足一手，按一手取整）" if rounded else ""),
        })

    plan.sort(key=lambda o: (0 if o["side"] == "sell" else 1, -o["shares"] * o["price"]))
    commission = float(bcfg.get("commission_rate", 0.00025))
    min_comm = float(bcfg.get("min_commission", 5.0))

    # 资金约束：先算卖出回款（扣佣金），再按可用现金逐笔分配买入。
    # 装不下的缩减到整手，一手都买不起就丢弃并记录——绝不把注定资金不足的
    # 订单留给执行环节（那种单在报单时一定失败，还会把整批订单搞脏）。
    cash_after = cash
    for o in plan:
        if o["side"] == "sell":
            gross = o["shares"] * o["price"]
            cash_after += gross - max(min_comm, gross * commission)

    kept: list[dict] = []
    dropped: list[dict] = []
    for o in plan:
        if o["side"] != "buy":
            kept.append(o)
            continue
        shares = int(o["shares"])
        while shares > 0:
            need = shares * o["price"]
            if need + max(min_comm, need * commission) <= cash_after + 1e-6:
                break
            shares -= lot
        if shares <= 0:
            need_v = o["shares"] * o["price"]
            dropped.append({"code": o["code"], "name": o["name"],
                            "need": round(need_v, 0), "cash": round(cash_after, 0),
                            "message": f"{o['name']} 需 {need_v:,.0f} 元，可用现金仅 "
                                       f"{cash_after:,.0f} 元，本单放弃"})
            continue
        o["shares"] = shares
        need = shares * o["price"]
        cash_after -= need + max(min_comm, need * commission)
        kept.append(o)

    kept.sort(key=lambda o: (0 if o["side"] == "sell" else 1, -o["shares"] * o["price"]))
    # 订单已按现金约束调整过，理论缺口恒为 0；保留键位兼容既有调用方
    return {"orders": kept, "cash_shortfall": 0.0, "nav": nav,
            "too_small": too_small, "dropped": dropped}
