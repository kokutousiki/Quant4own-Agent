"""每日调度：08:10 决策兜底 → 08:30 更新 → 08:40 订单 → 09:35 执行
→ 15:05 结算 → 15:10 信号 → 15:30 快照+复核 → 15:35 收盘后决策 → 18:05 决策修复。

决策是**按数据就绪触发**，不是按死钟点：15:35 等到「当天 K 线到位」才跑，
到 16:45 还没到就明确放弃并告警（绝不拿昨天的 bar 出一份"今天"的决策）；
18:05 只做修复（缺决策 / 被拒 / 上一版是兜底）；08:10 兜底防「昨晚电脑没开」。

幂等：每个任务每天只跑一次（meta 记录），重复触发直接跳过。
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta

from ..config import load_config
from ..core import pool
from ..guard import validator
from ..util import BUS, ensure_utf8_stdio, now_cn


class Scheduler:
    def __init__(self, engine, notifier=None) -> None:
        self.engine = engine
        self.cfg = engine.cfg
        self.store = engine.store
        self.notifier = notifier or engine.notifier

    # ------------------------------------------------------------ jobs
    def jobs(self) -> list[dict]:
        return list(self.cfg.get("schedule", {}).get("jobs", []))

    def _key(self, job_id: str, day: str) -> str:
        return f"job:{job_id}:{day}"

    def last_run(self, job_id: str, day: str):
        return self.store.get_meta(self._key(job_id, day))

    def _mark(self, job_id: str, day: str) -> None:
        self.store.set_meta(self._key(job_id, day), now_cn().isoformat())

    # 任务到点后的补跑宽限（分钟）：执行类任务宽限很短，避免收盘后补跑去报单
    GRACE_MIN = {"morning": 240, "orders": 180, "execute": 8, "settle": 180,
                 "signal": 240, "snapshot": 300,
                 "decide_e": 240, "decide_repair": 240, "decide_m": 40, "decide": 240}

    # 需要「数据就绪」才允许跑的任务：行情没到就等，等过了窗口就明确放弃（并告警），
    # 绝不拿昨天的 bar 出一份"今天"的决策。
    READY_JOBS = {"decide_e": "today_bar"}
    RETRY_MIN = {"decide_e": 70}      # 15:35 起最多等到 16:45

    def _bar_ready(self, job_id: str, now: datetime) -> bool:
        if job_id != "decide_e":
            return True
        try:
            # 用传进来的 now 判断，不要用 now_cn()：due(now) 允许用模拟时间驱动，
            # 两处取不同时钟会让「今天」在测试/补跑时对不上。
            return str(self.engine.as_of()) >= now.date().isoformat()
        except Exception:  # noqa: BLE001
            return False

    def _skip_job(self, job: dict, day: str, reason: str) -> None:
        """把任务标记成「今天主动跳过」，避免每 20 秒重试，同时留下可查的证据。"""
        self.store.set_meta(self._key(job["id"], day), f"skipped:{now_cn().isoformat()}")
        BUS.warn(f"任务 {job['id']} 今日跳过：{reason}")
        self.store.log_event("WARN", "job", f"{job['id']} 跳过：{reason}", {"job": job["id"]})
        try:
            self.notifier.send("WARN", f"{job['label']}未执行", reason)
        except Exception:  # noqa: BLE001
            pass

    def due(self, now: datetime | None = None) -> list[dict]:
        now = now or now_cn()
        if not self.cfg.get("schedule", {}).get("enabled", True):
            return []
        try:
            if not self.engine.is_trading_day(now.date()):
                return []          # 周末/节假日不空跑行情与决策
        except Exception:
            pass
        day = now.date().isoformat()
        out = []
        for job in self.jobs():
            hh, mm = job["time"].split(":")
            due_at = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
            grace = int(self.GRACE_MIN.get(job["id"], 60))
            expired = now > due_at + timedelta(minutes=grace)
            if not (due_at <= now and not expired and not self.last_run(job["id"], day)):
                continue
            if not self._bar_ready(job["id"], now):
                wait_until = due_at + timedelta(minutes=int(self.RETRY_MIN.get(job["id"], 0)))
                if now > wait_until:
                    self._skip_job(job, day,
                                   f"行情未就绪：最新只到 {self.engine.as_of()}（今天 {day}），"
                                   f"今天不做决策，等明早 08:10 的兜底任务")
                continue
            out.append(job)
        return out

    # ------------------------------------------------------------ run
    def run_job(self, job_id: str, force: bool = False) -> dict:
        day = now_cn().date().isoformat()
        if not force and self.last_run(job_id, day):
            return {"job": job_id, "skipped": True, "reason": "今日已执行"}
        try:
            result = self._dispatch(job_id)
            self._mark(job_id, day)
            self.store.log_event("INFO", "job", f"任务 {job_id} 完成", {"result": _brief(result)})
            return {"job": job_id, "ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            BUS.error(f"任务 {job_id} 失败: {exc}")
            self.notifier.send("ERROR", f"任务失败 {job_id}", str(exc)[:200])
            self.store.log_event("ERROR", "job", f"任务 {job_id} 失败: {exc}")
            return {"job": job_id, "ok": False, "error": str(exc)}

    def _dispatch(self, job_id: str) -> dict:
        eng = self.engine
        if job_id == "morning":
            return eng.update_market()
        if job_id == "orders":
            return self._ensure_orders()
        if job_id == "execute":
            auto_robot = bool((eng.cfg.get("rpa") or {}).get("auto_run", False))
            out = {}
            for p in eng.profiles():
                # force=False：必须让 broker.auto_execute 这个开关真正生效。
                # 早先这里传 force=True，QMT 通道会绕过「自动执行」开关直接报单，
                # 用户在设置页关掉开关也拦不住 09:35 的自动下单。
                r = eng.execute(p, force=False, robot=auto_robot)
                out[p] = {"executed": r["executed"], "skipped": r.get("skipped", ""),
                          "robot": bool(r.get("robot"))}
            return out
        if job_id == "settle":
            # 15:05 结算必须用「今天」的收盘价。若当天没补过行情，latest_date
            # 还停在昨天，结算会把昨天的净值重算一遍、今天的 NAV 根本不落库。
            eng.update_market()
            return {p: {"nav": eng.settle(p)["nav"]} for p in eng.profiles()}
        if job_id == "signal":
            return {p: len(eng.signal_rows(p)) for p in eng.profiles()}
        if job_id == "snapshot":
            # 15:30 复核：15:05 结算用的那根当日 K 线，数据源可能还在修正
            # （收盘价/成交量延迟补齐）。这里再把当天的 bar 抓一次并重算净值；
            # 结算本身幂等（持有天数按 settled_day 推进，同日不会重复 +1）。
            rebuilt = eng.update_market(refresh_today=True)
            for p in eng.profiles():
                try:
                    eng.settle(p)
                except Exception as exc:  # noqa: BLE001
                    BUS.warn(f"{p} 收盘复核结算失败：{exc}")
            out = {p: eng.build_snapshot(p)["regime"] for p in eng.profiles()}
            out["_refresh"] = {"updated": len(rebuilt.get("updated") or [])}
            return out
        if job_id in ("decide_e", "decide_m", "decide"):
            # 收盘后 / 开盘前的主决策：先补一次行情，再确认数据真的到了
            eng.update_market()
            return self._decide_profiles("all")
        if job_id == "decide_repair":
            # 18:05 只做「修复」：缺决策、被拒、或首次是兜底时才重跑。
            # 已有有效 LLM 决策就不再打扰，避免一晚上来回改单。
            return self._decide_profiles("repair")
        raise ValueError(f"未知任务 {job_id}")

    def _decide_reason(self, profile: str, mode: str) -> str:
        """该组合现在要不要跑决策；返回空串表示不用跑。"""
        as_of = self.engine.as_of()
        dec = self.store.decision(as_of, profile)
        if mode == "all":
            return "决策" if not dec else ""
        if dec is None:
            return "补决策（当日缺失）"
        if not int(dec.get("validated") or 0):
            return "补决策（上一版被校验拒绝）"
        src = str(dec.get("source") or "")
        if src != "llm" and self.engine.agent.available():
            return f"补决策（上一版是 {src} 兜底，模型已可用）"
        return ""

    def _decide_profiles(self, mode: str) -> dict:
        eng = self.engine
        today = now_cn().date().isoformat()
        latest = eng.as_of()
        if latest < today:
            # 行情没到就决策，as_of 会停在昨天、命中"昨日已有决策"直接返回缓存，
            # 表现为「今天什么都没发生」。必须留痕，不能静默空转。
            BUS.warn(f"行情最新只到 {latest}（今天 {today}），决策将基于该日数据，"
                     f"请检查数据源或手动补行情")
            self.store.log_event("WARN", "job", f"decide: 行情滞后 {latest} < {today}")
        out = {}
        for p in eng.profiles():
            why = self._decide_reason(p, mode)
            if not why:
                out[p] = "已有当日有效决策，跳过"
                continue
            d = eng.decide(p, mode="close")
            out[p] = {"ok": d["ok"], "orders": len(d.get("orders", [])),
                      "cached": d.get("cached", False), "why": why}
        return out

    def _ensure_orders(self) -> dict:
        """08:40：确保「当前决策」的订单已经落进待执行队列（幂等）。

        decide 在 18:05 通常已经把订单建好了，这里是补漏：进程若在「存决策」
        与「建订单」之间退出、或订单被误删，早盘能自动补回来。补单沿用决策
        自己的 as_of 拼 client_id，和 decide 建的单是同一批，不会重复。
        """
        eng = self.engine
        as_of = eng.as_of()
        out = {}
        for p in eng.profiles():
            dec = self.store.decision(as_of, p) or self.store.last_decision(p, as_of)
            if not dec:
                out[p] = "无决策"
                continue
            existing = [o for o in self.store.orders(p, 100)
                        if o["as_of"] == dec["as_of"]
                        and o["status"] in ("pending", "sent", "submitted", "partial")]
            try:
                targets = json.loads(dec.get("targets_json") or "[]")
            except Exception:  # noqa: BLE001
                targets = []
            if not dec.get("validated") or not targets:
                out[p] = f"已有 {len(existing)} 笔待执行" if existing else "决策无可执行目标"
                continue
            pv = eng.portfolio(p, dec["as_of"])
            snap = self.store.snapshot(dec["as_of"], p) or eng.build_snapshot(
                p, dec["as_of"], with_news=False, save=False)
            plan = validator.make_orders(eng.cfg, p, snap, pv, targets, dec["as_of"])
            have = {o.get("client_id") for o in existing}
            added = 0
            for o in plan["orders"]:
                cid = f"{dec['as_of']}:{p}:{o['code']}:{o['side']}"
                if cid in have:
                    continue    # 这一腿已经在队列里，不能因为「还有别的腿」就整批跳过
                self.store.add_order({
                    "client_id": cid, "as_of": dec["as_of"], "profile": p, "code": o["code"],
                    "name": o.get("name"), "side": o["side"], "shares": int(o["shares"]),
                    "price": float(o["price"]), "status": "pending",
                    "reason": (o.get("reason") or "") + "（08:40 补单）",
                    "note": "ensure_orders",
                })
                added += 1
            out[p] = (f"补充生成 {added} 笔" if added
                      else f"已有 {len(existing)} 笔待执行，无需补单")
        return out

    def tick(self, now: datetime | None = None) -> list[dict]:
        results = []
        for job in self.due(now):
            BUS.info(f"调度触发：{job['label']}（{job['time']}）")
            results.append(self.run_job(job["id"]))
        return results


def _brief(obj) -> dict:
    if isinstance(obj, dict):
        return {k: (v if isinstance(v, (int, float, str, bool)) else _brief(v)) for k, v in list(obj.items())[:6]}
    if isinstance(obj, list):
        return {"count": len(obj)}
    return {"value": str(obj)[:80]}


def main() -> int:
    ensure_utf8_stdio()
    ap = argparse.ArgumentParser(description="量化系统调度器")
    ap.add_argument("--once", action="store_true", help="立刻按今日时间表跑一遍到期任务")
    ap.add_argument("--job", help="只跑指定任务 id")
    ap.add_argument("--loop", action="store_true", help="常驻循环（每 20 秒检查）")
    args = ap.parse_args()

    from .engine import Engine
    eng = Engine(load_config())
    sch = Scheduler(eng)
    if args.job:
        print(sch.run_job(args.job, force=True))
        return 0
    if args.loop:
        print("调度器已启动，Ctrl+C 退出")
        while True:
            for r in sch.tick():
                print(r)
            time.sleep(20)
    for r in sch.tick():
        print(r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
