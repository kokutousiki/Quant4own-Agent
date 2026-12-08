"""回测页：规则策略历史验证。"""
from __future__ import annotations

from datetime import date

from PyQt5.QtCore import QDate, Qt
from PyQt5.QtWidgets import (QComboBox, QDateEdit, QDoubleSpinBox, QHBoxLayout, QLabel,
                             QProgressBar, QPushButton, QVBoxLayout)

from ...core import pool
from ..theme import COL
from ..widgets import BarChart, Card, DataTable, KpiCard, LineChart, pct
from .base import BasePage


class BacktestPage(BasePage):
    title = "回测"
    subtitle = "规则层历史验证（LLM 不参与，避免数据泄漏）"
    key = "backtest"

    def build(self) -> None:
        self._last = None
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        params = Card()
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(QLabel("策略"))
        self.cb_profile = QComboBox()
        # 从 config 动态生成，新增组合（如「激进模式」）无需改这里
        for _p, _d in (self.app.engine.cfg.get("profiles") or {}).items():
            self.cb_profile.addItem(_d.get("label", _p), _p)
        self.cb_profile.setFixedWidth(120)
        row.addWidget(self.cb_profile)
        row.addWidget(QLabel("开始"))
        self.dt_start = QDateEdit(QDate(2019, 1, 1))
        self.dt_start.setCalendarPopup(True)
        self.dt_start.setDisplayFormat("yyyy-MM-dd")
        self.dt_start.setFixedWidth(120)
        row.addWidget(self.dt_start)
        row.addWidget(QLabel("结束"))
        self.dt_end = QDateEdit(QDate.currentDate())
        self.dt_end.setCalendarPopup(True)
        self.dt_end.setDisplayFormat("yyyy-MM-dd")
        self.dt_end.setFixedWidth(120)
        row.addWidget(self.dt_end)
        row.addWidget(QLabel("本金"))
        self.sp_capital = QDoubleSpinBox()
        self.sp_capital.setRange(10000, 100_000_000)
        self.sp_capital.setDecimals(0)
        self.sp_capital.setSingleStep(10000)
        self.sp_capital.setValue(100000)
        self.sp_capital.setFixedWidth(120)
        row.addWidget(self.sp_capital)
        row.addStretch(1)
        self.bar = QProgressBar()
        self.bar.setFixedWidth(160)
        self.bar.setVisible(False)
        row.addWidget(self.bar)
        self.btn_run = QPushButton("运行回测")
        self.btn_run.setObjectName("primary")
        row.addWidget(self.btn_run)
        params.add_layout(row)
        root.addWidget(params)

        kpi = QHBoxLayout()
        kpi.setSpacing(12)
        self.k_ret = KpiCard("累计收益", "—", accent=COL["up"])
        self.k_cagr = KpiCard("年化收益", "—", accent=COL["cyan"])
        self.k_dd = KpiCard("最大回撤", "—", accent=COL["danger"])
        self.k_sharpe = KpiCard("夏普", "—", accent=COL["accent"])
        self.k_win = KpiCard("胜率", "—", accent=COL["warn"])
        self.k_trades = KpiCard("交易笔数", "—", accent=COL["purple"])
        for k in (self.k_ret, self.k_cagr, self.k_dd, self.k_sharpe, self.k_win, self.k_trades):
            kpi.addWidget(k, 1)
        root.addLayout(kpi)

        mid = QHBoxLayout()
        mid.setSpacing(13)
        nav_card = Card("净值曲线", "次日开盘成交，含佣金与滑点")
        self.chart = LineChart()
        nav_card.add(self.chart, 1)
        mid.addWidget(nav_card, 3)
        mon_card = Card("月度收益")
        self.monthly = BarChart()
        mon_card.add(self.monthly, 1)
        mid.addWidget(mon_card, 1)
        root.addLayout(mid, 3)

        trade_card = Card("交易明细", "最近 300 笔")
        self.trades = DataTable([("入场", 100), ("出场", 104), ("标的", 152), ("原因", 108),
                                 ("持有", 58), ("收益", 76), ("盈亏", 92)], stretch_last=False)
        trade_card.add(self.trades, 1)
        root.addWidget(trade_card, 2)

        self.btn_run.clicked.connect(self._run)

    def refresh(self) -> None:
        if self._last:
            self._render(self._last)

    def _run(self) -> None:
        profile = self.cb_profile.currentData()
        start = self.dt_start.date().toString("yyyy-MM-dd")
        end = self.dt_end.date().toString("yyyy-MM-dd")
        capital = float(self.sp_capital.value())
        cfg = self.app.engine.cfg
        hub = self.app.engine.hub
        self.btn_run.setEnabled(False)
        self.bar.setVisible(True)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)

        def run():
            from ...backtest.engine import BacktestEngine
            return BacktestEngine(cfg, hub).run(profile, start, end, capital)

        def done(res):
            self.btn_run.setEnabled(True)
            self.bar.setVisible(False)
            self._last = res
            self._render(res)
            self.toast(f"回测完成：{res['start']} ~ {res['end']}", "ok")

        def err(msg, tb):
            self.btn_run.setEnabled(True)
            self.bar.setVisible(False)
            self.app.toast(f"回测失败：{msg}", "error")

        def prog(i, total, label):
            self.bar.setMaximum(max(1, total))
            self.bar.setValue(i)

        self.app.run_bg(f"bt:{profile}", run, done, err, on_progress=prog, busy="回测中")

    def _render(self, r: dict) -> None:
        self.k_ret.set(pct(r["total_return"]),
                       delta_color=COL["up"] if r["total_return"] >= 0 else COL["down"],
                       hint=f"{r['start']} ~ {r['end']}")
        self.k_cagr.set(pct(r["cagr"]), hint=f"{r['days']} 交易日")
        self.k_dd.set(pct(r["max_drawdown"]), delta_color=COL["down"],
                      hint=f"波动 {r['volatility'] * 100:.1f}%")
        self.k_sharpe.set(f"{r['sharpe']:.2f}", hint=f"卡玛 {r['calmar']:.2f}")
        self.k_win.set(f"{r['win_rate'] * 100:.0f}%",
                       hint=f"均持有 {r['avg_hold_days']:.0f} 日")
        self.k_trades.set(f"{r['trades']} 笔", hint=f"暴露 {r['exposure'] * 100:.0f}%")
        pts = [(x["date"], x["nav"]) for x in r["nav_series"]]
        color = COL["up"] if r["total_return"] >= 0 else COL["down"]
        self.chart.set_data(pts, color)
        self.monthly.set_data([(m["month"], m["ret"]) for m in r["monthly"]])
        rows, colors = [], []
        for t in reversed(r.get("trade_list", [])[-60:]):
            rows.append([t["entry"], t["exit"], f"{pool.name(t['code'])} {t['code']}",
                         t["reason"], f"{t['days']} 天", pct(t["ret"]), f"{t['pnl']:+,.0f}"])
            colors.append([COL["text3"], COL["text3"], COL["text"], COL["text2"],
                           COL["text3"], COL["up"] if t["ret"] >= 0 else COL["down"],
                           COL["up"] if t["pnl"] >= 0 else COL["down"]])
        self.trades.set_rows(rows, colors, align_right={4, 5, 6})
        _idx = self.cb_profile.findData(r["profile"])
        if _idx >= 0:
            self.cb_profile.setCurrentIndex(_idx)
