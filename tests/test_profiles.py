"""第三个策略组合「激进模式」的回归测试。

覆盖：策略族(kind)解析、prompt 解析与占位符、规则层分发、趋势门槛、
小资金下的可执行下单。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quant.config import load_config
from quant.core import pool
from quant.decision import agent, rules
from quant.guard import validator

CFG = load_config()
P = "aggressive"
CODES = ["512480", "515030", "512660", "512880", "159869"]


def row(code: str, last: float = 1.0, above_ma20: bool = True, rel: float = 0.02,
        vol: float = 0.30, score: float = 0.05) -> dict:
    return {
        "code": code, "name": pool.name(code), "asset": "equity",
        "last": last, "ma20": last * 0.95, "ma60": last * 0.90,
        "rel_strength": rel, "vol20": vol, "vol_ratio": 1.0, "pct_chg": 0.01,
        "amount20": 2e8, "score": score, "ok": True,
        "above_ma20": above_ma20, "above_ma60": True,
    }


def snapshot(cap: float = 1.0, above_ma20: bool = True,
             holdings: list[dict] | None = None) -> dict:
    return {
        "as_of": "2026-11-27",
        "profile": P,
        "universe": [row(c, last=1.0, above_ma20=above_ma20) for c in CODES],
        "index": {"code": "000300", "close": 4000.0, "ma60": 3900.0, "ma120": 3800.0,
                  "above_ma60": True, "timing_label": "满仓区", "ok": True},
        "holdings": holdings or [],
        "cooling": {},
        "constraints": {"max_equity": cap, "max_single": 1.0, "max_positions": 1},
        "portfolio": {"nav": 500.0, "cash": 500.0},
        "data_quality": {"issues": [], "degraded": []},
        "prompt_ver": agent.PROMPT_VER[P],
    }


def test_third_profile_exists_with_kind() -> None:
    from quant.config import DEFAULTS

    profs = CFG["profiles"]
    assert "aggressive" in profs, list(profs)
    # 判「出厂默认」而不是用户配置：用户可以在设置页启用它
    assert DEFAULTS["profiles"]["aggressive"]["enabled"] is False, "新组合出厂默认关闭"
    assert abs(float(DEFAULTS["profiles"]["aggressive"]["capital"]) - 500.0) < 1e-9
    for name, d in profs.items():
        assert d.get("kind") in ("steady", "aggressive"), (name, d.get("kind"))


def test_kind_resolution() -> None:
    assert pool.kind(CFG, "steady") == "steady"
    assert pool.kind(CFG, "aggressive_lf") == "aggressive"
    assert pool.kind(CFG, "aggressive") == "aggressive"
    # 没有 kind 字段的老配置也不能误判成 steady
    c = {"profiles": {"x": {"limits": {}, "strategy": {}}}, "account": {"initial_capital": 1}}
    assert pool.kind(c, "x") == "aggressive"
    c2 = {"profiles": {"steady": {}}, "account": {"initial_capital": 1}}
    assert pool.kind(c2, "steady") == "steady"


def test_per_profile_capital() -> None:
    assert abs(pool.capital(CFG, "aggressive") - 500.0) < 1e-9
    # 没写 capital 的组合回落到全局本金
    c = {"profiles": {"x": {}}, "account": {"initial_capital": 12345.0}}
    assert abs(pool.capital(c, "x") - 12345.0) < 1e-9


def test_prompt_resolves_and_renders_for_every_profile() -> None:
    for p in CFG["profiles"]:
        text = agent.prompt_text(p)
        assert text.strip(), p
        assert "{{SNAPSHOT}}" in text, f"{p} 的模板缺少快照占位符"
        rendered = agent.DecisionAgent(CFG).render(snapshot(), p)
        assert "{{" not in rendered, f"{p} 渲染后仍有未替换占位符"


def test_prompt_version_matches_agent_table() -> None:
    from quant.core.snapshot import prompt_version
    for p in CFG["profiles"]:
        assert prompt_version(CFG, p) == agent.PROMPT_VER[p]


def test_rules_dispatch_for_new_profile() -> None:
    import copy

    # 显式给定 top_n/上限：不依赖用户当下 config.json 里的值
    cfg = copy.deepcopy(CFG)
    cfg["profiles"][P]["limits"].update({"max_single": 0.40, "max_positions": 3})
    cfg["profiles"][P]["strategy"]["top_n"] = 3
    dec = rules.decide(cfg, P, snapshot())
    assert dec["source"] == "rules"
    assert dec["model"] == f"rule-engine/{P}", dec["model"]
    assert isinstance(dec["targets"], list)
    # 满仓区 + 全部满足入场 → 按 top_n=3 / max_single=0.4 等分（各≈1/3，权重保留 4 位小数）
    assert len(dec["targets"]) == 3, dec
    assert sum(t["weight"] for t in dec["targets"]) <= 1.0 + 1e-4, dec
    assert all(abs(t["weight"] - 1 / 3) < 1e-3 for t in dec["targets"]), dec


def test_discretion_unlocks_trend_gate_and_cap() -> None:
    """开了 LLM 自主权：允许买 MA20 之下；权益可越过常规上限，但不得越过硬上限。"""
    import copy

    cfg = copy.deepcopy(CFG)
    cfg["profiles"]["aggressive"]["discretion"] = {
        "enabled": True, "allow_below_ma20": True, "equity_override": 0.15}
    # 显式给定上限：validator 读的是 cfg.limits，不能依赖用户当下的 config.json
    cfg["profiles"]["aggressive"]["limits"].update(
        {"max_single": 0.40, "max_positions": 3, "max_equity": 1.0})
    snap = snapshot(cap=0.30, above_ma20=False)

    var = validator.validate(cfg, "aggressive", snap,
                             [{"code": "512480", "weight": 0.20},
                              {"code": "515030", "weight": 0.20}])
    names = {c["name"]: c["passed"] for c in var.checks}
    assert "趋势门槛" not in names, names            # 门槛被跳过
    assert names.get("权益上限") is True, names      # 0.40 <= 0.30+0.15
    assert var.ok, var.reasons

    over = validator.validate(cfg, "aggressive", snap,
                              [{"code": "512480", "weight": 0.23},
                               {"code": "515030", "weight": 0.23}])
    assert not over.ok and any("硬上限" in r for r in over.reasons), over.reasons


def test_trend_gate_still_enforced_without_discretion() -> None:
    """关掉自主权的组合（进攻池）必须继续禁止买 MA20 之下。"""
    import copy

    cfg = copy.deepcopy(CFG)
    cfg["profiles"]["aggressive_lf"]["discretion"] = {"enabled": False}
    snap = snapshot(cap=1.0, above_ma20=False)
    vr = validator.validate(cfg, "aggressive_lf", snap, [{"code": "512480", "weight": 0.25}])
    gate = [c for c in vr.checks if c["name"] == "趋势门槛"]
    assert gate and gate[0]["passed"] is False, vr.checks


def test_small_capital_order_is_executable() -> None:
    """500 元本金 + 单只 100%，必须真的能出一笔买得起的整手单。"""
    snap = {"as_of": "2026-11-27", "universe": [{"code": "512480", "name": "半导体ETF",
                                                 "last": 0.766}]}
    pv = {"nav": 500.0, "cash": 500.0, "positions": []}
    plan = validator.make_orders(CFG, P, snap, pv, [{"code": "512480", "weight": 1.0}],
                                 "2026-11-27")
    assert len(plan["orders"]) == 1, plan
    o = plan["orders"][0]
    assert o["side"] == "buy" and o["shares"] >= 100 and o["shares"] % 100 == 0
    cost = o["shares"] * o["price"] + max(5.0, o["shares"] * o["price"] * 0.00025)
    assert cost <= pv["cash"] + 1e-6, (cost, pv["cash"])
    assert not plan["too_small"] and not plan["dropped"]


def test_apply_profile_selection() -> None:
    """设置页保存时的组合选择逻辑（纯函数，不依赖 Qt）。"""
    import copy

    from quant.config import apply_profile_selection

    base = copy.deepcopy(CFG)
    # 仅启用 aggressive
    enabled = apply_profile_selection(
        base, {"steady": False, "aggressive_lf": False, "aggressive": True},
        {"aggressive": 800})
    assert enabled == ["aggressive"]
    assert base["profiles"]["aggressive"]["enabled"] is True
    assert base["profiles"]["aggressive_lf"]["enabled"] is False
    assert abs(base["profiles"]["aggressive"]["capital"] - 800) < 1e-9

    # 一个都不选 → 拒绝
    bad = copy.deepcopy(CFG)
    try:
        apply_profile_selection(bad, {"steady": False, "aggressive": False})
        raise AssertionError("应该抛 ValueError")
    except ValueError:
        pass

    # 未知组合名被忽略，已知组合仍生效
    cfg3 = copy.deepcopy(CFG)
    got = apply_profile_selection(cfg3, {"aggressive": True, "does_not_exist": True})
    assert got == ["aggressive"], got


def test_undersized_target_rounds_up_to_one_lot() -> None:
    """500 元、目标 20%（100 元）而一手 100.6 元 → 必须买 1 手，不能丢弃。

    真实踩过：决策给 512880 20%，一手 101 元，被判定「买不进一手」→ 永远 0 单。
    """
    snap = {"as_of": "2026-11-27",
            "universe": [{"code": "512880", "name": "证券ETF", "last": 1.006}]}
    pv = {"nav": 500.0, "cash": 500.0, "positions": []}
    plan = validator.make_orders(CFG, P, snap, pv,
                                 [{"code": "512880", "weight": 0.20}], "2026-11-27")
    assert len(plan["orders"]) == 1, plan
    o = plan["orders"][0]
    assert o["side"] == "buy" and o["shares"] == 100, o
    assert not plan["too_small"], plan["too_small"]
    assert "按一手取整" in o["reason"], o["reason"]


def test_one_lot_beyond_single_cap_is_still_rejected() -> None:
    """一手超过单只上限时仍应拒绝（取整不能突破硬约束）。"""
    snap = {"as_of": "2026-11-27",
            "universe": [{"code": "511010", "name": "国债ETF", "last": 141.3}]}
    pv = {"nav": 10000.0, "cash": 10000.0, "positions": []}
    plan = validator.make_orders(CFG, "steady", snap, pv,
                                 [{"code": "511010", "weight": 0.30}], "2026-11-27")
    assert not plan["orders"], plan
    assert plan["too_small"], plan
    assert "买" not in plan["orders"]


def test_only_one_profile_may_be_enabled() -> None:
    """不共用账本时多选必须拒绝；共用一本账时允许，但只能有一个执行组合。"""
    import copy

    from quant.config import apply_profile_selection

    # 不共享账本 → 拒绝
    cfg = copy.deepcopy(CFG)
    cfg["account"]["primary_ledger"] = ""
    try:
        apply_profile_selection(cfg, {"aggressive_lf": True, "aggressive": True})
        raise AssertionError("不共享账本时应拒绝多组合")
    except ValueError as exc:
        assert "共用一本账" in str(exc), exc

    # 共享账本 → 允许两个
    cfg2 = copy.deepcopy(CFG)
    cfg2["account"]["primary_ledger"] = "aggressive_lf"
    got = apply_profile_selection(cfg2, {"aggressive_lf": True, "aggressive": True})
    assert sorted(got) == ["aggressive", "aggressive_lf"], got

    # 单个仍然可以
    got2 = apply_profile_selection(cfg2, {"aggressive_lf": False, "aggressive": True})
    assert got2 == ["aggressive"], got2


def test_executor_picks_exactly_one() -> None:
    """一本账多策略：执行组合只有一个，其余是观察组合。"""
    import copy

    from quant.live.engine import Engine

    class FakeEngine(Engine):
        def __init__(self, cfg):  # 不跑真正的初始化，只测选择逻辑
            self.cfg = cfg

    cfg = copy.deepcopy(CFG)
    cfg["account"]["primary_ledger"] = "aggressive_lf"
    cfg["profiles"]["aggressive"]["enabled"] = True
    cfg["profiles"]["aggressive_lf"]["enabled"] = True
    cfg["profiles"]["steady"]["enabled"] = False

    cfg["account"]["executor"] = "aggressive_lf"
    eng = FakeEngine(cfg)
    assert sorted(eng.profiles()) == ["aggressive", "aggressive_lf"]
    assert eng.executor() == "aggressive_lf"
    assert eng.is_executor("aggressive_lf") is True
    assert eng.is_executor("aggressive") is False

    cfg["account"]["executor"] = "aggressive"
    assert FakeEngine(cfg).executor() == "aggressive"

    # 配了但没启用 → 回落第一个启用的组合（按 config 里的顺序）
    cfg["account"]["executor"] = "steady"
    assert FakeEngine(cfg).executor() == FakeEngine(cfg).profiles()[0]

    # 没配 → 第一个启用的组合
    cfg["account"]["executor"] = ""
    assert FakeEngine(cfg).executor() == FakeEngine(cfg).profiles()[0]


def test_partial_bar_flag() -> None:
    """盘中跑决策时，当日 K 线未收盘必须被标记出来。"""
    from datetime import datetime, timedelta, timezone

    from quant.core.snapshot import is_partial_bar

    tz = timezone(timedelta(hours=8))
    morning = datetime(2026, 11, 27, 10, 30, tzinfo=tz)
    assert is_partial_bar("2026-11-27", morning) is True
    assert is_partial_bar("2026-11-27", morning.replace(hour=15, minute=30)) is False
    assert is_partial_bar("2026-11-26", morning) is False
    # 收盘后 15:05 起算完整
    assert is_partial_bar("2026-11-27", morning.replace(hour=15, minute=4)) is True
    assert is_partial_bar("2026-11-27", morning.replace(hour=15, minute=5)) is False


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"策略组合测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
