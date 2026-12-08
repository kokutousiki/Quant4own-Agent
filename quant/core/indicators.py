"""技术指标（全部用 pandas，数值一律由代码算，LLM 不算数）。

**窗口口径**：所有滚动指标都要求完整窗口（``min_periods=window``）。
早先 ``sma`` 用 ``min_periods=n//2``，MA60 只由 30 个点就能算出来——
上市不足 60 天的标的会得到一条"看起来正常"的均线，趋势门槛形同虚设；
``last_valid`` 又把 NaN 折成 0.0，让"算不出来"变成"算出来恰好是 0%"。
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252
NAN = float("nan")


def sma(s: pd.Series, n: int) -> pd.Series:
    """简单均线：不足 n 个点一律 NaN（不做半窗口近似）。"""
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def ret(s: pd.Series, n: int) -> pd.Series:
    return s / s.shift(n) - 1.0


def daily_ret(s: pd.Series) -> pd.Series:
    return s.pct_change()


def ann_vol(s: pd.Series, n: int = 20) -> pd.Series:
    # 波动率用 1/3 窗口起步：20 日波动只需要 7~20 个收益率，属于"估计"不是"平均值"，
    # 但仍不允许少于 7 个点，避免 3 个点算出来的年化波动冒充 20 日波动。
    return s.pct_change().rolling(n, min_periods=max(7, n // 3)).std(ddof=0) * math.sqrt(TRADING_DAYS)


def drawdown(s: pd.Series) -> pd.Series:
    peak = s.cummax()
    return s / peak - 1.0


def max_drawdown(s: pd.Series) -> float:
    if len(s) < 2:
        return 0.0
    dd = drawdown(s)
    return float(dd.min())


def sharpe(returns: pd.Series, rf: float = 0.0, periods: int = TRADING_DAYS) -> float:
    r = returns.dropna()
    if len(r) < 5:
        return 0.0
    excess = r - rf / periods
    sd = float(excess.std(ddof=0))
    if sd <= 1e-12:
        return 0.0
    return float(excess.mean() / sd * math.sqrt(periods))


def annual_return(nav: pd.Series) -> float:
    nav = nav.dropna()
    if len(nav) < 2 or nav.iloc[0] <= 0:
        return 0.0
    days = max(1, (nav.index[-1] - nav.index[0]).days)
    total = nav.iloc[-1] / nav.iloc[0]
    if total <= 0:
        return -1.0
    return float(total ** (365.0 / days) - 1.0)


def cagr_from_total(total_ret: float, years: float) -> float:
    if years <= 0:
        return 0.0
    return float((1.0 + total_ret) ** (1.0 / years) - 1.0)


def last_valid(s: pd.Series, default: float = NAN) -> float:
    """最后一个有效值；算不出来返回 NaN（默认），由调用方显式决定怎么降级。

    早先默认 0.0：``last_valid(ma60)`` 在窗口不足时返回 0，比较 ``price > 0`` 恒真，
    于是"没有 60 日线"的标的被当成"站上 60 日线"。
    """
    if s is None:
        return default
    s = s.dropna()
    if s.empty:
        return default
    return float(s.iloc[-1])


def is_valid(x) -> bool:
    """有限数才算有效（None / NaN / inf 都算无效）。"""
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def ready(s: pd.Series, n: int) -> bool:
    """序列里是否有足够多的有效点算 n 周期指标。"""
    if s is None:
        return False
    return int(s.notna().sum()) >= int(n)


def safe_div(a: float, b: float, default: float = 0.0) -> float:
    if b is None or abs(b) < 1e-12:
        return default
    return float(a) / float(b)


def zscore(s: pd.Series, n: int = 60) -> float:
    x = s.dropna()
    if len(x) < n:
        return 0.0
    win = x.tail(n)
    sd = float(win.std(ddof=0))
    if sd < 1e-12:
        return 0.0
    return float((win.iloc[-1] - win.mean()) / sd)
