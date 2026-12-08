"""决策页：历史决策、快照摘要、校验明细。"""
from __future__ import annotations

import json

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                             QVBoxLayout, QWidget)

from ...core import pool
from ..theme import COL
from ..widgets import Badge, Card, DataTable, DetailRow, pct
from .base import BasePage


class DecisionsPage(BasePage):
    title = "决策"
    subtitle = "可追溯的 LLM / 规则决策与校验记录"
    key = "decisions"

    def build(self) -> None:
        self._items: list[dict] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        bar = QHBoxLayout()
        self.hint = QLabel("—")
        self.hint.setObjectName("sub")
        bar.addWidget(self.hint)
        bar.addStretch(1)
        self.btn_pipeline = QPushButton("运行今日流水线")
        # 两个按钮 = 两种口径，点哪个就用哪种，不受设置里的默认口径影响
        self.btn_live = QPushButton("立即决策 · 实时")
        self.btn_close = QPushButton("立即决策 · 收盘")
        self.btn_close.setObjectName("primary")
        self.btn_live.setToolTip("用当前现价当作今天的收盘价重算；只在交易时段可用")
        self.btn_close.setToolTip("用最近一个已收盘交易日的数据决策；次日开盘执行")
        bar.addWidget(self.btn_pipeline)
        bar.addWidget(self.btn_live)
        bar.addWidget(self.btn_close)
        root.addLayout(bar)

        body = QHBoxLayout()
        body.setSpacing(13)
        left = Card("决策历史", "点击查看详情")
        self.table = DataTable([("日期", 94), ("口径", 56), ("来源", 74), ("模型", 84),
                                ("置信度", 58), ("校验", 50), ("订单", 44)],
                               stretch_last=False)
        self.table.selection_changed.connect(self._on_select)
        left.add(self.table, 1)
        body.addWidget(left, 3)

        right = Card("决策详情")
        self.badge_src = Badge("—", "muted")
        self.badge_ok = Badge("—", "muted")
        right.add_right(self.badge_ok)
        right.add_right(self.badge_src)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        self.detail = QWidget()
        self.detail_lay = QVBoxLayout(self.detail)
        self.detail_lay.setContentsMargins(0, 0, 6, 0)
        self.detail_lay.setSpacing(9)
        self.scroll.setWidget(self.detail)
        right.add(self.scroll, 1)
        body.addWidget(right, 4)
        root.addLayout(body, 1)

        self.btn_live.clicked.connect(lambda: self._decide("live"))
        self.btn_close.clicked.connect(lambda: self._decide("close"))
        self.btn_pipeline.clicked.connect(self._pipeline)

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        p = self.app.profile
        items = self.app.store.decisions(p, 80)
        self._items = items
        rows, colors = [], []
        for d in items:
            src = d.get("source") or "llm"
            label = {"llm": "DeepSeek", "rules": "规则基线", "hold": "持仓维持"}.get(src, src)
            ok = bool(d.get("validated"))
            model = d.get("model") or "—"
            if model.startswith("rule-engine"):
                model = "规则引擎"
            mode = str(d.get("mode") or "close")
            rows.append([d["as_of"], "实时" if mode == "live" else "收盘", label, model,
                         f"{float(d.get('confidence') or 0) * 100:.0f}%",
                         "通过" if ok else "拒绝",
                         str(len(json.loads(d.get("targets_json") or "[]")))])
            colors.append([COL["text"],
                           COL["warn"] if mode == "live" else COL["text3"],
                           COL["cyan"] if src == "llm" else COL["warn"],
                           COL["text3"], COL["text2"],
                           COL["cyan"] if ok else COL["down"], COL["text2"]])
        self.table.set_rows(rows, colors, align_right={4, 6})
        tip = ""
        if len(items) == 1:
            tip = "　（只有 1 条：账户被重置过，或程序没在每天收盘后运行；每个交易日只生成 1 条）"
        mode = "收盘"
        try:
            if self.app.engine.decision_mode() == "live":
                mode = "实时"
        except Exception:  # noqa: BLE001
            pass
        self.hint.setText(f"{pool.label(self.app.engine.cfg, p)} · 共 {len(items)} 条决策记录 · "
                          f"自动调度按「{mode}」口径跑{tip}")
        self._refresh_buttons()
        if items:
            self.table.selectRow(0)
        else:
            self._render(None)

    # ------------------------------------------------------------ actions
    def _refresh_buttons(self) -> None:
        """实时按钮只在交易时段可用；收盘按钮任何时候都能点。"""
        busy = bool(getattr(self, "_deciding", False))
        try:
            in_win = self.app.engine.in_trading_window()
        except Exception:  # noqa: BLE001
            in_win = False
        self.btn_live.setEnabled(in_win and not busy)
        self.btn_close.setEnabled(not busy)
        self.btn_live.setToolTip(
            "用当前现价当作今天的收盘价重算" if in_win
            else "非交易时段：实时决策需要盘中价格，收盘后请用「收盘」按钮")

    def _decide(self, mode: str = "close") -> None:
        mode = "live" if str(mode).lower() == "live" else "close"
        label = "实时" if mode == "live" else "收盘"
        p = self.app.profile
        self._deciding = True
        self._refresh_buttons()

        def done(res):
            self._deciding = False
            self._refresh_buttons()
            if res.get("skipped"):
                self.toast(str(res["skipped"]), "warn")
                return
            notes = [n for n in (res.get("notes") or []) if n.get("level") in ("WARN", "ERROR")]
            if res.get("cached"):
                self.toast(f"{label}决策：该交易日已有同口径决策（用「重新决策」可强制重算）", "info")
            elif res.get("ok"):
                n = len(res.get("orders", []))
                if notes:
                    self.toast(f"{label}决策：" + notes[0].get("text", "")[:70], "warn")
                else:
                    self.toast(f"{label}决策完成 · 校验通过 · 生成 {n} 笔订单", "ok")
            else:
                reasons = "；".join(res.get("validation", {}).get("reasons", [])[:2])
                self.toast(f"{label}决策被拒绝：{reasons or '见详情'}", "warn")
            self.refresh()
            self.app.refresh_all()
            if mode == "live":
                self._place_live(res)
            else:
                self._auto_place(res)

        def err(msg, tb):
            self._deciding = False
            self.btn_close.setEnabled(True)
            self._refresh_buttons()
            self.app.toast(f"{label}决策失败：{msg}", "error")

        started = self.app.run_bg(f"decide:{p}",
                                  lambda: self.app.engine.decide(p, force=True, mode=mode),
                                  done, err, busy=f"{label}决策中")
        if started is False:
            # 任务没起来（上一次决策还在跑）→ 立刻把按钮放开，别让界面卡死
            self._deciding = False
            self.btn_close.setEnabled(True)
            self._refresh_buttons()

    def _place_live(self, res: dict) -> None:
        """实时决策出单后：只有开了「实时决策自动提交」才直接报单。"""
        if not res or not res.get("ok") or not res.get("orders"):
            return
        eng = self.app.engine
        if not bool((eng.cfg.get("decision") or {}).get("live_auto_execute", False)):
            self.toast(f"实时决策已生成 {len(res.get('orders') or [])} 笔订单，"
                       f"去「订单」页执行；设置里可开「实时决策出单后立即提交」", "info")
            return
        p = self.app.profile
        use_robot = eng.broker.name == "manual"
        self.toast("按「实时决策自动提交」报单…", "info")
        self.app.run_bg("auto-order", lambda: eng.execute(p, force=True, robot=use_robot),
                        lambda r: (self.toast(r.get("robot", {}).get("message", "")
                                              or r.get("skipped", "") or "已提交", "ok"),
                                   self.refresh(), self.app.refresh_all()),
                        busy="实时下单")

    def _auto_place(self, res: dict) -> None:
        """开了「自动下单」且在交易时段：决策一出来就把订单打进客户端。"""
        if not res or not res.get("ok") or not res.get("orders"):
            return
        cfg = self.app.engine.cfg
        if not (cfg.get("rpa") or {}).get("auto_run"):
            return
        eng = self.app.engine
        if not eng.in_trading_window():
            self.toast("已生成订单，但当前不在交易时段，09:35 会自动下单", "info")
            return
        p = self.app.profile
        self.toast("按「自动下单」把订单打进客户端…", "info")
        # force=False：必须让 broker.auto_execute 这个开关继续生效（QMT 通道下
        # force=True 等于绕开用户在设置里关掉的「自动执行」）。robot 只在人工通道用。
        use_robot = eng.broker.name == "manual"
        self.app.run_bg("auto-order", lambda: eng.execute(p, force=False, robot=use_robot),
                        lambda r: (self.toast(r.get("robot", {}).get("message", "")
                                              or r.get("skipped", "") or "已提交", "ok"),
                                   self.refresh(), self.app.refresh_all()),
                        busy="自动下单")

    def _pipeline(self) -> None:
        p = self.app.profile
        self.btn_pipeline.setEnabled(False)

        def done(res):
            self.btn_pipeline.setEnabled(True)
            ok = all(s["ok"] for s in res["steps"])
            self.toast("今日流水线完成" if ok else "流水线部分失败，见日志", "ok" if ok else "warn")
            self.refresh()
            self.app.refresh_all()

        def err(msg, tb):
            self.btn_pipeline.setEnabled(True)
            self.app.toast(f"流水线失败：{msg}", "error")

        self.app.run_bg(f"pipeline:{p}", lambda: self.app.engine.run_day(p),
                        done, err, busy="运行流水线")

    # ------------------------------------------------------------ detail
    def _on_select(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        i = rows[0].row()
        if 0 <= i < len(self._items):
            self._render(self._items[i])

    def _render(self, d: dict | None) -> None:
        while self.detail_lay.count():
            item = self.detail_lay.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        if not d:
            self.badge_src.setText("无记录")
            self.badge_ok.setText("—")
            lab = QLabel("还没有决策记录。点击右上角「立即决策」生成第一条。")
            lab.setWordWrap(True)
            lab.setStyleSheet(f"color:{COL['text3']};")
            self.detail_lay.addWidget(lab)
            self.detail_lay.addStretch(1)
            return
        src = d.get("source") or "llm"
        label, kind = {"llm": ("DeepSeek", "accent"), "rules": ("规则基线", "warn"),
                       "hold": ("持仓维持", "muted")}.get(src, (src, "muted"))
        self.badge_src.setText(label)
        self.badge_src.set_kind(kind)
        ok = bool(d.get("validated"))
        self.badge_ok.setText("校验通过" if ok else "校验拒绝")
        self.badge_ok.set_kind("ok" if ok else "danger")

        head = QLabel(f"{d['as_of']} · {'实时' if d.get('mode') == 'live' else '收盘'} · "
                      f"{d.get('model') or '—'} · prompt {d.get('prompt_ver') or '—'}")
        head.setStyleSheet("font-size:13px; font-weight:600;")
        self.detail_lay.addWidget(head)
        sub = QLabel(f"快照指纹 {d.get('snapshot_hash') or '—'}   ·   注入经验 "
                     f"{len(json.loads(d.get('injected_lesson_ids') or '[]'))} 条")
        sub.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        self.detail_lay.addWidget(sub)

        conf = DetailRow("置信度")
        conf.set(f"{float(d.get('confidence') or 0) * 100:.0f}%")
        tok = DetailRow("Token（入/出）")
        tok.set(f"{d.get('tokens_in') or 0} / {d.get('tokens_out') or 0}")
        cost = DetailRow("本次成本")
        cost.set(f"¥{float(d.get('cost') or 0):.4f}")
        for w in (conf, tok, cost):
            self.detail_lay.addWidget(w)

        if not ok:
            rej = QLabel(f"拒绝原因：{d.get('reject_reason') or '—'}")
            rej.setWordWrap(True)
            rej.setStyleSheet(f"color:{COL['down']}; background:#131A22; border:1px solid #1F3A30;"
                              f" border-radius:6px; padding:8px;")
            self.detail_lay.addWidget(rej)

        sec = QLabel("目标组合")
        sec.setStyleSheet(f"color:{COL['text3']}; font-size:11px; margin-top:4px;")
        self.detail_lay.addWidget(sec)
        try:
            targets = json.loads(d.get("targets_json") or "[]")
        except Exception:
            targets = []
        if targets:
            for t in targets:
                row = DetailRow(f"{pool.name(t['code'])} {t['code']}")
                row.set(pct(t["weight"], 1, sign=False), COL["accent"])
                self.detail_lay.addWidget(row)
            cash = DetailRow("现金")
            cash.set(pct(float(d.get("cash") or 0), 1, sign=False), COL["text3"])
            self.detail_lay.addWidget(cash)
        else:
            self.detail_lay.addWidget(QLabel("空仓"))

        sec2 = QLabel("决策理由")
        sec2.setStyleSheet(f"color:{COL['text3']}; font-size:11px; margin-top:4px;")
        self.detail_lay.addWidget(sec2)
        rationale = QLabel(d.get("rationale") or "—")
        rationale.setWordWrap(True)
        rationale.setStyleSheet(f"color:{COL['text']}; font-size:12px; line-height:19px;")
        self.detail_lay.addWidget(rationale)

        risks = json.loads(d.get("key_risks_json") or "[]")
        if risks:
            sec3 = QLabel("主要风险")
            sec3.setStyleSheet(f"color:{COL['text3']}; font-size:11px; margin-top:4px;")
            self.detail_lay.addWidget(sec3)
            for r in risks:
                lab = QLabel(f"· {r}")
                lab.setWordWrap(True)
                lab.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
                self.detail_lay.addWidget(lab)

        cr = d.get("change_reason")
        if cr:
            sec4 = QLabel("与上次相比")
            sec4.setStyleSheet(f"color:{COL['text3']}; font-size:11px; margin-top:4px;")
            self.detail_lay.addWidget(sec4)
            lab = QLabel(cr)
            lab.setWordWrap(True)
            lab.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
            self.detail_lay.addWidget(lab)
        self.detail_lay.addStretch(1)
