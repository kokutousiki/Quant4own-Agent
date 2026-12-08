"""卖出判定：**规则层与回测共用这一份**，避免两边各写一套口径。

第三轮审计发现回测里的「冷却期」是死代码：它按
``reason in ("止损-10%", "峰值回撤", "单标熔断")`` 判定，而回测写的卖出原因
只有「止盈/止损」「调仓减仓」两种，于是 cooldown 从来没被设置过，
止损后第二天就能原价买回——回测因此系统性优于实盘。

所以这里把「什么情况该卖」和「卖出原因字符串」收敛成唯一一份：
- 组合级熔断（-10% 硬止损、-12% 峰值回撤、组合回撤、波动）仍然在 guard.circuit；
- 策略级卖出（跌破 MA20、时间止损、相对强度转负、策略自己的峰值回撤）在这里；
- 两边都用同一组常量，冷却期只对 ``COOLING_REASONS`` 生效。
"""
from __future__ import annotations

MA_BREAK = "跌破MA20"
PEAK_DD = "峰值回撤"
TIME_STOP = "时间止损"
REL_NEG = "相对强度转负"
HARD_STOP = "单标止损"
PORTFOLIO_HALT = "组合熔断"
REBALANCE_TRIM = "调仓减仓"
TAKE_PROFIT = "止盈/止损"          # 回测历史口径，保留兼容

# 触发后进入冷却期的原因（与 guard.circuit 的单标熔断判定对齐）
COOLING_REASONS = frozenset({HARD_STOP, PEAK_DD})
# 全部原因集合，供报表/校验做白名单
ALL_REASONS = frozenset({MA_BREAK, PEAK_DD, TIME_STOP, REL_NEG, HARD_STOP,
                         PORTFOLIO_HALT, REBALANCE_TRIM, TAKE_PROFIT})


def sell_reasons(*, above_ma20: bool = True, peak_dd: float = 0.0, days_held: int = 0,
                 pnl_pct: float = 0.0, rel_strength: float = 0.0,
                 stop_drawdown: float = 0.0, time_stop_days: int = 0,
                 time_stop_loss: float = 0.0, rel_neg_days: int = 0) -> list[str]:
    """按策略参数判定持仓该不该卖；返回原因列表（空=继续持有）。

    输入全是原始数字，调用方（规则层、回测）各自把它自己的持仓视图映射进来，
    这样两边的判断不可能再漂移。
    """
    reasons: list[str] = []
    if stop_drawdown > 0 and peak_dd <= -float(stop_drawdown) + 1e-12:
        reasons.append(PEAK_DD)
    if time_stop_days > 0 and days_held >= int(time_stop_days) and pnl_pct < float(time_stop_loss):
        reasons.append(TIME_STOP)
    if rel_neg_days > 0 and rel_strength < 0 and days_held >= int(rel_neg_days):
        reasons.append(REL_NEG)
    if not above_ma20:
        reasons.append(MA_BREAK)
    return reasons


def needs_cooling(reason: str) -> bool:
    return reason in COOLING_REASONS


def strategy_params(st: dict, lim: dict) -> dict:
    """把策略/风控配置整理成 sell_reasons 的关键字参数（两边同一份映射）。"""
    return {
        "stop_drawdown": float(st.get("stop_drawdown", 0.0) or 0.0),
        "time_stop_days": int(st.get("time_stop_days", 0) or 0),
        "time_stop_loss": float(st.get("time_stop_loss", 0.0) or 0.0),
        "rel_neg_days": int(st.get("rel_neg_days", 0) or 0),
    }
