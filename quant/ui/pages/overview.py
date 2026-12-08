"""总览页：净值、风险、持仓、最新决策。"""
from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QProgressBar, QSizePolicy,
                             QVBoxLayout, QWidget)

from ..theme import COL
from ..widgets import (Badge, Card, Chip, DataTable, DetailRow, KpiCard, LineChart, Segmented,
                       money, pct)
from .base import BasePage


class OverviewPage(BasePage):
    title = "总览"
    subtitle = "组合状态、风险与最新决策"
    key = "overview"

    def build(self) -> None:
        self._nav_full: list[dict] = []
        self._nav_range = "6M"
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        # ---------------- KPI
        kpi = QHBoxLayout()
        kpi.setSpacing(12)
        self.k_nav = KpiCard("总资产", "—", accent=COL["accent"])
        self.k_day = KpiCard("今日盈亏", "—", accent=COL["cyan"])
        self.k_total = KpiCard("累计收益", "—", accent=COL["up"])
        self.k_dd = KpiCard("当前回撤", "—", accent=COL["warn"])
        self.k_pos = KpiCard("仓位", "—", accent=COL["purple"])
        for k in (self.k_nav, self.k_day, self.k_total, self.k_dd, self.k_pos):
            kpi.addWidget(k, 1)
        root.addLayout(kpi)

        # ---------------- 净值 + 风险
        mid = QHBoxLayout()
        mid.setSpacing(13)
        chart_card = Card("净值曲线", "")
        self.range_seg = Segmented([("1M", "1月"), ("3M", "3月"), ("6M", "6月"),
                                    ("1Y", "1年"), ("ALL", "全部")])
        self.range_seg.set_current("6M")
        self.range_seg.changed.connect(self._on_range)
        chart_card.add_right(self.range_seg)
        self.chart = LineChart()
        chart_card.add(self.chart, 1)
        self.chart_note = QLabel("—")
        self.chart_note.setObjectName("dim")
        chart_card.add(self.chart_note)
        mid.addWidget(chart_card, 3)

        risk = Card("风险与状态")
        self.b_halt = Badge("正常", "ok")
        risk.add_right(self.b_halt)
        self.r_dd = DetailRow("组合回撤")
        self.r_vol = DetailRow("年化波动")
        self.r_pos = DetailRow("持仓 / 上限")
        self.r_cash = DetailRow("现金比例")
        self.r_cool = DetailRow("冷却标的")
        self.r_data = DetailRow("数据源", mono=False)
        self.r_llm = DetailRow("决策引擎", mono=False)
        for w in (self.r_dd, self.r_vol, self.r_pos, self.r_cash, self.r_cool,
                  self.r_data, self.r_llm):
            risk.add(w)
        self.dd_bar = QProgressBar()
        self.dd_bar.setRange(0, 100)
        self.dd_bar.setTextVisible(False)
        risk.add(self.dd_bar)
        self.halt_note = QLabel("")
        self.halt_note.setWordWrap(True)
        self.halt_note.setObjectName("dim")
        risk.add(self.halt_note)
        risk.body().addStretch(1)
        mid.addWidget(risk, 1)
        root.addLayout(mid, 3)

        # ---------------- 持仓 + 决策
        bottom = QHBoxLayout()
        bottom.setSpacing(13)
        pos_card = Card("当前持仓", "按权重排序")
        self.pos_table = DataTable([("标的", 150), ("权重", 66), ("现价", 74),
                                    ("盈亏", 88), ("持有", 56)], stretch_last=False)
        pos_card.add(self.pos_table, 1)
        bottom.addWidget(pos_card, 3)

        dec_card = Card("最新决策")
        self.b_src = Badge("—", "muted")
        self.dec_mode = Badge("收盘决策", "muted")
        dec_card.add_right(self.b_src)
        dec_card.add_right(self.dec_mode)
        self.dec_meta = QLabel("—")
        self.dec_meta.setObjectName("sub")
        dec_card.add(self.dec_meta)
        self.conf_bar = QProgressBar()
        self.conf_bar.setRange(0, 100)
        self.conf_bar.setTextVisible(False)
        self.conf_bar.setFixedHeight(5)
        dec_card.add(self.conf_bar)
        self.chip_box = QWidget()
        self.chip_lay = QGridLayout(self.chip_box)
        self.chip_lay.setContentsMargins(0, 0, 0, 0)
        self.chip_lay.setSpacing(6)
        dec_card.add(self.chip_box)
        self.ration = QLabel("—")
        self.ration.setWordWrap(True)
        self.ration.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.ration.setStyleSheet(f"color:{COL['text2']}; font-size:12px; line-height:18px;")
        self.ration.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        dec_card.add(self.ration, 1)
        bottom.addWidget(dec_card, 2)
        root.addLayout(bottom, 3)

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        eng = self.app.engine
        p = self.app.profile
        try:
            d = eng.dashboard(p)
        except Exception as exc:  # noqa: BLE001
            self.app.toast(f"读取总览失败：{exc}", "error")
            return
        self._nav_full = d["nav_series"]
        self._render_nav()

        init = d["nav"] - d["total_pnl"]
        self.k_nav.set(money(d["nav"]), f"{d['positions_n']} 只持仓",
                       hint=f"现金 {money(d['cash'])}")
        self.k_day.set(money(d["day_pnl"]), pct(d["day_pnl_pct"]),
                       # 行情没到「今天」时，这一格其实是最近一个交易日的盈亏，
                       # 把日期写出来，别让人以为看的是今天的数
                       hint=f"{d.get('as_of') or '—'} 较上一交易日",
                       delta_color=COL["up"] if d["day_pnl"] >= 0 else COL["down"])
        self.k_total.set(money(d["total_pnl"]), pct(d["total_pnl_pct"]),
                         hint=f"本金 {money(init)}",
                         delta_color=COL["up"] if d["total_pnl"] >= 0 else COL["down"])
        self.k_dd.set(pct(d["drawdown"]), hint=f"峰值 {money(d['peak_nav'])}",
                      delta_color=COL["down"] if d["drawdown"] < -0.05 else COL["text2"])
        self.k_pos.set(f"{d['equity_ratio'] * 100:.0f}%", f"权益仓位",
                       hint=f"现金 {d['cash_ratio'] * 100:.0f}%")

        self.b_halt.set_kind("danger" if d["halted"] else "ok")
        self.b_halt.setText("熔断中" if d["halted"] else "正常")
        self.r_dd.set(pct(d["drawdown"]), COL["down"] if d["drawdown"] < -0.05 else COL["text"])
        vol = self._vol(d["nav_series"])
        self.r_vol.set(f"{vol * 100:.1f}%", COL["warn"] if vol > 0.35 else COL["text"])
        self.r_pos.set(f"{d['positions_n']} / {eng.cfg['profiles'][p]['limits'].get('max_positions', 6)}")
        self.r_cash.set(pct(d["cash_ratio"], 1, sign=False))
        cool = d.get("cooling") or {}
        active = [k for k, v in cool.items() if v >= d["as_of"]]
        self.r_cool.set(f"{len(active)} 只" + (f"（{'、'.join(active)}）" if active else ""))
        data = d.get("data", {})
        srcs = set(data.get("sources", {}).values())
        name_map = {"sina": "新浪", "eastmoney": "东财", "cache": "缓存",
                    "synthetic": "离线合成", None: "", "": ""}
        src_txt = "离线合成" if data.get("degraded") else (
            " / ".join(sorted({name_map.get(s, s) for s in srcs if s})) or "缓存")
        self.r_data.set(f"{src_txt} · {data.get('latest_date') or '—'}")
        self.r_llm.set("DeepSeek 就绪" if d["llm_ready"] else "规则兜底",
                       COL["cyan"] if d["llm_ready"] else COL["warn"])
        dd_fill = max(0, min(100, int(abs(d["drawdown"]) / 0.18 * 100)))
        self.dd_bar.setValue(dd_fill)
        self.dd_bar.setStyleSheet(
            f"QProgressBar::chunk {{ background:{COL['danger'] if dd_fill > 60 else COL['warn']};"
            f" border-radius:3px; }}")
        self.halt_note.setText(f"熔断暂停至 {d['halt_until']}" if d["halted"] else "")

        rows, colors = [], []
        for pos in d["positions"]:
            rows.append([pos["name"], pct(pos["weight"], 1, sign=False), f"{pos['last']:.3f}",
                         pct(pos["pnl_pct"]), f"{pos['days_held']} 天"])
            colors.append([COL["text"], COL["text2"], COL["text"],
                           COL["up"] if pos["pnl_pct"] >= 0 else COL["down"], COL["text3"]])
        self.pos_table.set_rows(rows, colors, align_right={1, 2, 3, 4})

        self._render_decision(d)

    # ------------------------------------------------------------ parts
    def _render_nav(self) -> None:
        n = {"1M": 22, "3M": 64, "6M": 128, "1Y": 250, "ALL": 10000}[self._nav_range]
        rows = self._nav_full[-n:]
        pts = [(r["as_of"], r["nav"]) for r in rows]
        color = COL["cyan"]
        if len(pts) >= 2 and pts[-1][1] >= pts[0][1]:
            color = COL["up"]
        self.chart.set_data(pts, color)
        if len(pts) >= 2:
            chg = pts[-1][1] / pts[0][1] - 1 if pts[0][1] else 0
            self.chart_note.setText(
                f"{pts[0][0]} → {pts[-1][0]}   区间收益 {pct(chg)}   共 {len(pts)} 个交易日")

    def _on_range(self, key: str) -> None:
        self._nav_range = key
        self._render_nav()

    @staticmethod
    def _vol(series: list[dict]) -> float:
        if len(series) < 20:
            return 0.0
        navs = [r["nav"] for r in series]
        rets = [navs[i] / navs[i - 1] - 1 for i in range(1, len(navs)) if navs[i - 1]]
        if len(rets) < 10:
            return 0.0
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return (var ** 0.5) * (252 ** 0.5)

    def _render_decision(self, d: dict) -> None:
        dec = d.get("decision")
        mode = str(d.get("decision_mode") or "close")
        live_dec = d.get("live_decision")
        live_txt = ""
        if live_dec:
            live_txt = f"　实时决策 {str(live_dec.get('created_at') or '')[11:16]}"
        self.dec_mode.setText("实时决策" if mode == "live" else "收盘决策")
        self.dec_mode.set_kind("warn" if mode == "live" else "muted")
        self.dec_mode.setToolTip("实时：盘中用现价重算" if mode == "live"
                                 else "收盘：用最近一个已收盘交易日的数据")
        if not dec:
            self.b_src.setText("无记录")
            self.b_src.set_kind("muted")
            self.dec_meta.setText("尚未产生决策，点击右上角「立即决策」")
            self.ration.setText("—")
            self._clear_chips()
            return
        src = dec.get("source") or "llm"
        kinds = {"llm": ("DeepSeek", "accent"), "rules": ("规则兜底", "warn"),
                 "hold": ("持仓维持", "muted")}
        label, kind = kinds.get(src, (src, "muted"))
        self.b_src.setText(label)
        self.b_src.set_kind(kind)
        ok = bool(dec.get("validated"))
        self.dec_meta.setText(
            f"{dec['as_of']} · {'实时' if dec.get('mode') == 'live' else '收盘'} · "
            f"{dec.get('model', '')} · 置信度 {float(dec.get('confidence') or 0) * 100:.0f}%"
            f" · {'校验通过' if ok else '已拒绝'}{live_txt}")
        self.conf_bar.setValue(int(float(dec.get("confidence") or 0) * 100))
        self._clear_chips()
        import json
        try:
            targets = json.loads(dec.get("targets_json") or "[]")
        except Exception:
            targets = []
        for i, t in enumerate(targets[:6]):
            name = self._name(t["code"])
            chip = Chip(name, pct(t["weight"], 0, sign=False), COL["accent"])
            chip.setToolTip(f"{name} {t['code']} · 目标权重 {t['weight']:.1%}")
            self.chip_lay.addWidget(chip, i // 2, i % 2)
        if not targets:
            self.chip_lay.addWidget(Chip("空仓", "", COL["text3"]), 0, 0)
        text = dec.get("rationale") or ""
        if not ok:
            text = f"拒绝原因：{dec.get('reject_reason')}\n\n{text}"
        self.ration.setText(text)

    def _clear_chips(self) -> None:
        while self.chip_lay.count():
            item = self.chip_lay.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()

    def _name(self, code: str) -> str:
        from ...core.pool import name
        return name(code)
