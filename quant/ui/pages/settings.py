"""设置页：模型、账户、数据、风控、调度。"""
from __future__ import annotations

import copy
import secrets

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                             QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                             QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from ... import config as cfgmod
from ..theme import COL
from ..widgets import Badge, Card
from .base import BasePage


def _spin(lo: float, hi: float, val: float, dec: int = 0, step: float = 1.0) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(dec)
    w.setSingleStep(step)
    w.setValue(val)
    w.setFixedWidth(150)
    return w


def _int(lo: int, hi: int, val: int) -> QSpinBox:
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setValue(val)
    w.setFixedWidth(150)
    return w


def _pct(val: float, lo: float = 0.0, hi: float = 100.0) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(1)
    w.setSingleStep(0.5)
    w.setValue(val * 100)
    w.setSuffix(" %")
    w.setFixedWidth(150)
    return w


class SettingsPage(BasePage):
    title = "设置"
    subtitle = "模型、账户、数据与风控参数"
    key = "settings"

    def build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        bar = QHBoxLayout()
        self.status = QLabel("修改后点击「保存设置」生效")
        self.status.setObjectName("sub")
        bar.addWidget(self.status)
        bar.addStretch(1)
        self.btn_probe = QPushButton("测试模型连接")
        self.btn_save = QPushButton("保存设置")
        self.btn_save.setObjectName("primary")
        bar.addWidget(self.btn_probe)
        bar.addWidget(self.btn_save)
        root.addLayout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 10, 0)
        lay.setSpacing(12)

        # ---------------- 模型
        m = Card("决策模型", "DeepSeek 兼容接口；Key 只保存在本机 config.json")
        f = QFormLayout()
        f.setSpacing(9)
        self.e_key = QLineEdit()
        self.e_key.setEchoMode(QLineEdit.Password)
        self.e_key.setPlaceholderText("sk-...（留空则读取环境变量 DEEPSEEK_API_KEY）")
        self.e_url = QLineEdit()
        self.e_url.setPlaceholderText("https://api.deepseek.com")
        self.e_model = QLineEdit()
        self.e_model.setPlaceholderText("deepseek-flash")
        self.e_temp = _spin(0, 2, 0, 1, 0.1)
        self.e_budget = _spin(0, 100, 2.0, 2, 0.5)
        self.e_fallback = QComboBox()
        self.e_fallback.addItem("规则基线兜底（推荐）", "rules")
        self.e_fallback.addItem("维持持仓不交易", "hold")
        self.e_lessons = _int(0, 20, 8)
        row1 = QHBoxLayout()
        row1.addWidget(self.e_key, 1)
        f.addRow("API Key", row1)
        f.addRow("Base URL", self.e_url)
        f.addRow("模型", self.e_model)
        f.addRow("temperature", self.e_temp)
        f.addRow("每日预算（元）", self.e_budget)
        f.addRow("LLM 失败时", self.e_fallback)
        f.addRow("单次注入经验上限", self.e_lessons)
        m.add_layout(f)
        self.probe_result = QLabel("")
        self.probe_result.setWordWrap(True)
        self.probe_result.setObjectName("dim")
        m.add(self.probe_result)
        lay.addWidget(m)

        # ---------------- 账户
        a = Card("账户与执行通道", "实盘模式默认走真实行情与真实记账")
        f2 = QFormLayout()
        f2.setSpacing(9)
        self.e_mode = QComboBox()
        self.e_mode.addItem("实盘 live（真实行情，不伪造成交）", "live")
        self.e_mode.addItem("模拟盘 paper", "paper")
        self.e_adapter = QComboBox()
        self.e_adapter.addItem("自动（有 QMT 用 QMT，否则人工清单）", "auto")
        self.e_adapter.addItem("人工执行（券商客户端下单）", "manual")
        self.e_adapter.addItem("miniQMT 实盘（同机）", "qmt")
        self.e_adapter.addItem("HTTP 桥接（QMT / 自建网关）", "http")
        self.e_adapter.addItem("模拟盘", "paper")
        self.e_capital = _spin(500, 100_000_000, 2000, 0, 500)
        self.e_rate = _spin(0, 0.005, 0.00025, 5, 0.00005)
        self.e_minfee = _spin(0, 100, 5.0, 2, 1)
        self.e_slip = _spin(0, 100, 5.0, 1, 1)
        self.e_auto = QCheckBox("生成订单后立即自动执行（QMT 通道有效）")
        self.e_qmt_path = QLineEdit()
        self.e_qmt_path.setPlaceholderText(r"D:\国金QMT交易端\userdata_mini")
        self.e_qmt_acct = QLineEdit()
        self.e_qmt_acct.setPlaceholderText("资金账号")
        self.e_http_url = QLineEdit()
        self.e_http_url.setPlaceholderText("http://127.0.0.1:8899")
        self.e_http_token = QLineEdit()
        self.e_http_token.setEchoMode(QLineEdit.Password)
        self.e_http_token.setPlaceholderText("桥接启动时打印的 token")
        self.e_autosync = QCheckBox("每次结算前用券商账户覆盖本地账本（auto_sync）")
        self.e_autorun = QCheckBox("自动下单（把待执行订单用键盘机器人打进客户端）")
        self.e_autorun.setStyleSheet(f"color:{COL['warn']}; font-weight:600;")
        self.lab_autorun = QLabel("开启后：09:35 到点、或程序启动时补完决策后，自动把订单打进金长江客户端")
        self.lab_autorun.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        self.btn_test_acc = QPushButton("测试账户连接")
        f2.addRow("运行模式", self.e_mode)
        f2.addRow("执行通道", self.e_adapter)
        f2.addRow("自动下单", self.e_autorun)
        f2.addRow("", self.lab_autorun)
        f2.addRow("初始资金（每池）", self.e_capital)
        f2.addRow("佣金费率", self.e_rate)
        f2.addRow("最低佣金（元）", self.e_minfee)
        f2.addRow("滑点（bp）", self.e_slip)
        f2.addRow("", self.e_auto)
        f2.addRow("QMT 路径", self.e_qmt_path)
        f2.addRow("QMT 账号", self.e_qmt_acct)
        f2.addRow("桥接地址", self.e_http_url)
        f2.addRow("桥接 Token", self.e_http_token)
        f2.addRow("", self.e_autosync)
        acc_row = QHBoxLayout()
        acc_row.addWidget(self.btn_test_acc)
        self.acc_result = QLabel("")
        self.acc_result.setWordWrap(True)
        self.acc_result.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        acc_row.addWidget(self.acc_result, 1)
        f2.addRow("", acc_row)
        a.add_layout(f2)
        lay.addWidget(a)

        # ---------------- 数据
        d = Card("数据源", "新浪为主源，东方财富为备源，均免鉴权")
        f3 = QFormLayout()
        f3.setSpacing(9)
        self.e_primary = QComboBox()
        for k, v in [("新浪财经", "sina"), ("东方财富", "eastmoney")]:
            self.e_primary.addItem(k, v)
        self.e_backup = QComboBox()
        for k, v in [("东方财富", "eastmoney"), ("新浪财经", "sina"), ("不使用", "")]:
            self.e_backup.addItem(k, v)
        self.e_hist = _int(300, 5000, 2500)
        self.e_interval = _spin(0, 5, 0.35, 2, 0.05)
        self.e_synth = QCheckBox("数据源全部失败时允许生成离线模拟数据（界面会标记）")
        f3.addRow("主数据源", self.e_primary)
        f3.addRow("备数据源", self.e_backup)
        f3.addRow("历史长度（交易日）", self.e_hist)
        f3.addRow("抓取间隔（秒）", self.e_interval)
        f3.addRow("", self.e_synth)
        d.add_layout(f3)
        lay.addWidget(d)

        # ---------------- 风控
        r = Card("风控阈值", "硬约束，LLM 无法绕过")
        f4 = QFormLayout()
        f4.setSpacing(9)
        self.e_stop = _pct(-0.10, -50, 0)
        self.e_peak = _pct(-0.12, -50, 0)
        self.e_dd_half = _pct(-0.12, -50, 0)
        self.e_dd_flat = _pct(-0.18, -50, 0)
        self.e_halt = _int(0, 60, 5)
        self.e_vol = _pct(0.35, 0, 200)
        self.e_ratio = _pct(0.5, 0, 100)
        self.e_crash = _pct(-0.05, -20, 0)
        f4.addRow("单标的止损", self.e_stop)
        f4.addRow("单标的峰值回撤", self.e_peak)
        f4.addRow("组合回撤→减半", self.e_dd_half)
        f4.addRow("组合回撤→清仓", self.e_dd_flat)
        f4.addRow("熔断停牌天数", self.e_halt)
        f4.addRow("组合年化波动上限", self.e_vol)
        f4.addRow("超波动后仓位比例", self.e_ratio)
        f4.addRow("指数单日暴跌阈值", self.e_crash)
        self.e_timing = QCheckBox("进攻池忽略择时上限（跌破 MA60/MA120 也允许满仓，仅小额试水用）")
        f4.addRow("", self.e_timing)
        r.add_layout(f4)
        lay.addWidget(r)

        # ---------------- 策略组合
        g = Card("策略组合", "启用哪个组合跑实盘。勾选「共用账本」后所有组合看到同一份持仓与现金"
                            "（同一个真实账户）；此时可以多选，但只有「执行组合」能下单，"
                            "其余组合只出决策供参考")
        fpg = QFormLayout()
        fpg.setSpacing(9)
        self.chk_shared = QCheckBox("共用账本：所有组合共享同一份持仓与现金（同一个真实账户）")
        self.lab_ledger = QLabel("—")
        self.lab_ledger.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        fpg.addRow("", self.chk_shared)
        fpg.addRow("", self.lab_ledger)
        self.cb_exec = QComboBox()
        self.cb_exec.setMinimumWidth(160)
        self.cb_exec.setToolTip("一本账多策略时，只有这个组合能下单；其余只出决策/建议")
        fpg.addRow("执行组合", self.cb_exec)
        self.prof_checks: dict[str, QCheckBox] = {}
        self.prof_caps: dict[str, QDoubleSpinBox] = {}
        self.prof_status: dict[str, QLabel] = {}
        for p, d in (self.app.engine.cfg.get("profiles") or {}).items():
            row = QHBoxLayout()
            row.setSpacing(8)
            chk = QCheckBox(d.get("label", p))
            chk.setMinimumWidth(90)
            cap = QDoubleSpinBox()
            cap.setRange(0, 10_000_000)
            cap.setDecimals(0)
            cap.setSingleStep(500)
            cap.setFixedWidth(110)
            lab = QLabel("—")
            lab.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
            row.addWidget(chk)
            row.addWidget(QLabel("本金"))
            row.addWidget(cap)
            row.addSpacing(6)
            row.addWidget(lab, 1)
            fpg.addRow("", row)
            self.prof_checks[p] = chk
            self.prof_caps[p] = cap
            self.prof_status[p] = lab
        g.add_layout(fpg)
        lay.addWidget(g)

        # ---------------- 决策口径
        dg = Card("决策口径", "两种模式共用同一套快照/校验/风控/账本，"
                            "区别只在「最后一根 K 线用收盘价还是现价」")
        dfg = QFormLayout()
        dfg.setSpacing(9)
        self.cb_dec_mode = QComboBox()
        self.cb_dec_mode.addItem("收盘数据 · T 日收盘决策 → T+1 执行（推荐）", "close")
        self.cb_dec_mode.addItem("实时数据 · 盘中每 N 分钟用现价重算，可立即报单", "live")
        self.cb_dec_mode.setFixedWidth(380)
        self.chk_live_auto = QCheckBox("实时决策出单后立即提交（人工通道会调用下单机器人）")
        self.sp_live_max = QSpinBox()
        self.sp_live_max.setRange(0, 10)
        self.sp_live_max.setSuffix(" 笔/日")
        self.sp_live_max.setFixedWidth(110)
        self.sp_intra_min = QSpinBox()
        self.sp_intra_min.setRange(1, 60)
        self.sp_intra_min.setSuffix(" 分钟")
        self.sp_intra_min.setFixedWidth(110)
        self.lab_dec = QLabel("—")
        self.lab_dec.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        dfg.addRow("数据口径", self.cb_dec_mode)
        dfg.addRow("实时间隔", self.sp_intra_min)
        dfg.addRow("每日上限", self.sp_live_max)
        dfg.addRow("", self.chk_live_auto)
        dfg.addRow("", self.lab_dec)
        dg.add_layout(dfg)
        lay.addWidget(dg)

        # ---------------- 调度
        s = Card("调度", "应用内调度器每 20 秒检查一次；也可用命令行常驻")
        f5 = QFormLayout()
        f5.setSpacing(9)
        self.e_sched = QCheckBox("启用应用内自动调度")
        f5.addRow("", self.e_sched)
        self.job_edits: dict[str, QLineEdit] = {}
        for job in [("decide_m", "决策兜底（开盘前）"), ("morning", "更新行情"),
                    ("orders", "生成订单"), ("execute", "执行订单"),
                    ("settle", "收盘结算"), ("signal", "计算信号"),
                    ("snapshot", "拼装快照"), ("decide_e", "收盘后决策"),
                    ("decide_repair", "决策修复（缺/兜底）")]:
            e = QLineEdit()
            e.setFixedWidth(90)
            e.setPlaceholderText("HH:MM")
            self.job_edits[job[0]] = e
            f5.addRow(job[1], e)
        s.add_layout(f5)
        lay.addWidget(s)

        # ---------------- 手机端
        mob = Card("手机端随身看", "同一局域网用手机浏览器打开即可，不需要装 App")
        f6 = QFormLayout()
        f6.setSpacing(9)
        self.e_mobile_on = QCheckBox("开启手机端（内置 HTTP 服务，只读）")
        self.e_mobile_port = _int(1024, 65535, 8765)
        self.e_mobile_token = QLineEdit()
        self.e_mobile_token.setPlaceholderText("访问令牌（链接里带它）")
        self.btn_token = QPushButton("重新生成")
        row_tok = QHBoxLayout()
        row_tok.addWidget(self.e_mobile_token, 1)
        row_tok.addWidget(self.btn_token)
        self.lab_mobile_url = QLabel("—")
        self.lab_mobile_url.setWordWrap(True)
        self.lab_mobile_url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lab_mobile_url.setStyleSheet(f"color:{COL['cyan']}; font-family:Consolas; font-size:11px;")
        self.btn_copy_url = QPushButton("复制链接")
        row_url = QHBoxLayout()
        row_url.addWidget(self.lab_mobile_url, 1)
        row_url.addWidget(self.btn_copy_url)
        self.lab_mobile_state = QLabel("")
        self.lab_mobile_state.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        f6.addRow("", self.e_mobile_on)
        f6.addRow("端口", self.e_mobile_port)
        f6.addRow("访问令牌", row_tok)
        f6.addRow("手机地址", row_url)
        f6.addRow("", self.lab_mobile_state)
        mob.add_layout(f6)
        lay.addWidget(mob)

        # ---------------- 危险 / 关于
        z = Card("维护", "换电脑时用「导出配置 → 导入配置」把账户参数搬过去")
        row = QHBoxLayout()
        self.btn_exp = QPushButton("导出配置")
        self.btn_imp = QPushButton("导入配置")
        self.btn_reset = QPushButton("重置当前策略账户")
        self.btn_reset.setObjectName("danger")
        row.addWidget(self.btn_exp)
        row.addWidget(self.btn_imp)
        row.addWidget(self.btn_reset)
        row.addStretch(1)
        self.lab_paths = QLabel("")
        self.lab_paths.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        row.addWidget(self.lab_paths)
        z.add_layout(row)
        lay.addWidget(z)
        lay.addStretch(1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        self.btn_save.clicked.connect(self._save)
        self.btn_probe.clicked.connect(self._probe)
        self.btn_reset.clicked.connect(self._reset)
        self.btn_test_acc.clicked.connect(self._test_account)
        self.btn_exp.clicked.connect(self._export_cfg)
        self.btn_imp.clicked.connect(self._import_cfg)
        self.btn_token.clicked.connect(self._new_token)
        self.btn_copy_url.clicked.connect(self._copy_url)

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        cfg = self.app.engine.cfg
        llm, br, dt, rk = cfg["llm"], cfg["broker"], cfg["data"], cfg["risk"]
        self.e_key.setText(llm.get("api_key") or "")
        self.e_url.setText(llm.get("base_url") or "")
        self.e_model.setText(llm.get("model") or "")
        self.e_temp.setValue(float(llm.get("temperature", 0)))
        self.e_budget.setValue(float(llm.get("daily_budget_cny", 2.0)))
        idx = self.e_fallback.findData(llm.get("fallback", "rules"))
        self.e_fallback.setCurrentIndex(max(0, idx))
        self.e_lessons.setValue(int(llm.get("max_lessons", 8)))

        self.e_mode.setCurrentIndex(max(0, self.e_mode.findData(cfg.get("mode", "live"))))
        self.e_adapter.setCurrentIndex(max(0, self.e_adapter.findData(br.get("adapter", "auto"))))
        self.e_capital.setValue(float(cfg["account"].get("initial_capital", 50000)))
        self.e_rate.setValue(float(br.get("commission_rate", 0.00025)))
        self.e_minfee.setValue(float(br.get("min_commission", 5.0)))
        self.e_slip.setValue(float(br.get("slippage_bp", 5.0)))
        self.e_auto.setChecked(bool(br.get("auto_execute", False)))
        self.e_qmt_path.setText(br.get("qmt_path") or "")
        self.e_qmt_acct.setText(br.get("qmt_account") or "")
        self.e_http_url.setText(br.get("http_base_url") or "")
        self.e_http_token.setText(br.get("http_token") or "")
        self.e_autosync.setChecked(bool(br.get("auto_sync", False)))
        self.e_autorun.setChecked(bool((cfg.get("rpa") or {}).get("auto_run", False)))

        self.e_primary.setCurrentIndex(max(0, self.e_primary.findData(dt.get("primary", "sina"))))
        self.e_backup.setCurrentIndex(max(0, self.e_backup.findData(dt.get("backup", "eastmoney"))))
        self.e_hist.setValue(int(dt.get("history_days", 2500)))
        self.e_interval.setValue(float(dt.get("request_interval_sec", 0.35)))
        self.e_synth.setChecked(bool(dt.get("allow_synthetic", True)))

        self.e_stop.setValue(float(rk.get("single_stop_loss", -0.10)) * 100)
        self.e_peak.setValue(float(rk.get("single_peak_drawdown", -0.12)) * 100)
        self.e_dd_half.setValue(float(rk.get("portfolio_dd_half", -0.12)) * 100)
        self.e_dd_flat.setValue(float(rk.get("portfolio_dd_flat", -0.18)) * 100)
        self.e_halt.setValue(int(rk.get("halt_days", 5)))
        self.e_vol.setValue(float(rk.get("annual_vol_cap", 0.35)) * 100)
        self.e_ratio.setValue(float(rk.get("vol_reduce_ratio", 0.5)) * 100)
        self.e_crash.setValue(float(rk.get("index_crash_day", -0.05)) * 100)
        self.e_timing.setChecked(
            not cfg["profiles"]["aggressive_lf"].get("strategy", {}).get("use_timing", True))

        self.e_sched.setChecked(bool(cfg["schedule"].get("enabled", True)))
        dcfg = cfg.get("decision") or {}
        icfg = cfg.get("intraday") or {}
        i = self.cb_dec_mode.findData(str(dcfg.get("mode") or "close"))
        self.cb_dec_mode.setCurrentIndex(i if i >= 0 else 0)
        self.chk_live_auto.setChecked(bool(dcfg.get("live_auto_execute", False)))
        self.sp_live_max.setValue(int(dcfg.get("live_max_orders_per_day",
                                               icfg.get("max_orders_per_day", 2))))
        self.sp_intra_min.setValue(max(1, int(icfg.get("interval_sec", 300)) // 60))
        try:
            st = self.app.intraday.status()
            live = st.get("mode") == "live"
            self.lab_dec.setText(
                "%s · 今日已下 %d 笔 · %s" % (
                    "实时决策" if live else "收盘决策", st["orders_today"],
                    "交易时段内" if st["in_window"] else "当前不在交易时段"))
        except Exception:  # noqa: BLE001
            self.lab_dec.setText("—")
        for job in cfg["schedule"].get("jobs", []):
            if job["id"] in self.job_edits:
                self.job_edits[job["id"]].setText(job.get("time", ""))
        mcfg = cfg.get("mobile") or {}
        self.e_mobile_on.setChecked(bool(mcfg.get("enabled", True)))
        self.e_mobile_port.setValue(int(mcfg.get("port") or 8765))
        self.e_mobile_token.setText(mcfg.get("token") or "")
        mob = self.app.mobile.status()
        if mob["running"]:
            self.lab_mobile_url.setText(mob["url"])
            self.lab_mobile_state.setText("● 正在运行，手机与电脑连同一个 Wi-Fi，扫不出码就直接输入上面的地址")
            self.lab_mobile_state.setStyleSheet(f"color:{COL['cyan']}; font-size:11px;")
        else:
            self.lab_mobile_url.setText("未启动")
            self.lab_mobile_state.setText(f"○ 未运行 {mob.get('error') or ''}")
            self.lab_mobile_state.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        self.lab_paths.setText(f"配置 {cfgmod.CONFIG_PATH.name} · 数据库 {cfgmod.DB_PATH.name}")

        # 策略组合：勾选状态 + 本金 + 账本现状
        pl = str((cfg.get("account") or {}).get("primary_ledger") or "").strip()
        self.chk_shared.setChecked(bool(pl))
        self.lab_ledger.setText(f"账本：{pl}（所有组合共用这一份持仓与现金）"
                                if pl else "账本：各组合独立记账")
        for p, d in (cfg.get("profiles") or {}).items():
            chk = self.prof_checks.get(p)
            if chk:
                chk.setChecked(bool(d.get("enabled", False)))
            sp = self.prof_caps.get(p)
            if sp:
                sp.setValue(float(d.get("capital")
                                  or cfg["account"].get("initial_capital", 50000)))
            lab = self.prof_status.get(p)
            if not lab:
                continue
            acc = self.app.engine.store.account_or_none(p)
            if not acc:
                lab.setText("账本未初始化（首次启用时按本金建立）")
                continue
            n = len(self.app.engine.store.positions(p))
            lab.setText("现金 %s · 初始 %s · 持仓 %d 只"
                        % (f"{float(acc['cash']):,.0f}", f"{float(acc['initial_capital']):,.0f}", n))
        # 执行组合下拉：只列已勾选的组合
        cur = str((cfg.get("account") or {}).get("executor") or "").strip()
        on = [p for p, c in self.prof_checks.items() if c.isChecked()]
        self.cb_exec.blockSignals(True)
        self.cb_exec.clear()
        for p in on:
            self.cb_exec.addItem(cfg["profiles"].get(p, {}).get("label", p), p)
        if cur in on:
            self.cb_exec.setCurrentIndex(on.index(cur))
        self.cb_exec.blockSignals(False)

    # ------------------------------------------------------------ actions
    def _save(self) -> None:
        # 先深拷贝：校验失败时**不能**留下半套已生效的配置
        # （早先是直接改 engine.cfg，profile 校验一抛错，风控/模式/token 已经在内存里变了）
        cfg = copy.deepcopy(self.app.engine.cfg)
        try:
            cfg["llm"]["api_key"] = self.e_key.text().strip()
            cfg["llm"]["base_url"] = self.e_url.text().strip() or "https://api.deepseek.com"
            cfg["llm"]["model"] = self.e_model.text().strip() or "deepseek-flash"
            cfg["llm"]["temperature"] = self.e_temp.value()
            cfg["llm"]["daily_budget_cny"] = self.e_budget.value()
            cfg["llm"]["fallback"] = self.e_fallback.currentData()
            cfg["llm"]["max_lessons"] = int(self.e_lessons.value())

            cfg["mode"] = self.e_mode.currentData()
            cfg["broker"]["adapter"] = self.e_adapter.currentData()
            cfg["account"]["initial_capital"] = self.e_capital.value()
            cfg["broker"]["commission_rate"] = self.e_rate.value()
            cfg["broker"]["min_commission"] = self.e_minfee.value()
            cfg["broker"]["slippage_bp"] = self.e_slip.value()
            cfg["broker"]["auto_execute"] = self.e_auto.isChecked()
            cfg["broker"]["qmt_path"] = self.e_qmt_path.text().strip()
            cfg["broker"]["qmt_account"] = self.e_qmt_acct.text().strip()
            cfg["broker"]["http_base_url"] = self.e_http_url.text().strip()
            cfg["broker"]["http_token"] = self.e_http_token.text().strip()
            cfg["broker"]["auto_sync"] = self.e_autosync.isChecked()
            cfg.setdefault("rpa", {})["auto_run"] = self.e_autorun.isChecked()

            cfg["data"]["primary"] = self.e_primary.currentData()
            cfg["data"]["backup"] = self.e_backup.currentData()
            cfg["data"]["history_days"] = int(self.e_hist.value())
            cfg["data"]["request_interval_sec"] = self.e_interval.value()
            cfg["data"]["allow_synthetic"] = self.e_synth.isChecked()

            cfg["risk"]["single_stop_loss"] = self.e_stop.value() / 100
            cfg["risk"]["single_peak_drawdown"] = self.e_peak.value() / 100
            cfg["risk"]["portfolio_dd_half"] = self.e_dd_half.value() / 100
            cfg["risk"]["portfolio_dd_flat"] = self.e_dd_flat.value() / 100
            cfg["risk"]["halt_days"] = int(self.e_halt.value())
            cfg["risk"]["annual_vol_cap"] = self.e_vol.value() / 100
            cfg["risk"]["vol_reduce_ratio"] = self.e_ratio.value() / 100
            cfg["risk"]["index_crash_day"] = self.e_crash.value() / 100
            cfg["profiles"].setdefault("aggressive_lf", {}).setdefault("strategy", {})[
                "use_timing"] = not self.e_timing.isChecked()

            cfg["schedule"]["enabled"] = self.e_sched.isChecked()
            dc = cfg.setdefault("decision", {})
            dc["mode"] = self.cb_dec_mode.currentData() or "close"
            dc["live_auto_execute"] = self.chk_live_auto.isChecked()
            dc["live_max_orders_per_day"] = int(self.sp_live_max.value())
            ic = cfg.setdefault("intraday", {})
            ic["enabled"] = True
            ic["interval_sec"] = max(60, int(self.sp_intra_min.value()) * 60)
            ic["max_orders_per_day"] = int(self.sp_live_max.value())
            for job in cfg["schedule"].get("jobs", []):
                e = self.job_edits.get(job["id"])
                if e and e.text().strip():
                    job["time"] = e.text().strip()
            cfg.setdefault("mobile", {})
            cfg["mobile"]["enabled"] = self.e_mobile_on.isChecked()
            cfg["mobile"]["port"] = int(self.e_mobile_port.value())
            tok = self.e_mobile_token.text().strip() or \
                (cfg["mobile"].get("token") or "").strip()
            if not tok:
                tok = secrets.token_urlsafe(16)   # 绝不让空令牌上线
            cfg["mobile"]["token"] = tok
            cfg["mobile"].setdefault("bind", "0.0.0.0")
            # 策略组合：至少一个；多个必须共用同一本账
            shared = self.chk_shared.isChecked()
            if shared:
                cur = str(cfg["account"].get("primary_ledger") or "").strip()
                first_on = next((p for p, c in self.prof_checks.items() if c.isChecked()), "")
                cfg["account"]["primary_ledger"] = cur or first_on
            else:
                cfg["account"]["primary_ledger"] = ""
            selected = {p: c.isChecked() for p, c in self.prof_checks.items()}
            caps = {p: float(sp.value()) for p, sp in self.prof_caps.items()}
            try:
                enabled = cfgmod.apply_profile_selection(cfg, selected, caps)
            except ValueError as exc:
                self.toast(str(exc), "warn")
                return
            # 执行组合必须落在启用列表里，否则回落第一个
            pick = self.cb_exec.currentData()
            cfg["account"]["executor"] = pick if pick in enabled else enabled[0]

            cfgmod.save_config(cfg)
            self.app.engine.reload_config(cfg)
            self.app.reload_profiles()
            self.app.reload_broker()
            self.app.reload_mobile()
            self.refresh()
            self.status.setText("设置已保存并生效")
            self.toast("设置已保存", "ok")
            mc = self.app.engine.min_capital(self.app.profile)
            if float(cfg["account"]["initial_capital"]) < mc["min_capital"]:
                self.toast(f"本金低于 {mc['min_capital']:,.0f} 元：{mc['name']} 一手要 "
                           f"{mc['lot_value']:,.0f} 元，建仓时会买不进", "warn")
            self.app.refresh_all()
        except Exception as exc:  # noqa: BLE001
            self.toast(f"保存失败：{exc}", "error")

    def _probe(self) -> None:
        agent = self.app.engine.agent
        self.btn_probe.setEnabled(False)
        self.probe_result.setText("正在连接…")

        def done(res):
            self.btn_probe.setEnabled(True)
            ok, msg = res
            self.probe_result.setText(("✓ " if ok else "✗ ") + msg)
            self.probe_result.setStyleSheet(
                f"color:{COL['cyan'] if ok else COL['down']}; font-size:12px;")

        def err(msg, tb):
            self.btn_probe.setEnabled(True)
            self.probe_result.setText(f"✗ {msg}")
        self.app.run_bg("probe", agent.probe, done, err, busy="测试连接")

    def _test_account(self) -> None:
        """用当前表单里的通道参数直接连一次，不需要先保存。"""
        import copy
        from ...broker.factory import create_broker
        cfg = copy.deepcopy(self.app.engine.cfg)
        br = cfg["broker"]
        br["adapter"] = self.e_adapter.currentData()
        br["qmt_path"] = self.e_qmt_path.text().strip()
        br["qmt_account"] = self.e_qmt_acct.text().strip()
        br["http_base_url"] = self.e_http_url.text().strip()
        br["http_token"] = self.e_http_token.text().strip()
        adapter = br["adapter"]
        p = self.app.profile
        store, hub = self.app.store, self.app.engine.hub
        self.btn_test_acc.setEnabled(False)
        self.acc_result.setText("正在连接…")
        self.acc_result.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")

        def run():
            broker = create_broker(cfg, store, hub, force=adapter)
            acc = broker.account(p)
            acc["label"] = broker.label
            return acc

        def done(acc: dict) -> None:
            self.btn_test_acc.setEnabled(True)
            if not acc.get("ok"):
                self.acc_result.setText("✗ " + str(acc.get("message") or "连接失败"))
                self.acc_result.setStyleSheet(f"color:{COL['down']}; font-size:11px;")
                return
            txt = (f"✓ {acc.get('label') or acc.get('broker')}  ·  现金 ¥{acc.get('cash', 0):,.2f}"
                   f"  ·  持仓 {len(acc.get('positions', []))} 只"
                   f"  ·  总资产 ¥{acc.get('total', 0):,.2f}")
            self.acc_result.setText(txt)
            self.acc_result.setStyleSheet(f"color:{COL['cyan']}; font-size:11px;")

        def err(msg: str, tb: str) -> None:
            self.btn_test_acc.setEnabled(True)
            self.acc_result.setText(f"✗ {msg}")
            self.acc_result.setStyleSheet(f"color:{COL['down']}; font-size:11px;")

        self.app.run_bg("test-account", run, done, err, busy="连接账户")

    def _new_token(self) -> None:
        import secrets
        self.e_mobile_token.setText(secrets.token_urlsafe(9))
        self.toast("已生成新令牌，点「保存设置」后生效；旧链接会失效", "info")

    def _copy_url(self) -> None:
        url = self.lab_mobile_url.text()
        if not url or url.startswith("未"):
            self.toast("手机端还没启动", "warn")
            return
        QApplication.clipboard().setText(url)
        self.toast("链接已复制，发到手机浏览器打开", "ok")

    def _export_cfg(self) -> None:
        import copy
        import json
        from datetime import datetime
        from pathlib import Path
        from PyQt5.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(
            self, "导出配置", f"quant-config-{datetime.now():%Y%m%d_%H%M}.json", "JSON (*.json)")
        if not path:
            return
        data = copy.deepcopy(self.app.engine.cfg)
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.toast("配置已导出（含 API Key，注意保管）", "ok")

    def _import_cfg(self) -> None:
        import json
        from pathlib import Path
        from PyQt5.QtWidgets import QFileDialog, QMessageBox
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", "", "JSON (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "profiles" not in data:
                raise ValueError("不是本程序的配置文件")
        except Exception as exc:  # noqa: BLE001
            self.toast(f"导入失败：{exc}", "error")
            return
        if QMessageBox.question(self, "导入配置",
                                "将用文件里的配置覆盖当前设置（账户、通道、模型、风控），\n"
                                "账本与持仓不受影响。继续？") != QMessageBox.Yes:
            return
        cfg = cfgmod.deep_merge(cfgmod.DEFAULTS, data)
        cfgmod.save_config(cfg)
        self.app.cfg = cfg
        self.app.engine.reload_config(cfg)
        self.app.reload_broker()
        self.app.reload_mobile()
        self.refresh()
        self.toast("配置已导入并生效", "ok")

    def _reset(self) -> None:
        p = self.app.profile
        if QMessageBox.question(
                self, "重置账户",
                f"将清空「{p}」的持仓、订单、净值与决策记录，并把现金重置为设定本金。\n\n确定继续？"
        ) != QMessageBox.Yes:
            return
        cap = self.app.engine.capital_of(p)
        self.app.store.reset_profile(p, cap)
        self.toast(f"{p} 已重置为 {cap:,.0f} 元", "ok")
        self.app.refresh_all()
