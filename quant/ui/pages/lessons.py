"""记忆页：经验条目、周度归因。"""
from __future__ import annotations

from PyQt5.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                             QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                             QPushButton, QTextEdit, QVBoxLayout)

from ...core import pool
from ...util import iso, today_cn
from ..theme import COL
from ..widgets import Card, DataTable, KpiCard, pct
from .base import BasePage

STATUS_CN = {"active": "生效", "candidate": "候选", "retired": "退役"}


class LessonDialog(QDialog):
    def __init__(self, cfg: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新增经验")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        form = QFormLayout()
        form.setSpacing(9)
        self.scope = QComboBox()
        for p in cfg["profiles"]:
            self.scope.addItem(cfg["profiles"][p].get("label", p), p)
        self.scope.addItem("通用", "ALL")
        self.regime = QLineEdit("ALL")
        self.regime.setPlaceholderText("ALL 或 trend_up_lowvol 等")
        self.condition = QTextEdit()
        self.condition.setFixedHeight(64)
        self.condition.setPlaceholderText("触发条件，例如：进攻池在震荡市连续两次止损")
        self.action = QTextEdit()
        self.action.setFixedHeight(64)
        self.action.setPlaceholderText("应该怎么做，例如：把新开仓额度打 7 折")
        self.evidence = QDoubleSpinBox()
        self.evidence.setRange(0, 999)
        self.evidence.setDecimals(0)
        self.evidence.setValue(5)
        self.confidence = QDoubleSpinBox()
        self.confidence.setRange(0, 0.95)
        self.confidence.setSingleStep(0.05)
        self.confidence.setValue(0.5)
        form.addRow("适用范围", self.scope)
        form.addRow("市场状态", self.regime)
        form.addRow("条件", self.condition)
        form.addRow("动作", self.action)
        form.addRow("证据样本数", self.evidence)
        form.addRow("置信度", self.confidence)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("保存")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> dict:
        n = int(self.evidence.value())
        return {
            "valid_from": iso(today_cn()),
            "regime": self.regime.text().strip() or "ALL",
            "scope": self.scope.currentData(),
            "condition": self.condition.toPlainText().strip(),
            "action": self.action.toPlainText().strip(),
            "evidence_n": n,
            "confidence": self.confidence.value(),
            "status": "active" if n >= 5 else "candidate",
        }


class LessonsPage(BasePage):
    title = "记忆"
    subtitle = "经验沉淀与 as-of 检索"
    key = "lessons"

    def build(self) -> None:
        self._items: list[dict] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        kpi = QHBoxLayout()
        kpi.setSpacing(12)
        self.k_active = KpiCard("生效经验", "—", accent=COL["cyan"])
        self.k_cand = KpiCard("候选经验", "—", accent=COL["warn"])
        self.k_win = KpiCard("平均胜率", "—", accent=COL["accent"])
        self.k_budget = KpiCard("单次注入上限", "—", accent=COL["purple"])
        for k in (self.k_active, self.k_cand, self.k_win, self.k_budget):
            kpi.addWidget(k, 1)
        root.addLayout(kpi)

        bar = QHBoxLayout()
        self.hint = QLabel("—")
        self.hint.setObjectName("sub")
        bar.addWidget(self.hint)
        bar.addStretch(1)
        self.btn_review = QPushButton("运行周度归因")
        self.btn_review.setObjectName("primary")
        self.btn_add = QPushButton("新增经验")
        self.btn_promote = QPushButton("晋升为生效")
        for b in (self.btn_review, self.btn_add, self.btn_promote):
            bar.addWidget(b)
        root.addLayout(bar)

        card = Card("经验库", "仅 active 且样本 ≥5 的经验会注入决策快照")
        self.table = DataTable([("生效日", 92), ("范围", 88), ("状态", 68), ("条件", 300),
                                ("动作", 340), ("样本", 56), ("胜率", 60), ("置信度", 64)],
                               stretch_last=False)
        card.add(self.table, 1)
        root.addWidget(card, 1)

        self.btn_review.clicked.connect(self._review)
        self.btn_add.clicked.connect(self._add)
        self.btn_promote.clicked.connect(self._promote)

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        items = self.app.store.lessons(limit=200)
        self._items = items
        rows, colors = [], []
        for l in items:
            scope = l["scope"]
            scope_label = (pool.label(self.app.engine.cfg, scope)
                           if scope in self.app.engine.cfg["profiles"] else "通用")
            wr = l.get("win_rate")
            rows.append([l["valid_from"], scope_label, STATUS_CN.get(l["status"], l["status"]),
                         l["condition"], l["action"], str(l["evidence_n"]),
                         f"{wr * 100:.0f}%" if wr is not None else "—",
                         f"{float(l['confidence']):.2f}"])
            colors.append([COL["text3"], COL["text2"],
                           COL["cyan"] if l["status"] == "active" else
                           COL["warn"] if l["status"] == "candidate" else COL["text3"],
                           COL["text"], COL["text2"], COL["text2"], COL["text2"], COL["text2"]])
        self.table.set_rows(rows, colors, align_right={5, 6, 7})
        active = [l for l in items if l["status"] == "active"]
        cand = [l for l in items if l["status"] == "candidate"]
        wins = [float(l["win_rate"]) for l in items if l.get("win_rate") is not None]
        self.k_active.set(f"{len(active)} 条")
        self.k_cand.set(f"{len(cand)} 条")
        self.k_win.set(f"{(sum(wins) / len(wins) * 100):.0f}%" if wins else "—")
        self.k_budget.set(f"{self.app.engine.cfg['llm'].get('max_lessons', 8)} 条 / 次")
        self.hint.setText(f"共 {len(items)} 条；每日决策自动检索与当前 regime 匹配的经验")

    # ------------------------------------------------------------ actions
    def _review(self) -> None:
        cfg = self.app.engine.cfg
        store = self.app.store

        def run():
            from ...review.weekly import WeeklyReview
            return WeeklyReview(cfg, store).run()

        def done(res):
            self.toast(f"复盘完成：新增 {len(res['created'])} 条，晋升 {len(res['promoted'])} 条", "ok")
            self.refresh()

        self.app.run_bg("weekly", run, done, busy="周度归因")

    def _add(self) -> None:
        dlg = LessonDialog(self.app.engine.cfg, self)
        if dlg.exec_() != QDialog.Accepted:
            return
        v = dlg.values()
        if not v["condition"] or not v["action"]:
            self.toast("条件与动作不能为空", "warn")
            return
        self.app.store.add_lesson(v)
        self.toast("经验已保存", "ok")
        self.refresh()

    def _promote(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.toast("先选中一条经验", "warn")
            return
        i = rows[0].row()
        if not (0 <= i < len(self._items)):
            return
        l = self._items[i]
        if int(l["evidence_n"]) < 5:
            if QMessageBox.question(self, "证据不足",
                                    f"该经验只有 {l['evidence_n']} 条证据（门槛 5 条），仍要强制生效？") != QMessageBox.Yes:
                return
        self.app.store.update_lesson(int(l["id"]), status="active")
        self.toast("已晋升为生效经验", "ok")
        self.refresh()
