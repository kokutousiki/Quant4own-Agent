"""页面基类。"""
from __future__ import annotations

from PyQt5.QtWidgets import QWidget

from ..theme import COL


class BasePage(QWidget):
    title = ""
    subtitle = ""
    key = ""

    def __init__(self, app, parent=None) -> None:
        super().__init__(parent)
        self.app = app
        self._built = False
        self._dirty = True

    def build(self) -> None:  # pragma: no cover - 子类实现
        pass

    def ensure_built(self) -> None:
        if not self._built:
            self.build()
            self._built = True

    def refresh(self) -> None:
        pass

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.ensure_built()
        if self._dirty:
            self.refresh()
            self._dirty = False

    def mark_dirty(self) -> None:
        self._dirty = True
        if self.isVisible():
            self.refresh()
            self._dirty = False

    # ---------------------------------------------------------- helpers
    def toast(self, msg: str, kind: str = "info") -> None:
        self.app.toast(msg, kind)
