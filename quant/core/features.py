"""特征计算：所有参与决策的数字在这里算好，LLM 只读不算。

**数据不足时 ``ok=False``**：均线窗口没凑齐的标的不会被"半条均线"算出来的
信号带进决策；调用方（规则层 / 回测 / 界面）必须看 ``ok``。
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from . import indicators as ta
from ..util import today_cn
from .pool import meta

# 判定 ok 所需的最短历史：MA120 与 ret60 都要满窗口
MIN_BARS = 121


def _upto(df: pd.DataFrame, as_of: date | str | None) -> pd.DataFrame:
    if as_of is None or df.empty:
        return df
    ts = pd.Timestamp(as_of)
    return df[df.index <= ts]


def feature_row(cfg: dict, profile: str, code: str, df: pd.DataFrame,
                idx_df: pd.DataFrame, as_of: date | str | None = None) -> dict:
    d = _upto(df, as_of)
    i = _upto(idx_df, as_of)
    st = cfg["profiles"][profile].get("strategy", {})
    m = meta(code)
    out: dict = {
        "code": code, "name": m["name"], "asset": m.get("asset", "equity"),
        "cat": m.get("cat", ""), "role": m.get("role", ""),
        "last": 0.0, "ret5": 0.0, "ret20": 0.0, "ret60": 0.0, "vol20": 0.0,
        "ma20": 0.0, "ma60": 0.0, "ma120": 0.0,
        "above_ma20": False, "above_ma60": False, "above_ma120": False,
        "rel_strength": 0.0, "dd_from_peak": 0.0, "pct_chg": 0.0,
        "amount20": 0.0, "vol_ratio": 0.0, "score": 0.0, "ok": False,
        "warmup": "",
    }
    if d.empty or len(d) < 25:
        out["warmup"] = f"历史不足（{0 if d.empty else len(d)} 根 < 25）"
        return out
    close = d["close"].astype(float)
    last = float(close.iloc[-1])
    ma20 = ta.last_valid(ta.sma(close, 20))
    ma60 = ta.last_valid(ta.sma(close, 60))
    ma120 = ta.last_valid(ta.sma(close, 120))
    ret5 = ta.last_valid(ta.ret(close, 5))
    ret20 = ta.last_valid(ta.ret(close, 20))
    ret60 = ta.last_valid(ta.ret(close, 60))
    vol20 = ta.last_valid(ta.ann_vol(close, 20))
    idx_close = i["close"].astype(float) if not i.empty else pd.Series(dtype=float)
    idx_ret20 = ta.last_valid(ta.ret(idx_close, 20)) if len(idx_close) > 21 else ta.NAN
    vol_series = d["volume"].astype(float)
    v5 = float(vol_series.tail(5).mean())
    v20 = float(vol_series.tail(20).mean())
    amount20 = float(d["amount"].astype(float).tail(20).mean())
    peak60 = float(close.tail(60).max())
    pct = float(close.iloc[-1] / close.iloc[-2] - 1.0) if len(close) > 1 else 0.0

    # --- 数据是否够算「完整信号」：缺哪个窗口就写清楚，别用 0 顶替
    missing: list[str] = []
    if not ta.is_valid(ma60):
        missing.append("MA60")
    if not ta.is_valid(ma120):
        missing.append("MA120")
    if not ta.is_valid(ret60):
        missing.append("ret60")
    if not ta.is_valid(idx_ret20):
        missing.append("指数ret20")
    if not ta.is_valid(vol20):
        missing.append("vol20")

    out.update({
        "last": round(last, 4),
        "ret5": round(ret5 if ta.is_valid(ret5) else 0.0, 4),
        "ret20": round(ret20 if ta.is_valid(ret20) else 0.0, 4),
        "ret60": round(ret60 if ta.is_valid(ret60) else 0.0, 4),
        "vol20": round(vol20 if ta.is_valid(vol20) else 0.0, 4),
        "ma20": round(ma20 if ta.is_valid(ma20) else 0.0, 4),
        "ma60": round(ma60 if ta.is_valid(ma60) else 0.0, 4),
        "ma120": round(ma120 if ta.is_valid(ma120) else 0.0, 4),
        "above_ma20": bool(ta.is_valid(ma20) and last > ma20),
        "above_ma60": bool(ta.is_valid(ma60) and last > ma60),
        "above_ma120": bool(ta.is_valid(ma120) and last > ma120),
        # 相对强度没有基准就不能算：用 ret20 冒充会让「相对强度>0」这条过滤器失效
        "rel_strength": round((ret20 - idx_ret20)
                              if (ta.is_valid(ret20) and ta.is_valid(idx_ret20)) else 0.0, 4),
        "dd_from_peak": round(last / peak60 - 1.0, 4) if peak60 > 0 else 0.0,
        "pct_chg": round(pct, 4),
        "amount20": round(amount20, 0),
        "vol_ratio": round(v5 / v20, 3) if v20 > 0 else 0.0,
        "ok": not missing,
        "warmup": "、".join(missing),
    })
    out["score"] = aggressive_score(out, st) if out["ok"] else 0.0
    return out


def aggressive_score(row: dict, st: dict) -> float:
    """§6.2 score = 0.5*ret20 + 0.3*ret60 + 0.2*rel_strength"""
    w20 = float(st.get("w_ret20", 0.5))
    w60 = float(st.get("w_ret60", 0.3))
    wr = float(st.get("w_rel", 0.2))
    return round(w20 * row.get("ret20", 0.0) + w60 * row.get("ret60", 0.0)
                 + wr * row.get("rel_strength", 0.0), 4)


def entry_filters(cfg: dict, profile: str, row: dict, cooling: bool = False) -> list[str]:
    """§6.2 入场过滤，返回不满足的原因（空列表=全部通过）。"""
    st = cfg["profiles"][profile].get("strategy", {})
    fails: list[str] = []
    if not row.get("ok"):
        return [f"数据不足（缺 {row['warmup']}）" if row.get("warmup") else "数据不足"]
    if not (row["last"] > row["ma20"] > row["ma60"]):
        fails.append("非多头排列(收盘>MA20>MA60)")
    if row.get("rel_strength", 0) <= 0:
        fails.append("相对强度非正")
    if row.get("vol20", 0) >= float(st.get("max_vol20", 0.40)):
        fails.append(f"20日年化波动≥{float(st.get('max_vol20', 0.4)):.0%}")
    if row.get("vol_ratio", 0) <= 0.8:
        fails.append("5日均量<20日均量0.8倍")
    if row.get("pct_chg", 0) > float(st.get("max_day_gain", 0.05)):
        fails.append("当日涨幅>5%")
    if row.get("amount20", 0) < float(st.get("min_amount", 1e8)):
        fails.append("日均成交额不足1亿")
    if cooling:
        fails.append("处于止损冷却期")
    return fails


def _num(v, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except Exception:  # noqa: BLE001
        return default


def live_row(code: str, hist: pd.DataFrame, quote: dict, idx_hist: pd.DataFrame,
             idx_quote: dict, st: dict, today=None) -> dict | None:
    """「历史日线 + 实时价」拼一行特征，等价于「如果现在收盘」。

    MA 用 (前 n-1 根收盘 + 现价) / n；窗口要求与日线一致（MA60/MA120 必须满窗），
    否则「半条均线」又会回来。量能类指标（量比/成交额）盘中只有半天，
    这里给中性占位并由 ``intraday_fails`` 跳过，不参与判断。
    """
    if hist is None or hist.empty or len(hist) < 25:
        return None
    last = _num(quote.get("last"))
    if last <= 0:
        return None
    close = hist["close"].astype(float)
    day = today or today_cn()
    if close.index[-1].date() == day:      # 缓存里已有今天这根（半根）→ 剔掉，用实时价代替
        close = close.iloc[:-1]
    if len(close) < 60:
        return None

    def _ma(n: int) -> float:
        if len(close) + 1 < n:
            return ta.NAN
        return (float(close.tail(n - 1).sum()) + last) / n

    ma20, ma60, ma120 = _ma(20), _ma(60), _ma(120)
    ret5 = last / float(close.iloc[-5]) - 1.0 if len(close) >= 5 else 0.0
    ret20 = last / float(close.iloc[-21]) - 1.0 if len(close) >= 21 else 0.0
    ret60 = last / float(close.iloc[-60]) - 1.0 if len(close) >= 60 else 0.0
    rets = list(close.pct_change().dropna().tail(19)) + [last / float(close.iloc[-1]) - 1.0]
    vol20 = float(pd.Series(rets).std(ddof=0)) * (252 ** 0.5)

    idx_last = _num(idx_quote.get("last"))
    idx_ret20 = ta.NAN
    if idx_hist is not None and not idx_hist.empty and len(idx_hist) > 21 and idx_last > 0:
        ic = idx_hist["close"].astype(float)
        if ic.index[-1].date() == day:
            ic = ic.iloc[:-1]
        if len(ic) > 21:
            idx_ret20 = idx_last / float(ic.iloc[-21]) - 1.0
    prev = _num(quote.get("prev_close"))
    pct = _num(quote.get("pct")) or (last / prev - 1.0 if prev > 0 else 0.0)

    m = meta(code)
    row = {
        "code": code, "name": m["name"], "asset": m.get("asset", "equity"),
        "cat": m.get("cat", ""), "role": m.get("role", ""),
        "last": round(last, 4),
        "ma20": round(ma20, 4) if ta.is_valid(ma20) else 0.0,
        "ma60": round(ma60, 4) if ta.is_valid(ma60) else 0.0,
        "ma120": round(ma120, 4) if ta.is_valid(ma120) else 0.0,
        "above_ma20": bool(ta.is_valid(ma20) and last > ma20),
        "above_ma60": bool(ta.is_valid(ma60) and last > ma60),
        "above_ma120": bool(ta.is_valid(ma120) and last > ma120),
        "ret5": round(ret5, 4), "ret20": round(ret20, 4), "ret60": round(ret60, 4),
        "rel_strength": round(ret20 - idx_ret20, 4) if ta.is_valid(idx_ret20) else 0.0,
        "vol20": round(vol20, 4), "pct_chg": round(pct, 4),
        "vol_ratio": 1.0,            # 盘中不判断量能：半天成交量算量比必然偏低
        "amount20": 1e9,             # 同上，占位避免被 min_amount 误杀
        "dd_from_peak": round(last / float(close.tail(60).max()) - 1.0, 4),
        "score": 0.0, "ok": ta.is_valid(ma60), "warmup": "" if ta.is_valid(ma60) else "MA60",
        "live": True, "px_time": str(quote.get("ts") or ""),
    }
    row["score"] = aggressive_score(row, st) if row["ok"] else 0.0
    return row


def live_market_state(cfg: dict, profile: str, idx_hist: pd.DataFrame,
                      idx_quote: dict) -> dict:
    """实时版择时：把指数现价当收盘价，复用同一份 ``timing_cap``。"""
    st = cfg["profiles"][profile].get("strategy", {})
    out = {
        "index_code": st.get("index_code", "000300"),
        "close": 0.0, "ma20": 0.0, "ma60": 0.0, "ma120": 0.0,
        "ret20": 0.0, "vol20": 0.0, "pct_chg": 0.0,
        "above_ma60": False, "below_ma120": False, "max_equity": 0.0,
        "timing_label": "实时行情不可用（不新开仓）", "ok": False, "live": True,
    }
    row = live_row(str(st.get("index_code", "000300")), idx_hist, idx_quote,
                   None, {}, st) if idx_hist is not None and not idx_hist.empty else None
    if not row or not row.get("ok"):
        return out
    cap, lbl = timing_cap(row["last"], row["ma60"], row["ma120"], row["ret20"],
                          bool(st.get("use_timing", False)))
    out.update({
        "close": round(row["last"], 2), "ma20": row["ma20"], "ma60": row["ma60"],
        "ma120": row["ma120"], "ret20": row["ret20"], "vol20": row["vol20"],
        "pct_chg": row["pct_chg"], "above_ma60": row["above_ma60"],
        "below_ma120": bool(row["ma120"] and row["last"] < row["ma120"]),
        "max_equity": cap, "timing_label": lbl, "ok": True,
    })
    return out


def timing_cap(close: float, ma60: float, ma120: float, ret20: float,
               use_timing: bool = True) -> tuple[float, str]:
    """择时上限：**实盘与回测共用这一份判定**，避免两边各写一套。

    返回 (权益上限, 标签)：
    - MA60 算不出来 → 0（看不见路就不踩油门）
    - 跌破 MA60 且跌破 MA120 且 20 日动量为负 → 0（空仓区）
    - 跌破 MA60 → 0.30（减仓区）
    - 站上 MA60 → 1.0（满仓区）
    MA120 还没满窗口时用 MA60 作为长期趋势的保守替代。
    """
    if not use_timing:
        return 1.0, "不适用（本池按自身规则）"
    if not ta.is_valid(ma60):
        return 0.0, "指数数据不足（不新开仓）"
    above60 = close > ma60
    below120 = (close < ma120) if ta.is_valid(ma120) else (close < ma60)
    ret = ret20 if ta.is_valid(ret20) else 0.0
    if not above60 and below120 and ret < 0:
        return 0.0, "空仓区"
    if not above60:
        return 0.30, "减仓区"
    return 1.0, "满仓区"


def market_state(cfg: dict, profile: str, idx_df: pd.DataFrame,
                 as_of: date | str | None = None) -> dict:
    st = cfg["profiles"][profile].get("strategy", {})
    d = _upto(idx_df, as_of)
    out = {
        "index_code": st.get("index_code", "000300"),
        "close": 0.0, "ma20": 0.0, "ma60": 0.0, "ma120": 0.0,
        "ret20": 0.0, "vol20": 0.0, "pct_chg": 0.0,
        "above_ma60": False, "below_ma120": False, "max_equity": 1.0,
        "timing_label": "未知", "ok": False,
    }
    close = d["close"].astype(float) if not d.empty else pd.Series(dtype=float)
    ma60 = ta.last_valid(ta.sma(close, 60))
    if not ta.is_valid(ma60):
        # 拿不到 MA60 = 算不出择时。放开满仓等于「看不见路就踩到底」，
        # 正确的默认是不新开仓（卖出/减仓仍可执行）。
        out["max_equity"] = 0.0
        out["timing_label"] = "指数数据不足（不新开仓）"
        return out

    last = float(close.iloc[-1])
    ma20 = ta.last_valid(ta.sma(close, 20))
    ma120 = ta.last_valid(ta.sma(close, 120))
    ret20 = ta.last_valid(ta.ret(close, 20))
    vol20 = ta.last_valid(ta.ann_vol(close, 20))
    pct = float(close.iloc[-1] / close.iloc[-2] - 1.0) if len(close) > 1 else 0.0
    cap, lbl = timing_cap(last, ma60, ma120, ret20, bool(st.get("use_timing", False)))
    out.update({
        "close": round(last, 2),
        "ma20": round(ma20, 2) if ta.is_valid(ma20) else 0.0,
        "ma60": round(ma60, 2),
        "ma120": round(ma120, 2) if ta.is_valid(ma120) else 0.0,
        "ret20": round(ret20 if ta.is_valid(ret20) else 0.0, 4),
        "vol20": round(vol20, 4) if ta.is_valid(vol20) else 0.0,
        "pct_chg": round(pct, 4), "above_ma60": bool(last > ma60),
        "below_ma120": bool(last < ma120) if ta.is_valid(ma120) else bool(last < ma60),
        "max_equity": cap, "timing_label": lbl, "ok": True,
    })
    return out


def regime_label(state: dict) -> str:
    if not state.get("ok"):
        return "unknown"
    if not state["above_ma60"]:
        trend = "down"
        if state.get("below_ma120") and state.get("ret20", 0) < 0:
            trend = "deep_down"
    elif state.get("ret20", 0) > 0.02:
        trend = "up"
    else:
        trend = "range"
    vol = state.get("vol20", 0.2)
    vol_tag = "lowvol" if vol < 0.16 else ("highvol" if vol > 0.30 else "midvol")
    return f"trend_{trend}_{vol_tag}"


def regime_cn(regime: str) -> str:
    table = {
        "trend_up_lowvol": "上行·低波", "trend_up_midvol": "上行·中波", "trend_up_highvol": "上行·高波",
        "trend_range_lowvol": "震荡·低波", "trend_range_midvol": "震荡·中波", "trend_range_highvol": "震荡·高波",
        "trend_down_lowvol": "下行·低波", "trend_down_midvol": "下行·中波", "trend_down_highvol": "下行·高波",
        "trend_deep_down_lowvol": "深跌·低波", "trend_deep_down_midvol": "深跌·中波",
        "trend_deep_down_highvol": "深跌·高波", "unknown": "未知",
    }
    return table.get(regime, regime)
