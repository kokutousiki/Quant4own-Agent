"""快照构建：特征 + 新闻 + 记忆 + 约束，一次拼装、指纹可重放。"""
from __future__ import annotations

from datetime import date
from typing import Any

from ..config import INDEX_NAME
from ..util import BUS, now_cn, sha256_short, today_cn
from . import features, pool


def portfolio_view(hub, store, profile: str, as_of: date | str | None = None,
                   live_prices: dict[str, float] | None = None) -> dict:
    cash = store.cash(profile)
    pos = store.positions(profile)
    rows: list[dict] = []
    mv = 0.0
    live_hit = 0
    stale: list[str] = []
    for p in pos:
        if live_prices and live_prices.get(p["code"]):
            pass
        elif as_of and not hub.has_bar(p["code"], as_of):
            # as_of 来自指数的最新交易日，个股可能落后一天；用旧价估值必须留痕
            stale.append(p["code"])
        try:
            price = hub.price(p["code"], as_of)
        except Exception as exc:  # noqa: BLE001
            # 不要静默降级：这里一旦回退到 last_price，净值/浮亏/止损就全是旧值
            BUS.warn(f"{profile} {p['code']} 取价失败，暂用上次价格：{exc}")
            price = float(p.get("last_price") or 0.0)
        is_live = False
        if live_prices and live_prices.get(p["code"]):
            price = float(live_prices[p["code"]])
            is_live = True
            live_hit += 1
        value = price * int(p["shares"])
        mv += value
        cost = float(p.get("cost") or 0.0)
        pnl = (price / cost - 1.0) if cost > 0 else 0.0
        peak = float(p.get("peak_price") or price)
        rows.append({
            "profile": profile,
            "code": p["code"],
            "name": p.get("name") or pool.name(p["code"]),
            "shares": int(p["shares"]),
            "cost": round(cost, 4),
            "last": round(price, 4),
            "market_value": round(value, 2),
            "pnl_pct": round(pnl, 4),
            "pnl": round((price - cost) * int(p["shares"]), 2),
            "entry_date": p.get("entry_date"),
            "peak_price": round(peak, 4),
            "peak_dd": round(price / peak - 1.0, 4) if peak > 0 else 0.0,
            "days_held": int(p.get("days_held") or 0),
            "defensive": pool.is_defensive(p["code"]),
            "live": is_live,
        })
    nav = cash + mv
    for r in rows:
        r["weight"] = round(r["market_value"] / nav, 4) if nav > 0 else 0.0
    reset = None
    try:
        # 高水位属于账本（共享账本时两个组合必须看到同一个峰值）
        reset = store.get_meta(f"peak_reset:{store.ledger_of(profile)}")
    except Exception:
        reset = None
    if reset:
        series = [r for r in store.nav_series(profile, 400) if r["as_of"] >= reset]
        peak_nav = max([nav] + [float(r["nav"]) for r in series])
    else:
        latest = store.latest_nav(profile)
        peak_nav = max(float(latest["peak_nav"]) if latest else nav, nav)
    return {
        "nav": round(nav, 2),
        "as_of": str(as_of) if as_of else "",
        "cash": round(cash, 2),
        "market_value": round(mv, 2),
        "cash_ratio": round(cash / nav, 4) if nav > 0 else 1.0,
        "positions": rows,
        "positions_n": len([r for r in rows if r["shares"] > 0]),
        "peak_nav": round(peak_nav, 2),
        "drawdown": round(nav / peak_nav - 1.0, 4) if peak_nav > 0 else 0.0,
        "equity_ratio": round(1.0 - (cash + sum(r["market_value"] for r in rows if r["defensive"])) / nav, 4)
        if nav > 0 else 0.0,
        "live": live_hit > 0,
        "live_n": live_hit,
        "stale": stale,
    }


def build_snapshot(cfg: dict, store, hub, news_hub, profile: str,
                   as_of: date | str | None = None, with_news: bool = True,
                   live_quotes: dict[str, dict] | None = None) -> dict:
    """拼快照。``live_quotes`` 非空时是「实时决策」：用现价当今天的收盘价。

    两种模式共用同一个函数，差别只有「最后一根 bar 用谁」：
    - 收盘模式（live_quotes=None）：只用 ≤ as_of 的已收盘日线，as_of 默认取最新 bar；
    - 实时模式：把现价接在日线末尾重算 MA/收益/波动，as_of = 今天。
    """
    live = bool(live_quotes)
    if live:
        as_of = as_of or today_cn()
    as_of = as_of or hub.latest_date()
    as_str = as_of.isoformat() if isinstance(as_of, date) else str(as_of)[:10]
    idx_df = hub.index_bars(profile)
    idx_code = str(pool.strategy(cfg, profile).get("index_code", "000300"))
    idx_quote = (live_quotes or {}).get(idx_code) or {}
    state = (features.live_market_state(cfg, profile, idx_df, idx_quote) if live
             else features.market_state(cfg, profile, idx_df, as_of))
    regime = features.regime_label(state)
    codes = pool.universe(cfg, profile)
    st = pool.strategy(cfg, profile)
    universe: list[dict] = []
    missing: list[dict] = []
    for code in codes:
        try:
            df = hub.bars(code)
        except Exception as exc:  # noqa: BLE001
            # 静默丢一只标的会让 LLM 看到「池子变小了」而不知情，
            # 校验器又会因为「不在池内」把它的目标整单拒绝，必须在快照里留痕。
            missing.append({"code": code, "name": pool.name(code), "error": str(exc)[:160]})
            if with_news:
                BUS.warn(f"{profile} {code} 行情取不到，本次快照缺少该标的：{exc}")
            continue
        row = None
        if live and (live_quotes or {}).get(code):
            row = features.live_row(code, df, live_quotes[code], idx_df, idx_quote, st)
        if row is None:
            # 实时价缺失 / 历史不够 → 退回日线口径，宁可慢一拍也不编造
            row = features.feature_row(cfg, profile, code, df, idx_df, as_of)
        if with_news and row.get("ok"):
            n = news_hub.for_code(code, row["name"], as_str) if news_hub else None
            row["news"] = {"sentiment": n["sentiment"], "event": n["event"],
                           "source": n["source"]} if n else {"sentiment": 0.0, "event": "", "source": "off"}
            # LLM 主导的组合把标题也给模型看（规则组合用不到，省 token）
            if _llm_led(cfg, profile) and n and n.get("headlines"):
                row["news"]["headlines"] = list(n["headlines"])[:3]
        else:
            row["news"] = {"sentiment": 0.0, "event": "", "source": "off"}
        universe.append(row)

    pv = portfolio_view(hub, store, profile, as_of,
                        live_prices=({c: q["last"] for c, q in live_quotes.items()
                                      if q.get("last")} if live else None))
    holdings = [{
        "code": r["code"], "name": r["name"], "weight": r["weight"],
        "days_held": r["days_held"], "pnl_pct": r["pnl_pct"], "peak_dd": r["peak_dd"],
        "last": r["last"], "shares": r["shares"],
    } for r in pv["positions"]]

    lim = pool.limits(cfg, profile)
    disc = pool.discretion(cfg, profile)
    base_cap = min(lim.get("max_equity", 1.0), state.get("max_equity", 1.0))
    constraints = {
        "max_single": lim.get("max_single", 0.25),
        "max_positions": lim.get("max_positions", 3),
        # max_equity = 常规上限（择时给的）；max_equity_hard = 加上 LLM 自主权后的硬上限
        "max_equity": base_cap,
        "max_equity_hard": min(1.0, base_cap + float(disc.get("equity_override", 0.0) or 0.0)),
        "allow_below_ma20": bool(disc.get("allow_below_ma20", False)),
        "min_defensive": lim.get("min_defensive", 0.0),
        "min_hold_days": lim.get("min_hold_days", 0),
        "cooldown_days": lim.get("cooldown_days", 0),
        "rebalance_band": lim.get("rebalance_band", 0.05),
        "max_weight_sum": 1.0,
    }
    lessons = store.retrieve_lessons(as_str, regime, profile,
                                     int(cfg["llm"].get("max_lessons", 8)))
    lesson_view = [{
        "id": l["id"], "condition": l["condition"], "action": l["action"],
        "win_rate": l["win_rate"], "evidence_n": l["evidence_n"],
        "confidence": l["confidence"], "regime": l["regime"],
    } for l in lessons]

    quality = hub.quality_all(codes)
    snap = {
        "as_of": as_str,
        "profile": profile,
        "mode": "live" if live else "close",
        "regime": regime,
        "prompt_ver": prompt_version(cfg, profile),
        # 实时决策本身就是用盘中价拼出来的，"K 线未收盘"是它的正常状态
        "partial_bar": True if live else is_partial_bar(as_str, now_cn()),
        "index": {"code": state.get("index_code"), "name": INDEX_NAME, **state},
        "universe": universe,
        "holdings": holdings,
        "lessons": lesson_view,
        "injected_lesson_ids": [l["id"] for l in lesson_view],
        "constraints": constraints,
        "portfolio": {
            "nav": pv["nav"], "cash": pv["cash"], "cash_ratio": pv["cash_ratio"],
            "market_value": pv["market_value"], "positions_n": pv["positions_n"],
            "drawdown": pv["drawdown"], "equity_ratio": pv["equity_ratio"],
        },
        "data_quality": {
            "issues": quality[:10],
            "degraded": hub.degraded_codes,
            "missing": missing,
            # 持仓里当天没有 K 线、只能拿旧价估值的标的（净值/止损的可信度依赖它）
            "stale": pv.get("stale", []),
            "live": live,
            "sources": {c: hub.status().get("sources", {}).get(c) for c in codes},
        },
        "generated_at": now_cn().isoformat(),
    }
    return snap


def is_partial_bar(as_of: str, now) -> bool:
    """as_of 是否是「今天且尚未收盘」的那根 K 线。

    新浪/东财的日线在盘中会带上当天未收盘的半根 K 线，此时算出来的
    收盘价、量比、涨跌幅都会随盘中变化，决策不可复现。
    """
    try:
        if str(as_of)[:10] != now.date().isoformat():
            return False
        return (now.hour * 100 + now.minute) < 1505
    except Exception:  # noqa: BLE001
        return False


def _llm_led(cfg: dict, profile: str) -> bool:
    """该组合是否由 LLM 主导（规则只作兜底）。"""
    return bool((cfg.get("profiles", {}).get(profile) or {}).get("llm_led", False))


def prompt_version(cfg: dict, profile: str) -> str:
    # 延迟导入：agent 模块反过来依赖 snapshot，模块级导入会成环
    from ..decision.agent import DEFAULT_PROMPT, PROMPT_VER
    return PROMPT_VER.get(profile) or PROMPT_VER[DEFAULT_PROMPT]


def hash_snapshot(snap: dict) -> str:
    body: dict[str, Any] = {k: v for k, v in snap.items() if k not in ("generated_at",)}
    return sha256_short(body)


def compact_for_prompt(snap: dict) -> dict:
    """控制注入体积：去掉新闻标题等冗长字段，保留决策必需数值。"""
    out = dict(snap)
    out["universe"] = [{
        k: r.get(k) for k in ("code", "name", "asset", "last", "ret5", "ret20", "ret60",
                              "vol20", "above_ma20", "above_ma60", "rel_strength",
                              "dd_from_peak", "pct_chg", "vol_ratio", "score", "news")
    } for r in snap.get("universe", [])]
    return out
