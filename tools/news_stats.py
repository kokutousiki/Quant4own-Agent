"""新闻事件研究的统计工具（纯函数，无 IO，可单测）。

为什么需要这些：
- **重叠窗口**：同一主题连续 5 天都发新闻，5 日超额收益高度重叠，
  朴素 t 检验会把有效样本数算大、把标准误算小 → 必须用 Newey-West 或 block bootstrap。
- **同日聚簇**：同一天 8 个主题一起涨/跌（大盘因子），个体观测并不独立
  → 需要用「按日期聚簇」的 bootstrap。
- **多重检验**：36 个假设里挑最小的 p 一定会「显著」→ BH 控制 FDR，
  BY 在任意相关性下也成立，Holm 控制 FWER。
- **非重叠子样本**：只保留彼此间隔 ≥ 持有期的观测，是最保守的稳健性检查。
"""
from __future__ import annotations

import math

import numpy as np


# ---------------------------------------------------------------- 多重检验
def _sorted_with_order(pvals):
    p = np.asarray(pvals, dtype=float)
    order = np.argsort(p)
    return p, order


def bh_fdr(pvals) -> np.ndarray:
    """Benjamini-Hochberg。返回与输入同序的 q 值。"""
    p, order = _sorted_with_order(pvals)
    m = len(p)
    if m == 0:
        return np.array([])
    ranked = p[order]
    q = ranked * m / np.arange(1, m + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]
    q = np.clip(q, 0, 1)
    out = np.empty(m)
    out[order] = q
    return out


def by_fdr(pvals) -> np.ndarray:
    """Benjamini-Yekutieli：对任意相关结构成立（更保守）。"""
    p, order = _sorted_with_order(pvals)
    m = len(p)
    if m == 0:
        return np.array([])
    c = float(np.sum(1.0 / np.arange(1, m + 1)))
    ranked = p[order]
    q = ranked * m * c / np.arange(1, m + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]
    q = np.clip(q, 0, 1)
    out = np.empty(m)
    out[order] = q
    return out


def holm(pvals) -> np.ndarray:
    """Holm-Bonferroni：控制族错误率 FWER。"""
    p, order = _sorted_with_order(pvals)
    m = len(p)
    if m == 0:
        return np.array([])
    ranked = p[order]
    adj = ranked * (m - np.arange(m))
    adj = np.maximum.accumulate(adj)
    adj = np.clip(adj, 0, 1)
    out = np.empty(m)
    out[order] = adj
    return out


# ---------------------------------------------------------------- 标准误
def nw_se(x, lag: int = 0) -> float:
    """Newey-West 标准误（均值的），lag 一般取 持有期-1。

    统一用 (n-1) 分母：lag=0 时与普通 t 检验的 SE 完全一致，
    便于横向对照；滞后项同样用 (n-1) 保持口径统一。
    """
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 3:
        return float("nan")
    e = x - x.mean()
    denom = n - 1
    s = float(e @ e) / denom
    for l in range(1, min(lag, n - 1) + 1):
        w = 1.0 - l / (lag + 1.0)
        cov = float(e[l:] @ e[:-l]) / denom
        s += 2.0 * w * cov
    var = max(s, 0.0) / n
    return math.sqrt(var)


def t_pvalue(t: float, df: int) -> float:
    if df < 1 or not math.isfinite(t):
        return 1.0
    try:
        from scipy import stats
        return float(2 * stats.t.sf(abs(t), df))
    except Exception:  # noqa: BLE001
        return float(2 * (1 - 0.5 * (1 + math.erf(abs(t) / math.sqrt(2)))))


def t_stat(x) -> tuple[float, float, float]:
    """(均值, 普通 t, 双侧 p)"""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 3:
        return (float(x.mean()) if n else 0.0, 0.0, 1.0)
    sd = float(x.std(ddof=1))
    if sd <= 0:
        return (float(x.mean()), 0.0, 1.0)
    t = float(x.mean()) / (sd / math.sqrt(n))
    return (float(x.mean()), t, t_pvalue(t, n - 1))


def t_stat_nw(x, lag: int) -> tuple[float, float, float]:
    """(均值, Newey-West t, 双侧 p)"""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 3:
        return (float(x.mean()) if n else 0.0, 0.0, 1.0)
    se = nw_se(x, lag)
    if not math.isfinite(se) or se <= 0:
        return (float(x.mean()), 0.0, 1.0)
    t = float(x.mean()) / se
    return (float(x.mean()), t, t_pvalue(t, n - 1))


# ---------------------------------------------------------------- bootstrap
def block_bootstrap_mean(x, block: int = 5, n_boot: int = 2000, seed: int = 7):
    """循环块 bootstrap 的均值分布。返回 (mean, lo95, hi95, p_two_sided)。"""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 5:
        return (float(x.mean()) if n else 0.0, float("nan"), float("nan"), 1.0)
    block = max(1, min(int(block), n))
    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(n / block))
    starts = rng.integers(0, n, size=(n_boot, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]) % n
    idx = idx.reshape(n_boot, -1)[:, :n]
    means = x[idx].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    # 双侧 bootstrap p：均值分布中越过 0 的比例
    p = 2 * min(float((means <= 0).mean()), float((means >= 0).mean()))
    return (float(x.mean()), float(lo), float(hi), min(1.0, p))


def cluster_bootstrap_mean(values, groups, n_boot: int = 2000, seed: int = 11):
    """按日期聚簇重采样（同日多主题不独立）。返回 (mean, p_two_sided)。"""
    v = np.asarray(values, dtype=float)
    g = np.asarray(groups)
    n = len(v)
    if n < 5:
        return (float(v.mean()) if n else 0.0, 1.0)
    uniq = np.unique(g)
    if len(uniq) < 3:
        return (float(v.mean()), 1.0)
    buckets = [v[g == u] for u in uniq]
    rng = np.random.default_rng(seed)
    means = np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.integers(0, len(buckets), size=len(buckets))
        sample = np.concatenate([buckets[i] for i in pick])
        means[b] = sample.mean()
    p = 2 * min(float((means <= 0).mean()), float((means >= 0).mean()))
    return (float(v.mean()), min(1.0, p))


# ---------------------------------------------------------------- 抽样
def non_overlapping(idx: np.ndarray, horizon: int) -> list[int]:
    """按「交易日序号」做贪心非重叠抽样：彼此间隔 >= horizon。"""
    keep: list[int] = []
    last = -10 ** 9
    for i in sorted(range(len(idx)), key=lambda k: idx[k]):
        if idx[i] - last >= horizon:
            keep.append(i)
            last = idx[i]
    return keep


def split_by_date(dates, frac: float = 0.6):
    """按日期把样本切成样本内/样本外，返回布尔掩码。"""
    d = np.asarray([str(x) for x in dates])
    order = np.argsort(np.unique(d))
    uniq = np.unique(d)[order]
    if len(uniq) < 5:
        mask = np.zeros(len(d), dtype=bool)
        return ~mask, mask
    cut = uniq[int(len(uniq) * frac)]
    in_sample = d < cut
    return in_sample, ~in_sample


def net_of_cost(gross_mean: float, capital: float, commission_rate: float = 0.00025,
                min_commission: float = 5.0, slippage_bp: float = 5.0) -> float:
    """一轮「买+卖」后的净收益（全额仓位口径）。"""
    if capital <= 0:
        return gross_mean
    fee = 2 * max(min_commission, capital * commission_rate)
    slip = capital * 2 * slippage_bp / 10000.0
    return gross_mean - (fee + slip) / capital
