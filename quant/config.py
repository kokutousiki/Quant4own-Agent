"""全局配置与路径。

config.json 缺失字段时由 DEFAULTS 补齐，保证升级不破坏旧配置。
"""
from __future__ import annotations

import copy
import json
import os
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "cache"
AUDIT_DIR = DATA_DIR / "audit"
DB_PATH = DATA_DIR / "quant.db"
LOG_DIR = BASE_DIR / "logs"


class ConfigError(RuntimeError):
    """config.json 损坏/结构非法：宁可启动失败，也不要带着默认值去实盘。"""


DEFAULTS: dict = {
    "version": "1.0.0",
    "mode": "live",
    "account": {"initial_capital": 50000.0, "currency": "CNY",
                # 非空时：所有组合共用这个名字的账本（同一份持仓/现金/净值）。
                # 此时可以有多个组合同时启用，但只有一个「执行组合」能下单，
                # 其余只出决策/建议（account.executor）。
                "primary_ledger": "",
                "executor": ""},
    "profiles": {
        "steady": {
            "label": "稳健池",
            "kind": "steady",
            "universe": ["510300", "510500", "512890", "513100", "518880", "511010"],
            "limits": {
                "max_single": 0.30,
                "max_positions": 6,
                "max_equity": 0.80,
                "min_defensive": 0.20,
                "rebalance_band": 0.05,
            },
            "strategy": {
                "top_n": 2,
                "momentum_window": 20,
                "hedge_code": "511010",
                "index_code": "000300",
                "use_timing": False,
                "ma_fast": 20,
                "ma_slow": 60,
                "ma_long": 120,
            },
        },
        "aggressive_lf": {
            "label": "进攻池",
            "kind": "aggressive",
            "universe": ["512480", "588000", "515030", "515790",
                         "512660", "512880", "512170", "159869"],
            "limits": {
                "max_single": 0.25,
                "max_positions": 3,
                "max_equity": 1.0,
                "min_defensive": 0.0,
                "rebalance_band": 0.08,
                "min_hold_days": 3,
                "cooldown_days": 5,
            },
            "strategy": {
                "top_n": 3,
                "min_amount": 100000000.0,
                "max_vol20": 0.40,
                "max_day_gain": 0.05,
                "stop_drawdown": 0.12,
                "time_stop_days": 25,
                "time_stop_loss": -0.03,
                "rel_neg_days": 3,
                "index_code": "000300",
                "use_timing": True,
                "ma_fast": 20,
                "ma_slow": 60,
                "ma_long": 120,
                "w_ret20": 0.5,
                "w_ret60": 0.3,
                "w_rel": 0.2,
            },
        },
        "aggressive": {
            "label": "激进模式",
            "kind": "aggressive",
            # 短线 + LLM 主导：持有 1~5 个交易日，规则层只做兜底与硬约束。
            # 小资金专用：单只集中（100%）、放弃 3 只分散，换来「一手装得下」。
            # 500 元本金下，若按 3 只 × 10% 配置，每只只有 50 元，
            # 而池内一手价 66~145 元，会 100% 触发「买不进一手」→ 永远 0 单。
            "capital": 500.0,
            "enabled": False,
            "llm_led": True,
            "horizon": "short",
            # LLM 自主权：允许它越过部分「规则层」判断，但资金与熔断类硬约束不动
            "discretion": {
                "enabled": True,
                "allow_below_ma20": True,   # 允许买入 MA20 之下（超跌/事件驱动）
                "equity_override": 0.15,    # 可在择时上限之上再加的绝对比例
            },
            "universe": ["512480", "588000", "515030", "515790",
                         "512660", "512880", "512170", "159869"],
            "limits": {
                "max_single": 0.40,
                "max_positions": 3,
                "max_equity": 1.00,
                "min_defensive": 0.0,
                "rebalance_band": 0.02,
                "min_hold_days": 1,
                "cooldown_days": 2,
            },
            "strategy": {
                "top_n": 3,
                "min_amount": 50000000.0,
                "max_vol20": 0.70,
                "max_day_gain": 0.10,
                "stop_drawdown": 0.05,
                "time_stop_days": 5,
                "time_stop_loss": -0.015,
                "rel_neg_days": 1,
                "index_code": "000300",
                "use_timing": True,
                "ma_fast": 20,
                "ma_slow": 60,
                "ma_long": 120,
                "w_ret20": 0.5,
                "w_ret60": 0.3,
                "w_rel": 0.2,
            },
        },
    },
    "llm": {
        "enabled": True,
        "model": "deepseek-flash",
        "research_model": "deepseek-v4-pro",
        "temperature": 0,
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "api_key": "",
        "daily_budget_cny": 2.0,
        "timeout_sec": 120,
        "max_retries": 2,
        "fallback": "rules",
        "max_lessons": 8,
        "lesson_token_budget": 2000,
        "price_in_cny_per_mtok": 1.0,
        "price_out_cny_per_mtok": 2.0,
        "disable_thinking": True,
    },
    "broker": {
        "adapter": "auto",
        "auto_execute": False,
        "commission_rate": 0.00025,
        "min_commission": 5.0,
        "slippage_bp": 5.0,
        "lot_size": 100,
        "qmt_path": "",
        "qmt_account": "",
        "qmt_account_type": "STOCK",
        "http_base_url": "",
        "http_token": "",
        "http_timeout": 10,
        "auto_sync": False,
    },
    "data": {
        "source": "auto",
        "primary": "sina",
        "backup": "eastmoney",
        "cache_dir": "data/cache",
        "history_days": 2600,
        "timeout_sec": 20,
        "retries": 3,
        "request_interval_sec": 0.35,
        "allow_synthetic": True,
        "quality_max_abs_change": 0.12,
        "repair_splits": True,
        "split_jump_threshold": 0.25,
    },
    "search": {
        "provider": "auto",
        "tavily": {"api_key": "", "api_key_env": "TAVILY_API_KEY",
                   "endpoint": "https://api.tavily.com/search"},
        "serper": {"api_key": "", "api_key_env": "SERPER_API_KEY",
                   "endpoint": "https://google.serper.dev/news"},
        "timeout_sec": 25,
        "max_results": 20,
        "rate_limit_sec": 1.0,
    },
    "decision": {
        # 决策口径：close = 收盘数据决策（默认，T 日收盘 → T+1 执行）
        #           live  = 实时数据决策（交易时段内每 interval 秒用现价重算一次）
        "mode": "close",
        "live_auto_execute": False,      # 实时决策出单后是否立即报单
        "live_max_orders_per_day": 2,    # 实时决策每天最多下几笔
    },
    "intraday": {
        # 实时决策的节拍（mode=live 时生效）：两次决策至少间隔 min_gap_sec
        "enabled": True,
        "interval_sec": 300,
        "max_orders_per_day": 2,
        "min_gap_sec": 1800,
    },
    "risk": {
        "single_stop_loss": -0.10,
        "single_peak_drawdown": -0.12,
        "portfolio_dd_half": -0.12,
        "portfolio_dd_flat": -0.18,
        "halt_days": 5,
        "annual_vol_cap": 0.35,
        "vol_reduce_ratio": 0.5,
        "index_crash_day": -0.05,
    },
    "schedule": {
        "enabled": True,
        "jobs": [
            {"id": "decide_m", "time": "08:10", "label": "决策兜底（开盘前）"},
            {"id": "morning", "time": "08:30", "label": "更新行情"},
            {"id": "orders", "time": "08:40", "label": "生成订单"},
            {"id": "execute", "time": "09:35", "label": "执行订单"},
            {"id": "settle", "time": "15:05", "label": "收盘结算"},
            {"id": "signal", "time": "15:10", "label": "计算信号"},
            {"id": "snapshot", "time": "15:30", "label": "拼装快照"},
            # 收盘后只要当日 K 线到了就决策；18:05 只做修复（缺/被拒/兜底），
            # 08:10 兜底防「昨晚电脑没开」——三级保障，任何一级成功即可出单。
            {"id": "decide_e", "time": "15:35", "label": "收盘后决策"},
            {"id": "decide_repair", "time": "18:05", "label": "决策修复"},
        ],
    },
    "ui": {
        "theme": "dark",
        "chart_days": 120,
        "window": {"width": 1440, "height": 900},
    },
    "mobile": {
        "enabled": True,
        "port": 8765,
        "bind": "0.0.0.0",
        "token": "",
    },
}

# 标的元数据：代码 -> (名称, 类别, 角色/主题, 是否防御)
UNIVERSE_META: dict[str, dict] = {
    "510300": {"name": "沪深300ETF", "asset": "equity", "cat": "权益", "role": "A股核心", "defensive": False},
    "510500": {"name": "中证500ETF", "asset": "equity", "cat": "权益", "role": "中盘弹性", "defensive": False},
    "512890": {"name": "红利低波ETF", "asset": "equity", "cat": "权益", "role": "防御性权益", "defensive": False},
    "513100": {"name": "纳指ETF", "asset": "equity", "cat": "权益", "role": "海外分散(QDII)", "defensive": False},
    "518880": {"name": "黄金ETF", "asset": "defensive", "cat": "防御", "role": "避险", "defensive": True},
    "511010": {"name": "国债ETF", "asset": "defensive", "cat": "防御", "role": "现金替代", "defensive": True},
    "512480": {"name": "半导体ETF", "asset": "equity", "cat": "主题", "role": "芯片国产化", "defensive": False},
    "588000": {"name": "科创50ETF", "asset": "equity", "cat": "主题", "role": "硬科技综合",
               "defensive": False, "limit_pct": 0.20},
    "515030": {"name": "新能源车ETF", "asset": "equity", "cat": "主题", "role": "锂电、整车", "defensive": False},
    "515790": {"name": "光伏ETF", "asset": "equity", "cat": "主题", "role": "新能源", "defensive": False},
    "512660": {"name": "军工ETF", "asset": "equity", "cat": "主题", "role": "国防军工", "defensive": False},
    "512880": {"name": "证券ETF", "asset": "equity", "cat": "主题", "role": "牛市旗手", "defensive": False},
    "512170": {"name": "医疗ETF", "asset": "equity", "cat": "主题", "role": "医药医疗", "defensive": False},
    "159869": {"name": "游戏ETF", "asset": "equity", "cat": "主题", "role": "传媒、AI 应用", "defensive": False},
}

INDEX_CODE = "000300"
INDEX_NAME = "沪深300"


def apply_profile_selection(cfg: dict, selected: dict[str, bool],
                            capital: dict[str, float] | None = None) -> list[str]:
    """把「勾选了哪些组合」写进 cfg，返回启用列表。

    至少保留一个组合；本金写回 profile.capital，只在组合首次建账时生效。
    """
    known = [p for p in cfg.get("profiles", {}) if selected.get(p)]
    if not known:
        raise ValueError("至少要启用一个组合")
    if len(known) > 1 and not str((cfg.get("account") or {}).get("primary_ledger") or "").strip():
        # 不共用账本时，多个组合会各自记一份账，同一笔真钱被重复计算
        raise ValueError("多个组合同时启用必须共用一本账（勾选「共用账本」）；"
                         "否则真实资金会被重复记账")
    for p, d in cfg["profiles"].items():
        d["enabled"] = p in known
        if capital and capital.get(p) and capital[p] > 0:
            d["capital"] = float(capital[p])
    return known


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def ensure_dirs() -> None:
    for d in (DATA_DIR, CACHE_DIR, AUDIT_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_config(path: Path | str | None = None) -> dict:
    p = Path(path) if path else CONFIG_PATH
    raw: dict = {}
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            # 配置文件坏了**不能**静默回落到出厂默认值：默认是 live + 5 万本金 +
            # 空账本，等于拿一个陌生账户去实盘。备份坏文件后直接报错让人修。
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            bad = p.with_name(f"{p.stem}.bad-{stamp}{p.suffix}")
            try:
                p.replace(bad)
            except Exception:  # noqa: BLE001
                bad = p
            raise ConfigError(
                f"配置文件解析失败：{p}\n原因：{exc}\n"
                f"坏文件已备份到：{bad}\n"
                f"修好（或删掉它用默认配置）后再启动。") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"配置文件顶层必须是 JSON 对象：{p}")
    cfg = deep_merge(DEFAULTS, raw)
    ensure_dirs()
    return cfg


def save_config(cfg: dict, path: Path | str | None = None) -> None:
    p = Path(path) if path else CONFIG_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def api_key(cfg: dict) -> str:
    key = (cfg.get("llm", {}).get("api_key") or "").strip()
    if key:
        return key
    env_name = cfg.get("llm", {}).get("api_key_env") or "DEEPSEEK_API_KEY"
    return (os.environ.get(env_name) or "").strip()


def fmt_money(v: float) -> str:
    return f"¥{v:,.2f}"


def fmt_pct(v: float, digits: int = 2) -> str:
    return f"{v * 100:+.{digits}f}%"


def setup_console_utf8() -> None:
    """Windows 控制台默认 GBK，统一成 UTF-8 以免中文乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
