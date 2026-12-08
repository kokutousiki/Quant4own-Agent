"""交易引擎：把数据、快照、决策、校验、执行、结算串成一条可审计的流水线。"""
from __future__ import annotations

import json
import threading
from datetime import date
from typing import Any

from .. import config as cfgmod
from ..broker.base import Broker, Ledger
from ..broker.factory import create_broker
from ..core import features, pool
from ..core.data import DataHub
from ..core.news import NewsHub
from ..core.quote import QuoteHub
from ..core.snapshot import build_snapshot, hash_snapshot, portfolio_view
from ..decision import rules
from ..decision.agent import BudgetExceeded, DecisionAgent, LLMError
from ..guard import validator
from ..guard.circuit import RiskDecision, RiskGuard
from ..memory.store import Store
from ..util import BUS, iso, now_cn, parse_date
from .notify import Notifier


class _null_scope:
    """空上下文：远程通道（QMT/HTTP）报单要联网，不能占着数据库写锁等网络。"""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Engine:
    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = cfg or cfgmod.load_config()
        self.store = Store()
        self.hub = DataHub(self.cfg)
        self.news = NewsHub(cfg=cfg)
        self.agent = DecisionAgent(self.cfg, self.store)
        self.risk = RiskGuard(self.cfg, self.store)
        self.quotes = QuoteHub()
        self.broker: Broker = create_broker(self.cfg, self.store, self.hub)
        self.ledger = Ledger(self.cfg, self.store)
        self.notifier = Notifier(self.cfg, self.store)
        self._lock = threading.RLock()          # 决策/执行序列化
        self._ledger_lock = threading.RLock()   # 账本读改写（估值、结算、折算）
        self._cache: dict[str, tuple[float, Any]] = {}
        self._apply_ledger()
        self._ensure_accounts()
        self._warn_shared_account()

    def _guard(self) -> threading.RLock:
        """账本锁：测试里常直接 Engine.__new__ 构造，缺属性时补一个。"""
        lock = getattr(self, "_ledger_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._ledger_lock = lock
        return lock

    def _batch(self):
        """store 的事务上下文；测试替身（假 store）没有 batch 时退化成空上下文。"""
        fn = getattr(self.store, "batch", None)
        return fn() if callable(fn) else _null_scope()

    def _apply_ledger(self) -> None:
        """按配置把组合映射到账本：primary_ledger 非空时，所有组合共用同一本账。"""
        pl = str((self.cfg.get("account") or {}).get("primary_ledger") or "").strip()
        mapping = {p: pl for p in self.cfg.get("profiles", {})} if pl else {}
        self.store.set_ledger_map(mapping)

    def _warn_shared_account(self) -> None:
        """账本模式提示：共用一本账时可以有多个策略，但只有执行组合能下单。"""
        pl = self._primary_ledger()
        raw = self.profiles()
        if pl:
            if len(raw) > 1:
                BUS.info(f"共用账本「{pl}」：{len(raw)} 个策略看同一份持仓；"
                         f"执行组合={self.executor()}，其余只出决策不下单。", profiles=raw)
            return
        if len(raw) > 1 and self.broker.name != "paper":
            BUS.warn(f"同时启用了 {len(raw)} 个组合（{'、'.join(raw)}），它们各自记账、"
                     f"真实资金会被重复计算；请在「策略组合」里勾选「共用账本」。", profiles=raw)

    # ------------------------------------------------------------ cache
    CACHE_TTL = 2.5

    def _memo(self, key: str, fn):
        """界面刷新的短缓存：同一份数据 2.5 秒内不重复算，切页面不卡。"""
        import time as _t
        hit = self._cache.get(key)
        now = _t.time()
        if hit and now - hit[0] < self.CACHE_TTL:
            return hit[1]
        value = fn()
        self._cache[key] = (now, value)
        return value

    def invalidate(self) -> None:
        self._cache.clear()

    # ------------------------------------------------------------ setup
    def profiles(self) -> list[str]:
        """启用的组合（可能多个：一本账、多策略）。"""
        return [p for p in self.cfg["profiles"]
                if self.cfg["profiles"][p].get("enabled", True)]

    def executor(self) -> str | None:
        """唯一允许下单的组合；其余组合只出决策/建议。

        一本账多策略时，多个组合同时下单会互相打架（同一份持仓抢着卖/买），
        所以执行权只给一个。未配置时取第一个启用的组合。
        """
        ps = self.profiles()
        if not ps:
            return None
        want = str((self.cfg.get("account") or {}).get("executor") or "").strip()
        return want if want in ps else ps[0]

    def is_executor(self, profile: str) -> bool:
        return self.executor() == profile

    def _primary_ledger(self) -> str:
        return str((self.cfg.get("account") or {}).get("primary_ledger") or "").strip()

    def all_profiles(self) -> list[str]:
        return list(self.cfg["profiles"].keys())

    def capital_of(self, profile: str) -> float:
        p = self.cfg["profiles"][profile]
        return float(p.get("capital") or self.cfg["account"].get("initial_capital", 50000.0))

    def _ensure_accounts(self) -> None:
        for p in self.profiles():
            self.store.account(p, self.capital_of(p))

    def reload_config(self, cfg: dict) -> None:
        # 就地更新而不是换对象：Scheduler、各页面、main_window 都持有 self.cfg
        # 的引用，换对象会让它们继续用旧配置（调度时间/enabled、auto_execute、
        # 通道都不生效，界面上却显示"已保存"）。
        if cfg is not self.cfg:
            self.cfg.clear()
            self.cfg.update(cfg)
        self.hub.cfg = self.cfg
        self.hub.dcfg = self.cfg.get("data", {})
        self.agent = DecisionAgent(self.cfg, self.store)
        self.risk = RiskGuard(self.cfg, self.store)
        self.notifier = Notifier(self.cfg, self.store)
        self._apply_ledger()
        self._ensure_accounts()
        self.invalidate()

    def mode(self) -> str:
        return self.cfg.get("mode", "live")

    # ------------------------------------------------------------ dates
    def as_of(self) -> str:
        return self.hub.latest_date().isoformat()

    def is_trading_day(self, d: date | None = None) -> bool:
        return self.hub.is_trade_day(d or now_cn().date())

    # ------------------------------------------------------------ market
    def update_market(self, force: bool = False, progress=None,
                      refresh_today: bool = False) -> dict:
        codes = pool.all_codes(self.cfg)
        res = self.hub.update(codes, force=force, progress=progress,
                              refresh_today=refresh_today)
        self.invalidate()
        if res["failed"]:
            self.notifier.send("ERROR", "行情更新失败",
                               "、".join(f"{f['code']}" for f in res["failed"]))
        return res

    # ------------------------------------------------------------ portfolio
    def portfolio(self, profile: str, as_of: str | None = None, live: bool = False) -> dict:
        as_of = as_of or self.as_of()
        # 实时报价是网络调用，先取（失败就是空），别把网络 I/O 关在账本锁里
        prices = None
        if live:
            codes = [p["code"] for p in self.store.positions(profile)]
            if codes:
                try:
                    got = self.quotes.quotes(codes)
                    prices = {c: d["last"] for c, d in got.items() if d.get("last")}
                except Exception:  # noqa: BLE001
                    prices = None
        # 所有估值都走这里，所以折算/除权也在这里「先落账再估值」：
        # 否则折算日 price/cost 会显示 -50%，被风控当成暴跌直接清仓。
        # 这里会写账本（分红进现金、折算改股数），手机端 HTTP 线程也会调，
        # 所以必须和结算/回填一起串行化。
        with self._guard():
            self._apply_corporate_actions(profile, as_of)
            return portfolio_view(self.hub, self.store, profile, as_of, live_prices=prices)

    def _apply_corporate_actions(self, profile: str, as_of: str) -> list[dict]:
        """折算/除权落账：整段在一个事务里，中途失败不会留下「现金加了、股数没改」。"""
        # 先把行情取进内存：hub.corporate_actions() 在缓存缺失时会联网抓日线，
        # 不能把网络 I/O 放进写事务里（会把别的写操作锁在 30 秒超时上）。
        for pos in self.store.positions(profile):
            try:
                self.hub.corporate_actions(pos["code"])
            except Exception:  # noqa: BLE001
                pass
        with self._guard(), self._batch():
            return self._apply_corporate_actions_body(profile, as_of)

    def _apply_corporate_actions_body(self, profile: str, as_of: str) -> list[dict]:
        """把折算/除权落到账本，保证「折算前后市值连续、盈亏不跳变」。

        - 分拆/缩股：股数 ×ratio、成本 ÷ratio、峰值 ÷ratio（券商那边股数也变了）
        - 现金分红：股数不变、成本 −= 每份分红、现金 += 分红（券商那边股数不变）
        每处事件每个账本只生效一次（落库标记），补算历史日期也不会重复调。
        """
        ledger = self.store.ledger_of(profile)
        done: list[dict] = []
        for pos in self.store.positions(profile):
            code = pos["code"]
            for ev in self.hub.corporate_actions(code):
                self.store.record_action(ledger, code, ev["day"], ev.get("ratio", 1.0),
                                         ev.get("kind", ""), ev.get("per_share", 0.0))
            for row in self.store.pending_actions(ledger, code):
                day = str(row["day"])
                if day > str(as_of):
                    continue
                p = self.store.position(profile, code)
                if not p:
                    break
                entry = str(p.get("entry_date") or "")
                if entry and day <= entry:
                    # 建仓之前发生的折算/分红不影响本次持仓成本
                    self.store.mark_action_applied(ledger, code, day)
                    continue
                kind = str(row.get("kind") or "")
                shares_n = int(p["shares"])
                cost = float(p["cost"])
                peak = float(p.get("peak_price") or 0.0)
                last = float(p.get("last_price") or 0.0)

                if kind == "distribution":
                    per = float(row.get("per_share") or 0.0)
                    if per <= 0:
                        self.store.mark_action_applied(ledger, code, day)
                        continue
                    cash = self.store.cash(profile) + per * shares_n
                    self.store.set_cash(profile, cash)
                    cost = max(0.0, cost - per)
                    peak = max(0.0, peak - per)
                    last = max(0.0, last - per)
                    note = f"每份分红 {per:.4f} 元，现金 +{per * shares_n:,.2f}"
                    new_shares = shares_n
                else:
                    ratio = float(row.get("ratio") or 0.0)
                    if not (0.05 <= ratio <= 20.0):
                        BUS.error(f"{profile} {code} {day} 折算比例异常 {ratio:.4g}，"
                                  f"未自动调整，请人工核对")
                        self.store.mark_action_applied(ledger, code, day)
                        continue
                    new_shares = int(round(shares_n * ratio))
                    cost = cost / ratio
                    peak = peak / ratio
                    last = last / ratio
                    note = f"股数 ×{ratio:g}、成本 ÷{ratio:g}"
                self.store.upsert_position(
                    profile, code, p.get("name") or pool.name(code),
                    max(0, new_shares), round(cost, 6), round(last, 4),
                    p.get("entry_date") or day, round(peak, 4),
                    int(p.get("days_held") or 0))
                self.store.mark_action_applied(ledger, code, day)
                done.append({"code": code, "day": day, "kind": kind,
                             "ratio": round(float(row.get("ratio") or 1.0), 6),
                             "per_share": round(float(row.get("per_share") or 0.0), 6),
                             "shares": new_shares, "cost": round(cost, 6)})
                BUS.warn(f"{profile} {code} {day} {kind} 已落账：{note} → "
                         f"{new_shares} 股 @ {cost:.4f}")
                self.store.log_event("WARN", "corporate_action",
                                     f"{profile} {code} {kind} 调整持仓",
                                     {"day": day, "note": note, "shares": new_shares,
                                      "cost": round(cost, 6)})
        return done

    # ------------------------------------------------------------ broker snapshot
    def broker_snapshot(self) -> dict | None:
        """人工录入的券商账户快照（金长江的总资产/可用现金）。

        manual 通道读不到券商账户，只能由用户按客户端显示录入；QMT/HTTP 通道
        走 broker.account() 的真实回报，不需要这个。
        """
        try:
            raw = self.store.get_meta("broker_snapshot")
        except Exception:  # noqa: BLE001
            return None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None

    def set_broker_snapshot(self, total: float, cash: float | None = None,
                            source: str = "manual") -> dict:
        snap = {"total": round(float(total), 2),
                "cash": round(float(cash), 2) if cash is not None else None,
                "at": now_cn().isoformat(), "source": source}
        self.store.set_meta("broker_snapshot", json.dumps(snap, ensure_ascii=False))
        self.invalidate()
        return snap

    # ------------------------------------------------------------ settle
    def profile_for_ledger(self, ledger: str) -> str:
        """账本 → 用于下单的组合。账本本身就是组合名时优先用它，避免多个组合共享账本时张冠李戴。"""
        if ledger in self.cfg.get("profiles", {}):
            return ledger
        for p in self.cfg.get("profiles", {}):
            if self.store.ledger_of(p) == ledger:
                return p
        return ledger

    def all_positions(self, live: bool = False) -> dict:
        """跨账本聚合的「总持仓」：所有账户的持仓 + 现金汇总。"""
        as_of = self.as_of()
        # 只汇总「当前启用组合用到的账本」，不要把停用组合遗留的空账户算进来
        ledgers: list[str] = []
        for p in self.profiles():
            lg = self.store.ledger_of(p)
            if lg not in ledgers:
                ledgers.append(lg)
        pos_by_ledger = {lg: self.store.positions_raw(lg) for lg in ledgers}
        codes = [p["code"] for ps in pos_by_ledger.values() for p in ps]
        quotes: dict[str, float] = {}
        if live and codes:
            try:
                quotes = {c: float(q["last"]) for c, q in self.quotes.quotes(codes).items()
                          if q and q.get("last")}
            except Exception:  # noqa: BLE001
                quotes = {}
        rows: list[dict] = []
        total_cash = 0.0
        total_mv = 0.0
        for lg in ledgers:
            total_cash += self.store.cash_raw(lg)
            owner = self.profile_for_ledger(lg)
            label = lg        # 账户列显示账本名，避免"进攻池的账本被激进模式管着"的歧义
            for p in pos_by_ledger[lg]:
                price = float(quotes.get(p["code"]) or 0.0)
                is_live = price > 0
                if price <= 0:
                    try:
                        price = self.hub.price(p["code"], as_of)
                    except Exception:  # noqa: BLE001
                        price = float(p.get("last_price") or p.get("cost") or 0.0)
                shares = int(p["shares"])
                cost = float(p.get("cost") or 0.0)
                value = price * shares
                total_mv += value
                peak = float(p.get("peak_price") or price or 0.0)
                rows.append({
                    "ledger": lg, "account": label, "profile": owner,
                    "code": p["code"], "name": p.get("name") or pool.name(p["code"]),
                    "shares": shares, "cost": round(cost, 4), "last": round(price, 4),
                    "market_value": round(value, 2),
                    "pnl": round((price - cost) * shares, 2),
                    "pnl_pct": round(price / cost - 1.0, 4) if cost > 0 else 0.0,
                    "entry_date": p.get("entry_date"),
                    "days_held": int(p.get("days_held") or 0),
                    "peak_price": round(peak, 4),
                    "peak_dd": round(price / peak - 1.0, 4) if peak > 0 else 0.0,
                    "defensive": pool.is_defensive(p["code"]),
                    "live": is_live,
                })
        nav = total_cash + total_mv
        for r in rows:
            r["weight"] = round(r["market_value"] / nav, 4) if nav > 0 else 0.0
        rows.sort(key=lambda r: (r["account"], -r["market_value"]))
        return {"as_of": as_of, "nav": round(nav, 2), "cash": round(total_cash, 2),
                "market_value": round(total_mv, 2), "positions": rows,
                "positions_n": len(rows),
                "cash_ratio": round(total_cash / nav, 4) if nav > 0 else 1.0,
                "live": bool(quotes), "live_n": len(quotes), "ledgers": ledgers}

    # ------------------------------------------------------------ settle
    def settle(self, profile: str, as_of: str | None = None) -> dict:
        as_of = as_of or self.as_of()
        if self.broker.name in ("qmt", "http") and self.cfg["broker"].get("auto_sync", False):
            try:
                self.adopt_broker_account(profile)
            except Exception as exc:  # noqa: BLE001
                BUS.warn(f"{profile} 自动同步券商账户失败：{exc}")
        # 结算会改持仓（价格/峰值/持有天数）并写净值：整段一个事务，
        # 中途失败回滚，不会留下「净值写了、持仓没更新」的半截账。
        with self._guard(), self._batch():
            return self._settle_body(profile, as_of)

    def _settle_body(self, profile: str, as_of: str) -> dict:
        # 先把折算/除权落到持仓，再估值：否则折算日会被当成暴跌
        applied = self._apply_corporate_actions(profile, as_of)
        pv = self.portfolio(profile, as_of)
        # 结算日按「账本」记：共享账本时两个组合不能各推进一次持有天数
        ledger = self.store.ledger_of(profile)
        day = self.store.get_meta(f"settled_day:{ledger}")
        # 只有传入比上次更新的日期才推进持有天数；补算历史日期时不能重复 +1，
        # 也不能把 settled_day 往回调（回调会让下一个交易日再 +1 一次，同一天算两次）
        advance = (not day) or str(as_of) > str(day)
        positions = self.store.positions(profile)
        # as_of 取自指数的最新交易日，个别标可能因停牌/源延迟没有当天 K 线。
        # price() 会静默退回上一根 bar —— 那正是「11-27 净值少算 1.06%」的成因，
        # 所以这里逐只核验并留痕，绝不把旧价当收盘价还不吭声。
        stale = [p["code"] for p in positions if not self.hub.has_bar(p["code"], as_of)]
        if stale:
            BUS.warn(f"{profile} @ {as_of} 有 {len(stale)} 只持仓当天无 K 线，"
                     f"按最近收盘价估值：{','.join(stale[:8])}")
        for p in positions:
            try:
                price = self.hub.price(p["code"], as_of)
            except Exception as exc:  # noqa: BLE001
                # 静默回退是上次净值停更两周的元凶，这里必须留痕
                BUS.warn(f"{profile} {p['code']} 取收盘价失败，暂用上次价格：{exc}")
                price = float(p.get("last_price") or 0.0)
            peak = max(float(p.get("peak_price") or price), price)
            days = int(p.get("days_held") or 0) + (1 if advance else 0)
            self.store.upsert_position(profile, p["code"], p.get("name") or pool.name(p["code"]),
                                       int(p["shares"]), float(p["cost"]), price,
                                       p.get("entry_date") or as_of, peak, days)
        if advance:
            self.store.set_meta(f"settled_day:{ledger}", as_of)
        pv = self.portfolio(profile, as_of)
        prev = self.store.latest_nav(profile)
        peak_nav = max(pv["nav"], float(pv.get("peak_nav") or pv["nav"]),
                       float(prev["peak_nav"]) if prev else pv["nav"])
        dd = pv["nav"] / peak_nav - 1.0 if peak_nav > 0 else 0.0
        self.store.record_nav(as_of, profile, pv["nav"], pv["cash"], pv["market_value"], dd, peak_nav)
        # 回填决策结果
        dec = self.store.decision(as_of, profile)
        if dec and prev:
            ret = pv["nav"] / float(prev["nav"]) - 1.0 if float(prev["nav"]) else 0.0
            flat_dd = float(self.cfg.get("risk", {}).get("portfolio_dd_flat", -0.18))
            self.store.record_outcome(int(dec["id"]), as_of, 1, pv["nav"], ret, dd, dd <= flat_dd)
        self.invalidate()
        BUS.info(f"结算完成 {profile} @ {as_of}", nav=round(pv["nav"], 2), drawdown=f"{dd:.2%}",
                 stale=stale[:8] if stale else None)
        return {"as_of": as_of, **pv, "drawdown": dd, "peak_nav": peak_nav,
                "stale_prices": stale, "corporate_actions": applied}

    # ------------------------------------------------------------ risk
    def risk_check(self, profile: str, as_of: str | None = None) -> RiskDecision:
        as_of = as_of or self.as_of()
        snap = self.build_snapshot(profile, as_of, with_news=False, save=False)
        return self.risk.evaluate(profile, self.portfolio(profile, as_of),
                                  snap.get("index", {}), parse_date(as_of))

    def halted(self, profile: str) -> bool:
        return self.risk.is_halted(profile, parse_date(self.as_of()))

    def cooling(self, profile: str) -> dict:
        return self.risk.cooling(profile)

    # ------------------------------------------------------------ snapshot
    def decision_mode(self) -> str:
        """当前决策口径：close（收盘数据） / live（实时数据）。"""
        m = str((self.cfg.get("decision") or {}).get("mode") or "close").strip().lower()
        return m if m in ("close", "live") else "close"

    def set_decision_mode(self, mode: str) -> None:
        mode = "live" if str(mode).lower() == "live" else "close"
        self.cfg.setdefault("decision", {})["mode"] = mode

    def build_snapshot(self, profile: str, as_of: str | None = None,
                       with_news: bool = True, save: bool = True) -> dict:
        as_of = as_of or self.as_of()
        snap = build_snapshot(self.cfg, self.store, self.hub, self.news, profile, as_of,
                              with_news=with_news)
        snap["cooling"] = self.cooling(profile)
        if save:
            self.store.save_snapshot(as_of, profile, snap, hash_snapshot(snap))
        return snap

    def live_quotes(self, profile: str) -> dict[str, dict]:
        """实时决策要用的一篮子报价（标的池 + 指数）。取不到的会缺项。"""
        codes = list(pool.universe(self.cfg, profile))
        idx = str(pool.strategy(self.cfg, profile).get("index_code", "000300"))
        if idx not in codes:
            codes.append(idx)
        try:
            return self.quotes.quotes(codes)
        except Exception as exc:  # noqa: BLE001
            BUS.warn(f"实时报价获取失败：{exc}")
            return {}

    def build_live_snapshot(self, profile: str, save: bool = True) -> dict:
        """实时决策快照：用现价当今天的收盘价，其余口径与收盘决策完全一致。"""
        as_of = now_cn().date().isoformat()
        quotes = self.live_quotes(profile)
        if not quotes:
            raise RuntimeError("取不到实时报价，无法做实时决策")
        snap = build_snapshot(self.cfg, self.store, self.hub, self.news, profile, as_of,
                              with_news=False, live_quotes=quotes)
        snap["cooling"] = self.cooling(profile)
        snap["live_quotes"] = {c: round(float(q.get("last") or 0), 4) for c, q in quotes.items()}
        if save:
            self.store.save_snapshot(as_of, profile, snap, hash_snapshot(snap))
        return snap

    # ------------------------------------------------------------ decide
    def decide(self, profile: str, as_of: str | None = None, force: bool = False,
               mode: str | None = None) -> dict:
        mode = (mode or self.decision_mode()).strip().lower()
        mode = mode if mode in ("close", "live") else "close"
        with self._lock:
            if mode == "live":
                if not self.in_trading_window():
                    return {"ok": False, "cached": False, "mode": "live", "profile": profile,
                            "as_of": now_cn().date().isoformat(),
                            "orders": [], "decision": None,
                            "skipped": "非交易时段，实时决策不运行",
                            "validation": {"ok": False, "checks": [],
                                           "reasons": ["非交易时段不做实时决策"]},
                            "notes": [{"level": "WARN",
                                       "text": "实时决策只在交易时段（09:30–11:30 / 13:00–14:57）"
                                               "运行；收盘后请用收盘决策"}]}
                as_of = now_cn().date().isoformat()
            else:
                as_of = as_of or self.as_of()
            existing = self.store.decision(as_of, profile, mode)
            if existing and not force:
                ok_cached = bool(existing["validated"])
                return {"ok": ok_cached, "cached": True, "profile": profile, "as_of": as_of,
                        "mode": mode, "decision": existing,
                        "validation": {"ok": ok_cached,
                                       "reasons": [existing.get("reject_reason") or ""] if not ok_cached else [],
                                       "checks": []},
                        "orders": [o for o in self.store.orders(profile, 100)
                                   if o["as_of"] == as_of],
                        "notes": [{"level": "INFO", "text": "该交易日已有同口径决策（幂等，未重复调用）"}]}

            snap = (self.build_live_snapshot(profile) if mode == "live"
                    else self.build_snapshot(profile, as_of))
            # 实时决策必须按现价估值：否则权重/上限/风控都还在用昨天的市值
            pv = self.portfolio(profile, as_of, live=(mode == "live"))
            market = snap.get("index", {})
            risk = self.risk.evaluate(profile, pv, market, parse_date(as_of))
            notes: list[dict] = list(risk.notes)
            if mode == "live":
                notes.append({"level": "INFO",
                              "text": f"实时决策：用 {now_cn():%H:%M:%S} 的现价当收盘价计算，"
                                      f"盘中会随价格变化，收盘决策会以当日收盘数据重新出一次"})
            elif snap.get("partial_bar"):
                notes.append({"level": "WARN",
                              "text": "当日 K 线尚未收盘：本次决策用的是盘中数据，"
                                      "收盘后请点「立即决策」重算一次"})
                BUS.warn(f"{profile} @ {as_of} 盘中决策（K 线未收盘），结论可能随后变化")

            decision: dict | None = None
            if self.agent.available():
                try:
                    decision = self.agent.decide(snap, profile)
                except BudgetExceeded as exc:
                    notes.append({"level": "ERROR", "text": str(exc)})
                    self.notifier.send("ERROR", "LLM 预算熔断", str(exc))
                except LLMError as exc:
                    notes.append({"level": "WARN", "text": f"LLM 失败，按配置回退：{exc}"})
                    self.notifier.send("WARN", "LLM 调用失败", str(exc)[:200])
                except Exception as exc:  # noqa: BLE001
                    notes.append({"level": "ERROR", "text": f"LLM 异常：{exc}"})
            else:
                notes.append({"level": "INFO",
                              "text": "未配置 API Key，使用规则基线决策（可在设置中填写 Key 后重跑）"})

            if decision is None:
                if str(self.cfg["llm"].get("fallback", "rules")) == "hold":
                    decision = self._hold_decision(profile, as_of, pv)
                    notes.append({"level": "WARN", "text": "LLM 不可用：维持当前持仓（不交易）"})
                else:
                    decision = rules.decide(self.cfg, profile, snap)

            targets = decision.get("targets", [])
            # 熔断覆盖
            if risk.halt:
                targets = []
                decision["rationale"] = (decision.get("rationale", "") +
                                         f"（风控熔断：组合回撤触发清仓，暂停交易至 {risk.halt_until}）")[:800]
            elif risk.scale_to is not None:
                targets = self._scale_targets(targets, risk.scale_to)

            held_codes = {p["code"] for p in pv["positions"]}
            targets = self._block_new_entries(profile, targets, held_codes, snap, risk, notes)

            vr = validator.validate(self.cfg, profile, snap, targets,
                                    cash=None if targets else 1.0)
            ok = vr.ok
            if risk.halt and not vr.ok:
                # 熔断清仓是硬覆盖：最短持有/调仓带这些「交易纪律」不能反过来
                # 拦住一次 −18% 的清仓（早先整单被拒 → 一股都卖不掉，防御仓还留着）
                ok = True
                notes.append({"level": "WARN",
                              "text": "熔断清仓：已覆盖「" + "；".join(vr.reasons)[:160] + "」"})
                BUS.warn(f"{profile} 熔断清仓覆盖校验：{'；'.join(vr.reasons)[:200]}")
            rec_targets = vr.targets if ok else []
            cash_w = float(decision.get("cash", 1.0 - sum(t["weight"] for t in rec_targets)))
            if ok:
                used = sum(t["weight"] for t in rec_targets)
                cash_w = round(max(0.0, 1.0 - used), 6)

            rec = {
                "as_of": as_of, "profile": profile, "mode": mode,
                "model": decision.get("model", "unknown"),
                "prompt_ver": decision.get("prompt_ver", ""),
                "snapshot_hash": hash_snapshot(snap),
                "targets": rec_targets, "cash": cash_w,
                "confidence": float(decision.get("confidence", 0.0) or 0.0),
                "rationale": decision.get("rationale", ""),
                "key_risks": decision.get("key_risks", []),
                "change_reason": decision.get("change_reason", ""),
                "injected_lesson_ids": snap.get("injected_lesson_ids", []),
                "tokens_in": int(decision.get("tokens_in", 0)),
                "tokens_out": int(decision.get("tokens_out", 0)),
                "cost": float(decision.get("cost", 0.0)),
                "validated": ok,
                "reject_reason": "" if ok else "；".join(vr.reasons)[:900],
                "source": decision.get("source", "llm"),
                "raw_response": decision.get("raw", ""),
            }
            dec_id = self.store.save_decision(rec)

            orders: list[dict] = []
            if ok and not self.is_executor(profile):
                # 一本账多策略：观察组合只保留决策，不下单（避免和主组合抢同一份持仓）
                notes.append({"level": "INFO",
                              "text": f"{profile} 是观察组合（执行组合 {self.executor()}），"
                                      f"本次只保存决策，不生成订单"})
                self.store.log_event("INFO", "observe",
                                     f"{profile} 观察组合决策 {len(rec_targets)} 个目标，未下单",
                                     {"targets": rec_targets})
            elif ok:
                plan = validator.make_orders(self.cfg, profile, snap, pv, rec_targets, as_of)
                if plan["cash_shortfall"] > max(5.0, 0.02 * max(pv["nav"], 1.0)):
                    # 资金缺口超出四舍五入容差 → 整单拒绝
                    self.store.save_decision({**rec, "validated": 0,
                                              "reject_reason": f"资金不足 {plan['cash_shortfall']:.0f} 元"})
                    ok = False
                    notes.append({"level": "ERROR",
                                  "text": f"现金不足 {plan['cash_shortfall']:.2f} 元，整单拒绝"})
                    orders = []
                else:
                    orders = plan["orders"]
                    if plan.get("too_small"):
                        for item in plan["too_small"]:
                            notes.append({"level": "WARN",
                                          "text": f"买不进一手：{item['message']}"})
                        BUS.warn(f"{profile} 有 {len(plan['too_small'])} 只目标买不起一手",
                                 detail=[i["message"] for i in plan["too_small"]])
                    for item in plan.get("dropped") or []:
                        notes.append({"level": "WARN",
                                      "text": f"现金不足已放弃：{item['message']}"})
                        BUS.warn(f"{profile} {item['code']} 现金不足，本单放弃",
                                 need=item["need"], cash=item["cash"])
            orders = self._merge_forced_sells(orders, risk, as_of, profile, pv)
            # 扣掉「已经在券商那边但还没收口」的股数：否则同一只腿会被反复下单
            orders = self._apply_inflight(orders, self._inflight(profile, as_of), notes)
            keep_ids = {f"{as_of}:{profile}:{o['code']}:{o['side']}" for o in orders}
            dropped = self._drop_superseded_orders(profile, as_of, keep_ids)
            if dropped:
                notes.append({"level": "WARN",
                              "text": f"本次决策取代了 {len(dropped)} 笔旧订单，已作废："
                                      f"{','.join(f'#{i}' for i in dropped)}"})
                BUS.warn(f"{profile} @ {as_of} 作废旧订单 {dropped}（决策已重算）")
            for o in orders:
                self.store.add_order({
                    "client_id": f"{as_of}:{profile}:{o['code']}:{o['side']}",
                    "as_of": as_of, "profile": profile, "code": o["code"], "name": o.get("name"),
                    "side": o["side"], "shares": int(o["shares"]), "price": float(o["price"]),
                    "status": "pending", "reason": o.get("reason", ""),
                    "note": o.get("note", ""), "mode": mode,
                })
            if not orders:
                BUS.info(f"{profile} @ {as_of} 无交易（调仓带内或空仓）")
            else:
                BUS.info(f"{profile} @ {as_of} 生成 {len(orders)} 笔订单")
            if risk.halt:
                self.notifier.send("ERROR", "组合熔断清仓",
                                   f"{profile} 回撤触发熔断，暂停至 {risk.halt_until}")
            self.invalidate()
            return {
                "ok": ok, "cached": False, "profile": profile, "as_of": as_of, "mode": mode,
                "decision_id": dec_id, "decision": self.store.decision(as_of, profile, mode),
                "validation": {"ok": vr.ok, "reasons": vr.reasons, "checks": vr.checks},
                "orders": [o for o in self.store.orders(profile, 100) if o["as_of"] == as_of],
                "risk": {"halt": risk.halt, "halt_until": risk.halt_until,
                         "scale_to": risk.scale_to, "notes": risk.notes},
                "notes": notes,
                "snapshot": snap,
                "portfolio": pv,
            }

    def _hold_decision(self, profile: str, as_of: str, pv: dict) -> dict:
        targets = [{"code": p["code"], "weight": round(p["weight"], 4)} for p in pv["positions"]]
        return {"as_of": as_of, "targets": targets, "cash": round(pv["cash_ratio"], 4),
                "confidence": 0.0, "rationale": "LLM 不可用，按文档要求维持当前持仓不交易。",
                "key_risks": ["LLM 不可用期间的行情跳空风险"], "change_reason": "无变化（持仓维持）",
                "source": "hold", "model": "hold", "prompt_ver": ""}

    @staticmethod
    def _scale_targets(targets: list[dict], scale: float) -> list[dict]:
        out = []
        for t in targets:
            if pool.is_defensive(t["code"]):
                out.append({"code": t["code"], "weight": t["weight"]})
            else:
                out.append({"code": t["code"], "weight": round(t["weight"] * scale, 4)})
        return [t for t in out if t["weight"] > 1e-6]

    def _block_new_entries(self, profile: str, targets: list[dict], held_codes: set[str],
                           snap: dict, risk: RiskDecision, notes: list[dict]) -> list[dict]:
        """两道「只能减仓、不许新开」的闸门。

        1. ``lockout_buy``：沪深300 单日 −5% 次日不新开仓。这条风控写在配置里、
           也算出了 risk.lockout_buy，但早先**没有任何地方读它**，等于没生效。
        2. ``data_quality`` 降级/缺失：行情是离线合成数据或整只取不到时，
           拿它算出来的多头信号不能用来开新仓（真金白银不能建立在随机游走上）。
        两道闸门都只拦「新增标的」，已有持仓的加仓/减仓不受影响。
        """
        if not targets:
            return targets
        out = list(targets)
        if risk.lockout_buy:
            keep = [t for t in out if t["code"] in held_codes]
            if len(keep) != len(out):
                notes.append({"level": "WARN",
                              "text": f"沪深300 单日跌幅超过阈值：次日不新开仓，"
                                      f"已取消 {len(out) - len(keep)} 个新标的"})
                BUS.warn(f"{profile} 指数暴跌次日不新开仓，取消 {len(out) - len(keep)} 个新标的")
            out = keep
        dq = snap.get("data_quality") or {}
        bad = set(dq.get("degraded") or [])
        bad |= {str(m.get("code")) for m in (dq.get("missing") or []) if m.get("code")}
        if bad:
            dropped = [t["code"] for t in out if t["code"] in bad and t["code"] not in held_codes]
            if dropped:
                notes.append({"level": "WARN",
                              "text": f"行情降级（合成/缺失）禁止开新仓：已取消 {','.join(dropped)}"})
                BUS.warn(f"{profile} 行情降级，取消新开仓 {dropped}")
            out = [t for t in out if not (t["code"] in bad and t["code"] not in held_codes)]
        return out

    def _inflight(self, profile: str, as_of: str) -> dict[tuple[str, str], int]:
        """在途委托（已报出/部分成交但没人收口）的股数，按 (code, side) 汇总。

        机器人/人工通道把单打出去后会标 `sent`，柜台结果可能一直没人回填；
        下一份决策如果再发一笔同样的腿，券商那边就是**两笔重复委托**
        （2026-12-02 实盘：159869 持仓 100 股，却挂着两笔 100 股的卖单 #11/#16）。
        这里只认最近 5 个交易日的在途单，更早的当作已失效，避免永久卡死。
        """
        try:
            cutoff = self.hub.last_n_dates(5)[0].isoformat()
        except Exception:  # noqa: BLE001
            cutoff = as_of
        out: dict[tuple[str, str], int] = {}
        for o in self.store.open_orders(profile):
            if o["status"] not in ("sent", "submitted", "partial"):
                continue
            if str(o.get("as_of") or "") < cutoff:
                continue
            left = max(0, int(o["shares"]) - int(o.get("filled_shares") or 0))
            if left:
                key = (str(o["code"]), str(o["side"]))
                out[key] = out.get(key, 0) + left
        return out

    @staticmethod
    def _apply_inflight(orders: list[dict], inflight: dict[tuple[str, str], int],
                        notes: list[dict]) -> list[dict]:
        """把「已经在路上的股数」从本次计划里扣掉，扣完不剩就不下单。"""
        if not inflight:
            return orders
        kept: list[dict] = []
        for o in orders:
            busy = int(inflight.get((str(o["code"]), str(o["side"])), 0))
            if busy <= 0:
                kept.append(o)
                continue
            remain = int(o["shares"]) - busy
            if remain <= 0:
                notes.append({"level": "WARN",
                              "text": f"{o['code']} {o['side']} 已有 {busy} 股在途委托"
                                      f"（待核对），本次不再重复下单"})
                BUS.warn(f"{o['code']} {o['side']} 已有 {busy} 股在途，跳过重复下单")
                continue
            notes.append({"level": "INFO",
                          "text": f"{o['code']} {o['side']} 扣减在途 {busy} 股，"
                                  f"本次下单 {remain} 股"})
            kept.append({**o, "shares": remain})
        return kept

    def _drop_superseded_orders(self, profile: str, as_of: str,
                                keep_ids: set[str]) -> list[int]:
        """同一天重新决策后，把「新决策不再需要」的旧 pending 单作废。

        否则会出现：16:26 的决策被拒绝（维持原持仓），但 10:30 那次通过时
        生成的订单还挂在队列里，下一个执行窗口照样报出去——决策说"不动"，
        订单却动了。手工单（manual:/test:/intraday:）不是决策产物，一律不碰。
        """
        dropped: list[int] = []
        for o in self.store.orders(profile, 200):
            if str(o.get("as_of")) != str(as_of) or o.get("status") != "pending":
                continue
            cid = str(o.get("client_id") or "")
            if cid in keep_ids:
                continue
            if cid.startswith(("manual:", "test:", "intraday:")):
                continue
            self.store.set_order_status(int(o["id"]), "cancelled",
                                        note="决策已重算，旧单作废（未执行）")
            dropped.append(int(o["id"]))
        return dropped

    def _merge_forced_sells(self, orders: list[dict], risk: RiskDecision,
                            as_of: str, profile: str, pv: dict) -> list[dict]:
        sells = {o["code"]: o for o in orders if o["side"] == "sell"}
        for f in risk.force_sells:
            held = next((p for p in pv["positions"] if p["code"] == f["code"]), None)
            if not held:
                continue
            sells[f["code"]] = {"code": f["code"], "name": f.get("name"), "side": "sell",
                                "shares": int(held["shares"]), "price": held["last"],
                                "reason": f.get("reason", "风控强制清仓"), "note": "risk"}
        if risk.scale_to is not None:
            # 不能只在「没有单标止损」时才降仓：暴跌日单标止损与组合熔断通常同时触发，
            # 早先这个条件会让整段清仓被跳过，只卖掉触发止损的那一只。
            for o in self.risk.apply_scale(pv, risk.scale_to):
                cur = sells.get(o["code"])
                if cur is None:
                    o["note"] = "risk-scale"
                    sells[o["code"]] = o
                elif int(o["shares"]) > int(cur["shares"]):
                    o["note"] = "risk-scale"
                    sells[o["code"]] = o
        others = [o for o in orders if o["side"] != "sell"
                  and o["code"] not in sells]
        return list(sells.values()) + others

    # ------------------------------------------------------------ execute
    def in_trading_window(self) -> bool:
        """连续竞价时段（粗略）：09:30-11:30 / 13:00-14:57。"""
        t = now_cn()
        if t.weekday() >= 5:
            return False
        hm = t.hour * 100 + t.minute
        return (930 <= hm <= 1130) or (1300 <= hm <= 1457)

    def robot_order(self, profile: str, as_of: str | None = None, live: bool = True) -> dict:
        """用键盘机器人把 pending 订单打进券商客户端。"""
        from ..rpa import OrderRobot
        if not self.is_executor(profile):
            return {"ok": False, "done": 0,
                    "message": f"{profile} 是观察组合（执行组合 {self.executor()}），不能下单"}
        as_of = as_of or self.as_of()
        # 与 execute() 保持一致：取所有 pending，而不是只取 as_of 当天的，
        # 否则决策日与执行日错开时机器人永远"没有待执行订单"
        pending = [o for o in self.store.open_orders(profile) if o["status"] == "pending"]
        pending = self._expire_stale_orders(profile, pending, as_of)
        if not pending:
            return {"ok": True, "done": 0, "message": "没有待执行订单"}
        robot = OrderRobot(self.cfg)
        if not robot.detect()["found"]:
            return {"ok": False, "done": 0,
                    "message": f"没找到标题含「{robot.title_keyword}」的客户端窗口"}
        orders = [{"code": o["code"], "name": o.get("name") or pool.name(o["code"]),
                   "side": o["side"], "shares": int(o["shares"]),
                   "price": float(o.get("price") or 0)} for o in pending]
        logs: list[str] = []
        res = robot.run(orders, live=live, log=logs.append)
        sent = 0
        if live:
            # 逐笔按结果更新：机器人只是「把键打出去了」，柜台是否受理/成交它并不知道。
            # 所以状态记 sent（待核对），不记 submitted——早先记 submitted 会让界面
            # 显示"已报单"，而柜台可能已经拒单，账本与券商从此对不上。
            for o, r in zip(pending, res.get("results") or []):
                if not r.get("ok"):
                    continue
                self.store.set_order_status(
                    int(o["id"]), "sent",
                    note=f"机器人已发送，柜台结果待核对：{(r.get('reason') or '')[:60]}")
                sent += 1
        self.invalidate()
        BUS.info(f"{profile} 机器人下单：发送 {sent if live else res['done']} 笔"
                 f"（{'真实，待核对' if live else '演练'}），失败 {res.get('failed', 0)}")
        return {"ok": res.get("failed", 0) == 0, "live": live, "logs": logs,
                "done": res.get("done", 0), "failed": res.get("failed", 0),
                "sent": sent, "results": res.get("results") or [],
                "message": f"发送 {res.get('done', 0)} 笔，失败 {res.get('failed', 0)}；"
                           f"请到券商委托查询核对结果"}

    def _expire_stale_orders(self, profile: str, pending: list[dict], as_of: str) -> list[dict]:
        """把超过 5 个交易日仍未执行的挂单作废。

        订单的 as_of 是「决策日」，执行发生在下一个交易日，两者天然不相等。
        早先 execute 只按 as_of 精确匹配，一旦日期错开订单就永远找不到执行
        窗口（账本里 `job:execute` 从未成功跑过就是这么来的）。
        """
        try:
            dates = self.hub.last_n_dates(5)
            cutoff = dates[0].isoformat() if dates else as_of
        except Exception:  # noqa: BLE001
            cutoff = as_of
        fresh: list[dict] = []
        for o in pending:
            if str(o.get("as_of") or "") < cutoff:
                self.store.set_order_status(int(o["id"]), "expired",
                                            note=f"早于 {cutoff} 的挂单，自动作废")
                BUS.warn(f"{profile} 订单 #{o['id']} {o['code']} 超期未执行，已作废")
            else:
                fresh.append(o)
        return fresh

    def execute(self, profile: str, as_of: str | None = None, force: bool = False,
                robot: bool = False) -> dict:
        with self._lock:
            as_of = as_of or self.as_of()
            if not self.is_executor(profile):
                return {"executed": 0, "results": [],
                        "broker": self.broker.describe(),
                        "skipped": f"{profile} 是观察组合（执行组合是 {self.executor()}），不下单"}
            auto = bool(self.cfg["broker"].get("auto_execute", False))
            if not force and self.broker.name == "qmt" and not auto:
                return {"executed": 0, "results": [],
                        "broker": self.broker.describe(),
                        "skipped": "未开启「自动执行」，QMT 通道不会自动报单"}
            if robot and self.broker.name == "manual":
                live = bool((self.cfg.get("rpa") or {}).get("auto_run", False))
                r = self.robot_order(profile, as_of, live=live)
                return {"executed": r.get("done", 0), "results": [{"result": r.get("message", "")}],
                        "broker": self.broker.describe(), "robot": r}
            # 取「所有」待执行订单，而不是只取 as_of 当天的那批；
            # 否则决策(18:05，as_of=T)与执行(T+1，as_of=T+1)日期错开就永远对不上。
            # partial 也要再进来：部分成交的剩余股数不补，那些股数就永远丢了。
            pending = [o for o in self.store.open_orders(profile)
                       if o["status"] in ("pending", "partial")]
            pending = self._expire_stale_orders(profile, pending, as_of)
            results = []
            # 成交日 = 实际执行这一天（T+1 的开盘日），不是订单的决策日。
            # broker 用它取「执行日开盘价」并给成交/建仓记账。
            fill_day = now_cn().date().isoformat()
            # 本地通道（paper/manual）在 submit 里就会改账本：把「报单 + 改订单状态」
            # 放进同一个事务，避免出现「成交已记账、订单还是 pending」→ 重启后重复下单。
            local_book = self.broker.name in ("paper", "manual")
            for o in pending:
                if o["side"] == "buy" and self.risk.is_halted(profile, parse_date(as_of)):
                    self.store.set_order_status(o["id"], "rejected", note="熔断期内禁止买入")
                    results.append({**o, "result": "熔断期内禁止买入"})
                    continue
                # 已部分成交的单只报「剩余股数」，不能把整笔再报一遍
                remaining = int(o["shares"]) - int(o.get("filled_shares") or 0)
                if remaining <= 0:
                    self.store.set_order_status(o["id"], "filled", note="已全部成交（跳过重复报单）")
                    results.append({**o, "result": "已全部成交，跳过"})
                    continue
                order_in = dict(o)
                order_in["shares"] = remaining
                try:
                    scope = self.store.batch() if local_book else _null_scope()
                    with scope:
                        fill = self.broker.submit(order_in, profile, fill_day)
                        if fill.ok and fill.status == "filled":
                            got = int(fill.filled_shares or 0)
                            total = int(o.get("filled_shares") or 0) + got
                            done = total >= int(o["shares"])
                            self.store.set_order_status(
                                o["id"], "filled" if done else "partial",
                                filled_shares=min(total, int(o["shares"])),
                                filled_price=round(fill.price, 4), fee=fill.fee,
                                filled_at=now_cn().isoformat(), note=fill.message)
                        elif fill.ok:
                            self.store.set_order_status(o["id"], "submitted", note=fill.message)
                        else:
                            self.store.set_order_status(o["id"], "rejected", note=fill.message)
                except Exception as exc:  # noqa: BLE001
                    # 超时/断线不等于「被拒」：委托可能已经在券商侧成交。
                    # 记成 rejected 会让下一次决策把它当空仓、重复买入；
                    # 记成 submitted 至少让它留在待核对队列里，由人工对账收口。
                    msg = str(exc)[:200]
                    self.store.set_order_status(o["id"], "submitted",
                                                note=f"报单结果未知（{msg}），请核对券商委托")
                    results.append({**o, "result": f"报单结果未知：{exc}"})
                    BUS.error(f"{profile} 订单 #{o['id']} 报单结果未知：{exc}，请核对券商")
                    continue
                results.append({**o, "result": fill.message, "status_now": fill.status})
            self.invalidate()
            if results:
                BUS.info(f"{profile} 执行 {len(results)} 笔订单（{self.broker.label}）")
            return {"executed": len(results), "results": results,
                    "broker": self.broker.describe()}

    def confirm_fill(self, order_id: int, price: float, shares: int | None = None,
                     fee: float | None = None) -> dict:
        # 成交记账 + 订单状态必须一起提交：中间失败会留下「钱货已动、订单还挂 pending」，
        # 下一次执行就会把同一笔再报一遍。
        with self._lock, self._batch():
            o = self.store.order(order_id)
            if not o:
                return {"ok": False, "message": "订单不存在"}
            if o["status"] not in ("pending", "sent", "submitted", "partial"):
                return {"ok": False, "message": f"订单状态 {o['status']} 不可回填"}
            if shares is None:
                shares = int(o["shares"])
            shares = int(shares)
            if shares <= 0:
                return {"ok": False, "message": "成交股数必须大于 0"}
            # 已部分成交的订单只允许回填剩余股数；回填不足时置 partial，
            # 不能整单置 filled（余量会既无记录也不会再执行）
            remaining = int(o["shares"]) - int(o.get("filled_shares") or 0)
            if remaining <= 0:
                return {"ok": False, "message": "该订单已全部成交"}
            shares = min(shares, remaining)
            # 成交日 = **实际回填的这一天**，不是订单的决策日。
            # 早先直接拿 o["as_of"] 记账：11-30 的决策、12-01 成交，成交记录写 11-30，
            # 新建仓的 entry_date 也跟着写成 11-30 → 持有天数多算一天、最短持有提前解除。
            fill_day = now_cn().date().isoformat()
            if hasattr(self.broker, "confirm_fill"):
                fill = self.broker.confirm_fill(o["profile"], o["code"], o["side"], shares,
                                                float(price), fill_day, o["id"], fee)
            else:
                value = float(price) * shares
                fee_v = self.broker.commission(value) if fee is None else float(fee)
                res = self.ledger.apply_fill(o["profile"], o["code"], o["side"], shares,
                                             float(price), fee_v, fill_day, o["id"])
                from ..broker.base import Fill
                # 账本可能把卖出股数截到实际持仓（例如持仓 500 却回填 1000），
                # 这里必须用**账本实际记账数**，否则订单表记 1000、持仓只减 500
                booked = int(res.get("shares") or 0) if res.get("ok") else 0
                fill = Fill(ok=bool(res.get("ok")), status="filled" if res.get("ok") else "rejected",
                            filled_shares=booked, price=float(price), fee=fee_v,
                            message=res.get("message", ""))
            if not fill.ok:
                return {"ok": False, "message": fill.message}
            # 以「账本实际记账的股数」为准：卖出可能被截到实际持仓
            actual = int(getattr(fill, "filled_shares", 0) or 0)
            if actual <= 0:
                return {"ok": False, "message": "成交股数为 0，未记账"}
            filled_total = int(o.get("filled_shares") or 0) + actual
            done = filled_total >= int(o["shares"])
            self.store.set_order_status(
                o["id"], "filled" if done else "partial",
                filled_shares=min(filled_total, int(o["shares"])),
                filled_price=round(float(price), 4), fee=fill.fee,
                filled_at=now_cn().isoformat(),
                note="人工回填" if done else f"部分成交 {filled_total}/{o['shares']}，余量待回填")
            self.invalidate()
            BUS.info(f"回填成交 {o['code']} {o['side']} {actual} 股 @ {price}")
            return {"ok": True, "message": fill.message}

    def manual_trade(self, profile: str, code: str, side: str, shares: int,
                     price: float | None = None) -> dict:
        """界面上的手工买卖：生成订单并按给定价立即记账（人工实盘）。"""
        import time as _t
        # 手工单记「今天」：行情最新日可能是昨天（数据源还没发今天的 bar），
        # 拿它当成交日会让今天的建仓记成昨天，持有天数从昨天开始算。
        as_of = now_cn().date().isoformat()
        if price is None or price <= 0:
            try:
                price = self.hub.price(code)      # 最新收盘价
            except Exception:
                return {"ok": False, "message": "无法获取最新价"}
        shares = int(shares)
        if shares <= 0:
            return {"ok": False, "message": "股数必须大于 0"}
        client_id = f"manual:{as_of}:{profile}:{code}:{side}:{int(_t.time() * 1000)}"
        oid = self.store.add_order({
            "client_id": client_id, "as_of": as_of, "profile": profile, "code": code,
            "name": pool.name(code), "side": side, "shares": shares, "price": float(price),
            "status": "pending", "reason": "界面手工下单", "note": "manual",
        })
        res = self.confirm_fill(oid, float(price), shares)
        res["order_id"] = oid
        return res

    def cancel_order(self, order_id: int, force: bool = False) -> dict:
        # 与 execute() 共用一把锁：否则 execute 正在报单时界面把这笔标成「已撤销」，
        # 券商那边却真的成交了（或者反过来，撤销覆盖掉刚写入的成交）。
        with self._lock:
            return self._cancel_order(order_id, force)

    def _cancel_order(self, order_id: int, force: bool) -> dict:
        o = self.store.order(order_id)
        if not o:
            return {"ok": False, "message": "订单不存在"}
        if o["status"] not in ("pending", "sent", "submitted", "partial"):
            return {"ok": False, "message": f"订单状态 {o['status']} 不可撤销"}
        if o["status"] == "sent" and not force:
            # 机器人发出去的单，柜台到底收没收到我们不知道：
            # 直接本地标「已撤销」会和券商脱节（可能其实已成交）。
            return {"ok": False,
                    "message": "这笔由机器人发送、柜台结果未知。请先在券商「撤单/委托查询」确认，"
                               "确认是废单或已撤后再确认撤销。"}
        # 只有「已经在券商那边活着」的单才需要真的去撤；撤单失败就绝不能把本地状态
        # 改成已撤销——否则界面显示已撤，委托其实还在券商挂着，成交后账实背离。
        live_at_broker = o["status"] in ("submitted", "partial")
        if live_at_broker:
            try:
                fill = self.broker.cancel(o)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "message": f"撤单失败：{exc}"}
            if fill is not None and not getattr(fill, "ok", False):
                return {"ok": False,
                        "message": (getattr(fill, "message", "") or "券商未确认撤单") + "（本地状态未改）"}
        self.store.set_order_status(order_id, "cancelled", note="人工撤单")
        self.invalidate()
        BUS.info(f"撤单 #{order_id} {o['code']} {o['side']} {o['shares']} 股")
        return {"ok": True, "message": "已撤单"}

    # ------------------------------------------------------------ day
    def run_day(self, profile: str, as_of: str | None = None, progress=None) -> dict:
        steps: list[dict] = []
        def step(name: str, fn):
            if progress:
                progress(name)
            try:
                r = fn()
                steps.append({"step": name, "ok": True, "result": r})
                return r
            except Exception as exc:  # noqa: BLE001
                BUS.error(f"{profile} {name} 失败: {exc}")
                steps.append({"step": name, "ok": False, "error": str(exc)})
                raise

        step("更新行情", lambda: self.update_market())
        as_of = as_of or self.as_of()
        step("收盘结算", lambda: self.settle(profile, as_of))
        dec = step("LLM/规则决策", lambda: self.decide(profile, as_of, mode="close"))
        ex = step("执行订单", lambda: self.execute(profile, as_of))
        return {"profile": profile, "as_of": as_of, "steps": steps,
                "decision": dec, "execution": ex}

    def run_all(self, progress=None) -> list[dict]:
        out = []
        for p in self.profiles():
            out.append(self.run_day(p, progress=progress))
        return out

    # ------------------------------------------------------------ views
    def dashboard(self, profile: str) -> dict:
        return self._memo(f"dash:{profile}:{self.as_of()}", lambda: self._dashboard(profile))

    @staticmethod
    def _prev_nav(nav_rows: list[dict], as_of: str, fallback: float) -> float:
        """上一交易日的净值：取 as_of **之前**最近的一条，而不是「倒数第二条」。

        当天还没结算时 nav_rows[-1] 本身就是上一交易日；早先写死取 [-2]，
        今日盈亏会退到前天去算——今天这条账上就差 7.9 元（显示 +1.9，实际 -6.0）。
        """
        prev = [r for r in nav_rows if str(r.get("as_of") or "") < str(as_of)]
        if not prev:
            return float(fallback)
        return float(prev[-1]["nav"])

    def _day_pnl_base(self, profile: str, nav_rows: list[dict], as_of: str,
                      fallback: float) -> float:
        """今日盈亏的基准净值。

        三种情况：
        1. 历史里没有 as_of 当天的净值 → 用最后一条（数据还没结算到今天）
        2. 有 as_of 当天的净值，且账本在此之后**没再动过** → 用前一条（正常"今日 vs 昨日"）
        3. 有 as_of 当天的净值，但之后有成交/改账 → 用这条本身作基准
           （否则会把「盘后买入」的市值变动藏进昨天的盈亏里）
        """
        if not nav_rows:
            return float(fallback)
        latest = nav_rows[-1]
        if str(latest.get("as_of") or "") < str(as_of):
            return float(latest["nav"])
        changed = str(self.store.last_change_at(profile) or "")
        settled = str(latest.get("created_at") or "")
        if changed and settled and changed > settled:
            return float(latest["nav"])
        if len(nav_rows) >= 2:
            return float(nav_rows[-2]["nav"])
        return float(latest["nav"])

    def _dashboard(self, profile: str) -> dict:
        as_of = self.as_of()
        pv = self.portfolio(profile, as_of)
        nav_rows = self.store.nav_series(profile, 260)
        yesterday_nav = self._day_pnl_base(profile, nav_rows, as_of, pv["nav"])
        dec = self.store.decision(as_of, profile) or self.store.last_decision(profile)
        today = now_cn().date().isoformat()
        live_dec = self.store.decision(today, profile, "live")
        acc = self.store.account(profile)
        halt_until = self.store.get_meta(f"halt_until:{profile}")
        return {
            "profile": profile,
            "as_of": as_of,
            "nav": pv["nav"],
            "cash": pv["cash"],
            "market_value": pv["market_value"],
            "positions_n": pv["positions_n"],
            "cash_ratio": pv["cash_ratio"],
            "equity_ratio": pv["equity_ratio"],
            "drawdown": pv["drawdown"],
            "peak_nav": pv["peak_nav"],
            "day_pnl": round(pv["nav"] - yesterday_nav, 2),
            "day_pnl_pct": round(pv["nav"] / yesterday_nav - 1.0, 6) if yesterday_nav else 0.0,
            "total_pnl": round(pv["nav"] - float(acc["initial_capital"]), 2),
            "total_pnl_pct": round(pv["nav"] / float(acc["initial_capital"]) - 1.0, 6)
            if float(acc["initial_capital"]) else 0.0,
            "nav_series": nav_rows,
            "positions": pv["positions"],
            "decision": dec,
            "decision_mode": self.decision_mode(),
            "live_decision": live_dec,
            "live_decision_at": (live_dec or {}).get("created_at"),
            "halted": self.risk.is_halted(profile, parse_date(as_of)),
            "halt_until": halt_until,
            "cooling": self.cooling(profile),
            "broker": self.broker.describe(),
            "cost_today": self.store.cost_today(as_of),
            "budget": float(self.cfg["llm"].get("daily_budget_cny", 2.0)),
            "llm_ready": self.agent.available(),
            "data": self.hub.status(),
            "regime": features.regime_label(
                features.market_state(self.cfg, profile, self.hub.index_bars(profile), as_of)),
        }

    def universe_rows(self, profile: str) -> list[dict]:
        return self._memo(f"uni:{profile}:{self.as_of()}", lambda: self._universe_rows(profile))

    def _universe_rows(self, profile: str) -> list[dict]:
        as_of = self.as_of()
        idx = self.hub.index_bars(profile)
        cooling = self.cooling(profile)
        holds = {p["code"]: p for p in self.store.positions(profile)}
        tail = 260  # MA120 + 60 日收益只需尾部数据，切片后滚动计算更快
        out = []
        for code in pool.universe(self.cfg, profile):
            try:
                df = self.hub.bars(code)
                row = features.feature_row(self.cfg, profile, code, df.tail(tail),
                                           idx.tail(tail), as_of)
            except Exception:
                row = {"code": code, "name": pool.name(code), "ok": False}
            row["held"] = code in holds
            row["held_shares"] = int(holds[code]["shares"]) if code in holds else 0
            row["cooling_until"] = cooling.get(code, "")
            row["filters"] = features.entry_filters(self.cfg, profile, row,
                                                    bool(cooling.get(code)))
            out.append(row)
        return out

    def signal_rows(self, profile: str) -> list[dict]:
        return self.universe_rows(profile)

    def min_capital(self, profile: str) -> dict:
        """按当前价格算「一手装得进单只上限」所需的最小本金。"""
        lim = pool.limits(self.cfg, profile)
        ms = float(lim["max_single"])
        worst_code, worst_price = "", 0.0
        for code in pool.universe(self.cfg, profile):
            try:
                price = float(self.hub.price(code))
            except Exception:
                continue
            if price > worst_price:
                worst_code, worst_price = code, price
        lot = worst_price * 100
        return {"profile": profile, "code": worst_code, "name": pool.name(worst_code) if worst_code else "",
                "price": round(worst_price, 3), "lot_value": round(lot, 0),
                "max_single": ms,
                "min_capital": round(lot / ms, 0) if ms else 0.0}

    # ------------------------------------------------------------ 手机端
    def mobile_payload(self, profile: str) -> dict:
        """手机看板一次取全：账户 + 持仓（盘中实时价）+ 订单 + 决策 + 净值。"""
        d = self.dashboard(profile)
        pv = self.portfolio(profile)
        as_of = d["as_of"]
        codes = [p["code"] for p in pv["positions"]]
        try:
            quotes = self.quotes.quotes(codes) if codes else {}
        except Exception:  # noqa: BLE001
            quotes = {}
        rows = []
        mv_live = 0.0
        for p in pv["positions"]:
            q = quotes.get(p["code"]) or {}
            last = float(q.get("last") or p["last"] or p["cost"])
            shares = int(p["shares"])
            value = last * shares
            mv_live += value
            cost_value = float(p["cost"]) * shares
            rows.append({
                "code": p["code"], "name": p["name"], "shares": shares,
                "cost": round(float(p["cost"]), 4), "last": round(last, 4),
                "pct": float(q.get("pct") or 0.0),
                "pnl": round(value - cost_value, 2),
                "pnl_pct": round((value - cost_value) / cost_value, 4) if cost_value else 0.0,
                "days_held": int(p["days_held"]),
                "live": bool(q),
                "weight": 0.0,
            })
        nav_live = float(pv["cash"]) + mv_live
        for r in rows:
            r["weight"] = round((r["last"] * r["shares"]) / nav_live, 4) if nav_live else 0.0

        orders = []
        for o in self.store.open_orders(profile)[:8]:
            if o["status"] not in ("pending", "sent", "submitted", "partial"):
                continue
            orders.append({
                "code": o["code"], "name": o.get("name") or pool.name(o["code"]),
                "side": o["side"], "shares": int(o["shares"]),
                "price": float(o.get("price") or 0),
                "status": {"pending": "待执行", "sent": "待核对", "submitted": "已报单",
                           "partial": "部分成交"}.get(o["status"], o["status"]),
            })

        dec = self.store.decision(as_of, profile) or self.store.last_decision(profile)
        decision = None
        if dec:
            try:
                import json as _json
                targets = _json.loads(dec.get("targets_json") or "[]")
            except Exception:
                targets = []
            decision = {
                "as_of": dec.get("as_of"), "source": dec.get("source") or "llm",
                "confidence": float(dec.get("confidence") or 0),
                "validated": bool(dec.get("validated")),
                "rationale": (dec.get("rationale") or "")[:600],
                "targets": [{"code": t.get("code"), "name": pool.name(str(t.get("code"))),
                             "weight": float(t.get("weight") or 0)} for t in targets],
            }

        yesterday = float(d["nav"]) - float(d["day_pnl"])
        return {
            "ok": True,
            "as_of": as_of,
            "ts": now_cn().strftime("%H:%M:%S"),
            "profile": profile,
            "label": pool.label(self.cfg, profile),
            "mode": self.mode(),
            "nav": round(nav_live, 2),
            "day_pnl": round(nav_live - yesterday, 2),
            "day_pnl_pct": round(nav_live / yesterday - 1.0, 6) if yesterday else 0.0,
            "cash": round(float(pv["cash"]), 2),
            "market_value": round(mv_live, 2),
            "cash_ratio": round(float(pv["cash"]) / nav_live, 4) if nav_live else 1.0,
            "equity_ratio": round(1.0 - float(pv["cash"]) / nav_live, 4) if nav_live else 0.0,
            "positions_n": len(rows),
            "positions": rows,
            "orders": orders,
            "decision": decision,
            "drawdown": d["drawdown"],
            "halted": d["halted"],
            "quotes_live": any(r["live"] for r in rows),
            "nav_series": [{"d": r["as_of"], "v": float(r["nav"])}
                           for r in d["nav_series"][-60:]],
        }

    # ------------------------------------------------------------ 试水单
    def test_buy(self, profile: str, code: str, shares: int,
                 price: float | None = None) -> dict:
        """小额试水买入：跳过趋势门槛，其余硬约束全部校验并留痕。

        用途：策略空仓时，用真钱验证「分析 → 校验 → 下单 → 记账」整条链路。
        """
        cfg = self.cfg
        lim = pool.limits(cfg, profile)
        bcfg = cfg.get("broker", {})
        pv = self.portfolio(profile)
        if price is None or price <= 0:
            try:
                price = float(self.quotes.last(code) or self.hub.price(code))
            except Exception:
                return {"ok": False, "message": "取不到价格", "checks": {}}
        price = float(price)
        shares = int(shares)
        value = price * shares
        fee = max(float(bcfg.get("min_commission", 5.0)),
                  value * float(bcfg.get("commission_rate", 0.00025)))
        held = code in {p["code"] for p in pv["positions"]}
        cooling = self.cooling(profile).get(code) or ""
        checks = {
            "在标的池内": code in pool.universe(cfg, profile),
            "整手": shares > 0 and shares % int(bcfg.get("lot_size", 100)) == 0,
            "单只上限": value / pv["nav"] <= float(lim["max_single"]) + 1e-6 if pv["nav"] else False,
            "持仓数": pv["positions_n"] + (0 if held else 1) <= int(lim["max_positions"]),
            "资金充足": value + fee <= pv["cash"] + 1e-6,
            "未熔断": not self.risk.is_halted(profile, parse_date(self.as_of())),
            "不在冷却期": not (cooling and cooling >= self.as_of()),
        }
        if not all(checks.values()):
            bad = [k for k, v in checks.items() if not v]
            return {"ok": False, "message": "校验未通过：" + "、".join(bad), "checks": checks}

        as_of = self.as_of()
        import time as _t
        cid = f"test:{as_of}:{profile}:{code}:{int(_t.time() * 1000)}"
        oid = self.store.add_order({
            "client_id": cid, "as_of": as_of, "profile": profile, "code": code,
            "name": pool.name(code), "side": "buy", "shares": shares,
            "price": round(price, 4), "status": "pending",
            "reason": f"试水单：跳过趋势门槛，{len(checks)} 项硬约束已校验",
            "note": "test_buy",
        })
        self.store.log_event("INFO", "test_buy", f"{profile} 试水买入 {code} {shares} 股",
                             {"price": price, "value": value, "checks": checks})
        self.invalidate()
        BUS.warn(f"试水单已生成：{pool.name(code)} {shares} 股 @ {price:.3f}"
                 f"（{value:,.0f} 元）")
        return {"ok": True, "order_id": oid, "price": price, "value": round(value, 2),
                "fee": round(fee, 2), "checks": checks, "weight": round(value / pv["nav"], 4)}

    # ------------------------------------------------------------ 账户对接
    def broker_account(self, profile: str) -> dict:
        try:
            acc = self.broker.account(profile)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": str(exc), "cash": 0.0, "available": 0.0,
                    "market_value": 0.0, "total": 0.0, "positions": [],
                    "source": self.broker.name, "ts": now_cn().isoformat()}
        acc.setdefault("broker", self.broker.name)
        acc.setdefault("label", self.broker.label)
        return acc

    def reconcile(self, profile: str) -> dict:
        """券商账户 vs 本地账本对账。"""
        acc = self.broker_account(profile)
        if not acc.get("ok"):
            return {"ok": False, "message": acc.get("message") or "券商账户不可用",
                    "account": acc, "diffs": [], "cash_diff": 0.0}
        if str(acc.get("source") or "") == "ledger":
            # 人工通道读不到券商账户：拿本地账本跟自己对账，永远是"平的"，纯属自欺
            return {"ok": False, "account": acc, "diffs": [], "cash_diff": 0.0,
                    "message": "人工通道读不到券商的真实持仓与现金，无法对账；"
                               "请用「录入券商数据」手工补录，或接 QMT/HTTP 通道"}
        local = self.portfolio(profile)
        local_pos = {p["code"]: p for p in local["positions"]}
        broker_pos = {p["code"]: p for p in acc.get("positions", [])}
        diffs = []
        for code in sorted(set(local_pos) | set(broker_pos)):
            b = int(broker_pos.get(code, {}).get("shares", 0))
            l = int(local_pos.get(code, {}).get("shares", 0))
            if b != l:
                diffs.append({"code": code, "name": pool.name(code),
                              "local": l, "broker": b, "diff": b - l})
        cash_diff = round(float(acc.get("cash", 0)) - float(local["cash"]), 2)
        return {
            "ok": not diffs and abs(cash_diff) < 1.0,
            "message": "" if (not diffs and abs(cash_diff) < 1.0) else "存在差异",
            "cash_broker": round(float(acc.get("cash", 0)), 2),
            "cash_local": round(float(local["cash"]), 2),
            "cash_diff": cash_diff,
            "market_value_broker": round(float(acc.get("market_value", 0)), 2),
            "market_value_local": local["market_value"],
            "diffs": diffs,
            "account": acc,
        }

    def adopt_broker_account(self, profile: str) -> dict:
        """以券商为准修正本地账本（外部成交、手工操作后的必要动作）。"""
        acc = self.broker_account(profile)
        if not acc.get("ok"):
            return {"ok": False, "message": acc.get("message") or "券商账户不可用"}
        if str(acc.get("source") or "") == "ledger":
            # 人工（manual）通道的 account() 只是把本地账本读回来，
            # 「以券商为准」会拿本地数据覆盖本地数据：看起来同步成功，实际什么都没发生。
            return {"ok": False,
                    "message": "人工通道读不到券商真实持仓与现金，「以券商为准」无效。\n"
                               "请用「录入券商数据」手工填写总资产/可用资金，"
                               "或改用 QMT / HTTP 通道。"}
        as_of = now_cn().date().isoformat()   # 对账是「今天」的动作，不是行情日
        kept = {p["code"]: p for p in self.store.positions(profile)}
        broker_codes = set()
        # 整本账一起换：中途失败不能留下「持仓换成券商的、现金还是本地的」
        with self._guard(), self._batch():
            for p in acc.get("positions", []):
                code = p["code"]
                broker_codes.add(code)
                old = kept.get(code, {})
                self.store.upsert_position(
                    profile, code, p.get("name") or pool.name(code), int(p["shares"]),
                    float(p.get("cost") or 0.0), float(p.get("last") or p.get("cost") or 0.0),
                    old.get("entry_date") or as_of,
                    max(float(old.get("peak_price") or 0.0), float(p.get("last") or 0.0),
                        float(p.get("cost") or 0.0)),
                    int(old.get("days_held") or 0))
            for code in set(kept) - broker_codes:
                self.store.remove_position(profile, code)
            self.store.set_cash(profile, float(acc.get("cash", 0.0)))
        self.invalidate()
        BUS.warn(f"{profile} 账本已按券商账户同步",
                 cash=acc.get("cash"), positions=len(broker_codes))
        self.store.log_event("WARN", "sync", f"{profile} 账本按券商同步",
                             {"cash": acc.get("cash"), "positions": len(broker_codes)})
        return {"ok": True, "positions": len(broker_codes), "cash": acc.get("cash")}
