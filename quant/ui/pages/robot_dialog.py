"""下单机器人面板：检测券商客户端、预览按键、演练 / 真实逐笔下单。"""
from __future__ import annotations

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel,
                             QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from ...rpa import OrderRobot
from ..theme import COL


class _Worker(QThread):
    log = pyqtSignal(str)
    done = pyqtSignal(dict)

    def __init__(self, robot: OrderRobot, orders: list[dict], live: bool) -> None:
        super().__init__()
        self.robot = robot
        self.orders = orders
        self.live = live
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            res = self.robot.run(self.orders, live=self.live,
                                 confirm=lambda o: True,
                                 log=lambda m: self.log.emit(m),
                                 stop_flag=lambda: self._stop)
        except Exception as exc:  # noqa: BLE001
            self.log.emit(f"出错：{exc}")
            res = {"done": 0, "skipped": 0, "failed": 1, "live": self.live}
        self.done.emit(res)


class RobotDialog(QDialog):
    def __init__(self, app, orders: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.app = app
        self.orders = orders
        self.robot = OrderRobot(app.engine.cfg)
        self.worker: _Worker | None = None
        self.setWindowTitle("下单机器人")
        self.setMinimumSize(720, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        # ---- 状态
        top = QHBoxLayout()
        self.lab_state = QLabel("检测中…")
        self.lab_state.setStyleSheet("font-size:13px; font-weight:600;")
        top.addWidget(self.lab_state, 1)
        self.btn_refresh = QPushButton("重新检测")
        self.btn_refresh.clicked.connect(self._detect)
        top.addWidget(self.btn_refresh)
        lay.addLayout(top)

        cfg = app.engine.cfg.get("rpa", {})
        self.lab_kw = QLabel(f"窗口关键字：{self.robot.title_keyword}　"
                             f"（config.json → rpa.title 可改）")
        self.lab_kw.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        lay.addWidget(self.lab_kw)

        # ---- 模式
        mode = QHBoxLayout()
        lab_mode = QLabel("模式")
        lab_mode.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
        mode.addWidget(lab_mode)
        self.cb_mode = QComboBox()
        self.cb_mode.addItem("演练（只打印按键，不发送）", False)
        self.cb_mode.addItem("真实下单（按键会打进客户端）", True)
        self.cb_mode.setFixedWidth(260)
        mode.addWidget(self.cb_mode)
        lab_order = QLabel("字段顺序")
        lab_order.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
        mode.addWidget(lab_order)
        self.cb_order = QComboBox()
        self.cb_order.addItem("代码→价格→数量（通达信默认）", "price_first")
        self.cb_order.addItem("代码→数量→价格（备选）", "shares_first")
        idx = 1 if self.robot.field_order == "shares_first" else 0
        self.cb_order.setCurrentIndex(idx)
        self.cb_order.currentIndexChanged.connect(self._on_order_changed)
        mode.addWidget(self.cb_order)
        mode.addStretch(1)
        lay.addLayout(mode)

        self.chk_focus = QCheckBox("开始时自动把客户端切到前台")
        self.chk_focus.setChecked(True)
        lay.addWidget(self.chk_focus)

        # ---- 预览
        lab_prev = QLabel("待执行订单与按键序列")
        lab_prev.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
        lay.addWidget(lab_prev)
        self.txt_preview = QPlainTextEdit()
        self.txt_preview.setReadOnly(True)
        self.txt_preview.setFixedHeight(150)
        lay.addWidget(self.txt_preview)

        lab_log = QLabel("运行日志")
        lab_log.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
        lay.addWidget(lab_log)
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(2000)
        lay.addWidget(self.txt_log, 1)

        # ---- 底部
        btn = QHBoxLayout()
        self.btn_start = QPushButton("开始")
        self.btn_start.setObjectName("primary")
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setEnabled(False)
        self.btn_close = QPushButton("关闭")
        btn.addWidget(self.btn_start)
        btn.addWidget(self.btn_stop)
        btn.addStretch(1)
        btn.addWidget(self.btn_close)
        lay.addLayout(btn)

        self.btn_start.clicked.connect(self._start)
        self.btn_stop.clicked.connect(self._stop)
        # 走 close() 而不是 reject()：reject 不触发 closeEvent，
        # 机器人还在打字时窗口会直接消失，停止按钮也跟着没了
        self.btn_close.clicked.connect(self.close)

        self._detect()
        self._render_preview()

    # ------------------------------------------------------------ 环境
    def _detect(self) -> None:
        st = self.robot.detect()
        if st["found"]:
            self.lab_state.setText(f"● 已找到客户端：{st['title']}")
            self.lab_state.setStyleSheet(f"color:{COL['cyan']}; font-size:13px; font-weight:600;")
        else:
            self.lab_state.setText(f"○ 没找到标题含「{st['keyword']}」的窗口，请先打开客户端")
            self.lab_state.setStyleSheet(f"color:{COL['warn']}; font-size:13px; font-weight:600;")

    def _render_preview(self) -> None:
        if not self.orders:
            self.txt_preview.setPlainText("没有待执行订单。先在订单页「执行待下单」。")
            return
        lines = []
        for i, line in enumerate(self.robot.preview(self.orders), 1):
            lines.append(f"{i}. {line}")
        self.txt_preview.setPlainText("\n".join(lines))

    def _on_order_changed(self) -> None:
        self.robot.set_field_order(self.cb_order.currentData())
        self._render_preview()

    # ------------------------------------------------------------ 运行
    def _start(self) -> None:
        if not self.orders:
            self.toast("没有待执行订单")
            return
        live = bool(self.cb_mode.currentData())
        if live:
            st = self.robot.detect()
            if not st["found"]:
                QMessageBox.warning(self, "客户端未找到",
                                    f"没有标题含「{st['keyword']}」的窗口。\n先打开金长江客户端。")
                return
            ans = QMessageBox.question(
                self, "确认真实下单",
                f"即将把 {len(self.orders)} 笔订单以键盘输入的方式打进客户端。\n\n"
                "请确认：\n"
                "· 客户端已登录，停在「行情/委托」界面\n"
                "· 你已经看过上面的按键序列\n"
                "· 你会盯着屏幕，随时可以按「停止」\n\n继续吗？")
            if ans != QMessageBox.Yes:
                return
            if self.chk_focus.isChecked():
                if not self.robot.focus_client():
                    QMessageBox.warning(self, "切窗口失败", "无法把客户端切到前台，已取消。")
                    return

        self.txt_log.clear()
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.worker = _Worker(self.robot, self.orders, live)
        self.worker.log.connect(self._on_log)
        self.worker.done.connect(self._on_done)
        # 线程真正结束后再释放引用：done 是在 run() 里 emit 的，此时线程还没退出，
        # 在 _on_done 里置 None 会让 QThread 对象被 GC 掉（"Destroyed while thread
        # is still running" → Qt fail-fast，也就是 logs/crash.log 里的 access violation）。
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()
        self._on_log("开始运行……" if live else "开始演练（不会发送任何按键）……")

    def _stop(self) -> None:
        if self.worker:
            self.worker.stop()
            self._on_log("已请求停止，当前这一笔结束后停下")

    def _on_log(self, msg: str) -> None:
        self.txt_log.appendPlainText(msg)

    def _on_done(self, res: dict) -> None:
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        mode = "真实下单" if res.get("live") else "演练"
        self._on_log(f"—— {mode}结束：完成 {res['done']}，跳过 {res['skipped']}，"
                     f"失败 {res['failed']}")
        if res.get("live") and res.get("done"):
            self._on_log("请到客户端核对成交，再回订单页点「按现价成交」或「回填成交」。")
        if res.get("live"):
            self._mark_sent(res)

    def _mark_sent(self, res: dict) -> None:
        """把真发出去的订单标成「待核对」（sent）。

        早先这个面板直接驱动 OrderRobot，绕过了 engine.robot_order 的唯一写入点，
        订单跑完仍是 pending：09:35 的调度、启动时的自动下单、或者再点一次「开始」
        都会把这些**已经打进券商**的单再打一遍——重复真实委托是不可逆的。
        """
        eng = getattr(self.app, "engine", None)
        results = res.get("results") or []
        sent = 0
        for o, r in zip(self.orders, results):
            if not isinstance(r, dict) or not r.get("ok") or not o.get("id"):
                continue
            try:
                eng.store.set_order_status(
                    int(o["id"]), "sent",
                    note=f"机器人已发送，柜台结果待核对：{(r.get('reason') or '')[:60]}")
                o["status"] = "sent"
                sent += 1
            except Exception as exc:  # noqa: BLE001
                self._on_log(f"标记订单 #{o.get('id')} 失败：{exc}")
        if sent:
            try:
                eng.invalidate()
            except Exception:  # noqa: BLE001
                pass
            self.orders = [o for o in self.orders if o.get("status") != "sent"]
            self._render_preview()
            self._on_log(f"已把这 {sent} 笔标记为「待核对」；再次运行前请先到券商委托查询确认。")

    def _on_worker_finished(self) -> None:
        w = self.worker
        self.worker = None
        if w is not None:
            w.deleteLater()

    def toast(self, msg: str) -> None:
        if hasattr(self.app, "toast"):
            self.app.toast(msg, "info")

    def closeEvent(self, e) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            if not self.worker.wait(3000):
                # 停止信号只在「当前这一笔」之间生效；没停下来就关窗，
                # 机器人会继续往券商客户端打字，而面板和停止按钮已经消失。
                QMessageBox.warning(self, "还在下单中",
                                    "机器人在 3 秒内没有停下，已阻止关闭。\n"
                                    "请等当前订单执行完，或再点一次「停止」。")
                e.ignore()
                return
        super().closeEvent(e)
