"""周度复盘与经验沉淀（§8.3）。

周五/周六运行：汇总近 N 日决策结果 → 生成候选经验 → 证据≥5 转 active。
纯规则归因，不调用 LLM，可解释、可追溯；若配置了 LLM 可另行开启。
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from ..core import pool
from ..util import BUS, iso, today_cn


class WeeklyReview:
    def __init__(self, cfg: dict, store) -> None:
        self.cfg = cfg
        self.store = store

    def run(self, profile: str | None = None, lookback_days: int = 14,
            dry_run: bool = False) -> dict:
        profiles = [profile] if profile else list(self.cfg["profiles"].keys())
        created: list[dict] = []
        promoted: list[dict] = []
        previews: list[dict] = []
        stats: dict[str, dict] = {}
        for p in profiles:
            decisions = [d for d in self.store.decisions(p, limit=60)
                         if d["as_of"] >= (today_cn() - timedelta(days=lookback_days)).isoformat()]
            if not decisions:
                continue
            wins, losses, rets = 0, 0, []
            for d in decisions:
                rows = self.store._q("SELECT * FROM outcomes WHERE decision_id=?", (d["id"],))
                if not rows:
                    continue
                r = float(rows[0]["ret"] or 0.0)
                rets.append(r)
                if r > 0:
                    wins += 1
                elif r < 0:
                    losses += 1
                # r == 0（横盘/未变动）既不算赢也不算输，不能塞进 losses
            n = wins + losses
            if n == 0:
                continue
            win_rate = wins / n
            avg_ret = sum(rets) / len(rets)
            regime = self._dominant_regime(p, [d["as_of"] for d in decisions])
            stats[p] = {"decisions": len(decisions), "outcomes": n, "win_rate": win_rate,
                        "avg_ret": avg_ret, "regime": regime}

            cands = self._candidates(p, regime, win_rate, avg_ret, n)
            for c in cands:
                hit = self.store._q(
                    "SELECT * FROM lessons WHERE condition=? AND action=? AND regime=?",
                    (c["condition"], c["action"], c["regime"]))
                if hit:
                    ex = hit[0]
                    # 去重：同一批 outcome 不能每点一次「周度归因」就再累加一遍证据，
                    # 否则点两次就能把候选经验刷到 active 并注入 LLM prompt
                    try:
                        seen_ids = {str(x) for x in json.loads(ex.get("source_ids") or "[]")}
                    except Exception:  # noqa: BLE001
                        seen_ids = set()
                    new_ids = [str(d["id"]) for d in decisions if str(d["id"]) not in seen_ids]
                    if not new_ids:
                        continue
                    if dry_run:
                        previews.append({"action": "update", "id": ex["id"],
                                         "condition": c["condition"],
                                         "would_evidence": int(ex["evidence_n"]) + len(new_ids)})
                        continue
                    new_n = int(ex["evidence_n"]) + len(new_ids)
                    conf = self._confidence(new_n, win_rate)
                    self.store.update_lesson(
                        int(ex["id"]), evidence_n=new_n, win_rate=win_rate,
                        avg_ret=avg_ret, confidence=conf,
                        status="active" if new_n >= 5 else ex["status"],
                        source_ids=json.dumps((list(seen_ids) + new_ids)[-60:], ensure_ascii=False))
                    if new_n >= 5 and ex["status"] != "active":
                        promoted.append({"id": ex["id"], "condition": c["condition"]})
                else:
                    if dry_run:
                        previews.append({"action": "create", "condition": c["condition"],
                                         "would_evidence": n})
                        continue
                    lid = self.store.add_lesson({**c, "evidence_n": n, "win_rate": win_rate,
                                                 "avg_ret": avg_ret,
                                                 "status": "active" if n >= 5 else "candidate",
                                                 "confidence": self._confidence(n, win_rate),
                                                 "source_ids": [d["id"] for d in decisions][:20]})
                    created.append({"id": lid, **c, "evidence_n": n})
                    if n >= 5:
                        promoted.append({"id": lid, "condition": c["condition"]})
        if not dry_run and (created or promoted):
            self.store.log_event("INFO", "weekly", f"周度复盘：新增 {len(created)} 条，晋升 {len(promoted)} 条")
        BUS.info(f"周度复盘完成：新增经验 {len(created)} 条，转 active {len(promoted)} 条")
        return {"profiles": profiles, "stats": stats, "created": created,
                "promoted": promoted, "previews": previews, "dry_run": dry_run}

    def _dominant_regime(self, profile: str, as_of_list: list[str]) -> str:
        counts: dict[str, int] = {}
        for d in as_of_list:
            snap = self.store.snapshot(d, profile)
            if snap:
                counts[snap.get("regime", "unknown")] = counts.get(snap.get("regime", "unknown"), 0) + 1
        if not counts:
            return "ALL"
        return max(counts, key=counts.get)

    @staticmethod
    def _confidence(n: int, win_rate: float) -> float:
        base = 0.4 + min(0.4, n / 25.0)
        return round(min(0.95, base * (0.6 + win_rate * 0.8)), 4)

    def _candidates(self, profile: str, regime: str, win_rate: float,
                    avg_ret: float, n: int) -> list[dict]:
        pname = pool.label(self.cfg, profile)
        out: list[dict] = []
        if avg_ret < 0 and win_rate < 0.5:
            out.append({
                "valid_from": iso(today_cn()), "regime": regime, "scope": profile,
                "condition": f"{pname}在 {regime} 状态下按当前规则开仓",
                "action": "把新开仓的权益额度打 7 折，并优先选择 rel_strength 更高的标的",
            })
            out.append({
                "valid_from": iso(today_cn()), "regime": regime, "scope": profile,
                "condition": f"{pname}连续出现负收益决策",
                "action": "暂停加仓，只做减仓与止损，直到出现 2 次正收益决策",
            })
        elif win_rate >= 0.5:
            out.append({
                "valid_from": iso(today_cn()), "regime": regime, "scope": profile,
                "condition": f"{pname}在 {regime} 状态下按当前规则开仓",
                "action": "维持当前打分权重与调仓带，不做参数扰动",
            })
        if pool.kind(self.cfg, profile) == "aggressive" and avg_ret < -0.01:
            out.append({
                "valid_from": iso(today_cn()), "regime": regime, "scope": profile,
                "condition": "趋势跟随在震荡/下行 regime 中频繁止损",
                "action": "把入场条件里的 rel_strength 阈值从 0 提高到 0.01，并延长冷却期到 8 日",
            })
        return out[:5]
