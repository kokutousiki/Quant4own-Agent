"""持仓页：明细、资产构成、手工交易与结算。"""
from __future__ import annotations

from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                             QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                             QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout,
                             QWidget)

from ...util import now_cn
from ..theme import COL
from ..widgets import (Badge, Card, DataTable, DetailRow, DonutChart, KpiCard, money, pct)
from .base import BasePage


class TradeDialog(QDialog):
    def __init__(self, name: str, code: str, side: str, last: float,
                 max_shares: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{'买入' if side == 'buy' else '卖出'} {name}")
        self.setMinimumWidth(360)
        self.side = side
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        head = QLabel(f"{name}  {code}")
        head.setStyleSheet("font-size:15px; font-weight:600;")
        lay.addWidget(head)
        form = QFormLayout()
        form.setSpacing(10)
        self.price = QDoubleSpinBox()
        self.price.setRange(0.0, 10000)
        self.price.setDecimals(3)
        self.price.setSingleStep(0.001)
        self.price.setSpecialValueText("未获取")
        self.price.setValue(max(0.0, float(last or 0)))
        self.shares = QSpinBox()
        if side == "sell":
            # 卖出允许小于 100 股（零股只能一次卖完），上限就是持仓量，
            # 不能再把它夹到 ≥100：持仓 40 股时会被记成卖出 100 股。
            top = max(1, int(max_shares))
            self.shares.setRange(1, top)
            self.shares.setSingleStep(100)
            self.shares.setValue(min(100, top))
        else:
            self.shares.setRange(100, 10_000_000)
            self.shares.setSingleStep(100)
            self.shares.setValue(100)
        form.addRow("成交价", self.price)
        form.addRow("股数", self.shares)
        lay.addLayout(form)
        self.amount = QLabel("—")
        self.amount.setStyleSheet(f"color:{COL['text2']};")
        lay.addWidget(self.amount)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("确认")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.shares.valueChanged.connect(self._calc)
        self.price.valueChanged.connect(self._calc)
        self._calc()

    def accept(self) -> None:
        if self.price.value() <= 0:
            QMessageBox.warning(self, "价格无效", "请先填写真实成交价。")
            return
        super().accept()

    def _calc(self) -> None:
        v = self.price.value() * self.shares.value()
        self.amount.setText(f"成交金额约 ¥{v:,.2f}   费用约 ¥{max(5.0, v * 0.00025):,.2f}")

    def values(self) -> tuple[float, int]:
        return self.price.value(), self.shares.value()


class ManualOrderDialog(QDialog):
    """手动下单：选标的 → 填价格股数 → 点确定即记入账本（人工通道）。"""

    def __init__(self, engine, side: str = "buy", parent=None) -> None:
        super().__init__(parent)
        from ...core import pool
        self.engine = engine
        self.side = side
        self.setWindowTitle("手动买入" if side == "buy" else "手动卖出")
        self.setMinimumWidth(400)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(11)

        profile = engine.profiles()[0]
        self.codes = pool.universe(engine.cfg, profile)
        form = QFormLayout()
        form.setSpacing(9)
        self.cb_code = QComboBox()
        for c in self.codes:
            price = self._price(c)
            self.cb_code.addItem(f"{pool.name(c)}  {c}   {price:.3f}", c)
        self.price = QDoubleSpinBox()
        self.price.setRange(0.0, 10000)
        self.price.setDecimals(3)
        self.price.setSingleStep(0.001)
        self.price.setSpecialValueText("未获取")
        self.shares = QSpinBox()
        self.shares.setRange(100, 1_000_000)
        self.shares.setSingleStep(100)
        self.shares.setValue(100)
        form.addRow("标的", self.cb_code)
        form.addRow("成交价", self.price)
        form.addRow("股数（100 的整数倍）", self.shares)
        lay.addLayout(form)

        self.summary = QLabel("—")
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
        lay.addWidget(self.summary)

        tip = QLabel("确认后按上面的价格直接记入账本；真实成交请以券商回报为准。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        lay.addWidget(tip)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("确认成交")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.cb_code.currentIndexChanged.connect(self._on_code)
        self.price.valueChanged.connect(self._calc)
        self.shares.valueChanged.connect(self._calc)
        self._on_code()

    def _price(self, code: str) -> float:
        """取最新价；取不到返回 0，绝不拿 1.0 之类假价格填进成交价。"""
        try:
            px = float(self.engine.hub.price(code))
            return px if px > 0 else 0.0
        except Exception:
            return 0.0

    def _on_code(self) -> None:
        code = self.cb_code.currentData()
        self.price.setValue(self._price(code))
        self._calc()

    def accept(self) -> None:
        # 价格无效时不许「确认成交」：早先取价失败回落 1.0，会把成本价和现金一起记错
        if self.price.value() <= 0:
            QMessageBox.warning(self, "价格无效", "取不到最新价，请先手工输入真实成交价。")
            return
        super().accept()

    def _calc(self) -> None:
        value = self.price.value() * self.shares.value()
        fee = max(float(self.engine.cfg["broker"].get("min_commission", 5.0)),
                  value * float(self.engine.cfg["broker"].get("commission_rate", 0.00025)))
        self.summary.setText(
            f"成交金额 ¥{value:,.2f} · 费用约 ¥{fee:,.2f} · 合计 ¥{value + fee:,.2f}")

    def values(self) -> tuple[str, str, int, float]:
        return (self.cb_code.currentData(), self.side,
                int(self.shares.value()), float(self.price.value()))


class BrokerInputDialog(QDialog):
    """按券商客户端显示，录入总资产与可用资金（manual 通道读不到券商账户）。"""

    def __init__(self, total: float = 0.0, cash: float = 0.0, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("录入券商账户数据")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        tip = QLabel("打开金长江「资金股份」页，照着填总资产与可用资金。\n"
                     "这只用于显示与对账，不改本地账本。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        f = QFormLayout()
        f.setSpacing(9)
        self.e_total = QLineEdit(f"{total:.2f}" if total else "")
        self.e_total.setPlaceholderText("例如 495.30")
        self.e_cash = QLineEdit(f"{cash:.2f}" if cash else "")
        self.e_cash.setPlaceholderText("例如 302.40")
        f.addRow("总资产", self.e_total)
        f.addRow("可用资金", self.e_cash)
        lay.addLayout(f)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> tuple[float, float | None]:
        def num(txt: str):
            txt = (txt or "").strip().replace(",", "")
            if not txt:
                return None
            try:
                return float(txt)
            except ValueError:  # noqa: BLE001
                return None

        total = num(self.e_total.text())
        return (total if total is not None else 0.0, num(self.e_cash.text()))


class PositionsPage(BasePage):
    title = "总持仓"
    subtitle = "所有账户（账本）的持仓汇总；「账户」列即账本名"
    key = "positions"

    def build(self) -> None:
        self._acc: dict | None = None
        self._acc_ts: float = 0.0
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.chk_live = QCheckBox("实时行情")
        self.chk_live.setToolTip("勾选后每 5 秒用盘口价刷新持仓市值/盈亏（只显示，不写账本）")
        self.chk_live.stateChanged.connect(lambda _: self.refresh())
        self.lab_live = QLabel("收盘价（勾「实时」看盘口价）")
        self.lab_live.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        bar.addWidget(self.chk_live)
        bar.addWidget(self.lab_live)
        bar.addStretch(1)
        root.addLayout(bar)

        kpi = QHBoxLayout()
        kpi.setSpacing(12)
        self.k_mv = KpiCard("持仓市值", "—", accent=COL["accent"])
        self.k_cash = KpiCard("可用现金", "—", accent=COL["cyan"])
        self.k_pnl = KpiCard("浮动盈亏", "—", accent=COL["up"])
        self.k_n = KpiCard("持仓只数", "—", accent=COL["purple"])
        for k in (self.k_mv, self.k_cash, self.k_pnl, self.k_n):
            kpi.addWidget(k, 1)
        root.addLayout(kpi)

        body = QHBoxLayout()
        body.setSpacing(13)
        table_card = Card("持仓明细（全部账户）", "双击一行可直接卖出；「账户」列表示这笔持仓记在哪个账本")
        self.table = DataTable([("账户", 88), ("标的", 116), ("代码", 58), ("份额", 70),
                                ("成本", 56), ("现价", 70), ("市值", 82), ("盈亏", 92),
                                ("权重", 54), ("持有", 58), ("峰值回撤", 60)],
                               stretch_last=False)
        self.table.doubleClicked.connect(self._on_row_double)
        table_card.add(self.table, 1)
        body.addWidget(table_card, 4)

        side = QVBoxLayout()
        side.setSpacing(13)
        acc_card = Card("券商账户", "真实资金与持仓")
        self.b_acc = Badge("—", "muted")
        acc_card.add_right(self.b_acc)
        self.a_cash = DetailRow("券商现金")
        self.a_mv = DetailRow("券商市值")
        self.a_total = DetailRow("券商总资产")
        self.a_diff = DetailRow("对账")
        for w in (self.a_total, self.a_cash, self.a_mv, self.a_diff):
            acc_card.add(w)
        acc_btns = QGridLayout()
        acc_btns.setSpacing(7)
        self.btn_acc_refresh = QPushButton("刷新")
        self.btn_acc_input = QPushButton("录入券商数据")
        self.btn_acc_sync = QPushButton("以券商为准")
        self.btn_acc_refresh.clicked.connect(lambda: self._fetch_account(force=True))
        self.btn_acc_input.clicked.connect(self._input_account)
        self.btn_acc_sync.clicked.connect(self._sync_account)
        acc_btns.addWidget(self.btn_acc_refresh, 0, 0)
        acc_btns.addWidget(self.btn_acc_input, 0, 1)
        acc_btns.addWidget(self.btn_acc_sync, 1, 0, 1, 2)
        acc_card.add_layout(acc_btns)
        side.addWidget(acc_card)

        alloc = Card("资产构成")
        self.donut = DonutChart()
        self.donut.setMinimumHeight(150)
        alloc.add(self.donut, 1)

        act = Card("操作")
        self.r_eq = DetailRow("权益仓位")
        self.r_def = DetailRow("防御仓位")
        self.r_cash2 = DetailRow("现金")
        self.r_dd = DetailRow("组合回撤")
        for w in (self.r_eq, self.r_def, self.r_cash2, self.r_dd):
            act.add(w)
        btns = QGridLayout()
        btns.setSpacing(7)
        self.btn_settle = QPushButton("收盘结算")
        self.btn_risk = QPushButton("风控检查")
        self.btn_buy = QPushButton("手动买入")
        self.btn_sell = QPushButton("卖出选中")
        self.btn_flat = QPushButton("全部清仓")
        self.btn_flat.setObjectName("danger")
        btns.addWidget(self.btn_settle, 0, 0)
        btns.addWidget(self.btn_risk, 0, 1)
        btns.addWidget(self.btn_buy, 1, 0)
        btns.addWidget(self.btn_sell, 1, 1)
        btns.addWidget(self.btn_flat, 2, 0, 1, 2)
        act.add_layout(btns)
        act.body().addStretch(1)
        side.addWidget(act)
        side.addWidget(alloc, 1)
        side.addStretch(1)
        side_wrap = QWidget()
        side_wrap.setLayout(side)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        scroll.setWidget(side_wrap)
        body.addWidget(scroll, 2)
        root.addLayout(body, 1)

        self.btn_settle.clicked.connect(self._settle)
        self.btn_risk.clicked.connect(self._risk)
        self.btn_buy.clicked.connect(self._manual_buy)
        self.btn_sell.clicked.connect(self._sell_selected)
        self.btn_flat.clicked.connect(self._flatten)
        # 注意：btn_acc_refresh / btn_acc_sync 已在上面连接过。
        # 这里再连一次会让「以券商为准」弹出两次确认、可能跑两次 adopt。

        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        """勾了「实时行情」且处于交易时段时，每 5 秒刷一次盘口价。"""
        if not self.isVisible():
            return          # 切到别的页面就别再占着线程和网络了
        if not getattr(self, "chk_live", None) or not self.chk_live.isChecked():
            return
        try:
            if not self.app.engine.in_trading_window():
                return
        except Exception:  # noqa: BLE001
            return
        self.refresh()

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        want_live = self.chk_live.isChecked()
        try:
            pv = self.app.engine.all_positions(live=want_live)
        except Exception as exc:  # noqa: BLE001
            self.app.toast(f"读取持仓失败：{exc}", "error")
            return
        self._pv = pv
        live_on = bool(pv.get("live"))
        if want_live and not live_on and pv["positions_n"]:
            self.lab_live.setText("实时价取不到，显示收盘价")
            self.lab_live.setStyleSheet(f"color:{COL['warn']}; font-size:11px;")
        elif live_on:
            self.lab_live.setText(f"实时 · {now_cn():%H:%M:%S} 刷新（不入账）")
            self.lab_live.setStyleSheet(f"color:{COL['cyan']}; font-size:11px;")
        else:
            self.lab_live.setText("收盘价（勾「实时」看盘口价）")
            self.lab_live.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        self.k_mv.set(money(pv["market_value"]),
                      "实时" if live_on else f"@{pv['as_of'] if pv.get('as_of') else ''}".strip())
        self.k_cash.set(money(pv["cash"]))
        rows, colors = [], []
        for pos in pv["positions"]:
            price_txt = f"{pos['last']:.3f}" + (" •" if pos.get("live") else "")
            rows.append([pos.get("account", "—"), pos["name"], pos["code"],
                         f"{pos['shares']:,}", f"{pos['cost']:.3f}", price_txt,
                         f"{pos['market_value']:,.0f}",
                         f"{pos['pnl']:+,.0f} ({pct(pos['pnl_pct'], 1, sign=False)})",
                         pct(pos["weight"], 1, sign=False), f"{pos['days_held']} 天",
                         pct(pos["peak_dd"], 1, sign=False)])
            colors.append([COL["text2"], COL["text"], COL["text3"], COL["text"], COL["text2"],
                           COL["cyan"] if pos.get("live") else COL["text"],
                           COL["text"], COL["up"] if pos["pnl"] >= 0 else COL["down"],
                           COL["text2"], COL["text3"],
                           COL["down"] if pos["peak_dd"] < -0.08 else COL["text3"]])
        self.table.set_rows(rows, colors, align_right={3, 4, 5, 6, 7, 8, 9, 10})
        total_pnl = sum(x["pnl"] for x in pv["positions"])
        self.k_pnl.set(f"¥{total_pnl:+,.2f}", delta_color=COL["up"] if total_pnl >= 0 else COL["down"])
        n_led = len(pv.get("ledgers") or [])
        self.k_n.set(f"{pv['positions_n']} 只", f"跨 {n_led} 个账本")

        eq_mv = sum(x["market_value"] for x in pv["positions"] if not x["defensive"])
        df_mv = sum(x["market_value"] for x in pv["positions"] if x["defensive"])
        eng = self.app.engine
        bs = eng.broker_snapshot()
        live_chan = eng.broker.name in ("qmt", "http")
        if bs and not live_chan:
            # 总资产以券商（金长江）为准：市值按账本里的权益/防御结构等比例放大到券商市值
            nav_d = float(bs.get("total") or 0)
            cb = bs.get("cash")
            cb = float(cb) if cb is not None else max(0.0, nav_d - (eq_mv + df_mv))
            mv_b = max(0.0, nav_d - cb)
            k = (mv_b / (eq_mv + df_mv)) if (eq_mv + df_mv) > 0 else 0.0
            eq, df, cash_d = eq_mv * k, df_mv * k, cb
            cap_label = "总资产（券商）"
        else:
            nav_d = pv["nav"] or 1
            eq, df, cash_d = eq_mv, df_mv, pv["cash"]
            cap_label = "总资产（账本）"
        cash_ratio = (cash_d / nav_d) if nav_d > 0 else 0.0
        segs = []
        if eq > 0:
            segs.append(("权益", eq / nav_d if nav_d else 0.0, COL["accent"]))
        if df > 0:
            segs.append(("防御", df / nav_d if nav_d else 0.0, COL["warn"]))
        segs.append(("现金", cash_ratio, COL["text3"]))
        self.donut.set_data(segs, cap_label, f"{nav_d:,.0f}")
        self.r_eq.set(pct(eq / nav_d if nav_d else 0.0, 1, sign=False))
        self.r_def.set(pct(df / nav_d if nav_d else 0.0, 1, sign=False))
        self.r_cash2.set(pct(cash_ratio, 1, sign=False))
        # 总持仓没有单一「组合回撤」，这里显示主账本的回撤作为参考
        dd = 0.0
        try:
            main = self.app.engine.profiles()[0]
            dd = float(self.app.engine.portfolio(main)["drawdown"])
        except Exception:  # noqa: BLE001
            dd = 0.0
        self.r_dd.set(pct(dd), COL["down"] if dd < -0.05 else COL["text"])
        self._render_account(self._acc)
        self._fetch_account()

    # ------------------------------------------------------------ 券商账户
    def _fetch_account(self, force: bool = False) -> None:
        import time
        eng = self.app.engine
        if eng.broker.name == "manual":
            # manual 通道的 account() 只是本地账本口径，读不到券商；直接用录入值渲染
            self._render_account(None)
            return
        if not force and self._acc is not None and time.time() - self._acc_ts < 8:
            return
        p = self.app.profile
        if self.app.tasks.is_running(f"acc:{p}"):
            return
        self.app.tasks.run(f"acc:{p}", lambda: eng.broker_account(p),
                           on_done=self._on_account)

    def _on_account(self, acc: dict) -> None:
        import time
        self._acc = acc
        self._acc_ts = time.time()
        self._render_account(acc)

    def _render_account(self, acc: dict | None) -> None:
        pv = getattr(self, "_pv", {"cash": 0.0, "market_value": 0.0, "nav": 0.0,
                                   "positions": []})
        eng = self.app.engine
        live = eng.broker.name in ("qmt", "http")
        if not live:
            # manual 通道：总资产以「录入的券商数据」为准，绝不拿本地账本冒充券商
            bs = eng.broker_snapshot()
            self.btn_acc_sync.setEnabled(False)
            if not bs:
                self.b_acc.setText("未录入")
                self.b_acc.set_kind("warn")
                self.a_total.set("—")
                self.a_cash.set("—")
                self.a_mv.set("—")
                self.a_diff.set("点「录入券商数据」按金长江显示填写", COL["warn"])
                return
            total = float(bs.get("total") or 0)
            cash_b = bs.get("cash")
            cash_b = float(cash_b) if cash_b is not None else None
            mv_b = (total - cash_b) if cash_b is not None else None
            self.b_acc.setText("券商(手动)")
            self.b_acc.set_kind("ok")
            self.a_total.set(money(total))
            self.a_cash.set(money(cash_b) if cash_b is not None else "—")
            self.a_mv.set(money(mv_b) if mv_b is not None else "—")
            local = float(pv.get("nav") or 0)
            diff = total - local
            when = str(bs.get("at") or "")[:16].replace("T", " ")
            self.a_diff.set(f"差 {diff:+,.2f}（账本 {local:,.2f}）· {when}",
                            COL["cyan"] if abs(diff) < 1.0 else COL["warn"])
            return
        if not acc:
            self.b_acc.setText("读取中")
            self.b_acc.set_kind("muted")
            self.a_cash.set("—")
            self.a_mv.set("—")
            self.a_total.set("—")
            self.a_diff.set(f"本地账本 · {eng.broker.label}", COL["text3"])
            self.btn_acc_sync.setEnabled(False)
            return
        if not acc.get("ok"):
            self.b_acc.setText("未连接")
            self.b_acc.set_kind("warn")
            self.a_cash.set("—")
            self.a_mv.set("—")
            self.a_total.set("—")
            self.a_diff.set(str(acc.get("message") or "账户不可用")[:36], COL["warn"])
            self.btn_acc_sync.setEnabled(False)
            return
        self.b_acc.setText(str(acc.get("source") or eng.broker.name).upper())
        self.b_acc.set_kind("ok" if live else "muted")
        self.a_cash.set(money(float(acc.get("cash") or 0)))
        self.a_mv.set(money(float(acc.get("market_value") or 0)))
        self.a_total.set(money(float(acc.get("total") or 0)))
        broker_pos = {x["code"]: int(x["shares"]) for x in acc.get("positions", [])}
        local_pos = {x["code"]: int(x["shares"]) for x in pv.get("positions", [])}
        diffs = sum(1 for c in set(broker_pos) | set(local_pos)
                    if broker_pos.get(c, 0) != local_pos.get(c, 0))
        cash_diff = float(acc.get("cash") or 0) - float(pv.get("cash") or 0)
        if diffs or abs(cash_diff) > 1.0:
            self.a_diff.set(f"差异 {diffs} 项 · 现金 {cash_diff:+,.0f}", COL["warn"])
        else:
            self.a_diff.set("与本地账本一致", COL["cyan"])
        self.btn_acc_sync.setEnabled(live)

    def _input_account(self) -> None:
        bs = self.app.engine.broker_snapshot() or {}
        dlg = BrokerInputDialog(float(bs.get("total") or 0),
                                float(bs.get("cash") or 0), self)
        if dlg.exec_() != QDialog.Accepted:
            return
        total, cash = dlg.values()
        if total <= 0:
            self.toast("总资产要大于 0（请照抄金长江显示的总资产）", "warn")
            return
        snap = self.app.engine.set_broker_snapshot(total, cash)
        self.toast(f"已录入券商数据：总资产 ¥{snap['total']:,.2f}", "ok")
        self.refresh()
        self.app.refresh_all()

    def _sync_account(self) -> None:
        p = self.app.profile
        if QMessageBox.question(
                self, "以券商为准",
                "将用券商账户的现金与持仓覆盖本地账本（历史成交记录保留）。\n\n继续？") != QMessageBox.Yes:
            return
        def done(r: dict) -> None:
            self._acc = None
            if not r.get("ok"):
                # 人工通道读不到券商账户，这里会返回拒绝：不能再显示"已同步"
                self.toast(r.get("message") or "同步失败", "warn")
                self.refresh()
                return
            self.toast(f"已同步：{r.get('positions', 0)} 只持仓，现金 ¥{r.get('cash', 0):,.2f}", "ok")
            self.refresh()
            self.app.refresh_all()

        self.app.run_bg(f"syncacc:{p}", lambda: self.app.engine.adopt_broker_account(p),
                        done, busy="同步账户")

    # ------------------------------------------------------------ actions
    def _settle(self) -> None:
        p = self.app.profile
        self.app.run_bg(f"settle:{p}", lambda: self.app.engine.settle(p),
                        lambda r: (self.toast(f"结算完成 · 净值 ¥{r['nav']:,.2f}", "ok"),
                                   self.refresh(), self.app.refresh_all()),
                        busy="结算中")

    def _risk(self) -> None:
        p = self.app.profile
        def done(res):
            notes = res.notes if res else []
            if not notes:
                self.toast("风控检查通过，无触发项", "ok")
            else:
                QMessageBox.warning(self, "风控检查",
                                    "\n".join(f"· {n['text']}" for n in notes))
            self.refresh()
        self.app.run_bg(f"risk:{p}", lambda: self.app.engine.risk_check(p),
                        done, busy="风控检查")

    def _on_row_double(self, index) -> None:
        self._sell_row(index.row())

    def _manual_buy(self) -> None:
        dlg = ManualOrderDialog(self.app.engine, "buy", self)
        if dlg.exec_() != QDialog.Accepted:
            return
        code, side, shares, price = dlg.values()
        p = self.app.profile
        res = self.app.engine.manual_trade(p, code, side, shares, price)
        if res.get("ok"):
            self.toast(f"已买入 {code} {shares} 股 @ {price:.3f}", "ok")
            self.refresh()
            self.app.refresh_all()
        else:
            self.toast(res.get("message", "买入失败"), "error")

    def _sell_selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.toast("先选中一行持仓", "warn")
            return
        self._sell_row(rows[0].row())

    def _sell_row(self, row: int) -> None:
        if row < 0 or row >= len(getattr(self, "_pv", {}).get("positions", [])):
            return
        pos = self._pv["positions"][row]
        dlg = TradeDialog(pos["name"], pos["code"], "sell", pos["last"], pos["shares"], self)
        if dlg.exec_() != QDialog.Accepted:
            return
        price, shares = dlg.values()
        p = pos.get("profile") or self.app.profile
        res = self.app.engine.manual_trade(p, pos["code"], "sell", shares, price)
        if res.get("ok"):
            self.toast(f"已卖出 {pos['name']} {shares} 股 @ {price:.3f}", "ok")
            self.refresh()
            self.app.refresh_all()
        else:
            self.toast(res.get("message", "卖出失败"), "error")

    def _flatten(self) -> None:
        positions = getattr(self, "_pv", {}).get("positions", [])
        if not positions:
            self.toast("当前没有持仓", "warn")
            return
        if QMessageBox.question(self, "全部清仓",
                                f"确认以最新价卖出全部 {len(positions)} 只标的？") != QMessageBox.Yes:
            return
        groups: dict[str, list[tuple]] = {}
        for pos in positions:
            groups.setdefault(pos.get("profile") or self.app.profile, []).append(
                (pos["code"], pos["shares"], pos["last"]))

        def run():
            ok = fail = 0
            for prof, items in groups.items():
                for code, shares, price in items:
                    res = self.app.engine.manual_trade(prof, code, "sell", shares, price)
                    ok += 1 if res.get("ok") else 0
                    fail += 0 if res.get("ok") else 1
            return ok, fail

        def done(res):
            ok, fail = res
            self.toast(f"清仓完成：成功 {ok} 只，失败 {fail} 只", "ok" if not fail else "warn")
            self.refresh()
            self.app.refresh_all()

        p = self.app.profile
        self.app.run_bg(f"flatten:{p}", run, done, busy="全部清仓")
