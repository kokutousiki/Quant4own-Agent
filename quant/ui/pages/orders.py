"""订单页：下单清单、执行、成交回填。"""
from __future__ import annotations

import csv
from datetime import datetime

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QDoubleSpinBox,
                             QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                             QSpinBox, QVBoxLayout)

from ...core import pool
from ..theme import COL
from ..widgets import Badge, Card, DataTable, KpiCard, money
from .base import BasePage

STATUS_CN = {"pending": "待执行", "sent": "待核对", "submitted": "已报单",
             "partial": "部分成交", "filled": "已成交", "rejected": "已拒绝",
             "cancelled": "已撤销", "expired": "已作废"}
STATUS_KIND = {"pending": "warn", "sent": "warn", "submitted": "info", "partial": "info",
               "filled": "ok", "rejected": "danger", "cancelled": "muted",
               "expired": "muted"}


class FillDialog(QDialog):
    def __init__(self, order: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("回填成交")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        side = "买入" if order["side"] == "buy" else "卖出"
        head = QLabel(f"{side} {order.get('name') or order['code']}  {order['shares']:,} 股")
        head.setStyleSheet("font-size:15px; font-weight:600;")
        lay.addWidget(head)
        tip = QLabel("在你自己的券商客户端成交后，把真实成交价与股数填回这里。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{COL['text3']}; font-size:12px;")
        lay.addWidget(tip)
        from PyQt5.QtWidgets import QFormLayout
        form = QFormLayout()
        form.setSpacing(10)
        self.price = QDoubleSpinBox()
        self.price.setRange(0.001, 10000)
        self.price.setDecimals(3)
        self.price.setSingleStep(0.001)
        self.price.setValue(float(order.get("price") or 0))
        self.shares = QSpinBox()
        self.shares.setRange(1, 10_000_000)
        self.shares.setSingleStep(100)
        self.shares.setValue(int(order.get("shares") or 0))
        form.addRow("成交价", self.price)
        form.addRow("成交股数", self.shares)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("确认回填")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> tuple[float, int]:
        return self.price.value(), self.shares.value()


class OrdersPage(BasePage):
    title = "订单"
    subtitle = "下单清单与成交回填"
    key = "orders"

    def build(self) -> None:
        self._orders: list[dict] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        kpi = QHBoxLayout()
        kpi.setSpacing(12)
        self.k_pending = KpiCard("待执行", "—", accent=COL["warn"])
        self.k_filled = KpiCard("今日成交", "—", accent=COL["cyan"])
        self.k_rejected = KpiCard("拒绝/撤销", "—", accent=COL["danger"])
        self.k_amount = KpiCard("今日成交额", "—", accent=COL["accent"])
        for k in (self.k_pending, self.k_filled, self.k_rejected, self.k_amount):
            kpi.addWidget(k, 1)
        root.addLayout(kpi)

        bar = QHBoxLayout()
        self.hint = QLabel("—")
        self.hint.setObjectName("sub")
        bar.addWidget(self.hint)
        bar.addStretch(1)
        self.btn_exec = QPushButton("执行待下单")
        self.btn_exec.setObjectName("primary")
        self.btn_fill = QPushButton("回填成交")
        self.btn_fill_now = QPushButton("按现价成交")
        self.btn_cancel = QPushButton("撤销")
        self.btn_export = QPushButton("导出清单")
        self.btn_robot = QPushButton("下单机器人")
        for b in (self.btn_exec, self.btn_fill, self.btn_fill_now, self.btn_cancel,
                  self.btn_export, self.btn_robot):
            bar.addWidget(b)
        root.addLayout(bar)

        card = Card("订单列表", "人工通道：执行后请在券商端下单，再回填成交")
        self.table = DataTable([("时间", 128), ("标的", 150), ("代码", 76), ("方向", 62),
                                ("股数", 76), ("价格", 70), ("金额", 96), ("状态", 74),
                                ("说明", 240)], stretch_last=False)
        self.table.doubleClicked.connect(lambda _: self._fill())
        card.add(self.table, 1)
        root.addWidget(card, 1)

        self.btn_exec.clicked.connect(self._execute)
        self.btn_fill.clicked.connect(self._fill)
        self.btn_fill_now.clicked.connect(lambda: self._fill_now(False))
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_export.clicked.connect(self._export)
        self.btn_robot.clicked.connect(self._robot)

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        p = self.app.profile
        orders = self.app.store.orders(p, 300)
        self._orders = orders
        rows, colors = [], []
        for o in orders:
            side = "买入" if o["side"] == "buy" else "卖出"
            amt = float(o.get("filled_price") or o.get("price") or 0) * int(o.get("filled_shares") or o["shares"])
            rows.append([(o.get("created_at") or "")[5:16].replace("T", " "),
                         o.get("name") or pool.name(o["code"]), o["code"],
                         side, f"{int(o['shares']):,}", f"{float(o.get('price') or 0):.3f}",
                         f"{amt:,.0f}", STATUS_CN.get(o["status"], o["status"]),
                         (o.get("note") or o.get("reason") or "")[:40]])
            colors.append([COL["text3"], COL["text"], COL["text3"],
                           COL["up"] if o["side"] == "buy" else COL["down"],
                           COL["text"], COL["text2"], COL["text"],
                           COL["warn"] if o["status"] in ("pending", "sent") else
                           COL["cyan"] if o["status"] in ("filled", "submitted") else
                           COL["down"] if o["status"] == "rejected" else COL["text3"],
                           COL["text3"]])
        self.table.set_rows(rows, colors, align_right={4, 5, 6})
        today = self.app.engine.as_of()
        pending = [o for o in orders if o["status"] in ("pending", "sent", "submitted", "partial")]
        filled_today = [o for o in orders if o["status"] == "filled" and (o.get("filled_at") or "").startswith(today)]
        rejected = [o for o in orders if o["status"] in ("rejected", "cancelled")]
        amount = sum(float(o.get("filled_price") or 0) * int(o.get("filled_shares") or 0) for o in filled_today)
        self.k_pending.set(f"{len(pending)} 笔", hint=f"最近交易日 {today}")
        self.k_filled.set(f"{len(filled_today)} 笔", money(amount))
        self.k_rejected.set(f"{len(rejected)} 笔")
        self.k_amount.set(money(amount))
        self.hint.setText(f"通道：{self.app.engine.broker.label} · 共 {len(orders)} 条记录")
        # 按钮语义跟随「自动下单」开关，避免"勾了自动还要手点"的困惑
        auto = bool((self.app.engine.cfg.get("rpa") or {}).get("auto_run", False))
        manual = self.app.engine.broker.name == "manual"
        if auto and manual:
            self.btn_exec.setText("执行并自动下单")
            self.btn_exec.setToolTip("按「自动下单」把订单用键盘机器人打进券商客户端；"
                                     "非交易时段只会生成清单")
        else:
            self.btn_exec.setText("执行待下单")
            self.btn_exec.setToolTip("人工通道：把订单标为已报单并生成清单，"
                                     "你在券商客户端下单后回来「回填成交」")

    # ------------------------------------------------------------ actions
    def _selected(self) -> dict | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        i = rows[0].row()
        return self._orders[i] if 0 <= i < len(self._orders) else None

    def _execute(self) -> None:
        p = self.app.profile
        eng = self.app.engine
        pending = [o for o in self._orders if o["status"] == "pending"]
        if not pending:
            self.toast("没有待执行订单", "info")
            return
        amount = sum(float(o.get("price") or 0) * int(o.get("shares") or 0) for o in pending)
        name = eng.broker.name
        if name in ("qmt", "http"):
            tip = "\n\n这是真实通道，报单后不可撤销。"
        elif name == "manual":
            tip = "\n\n人工通道：只会生成清单/把订单打进客户端，成交需你回填。"
        else:
            tip = "\n\n模拟通道，只改本地账本。"
        if QMessageBox.question(
                self, "确认执行订单",
                f"通道：{eng.broker.label}\n待执行 {len(pending)} 笔，参考金额约 ¥{amount:,.0f}{tip}\n\n"
                f"确认执行？") != QMessageBox.Yes:
            return
        auto = bool((eng.cfg.get("rpa") or {}).get("auto_run", False))
        robot = bool(auto and eng.broker.name == "manual")
        if robot and not eng.in_trading_window():
            # 非交易时段把订单打进客户端没有意义，也很危险
            self.toast("非交易时段：这次只生成清单；交易时段内会自动打进客户端", "info")
            robot = False
        self.app.run_bg(f"exec:{p}", lambda: eng.execute(p, force=True, robot=robot),
                        lambda r: (self.toast(
                            (r.get("robot") or {}).get("message", "")
                            or f"已处理 {r['executed']} 笔订单（{r['broker']['label']}）",
                            "ok" if r["executed"] else "info"),
                            self.refresh(), self.app.refresh_all()),
                        busy="执行订单")

    def _fill(self) -> None:
        o = self._selected()
        if not o:
            self.toast("先选中一笔订单", "warn")
            return
        if o["status"] not in ("pending", "sent", "submitted", "partial"):
            self.toast(f"订单状态为 {STATUS_CN.get(o['status'])}，不可回填", "warn")
            return
        dlg = FillDialog(o, self)
        if dlg.exec_() != QDialog.Accepted:
            return
        price, shares = dlg.values()
        res = self.app.engine.confirm_fill(int(o["id"]), price, shares)
        if res.get("ok"):
            self.toast(res.get("message", "回填成功"), "ok")
            self.refresh()
            self.app.refresh_all()
        else:
            self.toast(res.get("message", "回填失败"), "error")

    def _fill_now(self, all_orders: bool = False) -> None:
        """按当前实时价把待成交订单记为成交（小额人工通道最省事的路径）。"""
        p = self.app.profile
        opens = [o for o in self._orders if o["status"] in ("pending", "sent", "submitted", "partial")]
        if not opens:
            self.toast("没有待成交的订单", "info")
            return
        if all_orders:
            targets = opens
            if QMessageBox.question(
                    self, "按现价全部成交",
                    f"把 {len(targets)} 笔待执行订单按当前价记为成交？\n\n"
                    f"（实际券商成交价可能略有差异）") != QMessageBox.Yes:
                return
        else:
            o = self._selected()
            if not o or o["status"] not in ("pending", "sent", "submitted", "partial"):
                self.toast("先选中一笔待成交订单", "warn")
                return
            targets = [o]
        eng = self.app.engine
        codes = [o["code"] for o in targets]

        def run():
            quotes = eng.quotes.quotes(codes) or {}
            done, failed, amount = 0, 0, 0.0
            for o in targets:
                price = float((quotes.get(o["code"]) or {}).get("last") or o.get("price") or 0)
                if price <= 0:
                    failed += 1
                    continue
                res = eng.confirm_fill(int(o["id"]), price, int(o["shares"]))
                if res.get("ok"):
                    done += 1
                    amount += price * int(o["shares"])
                else:
                    failed += 1
            return done, failed, amount

        def done(res) -> None:
            d, f, amount = res
            msg = f"按现价成交 {d} 笔，金额 ¥{amount:,.0f}"
            if f:
                msg += f"，失败 {f} 笔"
            self.toast(msg, "ok" if not f else "warn")
            self.refresh()
            self.app.refresh_all()

        self.app.run_bg(f"fillnow:{p}", run, done, busy="回填成交")

    def _robot(self) -> None:
        """下单机器人：把订单变成键盘输入，打进券商 PC 客户端（默认只演练）。"""
        from .robot_dialog import RobotDialog
        pending = [{"id": int(o["id"]), "code": o["code"], "name": o.get("name") or o["code"],
                    "side": o["side"], "shares": int(o["shares"]),
                    "price": float(o.get("price") or 0)}
                   for o in self._orders if o["status"] == "pending"]
        dlg = RobotDialog(self.app, pending, self)
        dlg.exec_()
        self.refresh()
        self.app.refresh_all()

    def _cancel(self) -> None:
        o = self._selected()
        if not o:
            self.toast("先选中一笔订单", "warn")
            return
        if o["status"] == "sent":
            if QMessageBox.question(
                    self, "先去券商核对",
                    "这笔是机器人发送的，柜台结果未知。\n\n"
                    "请先在券商里查「委托/撤单」：\n"
                    "· 已是废单或已撤 → 点「是」，本地标记撤销\n"
                    "· 已经成交 → 取消，改用「回填成交」\n\n继续撤销？") != QMessageBox.Yes:
                return
            res = self.app.engine.cancel_order(int(o["id"]), force=True)
        else:
            if QMessageBox.question(self, "撤销订单", "确认撤销这笔订单？") != QMessageBox.Yes:
                return
            res = self.app.engine.cancel_order(int(o["id"]))
        self.toast(res.get("message", ""), "ok" if res.get("ok") else "error")
        self.refresh()

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出下单清单", f"下单清单_{datetime.now():%Y%m%d_%H%M}.csv", "CSV (*.csv)")
        if not path:
            return
        pending = [o for o in self._orders if o["status"] in ("pending", "sent", "submitted", "partial")]
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["交易日", "代码", "名称", "方向", "股数", "参考价", "金额", "状态", "说明"])
                for o in pending:
                    w.writerow([o["as_of"], o["code"], o.get("name") or "", o["side"],
                                o["shares"], o.get("price"),
                                round(float(o.get("price") or 0) * int(o["shares"]), 2),
                                STATUS_CN.get(o["status"]), (o.get("reason") or "")])
            self.toast(f"已导出 {len(pending)} 笔待执行订单", "ok")
        except Exception as exc:  # noqa: BLE001
            self.toast(f"导出失败：{exc}", "error")
