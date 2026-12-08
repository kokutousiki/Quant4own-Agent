"""日志页：实时事件流。"""
from __future__ import annotations

import os
import subprocess

from PyQt5.QtCore import QObject, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QTextCursor
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QPlainTextEdit,
                             QPushButton, QVBoxLayout)

from ... import config as cfgmod
from ...util import BUS
from ..theme import COL
from .base import BasePage

LEVEL_COLOR = {"INFO": COL["text2"], "WARN": COL["warn"], "ERROR": COL["up"],
               "DEBUG": COL["text3"], "CRIT": COL["danger"]}


class _Bridge(QObject):
    record = pyqtSignal(dict)


class LogsPage(BasePage):
    title = "日志"
    subtitle = "调度、决策、执行与告警"
    key = "logs"

    def build(self) -> None:
        self._level = "ALL"
        self._bridge = _Bridge()
        self._bridge.record.connect(self._append)
        BUS.subscribe(lambda rec: self._bridge.record.emit(rec))
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(11)

        bar = QHBoxLayout()
        bar.setSpacing(9)
        bar.addWidget(QLabel("级别"))
        self.cb_level = QComboBox()
        for k, v in [("全部", "ALL"), ("INFO", "INFO"), ("WARN", "WARN"), ("ERROR", "ERROR")]:
            self.cb_level.addItem(k, v)
        self.cb_level.setFixedWidth(100)
        bar.addWidget(self.cb_level)
        self.cb_auto = QCheckBox("自动滚动")
        self.cb_auto.setChecked(True)
        bar.addWidget(self.cb_auto)
        bar.addStretch(1)
        self.count = QLabel("")
        self.count.setObjectName("dim")
        bar.addWidget(self.count)
        self.btn_clear = QPushButton("清空显示")
        self.btn_dir = QPushButton("打开日志目录")
        bar.addWidget(self.btn_clear)
        bar.addWidget(self.btn_dir)
        root.addLayout(bar)

        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(5000)
        self.text.setStyleSheet(
            f"background:#080C12; border:1px solid #16202C; border-radius:8px;"
            f"color:{COL['text2']}; font-family:Consolas; font-size:12px; padding:8px;")
        root.addWidget(self.text, 1)

        self.cb_level.currentIndexChanged.connect(self._on_level)
        self.btn_clear.clicked.connect(lambda: self.text.clear())
        self.btn_dir.clicked.connect(self._open_dir)

    def refresh(self) -> None:
        self.text.clear()
        for rec in BUS.tail(500):
            self._append(rec, force=True)

    def _on_level(self) -> None:
        self._level = self.cb_level.currentData()
        self.refresh()

    def _append(self, rec: dict, force: bool = False) -> None:
        if not force and self._level != "ALL" and rec.get("level") != self._level:
            return
        color = LEVEL_COLOR.get(rec.get("level"), COL["text2"])
        line = f"{rec.get('ts', '')}  {rec.get('level', ''):<5}  {rec.get('message', '')}"
        extra = {k: v for k, v in rec.items() if k not in ("ts", "level", "message")}
        if extra:
            line += "   " + "  ".join(f"{k}={v}" for k, v in extra.items())
        self.text.appendHtml(
            f'<span style="color:{color}; white-space:pre;">{self._esc(line)}</span>')
        if self.cb_auto.isChecked():
            self.text.moveCursor(QTextCursor.End)

    @staticmethod
    def _esc(s: str) -> str:
        return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    def _open_dir(self) -> None:
        path = str(cfgmod.LOG_DIR)
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", path])
