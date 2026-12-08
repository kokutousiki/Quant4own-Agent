"""标的池与元数据。"""
from __future__ import annotations

from ..config import INDEX_CODE, INDEX_NAME, UNIVERSE_META

PROFILES = ("steady", "aggressive_lf")


def meta(code: str) -> dict:
    m = UNIVERSE_META.get(code)
    if m:
        return m
    if code == INDEX_CODE:
        return {"name": INDEX_NAME, "asset": "index", "cat": "指数", "role": "基准", "defensive": False}
    return {"name": code, "asset": "equity", "cat": "其他", "role": "", "defensive": False}


def name(code: str) -> str:
    return meta(code)["name"]


def is_defensive(code: str) -> bool:
    return bool(meta(code).get("defensive"))


def limit_pct(code: str) -> float:
    """该标的单日涨跌幅限制（ETF 默认 10%，科创板/创业板相关 20%）。

    用来区分「正常交易」与「折算/除权」：越过涨跌停的单日跳空一定是公司行为。
    """
    return float(meta(code).get("limit_pct", 0.10))


def universe(cfg: dict, profile: str) -> list[str]:
    return list(cfg["profiles"][profile]["universe"])


def profile_codes(cfg: dict) -> dict[str, list[str]]:
    return {p: universe(cfg, p) for p in cfg["profiles"]}


def all_codes(cfg: dict) -> list[str]:
    out: list[str] = []
    for p in cfg["profiles"]:
        for c in cfg["profiles"][p]["universe"]:
            if c not in out:
                out.append(c)
    return out


def label(cfg: dict, profile: str) -> str:
    return cfg["profiles"][profile].get("label", profile)


def limits(cfg: dict, profile: str) -> dict:
    return cfg["profiles"][profile]["limits"]


def strategy(cfg: dict, profile: str) -> dict:
    return cfg["profiles"][profile].get("strategy", {})


def kind(cfg: dict, profile: str) -> str:
    """策略族：steady（动量 top2 + 避险切换）或 aggressive（趋势跟随）。

    判断一律走这里，不要按 profile 名字写死——新增组合（如「激进模式」）
    才不会悄悄绕过趋势门槛等硬约束。
    """
    p = cfg.get("profiles", {}).get(profile) or {}
    k = p.get("kind")
    if k in ("steady", "aggressive"):
        return k
    return "steady" if profile == "steady" else "aggressive"


def capital(cfg: dict, profile: str) -> float:
    """该组合的初始本金：优先 profile.capital，否则回落到全局账户本金。"""
    p = cfg.get("profiles", {}).get(profile) or {}
    return float(p.get("capital") or cfg.get("account", {}).get("initial_capital", 50000.0))


def discretion(cfg: dict, profile: str) -> dict:
    """LLM 自主权配置；未启用时返回空 dict（= 全部按规则层硬约束执行）。"""
    d = (cfg.get("profiles", {}).get(profile) or {}).get("discretion") or {}
    return d if d.get("enabled") else {}


def index_code(cfg: dict, profile: str) -> str:
    return strategy(cfg, profile).get("index_code", INDEX_CODE)
