"""统计工具单测：多重检验、重叠修正、bootstrap、非重叠抽样、成本。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import numpy as np  # noqa: E402

import news_stats as ns  # noqa: E402


def test_bh_fdr_reference() -> None:
    q = ns.bh_fdr([0.01, 0.02, 0.03, 0.04])
    assert np.allclose(q, 0.04, atol=1e-9), q
    assert abs(ns.bh_fdr([0.03])[0] - 0.03) < 1e-12
    ps = [0.001, 0.02, 0.5]
    qs = ns.bh_fdr(ps)
    assert all(q >= p - 1e-12 for p, q in zip(ps, qs))


def test_by_is_more_conservative_than_bh() -> None:
    ps = [0.001, 0.01, 0.04, 0.2, 0.9]
    bh, by = ns.bh_fdr(ps), ns.by_fdr(ps)
    assert all(y >= x - 1e-12 for x, y in zip(bh, by)), (bh, by)
    assert by[0] > bh[0]          # 任意相关下更保守


def test_holm_reference() -> None:
    # Holm: p_(i) * (m - i + 1)，且有单调累计 max
    q = ns.holm([0.01, 0.02, 0.03, 0.04])
    assert np.allclose(q, [0.04, 0.06, 0.06, 0.06], atol=1e-9), q


def test_nw_se_reduces_to_plain_for_lag0() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(0.2, 1.0, 300)
    plain = x.std(ddof=1) / np.sqrt(len(x))
    nw0 = ns.nw_se(x, lag=0)
    assert abs(nw0 - plain) < 1e-9, (nw0, plain)


def test_nw_se_wider_under_positive_autocorrelation() -> None:
    rng = np.random.default_rng(1)
    white = rng.normal(0, 1, 2000)
    # 强正相关过程（AR(1) 近似）
    ar = np.zeros(2000)
    for i in range(1, 2000):
        ar[i] = 0.8 * ar[i - 1] + white[i]
    assert ns.nw_se(ar, lag=5) > ns.nw_se(ar, lag=0) * 1.5


def test_t_stat_and_pvalue() -> None:
    mean, t, p = ns.t_stat([0.99 + (i % 2) * 0.02 for i in range(200)])
    assert mean > 0.99 and t > 10 and p < 1e-6
    _m, t0, p0 = ns.t_stat([-0.01, 0.01] * 50)
    assert abs(t0) < 1e-9 and p0 > 0.99


def test_block_bootstrap_directions() -> None:
    pos = [0.01 + (i % 3) * 0.001 for i in range(80)]
    mean, lo, hi, p = ns.block_bootstrap_mean(pos, block=5, n_boot=800, seed=3)
    assert mean > 0 and lo > 0 and p < 0.05, (mean, lo, p)
    sym = [(-0.01 if i % 2 else 0.01) for i in range(80)]
    _m, _lo, _hi, p2 = ns.block_bootstrap_mean(sym, block=5, n_boot=800, seed=3)
    assert p2 > 0.5, p2


def test_cluster_bootstrap() -> None:
    rng = np.random.default_rng(5)
    vals, groups = [], []
    for d in range(40):
        for _ in range(3):
            vals.append(0.01 + rng.normal(0, 0.002))
            groups.append(f"2026-01-{d % 28 + 1:02d}")
    mean, p = ns.cluster_bootstrap_mean(vals, groups, n_boot=400, seed=9)
    assert mean > 0.008 and p < 0.05, (mean, p)


def test_non_overlapping_respects_gap() -> None:
    idx = np.array([0, 1, 2, 3, 10, 11, 12])
    keep = ns.non_overlapping(idx, 3)
    picked = sorted(idx[keep])
    assert picked == [0, 3, 10], picked
    for a, b in zip(picked, picked[1:]):
        assert b - a >= 3


def test_split_by_date_is_ordered_partition() -> None:
    dates = [f"2026-01-{d:02d}" for d in range(1, 21)]
    is_m, oos_m = ns.split_by_date(dates, 0.6)
    assert is_m.sum() + oos_m.sum() == len(dates)
    assert not (is_m & oos_m).any()
    assert is_m.sum() >= 8 and oos_m.sum() >= 4
    assert max(np.array(dates)[is_m]) < min(np.array(dates)[oos_m])


def test_net_of_cost_matches_formula() -> None:
    # 500 元：两边各 5 元佣金 + 双边滑点 5bp
    net = ns.net_of_cost(0.01, 500.0, 0.00025, 5.0, 5.0)
    expect = 0.01 - (2 * 5.0 + 500.0 * 0.001) / 500.0
    assert abs(net - expect) < 1e-12
    # 大资金时成本占比小
    assert ns.net_of_cost(0.01, 100000.0, 0.00025, 5.0, 5.0) > 0.005


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"统计工具测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
