"""主窗口：侧边导航、头部控制、页面容器、状态栏。"""
from __future__ import annotations

import secrets

from PyQt5.QtCore import QSize, Qt, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (QApplication, QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel,
                             QMainWindow, QProgressBar, QPushButton, QStackedWidget,
                             QVBoxLayout, QWidget)

from .. import config as cfgmod
from ..live.scheduler import Scheduler
from ..live.intraday import IntradayLoop
from ..util import BUS, now_cn
from ..web import MobileServer
from .pages.backtest import BacktestPage
from .pages.base import BasePage
from .pages.decisions import DecisionsPage
from .pages.lessons import LessonsPage
from .pages.logs import LogsPage
from .pages.orders import OrdersPage
from .pages.overview import OverviewPage
from .pages.positions import PositionsPage
from .pages.settings import SettingsPage
from .pages.universe import UniversePage
from .tasks import TaskManager
from .theme import COL
from .widgets import Badge, Segmented, StatusDot, Toast

NAV = [
    ("overview", "◎", "总览"),
    ("positions", "▤", "总持仓"),
    ("universe", "☰", "标的池"),
    ("decisions", "◆", "决策"),
    ("orders", "⇅", "订单"),
    ("lessons", "❖", "记忆"),
    ("backtest", "◷", "回测"),
    ("logs", "≡", "日志"),
    ("settings", "⚙", "设置"),
]

PAGES = {
    "overview": OverviewPage,
    "positions": PositionsPage,
    "universe": UniversePage,
    "decisions": DecisionsPage,
    "orders": OrdersPage,
    "lessons": LessonsPage,
    "backtest": BacktestPage,
    "logs": LogsPage,
    "settings": SettingsPage,
}


class MainWindow(QMainWindow):
    def __init__(self, engine) -> None:
        super().__init__()
        self.engine = engine
        self.cfg = engine.cfg
        self.store = engine.store
        self.profile = engine.profiles()[0]
        self.tasks = TaskManager(self)
        self.scheduler = Scheduler(engine)
        self.intraday = IntradayLoop(engine)
        self._intra_busy = False
        self._intra_last = 0.0
        self._sched_busy = False
        self._pages: dict[str, BasePage] = {}

        mcfg = self.cfg.get("mobile") or {}
        token = (mcfg.get("token") or "").strip()
        if not token:
            # 留空就生成并落盘：否则空令牌会把局域网看板完全敞开，
            # 且每次启动换一个令牌、手机上的旧链接全部失效
            token = secrets.token_urlsafe(16)
            mcfg["token"] = token
            self.cfg["mobile"] = mcfg
            try:
                cfgmod.save_config(self.cfg)
            except Exception:  # noqa: BLE001
                pass
        self.mobile = MobileServer(engine, token=token,
                                   port=int(mcfg.get("port") or 8765),
                                   bind=mcfg.get("bind") or "0.0.0.0")
        if mcfg.get("enabled", True):
            self.mobile.start()

        self.setWindowTitle("QUANT · 个人量化终端")
        self.setMinimumSize(1180, 720)
        w = self.cfg.get("ui", {}).get("window", {})
        self.resize(int(w.get("width", 1440)), int(w.get("height", 900)))

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())

        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(0)
        rlay.addWidget(self._build_header())

        self.stack = QStackedWidget()
        for key, _icon, _label in NAV:
            page = PAGES[key](self)
            self._pages[key] = page
            self.stack.addWidget(page)
        rlay.addWidget(self.stack, 1)
        rlay.addWidget(self._build_statusbar())
        outer.addWidget(right, 1)

        self.toast_widget = Toast(self)

        self.tasks.busy.connect(self._on_busy)
        self.tasks.progress.connect(self._on_progress)

        self.timer = QTimer(self)
        self.timer.setInterval(30000)
        self.timer.timeout.connect(self._tick)
        self.timer.timeout.connect(self._tick_intraday)
        self.timer.start()

        self._nav_click("overview")
        self._update_header()
        QTimer.singleShot(400, self._boot)

    # ------------------------------------------------------------ sidebar
    def _build_sidebar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("sidebar")
        bar.setFixedWidth(208)
        lay = QVBoxLayout(bar)
        lay.setContentsMargins(14, 20, 14, 16)
        lay.setSpacing(4)

        logo = QLabel("QUANT")
        logo.setStyleSheet("font-family:Consolas; font-size:19px; font-weight:700;"
                           "letter-spacing:3px; color:#E8EEF7;")
        sub = QLabel("个人量化终端")
        sub.setStyleSheet("color:#5E6D84; font-size:11px; letter-spacing:1px;")
        lay.addWidget(logo)
        lay.addWidget(sub)
        lay.addSpacing(18)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_btns: dict[str, QPushButton] = {}
        for key, icon, label in NAV:
            b = QPushButton(f"{icon}   {label}")
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(38)
            b.clicked.connect(lambda _=False, k=key: self._nav_click(k))
            self.nav_group.addButton(b)
            self.nav_btns[key] = b
            lay.addWidget(b)
        lay.addStretch(1)

        self.side_mode = Badge("实盘 LIVE", "live")
        self.side_mode.setFixedWidth(96)
        lay.addWidget(self.side_mode)
        lay.addSpacing(6)
        self.side_broker = QLabel("—")
        self.side_broker.setWordWrap(True)
        self.side_broker.setStyleSheet("color:#5E6D84; font-size:10px;")
        lay.addWidget(self.side_broker)
        ver = QLabel("v1.0.0 · SQLite WAL")
        ver.setStyleSheet("color:#3A4658; font-size:10px;")
        lay.addWidget(ver)
        return bar

    # ------------------------------------------------------------ header
    def _build_header(self) -> QWidget:
        head = QWidget()
        head.setObjectName("header")
        head.setFixedHeight(66)
        lay = QHBoxLayout(head)
        lay.setContentsMargins(20, 10, 20, 10)
        lay.setSpacing(14)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.lab_title = QLabel("总览")
        self.lab_title.setObjectName("h1")
        self.lab_sub = QLabel("")
        self.lab_sub.setObjectName("dim")
        titles.addWidget(self.lab_title)
        titles.addWidget(self.lab_sub)
        lay.addLayout(titles)
        lay.addStretch(1)

        self._head_lay = lay        # 设置页改启用组合后，要在这里替换切换器
        self.prof_seg = Segmented([(p, self.cfg["profiles"][p].get("label", p))
                                   for p in self.engine.profiles()])
        self.prof_seg.changed.connect(self._on_profile)
        lay.addWidget(self.prof_seg)

        self.lab_date = QLabel("—")
        self.lab_date.setStyleSheet(f"color:{COL['text2']}; font-family:Consolas; font-size:12px;")
        lay.addWidget(self.lab_date)

        self.head_mode = Badge("实盘 LIVE", "live")
        lay.addWidget(self.head_mode)

        self.btn_mobile = QPushButton("手机端")
        self.btn_mobile.setObjectName("ghost")
        self.btn_mobile.setToolTip("手机看实时持仓（局域网，只读）")
        self.btn_mobile.clicked.connect(self._show_mobile)
        lay.addWidget(self.btn_mobile)

        self.btn_decide = QPushButton("立即决策")
        self.btn_decide.setObjectName("primary")
        self.btn_decide.clicked.connect(self._quick_decide)
        self.btn_decide.setToolTip("按设置里的默认口径决策；决策页有「实时 / 收盘」两个独立按钮")
        lay.addWidget(self.btn_decide)
        return head

    # ------------------------------------------------------------ status
    def _build_statusbar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("statusbar")
        bar.setFixedHeight(30)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(18)
        self.dot_data = StatusDot(COL["down"], "数据 —")
        self.dot_broker = StatusDot(COL["warn"], "通道 —")
        self.dot_llm = StatusDot(COL["warn"], "模型 —")
        self.dot_sched = StatusDot(COL["text3"], "调度 —")
        self.dot_mobile = StatusDot(COL["text3"], "手机端 关")
        for d in (self.dot_data, self.dot_broker, self.dot_llm, self.dot_sched, self.dot_mobile):
            lay.addWidget(d)
        lay.addStretch(1)
        self.lab_cost = QLabel("")
        self.lab_cost.setStyleSheet(f"color:{COL['text3']}; font-family:Consolas; font-size:11px;")
        lay.addWidget(self.lab_cost)
        self.bar = QProgressBar()
        self.bar.setFixedWidth(140)
        self.bar.setTextVisible(False)
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
        self.lab_busy = QLabel("")
        self.lab_busy.setStyleSheet(f"color:{COL['accent']}; font-size:11px;")
        lay.addWidget(self.lab_busy)
        return bar

    # ------------------------------------------------------------ nav
    def _nav_click(self, key: str) -> None:
        self.nav_btns[key].setChecked(True)
        page = self._pages[key]
        self.stack.setCurrentWidget(page)
        page.ensure_built()
        self.lab_title.setText(page.title)
        page.refresh()

    def _on_profile(self, key: str) -> None:
        self.profile = key
        self.refresh_all()

    # ------------------------------------------------------------ toast
    def toast(self, msg: str, kind: str = "info") -> None:
        self.toast_widget.show_message(msg, kind)

    # ------------------------------------------------------------ tasks
    def run_bg(self, key: str, fn, on_done=None, on_error=None,
               on_progress=None, busy: str = "") -> bool:
        def done(res):
            if on_done:
                on_done(res)

        def error(msg: str, tb: str) -> None:
            BUS.error(f"{busy or key} 失败: {msg}")
            if on_error:
                on_error(msg, tb)
            else:
                self.toast(f"{busy or '任务'}失败：{msg}", "error")

        started = self.tasks.run(key, fn, on_done=done, on_error=error,
                                 on_progress=on_progress)
        if not started:
            self.toast("任务正在运行中，请稍候", "warn")
            return False
        return True

    def _on_busy(self, busy: bool, key: str) -> None:
        self.bar.setVisible(busy)
        self.bar.setRange(0, 0) if busy else self.bar.setRange(0, 100)
        self.lab_busy.setText(self._busy_label(key) if busy else "")
        self.btn_decide.setEnabled(not busy)

    def _busy_label(self, key: str) -> str:
        return {
            "market": "更新行情…", "probe": "连接模型…", "weekly": "周度归因…",
        }.get(key, "处理中…")

    def _on_progress(self, i: int, total: int, label: str) -> None:
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(i)
        self.lab_busy.setText(f"{i}/{total} {label}" if label else f"{i}/{total}")

    # ------------------------------------------------------------ header data
    def _update_header(self) -> None:
        try:
            as_of = self.engine.as_of()
        except Exception:
            as_of = "—"
        now = now_cn().strftime("%H:%M")
        self.lab_date.setText(f"{as_of}  {now}")
        live = self.cfg.get("mode", "live") == "live"
        self.head_mode.set_kind("live" if live else "warn")
        self.head_mode.setText("实盘 LIVE" if live else "模拟 PAPER")
        self.side_mode.set_kind("live" if live else "warn")
        self.side_mode.setText("实盘" if live else "模拟")
        b = self.engine.broker
        self.side_broker.setText(f"{b.label}\n{as_of}")

        data = self.engine.hub.status()
        stale = data.get("stale_days")
        degraded = bool(data.get("degraded"))
        self.dot_data.set_color(COL["warn"] if degraded or (stale or 0) > 3 else COL["down"])
        self.dot_data.set_text(f"数据 {data.get('latest_date') or '—'}"
                               + (" · 离线模拟" if degraded else ""))
        bdesc = b.describe()
        self.dot_broker.set_color(COL["down"] if bdesc["available"] else COL["warn"])
        self.dot_broker.set_text(f"通道 {bdesc['label']}")
        ready = self.engine.agent.available()
        self.dot_llm.set_color(COL["down"] if ready else COL["warn"])
        self.dot_llm.set_text(f"模型 {self.engine.agent.model() if ready else '规则兜底'}")
        enabled = self.cfg["schedule"].get("enabled", True)
        self.dot_sched.set_color(COL["down"] if enabled else COL["text3"])
        self.dot_sched.set_text("调度 开" if enabled else "调度 关")
        mob = self.mobile.status()
        self.dot_mobile.set_color(COL["cyan"] if mob["running"] else COL["text3"])
        self.dot_mobile.set_text(f"手机端 {mob['port']}" if mob["running"] else "手机端 关")
        cost = self.store.cost_today(as_of)
        budget = float(self.cfg["llm"].get("daily_budget_cny", 2.0))
        self.lab_cost.setText(f"今日成本 ¥{cost:.4f} / ¥{budget:.2f}")

    def refresh_all(self) -> None:
        for p in self._pages.values():
            p.mark_dirty()
        self._update_header()

    def reload_broker(self) -> None:
        from ..broker.factory import create_broker
        try:
            self.engine.broker = create_broker(self.cfg, self.store, self.engine.hub)
        except Exception as exc:  # noqa: BLE001
            self.toast(f"执行通道切换失败：{exc}", "error")
        self._update_header()

    def reload_mobile(self) -> None:
        """设置里改了端口/token/开关后重启手机端服务。"""
        mcfg = self.cfg.get("mobile") or {}
        self.mobile.stop()
        self.mobile.token = (mcfg.get("token") or "").strip()
        self.mobile.port = int(mcfg.get("port") or 8765)
        self.mobile.bind = mcfg.get("bind") or "0.0.0.0"
        if mcfg.get("enabled", True):
            ok, info = self.mobile.start()
            if not ok:
                self.toast(f"手机端启动失败：{info}", "error")
        self._update_header()

    def reload_profiles(self) -> None:
        """设置里改了启用的组合后，重建顶部组合切换器并刷新所有页面。"""
        profs = self.engine.profiles()
        if not profs:
            self.toast("至少要启用一个组合", "warn")
            return
        if self.profile not in profs:
            self.profile = profs[0]
        cfg = self.engine.cfg
        seg = Segmented([(p, cfg["profiles"][p].get("label", p)) for p in profs])
        seg.changed.connect(self._on_profile)
        seg.set_current(self.profile)
        try:
            self._head_lay.replaceWidget(self.prof_seg, seg)
        except Exception:  # noqa: BLE001
            self._head_lay.addWidget(seg)
        self.prof_seg.hide()
        self.prof_seg.deleteLater()
        self.prof_seg = seg
        self.refresh_all()
        self._update_header()

    # ------------------------------------------------------------ actions
    def _quick_decide(self) -> None:
        p = self.profile
        self.btn_decide.setEnabled(False)

        def done(res):
            self.btn_decide.setEnabled(True)
            if res.get("skipped"):
                self.toast(str(res["skipped"]), "warn")
            elif res.get("cached"):
                self.toast("该交易日已有决策；可在「决策」页强制重算", "info")
            elif res.get("ok"):
                self.toast(f"决策完成，生成 {len(res.get('orders', []))} 笔订单，去「订单」页执行", "ok")
            else:
                self.toast("决策被校验拒绝，维持原持仓（详见决策页）", "warn")
            self.refresh_all()

        def err(msg, tb):
            self.btn_decide.setEnabled(True)
            self.toast(f"决策失败：{msg}", "error")

        mode = "live" if self.engine.decision_mode() == "live" else "close"
        self.run_bg(f"decide:{p}", lambda: self.engine.decide(p, force=True, mode=mode),
                    done, err, busy=f"{'实时' if mode == 'live' else '收盘'}决策中")

    def _show_mobile(self) -> None:
        st = self.mobile.status()
        dlg = QDialog(self)
        dlg.setWindowTitle("手机端随身看")
        dlg.setMinimumWidth(460)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(12)

        title = QLabel("手机连同一个 Wi-Fi，浏览器打开下面的地址")
        title.setStyleSheet("font-size:14px; font-weight:600;")
        lay.addWidget(title)

        url = st["url"] if st["running"] else ""
        lab = QLabel(url or "服务未运行")
        lab.setWordWrap(True)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lab.setStyleSheet(
            f"color:{COL['cyan'] if url else COL['text3']}; font-family:Consolas; font-size:12px;"
            f"background:#0D141E; border:1px solid #243244; border-radius:8px; padding:10px;")
        lay.addWidget(lab)

        tips = QLabel(
            "· 手机端是只读的：能看不能下单\n"
            "· 手机浏览器菜单「添加到主屏幕」，可以像 App 一样打开\n"
            "· 外网访问请用 Tailscale，不要把端口映射到公网\n"
            "· 地址里的令牌可在「设置 → 手机端随身看」重置")
        tips.setStyleSheet(f"color:{COL['text3']}; font-size:11px; line-height:18px;")
        lay.addWidget(tips)

        row = QHBoxLayout()
        btn_copy = QPushButton("复制链接")
        btn_copy.setObjectName("primary")
        btn_copy.setEnabled(bool(url))
        btn_copy.clicked.connect(lambda: (QApplication.clipboard().setText(url),
                                          self.toast("链接已复制，发到手机打开", "ok")))
        btn_cfg = QPushButton("打开设置")
        btn_cfg.clicked.connect(lambda: (dlg.accept(), self._nav_click("settings")))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(dlg.reject)
        row.addWidget(btn_copy)
        row.addWidget(btn_cfg)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)
        dlg.exec_()

    def _tick(self) -> None:
        if self._sched_busy or not self.cfg["schedule"].get("enabled", True):
            return
        if not self.scheduler.due():
            return
        self._sched_busy = True

        def done(res):
            self._sched_busy = False
            if res:
                self.toast(f"自动调度执行 {len(res)} 个任务", "info")
                self.refresh_all()

        def err(msg, tb):
            self._sched_busy = False

        self.run_bg("scheduler", lambda: self.scheduler.tick(), done, err, busy="自动调度")

    def _tick_intraday(self) -> None:
        """盘中信号轮询：按 interval_sec 节流，后台线程跑一次评估。"""
        loop = getattr(self, "intraday", None)
        if loop is None or self._intra_busy:
            return
        try:
            if not loop.enabled() or not loop.in_window():
                return
        except Exception:  # noqa: BLE001
            return
        import time as _t
        gap = max(60, int((self.engine.cfg.get("intraday") or {}).get("interval_sec", 300)))
        if _t.time() - self._intra_last < gap:
            return
        self._intra_last = _t.time()
        self._intra_busy = True

        def done(res):
            self._intra_busy = False
            if res.get("orders"):
                self.toast(f"实时决策：已下 {len(res['orders'])} 笔", "ok")
                self.refresh_all()
            elif res.get("notes"):
                BUS.info("实时决策检查：" + "；".join(res["notes"][:2]))

        def err(msg, tb):
            self._intra_busy = False

        self.run_bg("intraday", lambda: loop.tick(), done, err, busy="实时决策")

    def _boot(self) -> None:
        """启动：刷新界面 → 后台预热各页面 → 行情过期就补 → 当天没有决策就生成一条。"""
        import os as _os
        self.refresh_all()
        for i, page in enumerate(self._pages.values()):
            QTimer.singleShot(700 + i * 90, page.ensure_built)
        if _os.environ.get("QUANT_NO_BOOT") == "1":
            return
        data = self.engine.hub.status()
        stale = data.get("stale_days")
        need = data.get("latest_date") is None or (stale is not None and stale > 0)
        if not need:
            self._maybe_boot_decide()
            return

        def after_update(res):
            self.refresh_all()
            if res.get("failed"):
                self.toast(f"部分标的更新失败：{len(res['failed'])} 只", "warn")
            self._maybe_boot_decide()

        self.run_bg("market", lambda: self.engine.update_market(),
                    after_update, busy="更新行情")

    def _maybe_boot_decide(self) -> None:
        """当天还没决策的组合，补一次「结算 + 决策」（不会自动下单）。"""
        eng = self.engine
        as_of = eng.as_of()
        pending = [p for p in eng.profiles() if not self.store.decision(as_of, p)]
        if not pending:
            return
        if not self.cfg["schedule"].get("enabled", True):
            return

        def run():
            for p in pending:
                try:
                    eng.settle(p, as_of)
                except Exception:
                    pass
            return {p: eng.decide(p, mode="close") for p in pending}

        def done(res):
            self.refresh_all()
            total = sum(len(r.get("orders", [])) for r in res.values() if isinstance(r, dict))
            if not total:
                return
            auto = bool((self.cfg.get("rpa") or {}).get("auto_run", False))
            if auto and eng.in_trading_window():
                self.toast(f"已生成 {total} 笔订单，按「自动下单」正在报单…", "info")
                # force=False：与调度器一致，让 broker.auto_execute 开关真正生效
                use_robot = eng.broker.name == "manual"
                self.run_bg("auto-order", lambda: eng.execute(pending[0], force=False,
                                                              robot=use_robot),
                            lambda r: (self.toast(
                                r.get("robot", {}).get("message", "") or r.get("skipped", "")
                                or "已提交", "ok"),
                                self.refresh_all()),
                            busy="自动下单")
            else:
                self.toast(f"已生成今日决策与 {total} 笔订单，请在「订单」页确认执行", "info")

        self.run_bg("boot-decide", run, done, lambda m, t: None, busy="生成今日决策")

    def closeEvent(self, e) -> None:
        if getattr(self, "_closing", False):
            super().closeEvent(e)
            return
        self._closing = True
        # 1) 停掉所有定时器（含各页面自己的），避免退出过程中还在刷数据
        try:
            self.timer.stop()
        except Exception:
            pass
        for page in getattr(self, "_pages", {}).values():
            t = getattr(page, "_timer", None)
            if t is not None:
                try:
                    t.stop()
                except Exception:
                    pass
        # 2) 等后台线程收尾（没等到的保活，绝不在这里删除 QThread）
        try:
            self.tasks.stop_all(2500)
        except Exception as exc:  # noqa: BLE001
            BUS.warn(f"停止后台任务时出错：{exc}")
        # 3) 手机端服务
        try:
            self.mobile.stop()
        except Exception:
            pass
        # 4) 落盘：只写窗口尺寸
        # 注意：不要把内存里的 self.cfg 整份写回——程序运行期间配置可能被
        # 设置页/命令行工具改过，整份回写会把它覆盖回去（真踩过：共享账本
        # 设置就是这样被关窗时冲掉的）。这里改为「重读磁盘 + 只更新窗口尺寸」。
        try:
            fresh = cfgmod.load_config()
            fresh.setdefault("ui", {})["window"] = {"width": self.width(),
                                                    "height": self.height()}
            cfgmod.save_config(fresh)
        except Exception:
            pass
        try:
            self.engine.store.close()
        except Exception:
            pass
        BUS.info("终端退出")
        super().closeEvent(e)
