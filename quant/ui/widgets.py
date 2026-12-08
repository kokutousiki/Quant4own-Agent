"""通用控件与图表（全部自绘，无第三方图表依赖）。"""
from __future__ import annotations

import math
from datetime import datetime

from PyQt5.QtCore import (QAbstractTableModel, QModelIndex, QPoint, QPointF, QRectF, QSize,
                          Qt, QTimer, pyqtSignal)
from PyQt5.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                         QPainterPath, QPalette, QPen)
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFrame, QHBoxLayout,
                             QHeaderView, QLabel, QSizePolicy, QStyle, QStyledItemDelegate,
                             QStyleOptionViewItem, QTableView, QVBoxLayout, QWidget)

from .theme import COL, FONT_NUM, FONT_UI, ui_font


# ---------------------------------------------------------------- helpers
def money(v: float, digits: int = 2, symbol: bool = True) -> str:
    s = f"{v:,.{digits}f}"
    return f"¥{s}" if symbol else s


def pct(v: float, digits: int = 2, sign: bool = True) -> str:
    if v is None:
        return "—"
    return f"{v * 100:+.{digits}f}%" if sign else f"{v * 100:.{digits}f}%"


def compact_money(v: float) -> str:
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if a >= 1e4:
        return f"{v / 1e4:.2f}万"
    return f"{v:.0f}"


class Card(QFrame):
    def __init__(self, title: str = "", subtitle: str = "", parent=None,
                 object_name: str = "card") -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(16, 14, 16, 14)
        self._lay.setSpacing(10)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("h3")
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("dim")
        if title:
            self.header.addWidget(self.title_label)
        if subtitle:
            self.header.addWidget(self.subtitle_label)
        self.header.addStretch(1)
        self._has_header = bool(title or subtitle)
        if self._has_header:
            self._lay.addLayout(self.header)

    def add_right(self, w: QWidget) -> None:
        self.header.addWidget(w)

    def add(self, w: QWidget, stretch: int = 0) -> None:
        self._lay.addWidget(w, stretch)

    def add_layout(self, lay, stretch: int = 0) -> None:
        self._lay.addLayout(lay, stretch)

    def body(self) -> QVBoxLayout:
        return self._lay


class HSep(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("hline")
        self.setFixedHeight(1)


class Badge(QLabel):
    KINDS = {
        "up": ("#2A1418", "#F6465D"), "down": ("#0E241C", "#0ECB81"),
        "warn": ("#2A2310", "#F0B90B"), "danger": ("#2E1215", "#FF6B6B"),
        "info": ("#101F38", "#5B9CFF"), "muted": ("#161D28", "#8A99AE"),
        "accent": ("#1B2B4D", "#7FB0FF"), "live": ("#2C1216", "#FF5A5F"),
        "ok": ("#0F2A22", "#2ED3B7"),
    }

    def __init__(self, text: str = "", kind: str = "muted", parent=None) -> None:
        super().__init__(text, parent)
        self.set_kind(kind)
        self.setAlignment(Qt.AlignCenter)
        f = QFont(FONT_UI, 8)
        f.setBold(True)
        self.setFont(f)

    def set_kind(self, kind: str) -> None:
        if getattr(self, "_kind", None) == kind:
            return
        self._kind = kind
        bg, fg = self.KINDS.get(kind, self.KINDS["muted"])
        self.setStyleSheet(
            f"background:{bg}; color:{fg}; border-radius:9px; padding:2px 9px;"
            f"border:1px solid {fg}33; font-size:11px;")
        self.setFixedHeight(20)


class Chip(QLabel):
    """目标权重等小标签：用富文本 + 内边距，避免 QLabel 内嵌布局导致的尺寸塌陷。"""

    def __init__(self, text: str, sub: str = "", color: str | None = None, parent=None) -> None:
        dot = color or COL["accent"]
        html = (f'<span style="color:{dot};">●</span>&nbsp;'
                f'<span style="color:#E8EEF7;">{text}</span>')
        if sub:
            html += (f'&nbsp;<span style="color:{COL["text2"]};'
                     f'font-family:{FONT_NUM};">{sub}</span>')
        super().__init__(html, parent)
        self.setTextFormat(Qt.RichText)
        self.setObjectName("chip")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        fm = QFontMetrics(ui_font(12))
        w = fm.horizontalAdvance(text) + (fm.horizontalAdvance(sub) if sub else 0) + 40
        self.setFixedSize(w, 26)


class StatusDot(QWidget):
    def __init__(self, color: str = None, text: str = "", parent=None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.dot = QLabel()
        self.dot.setFixedSize(7, 7)
        self.set_color(color or COL["down"])
        self.text = QLabel(text)
        self.text.setStyleSheet(f"color:{COL['text2']}; font-size:12px;")
        lay.addWidget(self.dot)
        lay.addWidget(self.text)

    def set_color(self, color: str) -> None:
        self.dot.setStyleSheet(f"background:{color}; border-radius:3px;")

    def set_text(self, text: str) -> None:
        self.text.setText(text)


class KpiCard(QFrame):
    def __init__(self, label: str, value: str = "—", delta: str = "",
                 hint: str = "", accent: str = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.accent = accent or COL["accent"]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.label = QLabel(label)
        self.label.setStyleSheet(f"color:{COL['text3']}; font-size:11px; letter-spacing:1px;")
        top.addWidget(self.label)
        top.addStretch(1)
        self.dot = QLabel("●")
        self.dot.setStyleSheet(f"color:{self.accent}; font-size:9px;")
        top.addWidget(self.dot)
        lay.addLayout(top)
        self.value = QLabel(value)
        self.value.setObjectName("kpi")
        self.value.setStyleSheet(f"color:{COL['text']}; font-family:{FONT_NUM};"
                                 f"font-size:23px; font-weight:700;")
        lay.addWidget(self.value)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.delta = QLabel(delta)
        self.delta.setStyleSheet(f"color:{COL['text2']}; font-family:{FONT_NUM}; font-size:12px;")
        self._delta_color: str | None = COL["text2"]
        self.hint = QLabel(hint)
        self.hint.setStyleSheet(f"color:{COL['text3']}; font-size:11px;")
        bottom.addWidget(self.delta)
        bottom.addWidget(self.hint)
        bottom.addStretch(1)
        lay.addLayout(bottom)

    def set(self, value: str, delta: str = "", hint: str = "", delta_color: str | None = None) -> None:
        self.value.setText(value)
        self.delta.setText(delta)
        self.hint.setText(hint)
        if delta_color and delta_color != self._delta_color:
            self._delta_color = delta_color
            self.delta.setStyleSheet(
                f"color:{delta_color}; font-family:{FONT_NUM}; font-size:12px;")


class _TableModel(QAbstractTableModel):
    """轻量表格模型：只在数据变化时 reset，滚动的行才绘制。"""

    def __init__(self, headers: list[str]) -> None:
        super().__init__()
        self.headers = headers
        self.rows: list[list[str]] = []
        self.colors: list[list] = []
        self.aligns: list[int] = []
        self.fonts: list[QFont] = []

    def set_data(self, rows: list[list], colors, align_right, bold) -> None:
        self.beginResetModel()
        align_right = align_right or set()
        bold = bold or set()
        self.rows = [["" if v is None else str(v) for v in r] for r in rows]
        self.colors = [[QColor(c) if c else None for c in (cols or [])] for cols in (colors or [])]
        self.aligns = [int(Qt.AlignRight | Qt.AlignVCenter) if i in align_right
                       else int(Qt.AlignLeft | Qt.AlignVCenter)
                       for i in range(len(self.headers))]
        self.fonts = [ui_font(12, bold=(i in bold), mono=(i in align_right))
                      for i in range(len(self.headers))]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self.headers):
            return self.headers[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if role == Qt.DisplayRole:
            try:
                return self.rows[r][c]
            except IndexError:
                return ""
        if role == Qt.TextAlignmentRole:
            return self.aligns[c] if c < len(self.aligns) else int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            try:
                return self.colors[r][c]
            except IndexError:
                return None
        if role == Qt.FontRole:
            return self.fonts[c] if c < len(self.fonts) else None
        if role == Qt.ToolTipRole:
            try:
                text = self.rows[r][c]
            except IndexError:
                return None
            return text if len(text) > 12 else None
        return None


class _CellDelegate(QStyledItemDelegate):
    """自绘单元格：固定 10px 侧边距 + 省略号，背景自己画（选中/斑马纹/悬停）。"""

    PAD = 10
    BG_SEL = QColor("#1A2740")
    BG_ALT = QColor("#0E1520")
    BG_HOVER = QColor(255, 255, 255, 8)
    LINE = QColor("#141C27")

    def sizeHint(self, option, index):  # noqa: N802
        return QSize(60, 34)

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        rect = opt.rect
        selected = bool(opt.state & QStyle.State_Selected)
        hover = bool(opt.state & QStyle.State_MouseOver)

        painter.save()
        painter.setClipRect(rect)
        if selected:
            painter.fillRect(rect, self.BG_SEL)
        elif hover:
            painter.fillRect(rect, self.BG_HOVER)
        elif index.row() % 2 == 1:
            painter.fillRect(rect, self.BG_ALT)
        painter.setPen(self.LINE)
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())

        text = index.data(Qt.DisplayRole)
        if text:
            font = index.data(Qt.FontRole) or opt.font
            painter.setFont(font)
            color = index.data(Qt.ForegroundRole)
            if isinstance(color, QBrush):
                color = color.color()
            if not isinstance(color, QColor):
                color = opt.palette.color(QPalette.Text)
            if selected:
                color = QColor("#FFFFFF")
            painter.setPen(color)
            align = index.data(Qt.TextAlignmentRole)
            align = int(align) if align is not None else int(Qt.AlignLeft | Qt.AlignVCenter)
            inner = rect.adjusted(self.PAD, 0, -self.PAD, 0)
            fm = painter.fontMetrics()
            painter.drawText(inner, align,
                             fm.elidedText(str(text), Qt.ElideRight, max(0, inner.width())))
        painter.restore()


class DataTable(QTableView):
    """列定义 + set_rows 的表格；底层用 model/view，刷新只 reset 模型。"""

    def __init__(self, columns: list[tuple[str, int]], parent=None,
                 stretch_last: bool = True, row_height: int = 34) -> None:
        super().__init__(parent)
        self._cols = columns
        self._model = _TableModel([c[0] for c in columns])
        self.setModel(self._model)
        self.setItemDelegate(_CellDelegate(self))
        self.setShowGrid(False)
        self.setAlternatingRowColors(False)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(row_height)
        self.horizontalHeader().setHighlightSections(False)
        self.horizontalHeader().setFixedHeight(30)
        self.horizontalHeader().setStretchLastSection(stretch_last)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for i, (_, w) in enumerate(columns):
            if i > 0:
                self.setColumnWidth(i, w)
        self.setObjectName("dataTable")
        self.selection_changed = self.selectionModel().selectionChanged
        self._sig = None

    def clear_rows(self) -> None:
        self._model.set_data([], None, None, None)

    def add_row(self, values: list, colors: list[str | None] | None = None,
                align_right: set[int] | None = None, bold: set[int] | None = None) -> int:
        rows = [r[:] for r in self._model.rows]
        rows.append(["" if v is None else str(v) for v in values])
        self.set_rows(rows, None, align_right, bold)
        return len(rows) - 1

    def set_rows(self, rows: list[list], colors: list[list[str | None]] | None = None,
                 align_right: set[int] | None = None, bold: set[int] | None = None) -> None:
        sig = (tuple(tuple(r) for r in rows),
               tuple(tuple(c or "" for c in col) for col in (colors or [])),
               tuple(sorted(align_right or ())), tuple(sorted(bold or ())))
        if sig == self._sig:
            return
        self._sig = sig
        self._model.set_data(rows, colors, align_right, bold)


# ---------------------------------------------------------------- charts
class LineChart(QWidget):
    """净值 / 价格折线，带渐变面积与悬浮读数。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.points: list[tuple[str, float]] = []
        self.color = COL["cyan"]
        self.unit = ""
        self.setMinimumHeight(180)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self._hover = -1
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_data(self, points: list[tuple[str, float]], color: str | None = None,
                 unit: str = "") -> None:
        self.points = [(str(p[0]), float(p[1])) for p in points if p[1] is not None]
        self.color = color or COL["cyan"]
        self.unit = unit
        self._hover = -1
        self.update()

    def sizeHint(self):
        return QSize(520, 190)

    def _rect(self) -> tuple[float, float, float, float]:
        return 68, 14, max(10, self.width() - 82), max(10, self.height() - 34)

    @staticmethod
    def _fmt_val(v: float) -> str:
        a = abs(v)
        if a >= 1e6:
            return f"{v / 1e4:.0f}万"
        if a >= 1000:
            return f"{v:,.0f}"
        return f"{v:,.2f}"

    def mouseMoveEvent(self, e) -> None:
        if len(self.points) < 2:
            return
        x0, y0, w, h = self._rect()
        if e.x() < x0 - 10 or e.x() > x0 + w + 10:
            if self._hover != -1:
                self._hover = -1
                self.update()
            return
        n = len(self.points)
        idx = int(round((e.x() - x0) / w * (n - 1)))
        idx = max(0, min(n - 1, idx))
        if idx != self._hover:
            self._hover = idx
            self.update()

    def leaveEvent(self, e) -> None:
        if self._hover != -1:
            self._hover = -1
            self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(COL["card"]))
        x0, y0, w, h = self._rect()
        if len(self.points) < 2:
            p.setPen(QColor(COL["text3"]))
            p.setFont(QFont(FONT_UI, 9))
            p.drawText(self.rect(), Qt.AlignCenter, "暂无数据")
            return
        vals = [v for _, v in self.points]
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            hi = lo + 1
            lo = lo - 1
        pad = (hi - lo) * 0.12
        lo -= pad
        hi += pad
        span = hi - lo

        def yy(v: float) -> float:
            return y0 + h - (v - lo) / span * h

        def xx(i: int) -> float:
            return x0 + (i / (len(vals) - 1)) * w

        # 网格 + y 轴
        p.setFont(QFont(FONT_NUM, 7))
        for k in range(4):
            gy = y0 + h * k / 3
            p.setPen(QPen(QColor("#1A2432"), 1, Qt.DashLine))
            p.drawLine(QPointF(x0, gy), QPointF(x0 + w, gy))
            val = hi - span * k / 3
            p.setPen(QColor(COL["text3"]))
            p.drawText(QRectF(2, gy - 8, x0 - 12, 16), Qt.AlignRight | Qt.AlignVCenter,
                       self._fmt_val(val))

        # 面积
        path = QPainterPath()
        path.moveTo(xx(0), y0 + h)
        for i, v in enumerate(vals):
            path.lineTo(xx(i), yy(v))
        path.lineTo(xx(len(vals) - 1), y0 + h)
        path.closeSubpath()
        grad = QLinearGradient(0, y0, 0, y0 + h)
        c = QColor(self.color)
        c.setAlpha(70)
        grad.setColorAt(0.0, c)
        c2 = QColor(self.color)
        c2.setAlpha(0)
        grad.setColorAt(1.0, c2)
        p.fillPath(path, QBrush(grad))

        # 折线
        line = QPainterPath()
        line.moveTo(xx(0), yy(vals[0]))
        for i, v in enumerate(vals[1:], 1):
            line.lineTo(xx(i), yy(v))
        p.setPen(QPen(QColor(self.color), 1.8))
        p.drawPath(line)

        # 末端点
        p.setBrush(QColor(self.color))
        p.setPen(QPen(QColor(COL["card"]), 2))
        p.drawEllipse(QPointF(xx(len(vals) - 1), yy(vals[-1])), 4, 4)

        # x 轴标签
        p.setPen(QColor(COL["text3"]))
        p.setFont(QFont(FONT_NUM, 7))
        n = len(vals)
        for k in (0, n // 3, 2 * n // 3, n - 1):
            if 0 <= k < n:
                lab = self._label_for(k)
                pxt = min(max(xx(k), 26), x0 + w - 30)
                tw = 62
                p.drawText(QRectF(pxt - tw / 2, y0 + h + 6, tw, 14),
                           Qt.AlignCenter, lab)

        # 悬浮
        if 0 <= self._hover < len(vals):
            i = self._hover
            hx, hy = xx(i), yy(vals[i])
            p.setPen(QPen(QColor("#3A4D66"), 1, Qt.DashLine))
            p.drawLine(QPointF(hx, y0), QPointF(hx, y0 + h))
            p.setBrush(QColor(self.color))
            p.setPen(QPen(QColor(COL["card"]), 2))
            p.drawEllipse(QPointF(hx, hy), 4, 4)
            txt = f"{self._label_for(i)}   {vals[i]:,.2f}{self.unit}"
            p.setFont(QFont(FONT_NUM, 8))
            fm = QFontMetrics(p.font())
            tw = fm.width(txt) + 16
            bx = min(max(x0, hx - tw / 2), x0 + w - tw)
            rect = QRectF(bx, max(2, hy - 30), tw, 22)
            p.setBrush(QColor("#1A2433"))
            p.setPen(QPen(QColor(COL["border_hi"]), 1))
            p.drawRoundedRect(rect, 5, 5)
            p.setPen(QColor(COL["text"]))
            p.drawText(rect, Qt.AlignCenter, txt)

    @staticmethod
    def _fmt_label(s: str) -> str:
        s = str(s)
        if len(s) >= 10 and s[4] == "-":
            return s[5:10]
        return s[:7]

    def _label_for(self, i: int) -> str:
        """跨度超过 1 年时显示 年-月，否则 月-日。"""
        s = str(self.points[i][0])
        if len(s) < 10 or s[4] != "-":
            return s[:7]
        try:
            span = abs((datetime.fromisoformat(self.points[-1][0])
                        - datetime.fromisoformat(self.points[0][0])).days)
        except Exception:
            span = 0
        return f"{s[:4]}-{s[5:7]}" if span > 400 else s[5:10]


class CandleChart(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.bars: list[dict] = []
        self.title = ""
        self.setMinimumHeight(220)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self._hover = -1

    def set_data(self, bars: list[dict], title: str = "") -> None:
        self.bars = bars[-160:]
        self.title = title
        self._hover = -1
        self.update()

    def sizeHint(self):
        return QSize(560, 240)

    def mouseMoveEvent(self, e) -> None:
        if not self.bars:
            return
        x0, y0, w, h = 10, 22, self.width() - 64, self.height() - 62
        if not (x0 <= e.x() <= x0 + w):
            return
        n = len(self.bars)
        idx = int((e.x() - x0) / w * n)
        idx = max(0, min(n - 1, idx))
        if idx != self._hover:
            self._hover = idx
            self.update()

    def leaveEvent(self, e) -> None:
        self._hover = -1
        self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(COL["card"]))
        if len(self.bars) < 2:
            p.setPen(QColor(COL["text3"]))
            p.setFont(QFont(FONT_UI, 9))
            p.drawText(self.rect(), Qt.AlignCenter, "选择标的后显示 K 线")
            return
        bars = self.bars
        left, top = 10, 22
        w = max(20, self.width() - 66)
        total_h = self.height() - 62
        price_h = total_h * 0.76
        vol_h = total_h * 0.18
        vol_top = top + price_h + 10

        hi = max(max(b["high"], b["ma20"] or 0, b["ma60"] or 0) for b in bars)
        lo = min(min(b["low"], b["ma20"] or 1e9, b["ma60"] or 1e9) for b in bars)
        if hi - lo < 1e-9:
            hi, lo = hi * 1.01, lo * 0.99
        pad = (hi - lo) * 0.06
        hi += pad
        lo -= pad
        span = hi - lo
        bw = w / len(bars)

        def yy(v: float) -> float:
            return top + price_h - (v - lo) / span * price_h

        # 标题
        p.setFont(QFont(FONT_UI, 9, QFont.Bold))
        p.setPen(QColor(COL["text"]))
        p.drawText(QRectF(left, 2, 300, 18), Qt.AlignLeft | Qt.AlignVCenter, self.title)
        tw = QFontMetrics(p.font()).horizontalAdvance(self.title)
        lx0 = left + min(280, tw + 20)
        p.setFont(QFont(FONT_NUM, 7))
        p.setPen(QColor(COL["cyan"]))
        p.drawText(QRectF(lx0, 2, 40, 18), Qt.AlignLeft | Qt.AlignVCenter, "MA20")
        p.setPen(QColor(COL["orange"]))
        p.drawText(QRectF(lx0 + 38, 2, 40, 18), Qt.AlignLeft | Qt.AlignVCenter, "MA60")
        p.setPen(QColor(COL["text3"]))
        p.drawText(QRectF(lx0 + 80, 2, 200, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   f"{len(bars)} 个交易日")

        # 网格
        p.setFont(QFont(FONT_NUM, 7))
        for k in range(4):
            gy = top + price_h * k / 3
            p.setPen(QPen(QColor("#1A2432"), 1, Qt.DashLine))
            p.drawLine(QPointF(left, gy), QPointF(left + w, gy))
            p.setPen(QColor(COL["text3"]))
            p.drawText(QRectF(left + w + 6, gy - 8, 54, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       f"{hi - span * k / 3:.3f}")

        # 蜡烛
        for i, b in enumerate(bars):
            cx = left + bw * (i + 0.5)
            up = b["close"] >= b["open"]
            col = QColor(COL["up"] if up else COL["down"])
            p.setPen(QPen(col, 1))
            p.drawLine(QPointF(cx, yy(b["high"])), QPointF(cx, yy(b["low"])))
            body_top = yy(max(b["open"], b["close"]))
            body_bot = yy(min(b["open"], b["close"]))
            bh = max(1.0, body_bot - body_top)
            rect = QRectF(cx - max(1.0, bw * 0.32), body_top, max(1.6, bw * 0.64), bh)
            p.fillRect(rect, col)
            if self._hover == i:
                p.setPen(QPen(QColor("#8FA6C4"), 1, Qt.DashLine))
                p.drawLine(QPointF(cx, top), QPointF(cx, vol_top + vol_h))

        # 均线
        for key, colr in (("ma20", COL["cyan"]), ("ma60", COL["orange"])):
            path = QPainterPath()
            started = False
            for i, b in enumerate(bars):
                v = b.get(key)
                if v is None or v != v:
                    continue
                pt = QPointF(left + bw * (i + 0.5), yy(v))
                if not started:
                    path.moveTo(pt)
                    started = True
                else:
                    path.lineTo(pt)
            if started:
                p.setPen(QPen(QColor(colr), 1.2))
                p.drawPath(path)

        # 成交量
        vmax = max((b["volume"] for b in bars), default=1) or 1
        for i, b in enumerate(bars):
            cx = left + bw * (i + 0.5)
            up = b["close"] >= b["open"]
            col = QColor(COL["up"] if up else COL["down"])
            col.setAlpha(150)
            vh = (b["volume"] / vmax) * vol_h
            p.fillRect(QRectF(cx - max(1.0, bw * 0.32), vol_top + vol_h - vh,
                              max(1.6, bw * 0.64), vh), col)

        # x 轴
        p.setPen(QColor(COL["text3"]))
        p.setFont(QFont(FONT_NUM, 7))
        for k in (0, len(bars) // 3, 2 * len(bars) // 3, len(bars) - 1):
            lab = str(bars[k]["date"])[5:10]
            p.drawText(QRectF(left + bw * k - 20, vol_top + vol_h + 4, 50, 14),
                       Qt.AlignLeft, lab)

        # 悬浮信息
        if 0 <= self._hover < len(bars):
            b = bars[self._hover]
            txt = (f"{b['date']}  开 {b['open']:.3f}  高 {b['high']:.3f}  "
                   f"低 {b['low']:.3f}  收 {b['close']:.3f}")
            p.setFont(QFont(FONT_NUM, 8))
            p.setBrush(QColor("#1A2433"))
            p.setPen(QPen(QColor(COL["border_hi"]), 1))
            rect = QRectF(left, top - 20, 420, 20)
            p.drawRoundedRect(rect, 4, 4)
            p.setPen(QColor(COL["text"]))
            p.drawText(rect, Qt.AlignCenter, txt)


class DonutChart(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.segments: list[tuple[str, float, str]] = []
        self.center_top = ""
        self.center_main = ""
        self.setMinimumHeight(170)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def set_data(self, segments: list[tuple[str, float, str]], center_top: str = "",
                 center_main: str = "") -> None:
        total = sum(s[1] for s in segments) or 1.0
        self.segments = [(s[0], s[1] / total, s[2]) for s in segments if s[1] > 0]
        self.center_top = center_top
        self.center_main = center_main
        self.update()

    def sizeHint(self):
        return QSize(300, 190)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(COL["card"]))
        if not self.segments:
            p.setPen(QColor(COL["text3"]))
            p.setFont(QFont(FONT_UI, 9))
            p.drawText(self.rect(), Qt.AlignCenter, "暂无持仓")
            return
        size = min(self.height() - 18, max(90, self.width() * 0.42))
        rect = QRectF(16, (self.height() - size) / 2, size, size)
        start = 90 * 16
        for _, frac, color in self.segments:
            span = int(-frac * 360 * 16)
            pen = QPen(QColor(color), 13)
            pen.setCapStyle(Qt.FlatCap)
            p.setPen(pen)
            p.drawArc(rect.adjusted(7, 7, -7, -7), start, span)
            start += span
        p.setPen(QColor(COL["text3"]))
        p.setFont(QFont(FONT_UI, 7))
        p.drawText(rect.adjusted(0, -14, 0, -14), Qt.AlignCenter, self.center_top)
        p.setPen(QColor(COL["text"]))
        p.setFont(QFont(FONT_NUM, 10, QFont.Bold))
        p.drawText(rect.adjusted(0, 10, 0, 10), Qt.AlignCenter, self.center_main)

        # 图例
        lx = int(rect.right()) + 20
        avail = self.width() - lx - 10
        if avail < 110:
            return
        ly = 18
        pct_w = 44
        label_w = max(40, avail - pct_w - 22)
        p.setFont(QFont(FONT_UI, 8))
        fm = QFontMetrics(p.font())
        for label, frac, color in self.segments[:8]:
            p.setBrush(QColor(color))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(lx, ly + 3, 8, 8), 2, 2)
            p.setPen(QColor(COL["text2"]))
            txt = fm.elidedText(label, Qt.ElideRight, label_w)
            p.drawText(QRectF(lx + 14, ly - 2, label_w, 16), Qt.AlignLeft | Qt.AlignVCenter, txt)
            p.setPen(QColor(COL["text"]))
            p.setFont(QFont(FONT_NUM, 8))
            p.drawText(QRectF(lx + 14 + label_w, ly - 2, pct_w, 16),
                       Qt.AlignRight | Qt.AlignVCenter, f"{frac * 100:.0f}%")
            p.setFont(QFont(FONT_UI, 8))
            ly += 20


class BarChart(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.values: list[tuple[str, float]] = []
        self.setMinimumHeight(140)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def set_data(self, values: list[tuple[str, float]]) -> None:
        self.values = values
        self.update()

    def sizeHint(self):
        return QSize(280, 150)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(COL["card"]))
        if not self.values:
            p.setPen(QColor(COL["text3"]))
            p.setFont(QFont(FONT_UI, 9))
            p.drawText(self.rect(), Qt.AlignCenter, "暂无数据")
            return
        left, top = 42, 14
        w = self.width() - 54
        h = self.height() - 34
        vals = [v for _, v in self.values]
        hi = max(max(vals), 0.0)
        lo = min(min(vals), 0.0)
        span = (hi - lo) or 1.0
        zero_y = top + (hi / span) * h
        p.setPen(QPen(QColor("#1A2432"), 1))
        p.drawLine(QPointF(left, zero_y), QPointF(left + w, zero_y))
        bw = w / len(self.values)
        p.setFont(QFont(FONT_NUM, 7))
        for i, (label, v) in enumerate(self.values):
            cx = left + bw * (i + 0.5)
            bh = abs(v) / span * h
            color = QColor(COL["up"] if v >= 0 else COL["down"])
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            if v >= 0:
                p.drawRect(QRectF(cx - bw * 0.3, zero_y - bh, max(2.0, bw * 0.6), bh))
            else:
                p.drawRect(QRectF(cx - bw * 0.3, zero_y, max(2.0, bw * 0.6), bh))
            step = max(1, math.ceil(len(self.values) / 5))
            if i % step == 0:
                p.setPen(QColor(COL["text3"]))
                txt = str(label)
                txt = txt[2:7] if len(txt) >= 7 else txt
                p.drawText(QRectF(cx - 18, self.height() - 15, 36, 12), Qt.AlignCenter, txt)


class Toast(QLabel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setVisible(False)
        self.setWordWrap(True)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, kind: str = "info", ms: int = 3200) -> None:
        colors = {"info": (COL["card_hi"], COL["text"], COL["border_hi"]),
                  "ok": ("#0F2A22", "#8FF3D8", "#2ED3B7"),
                  "warn": ("#2A2310", "#F5D97A", "#F0B90B"),
                  "error": ("#2E1215", "#FFB3B3", "#FF4D4F")}
        bg, fg, bd = colors.get(kind, colors["info"])
        self.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {bd}; border-radius:8px;"
            f"padding:10px 14px; font-size:12px;")
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            self.move(max(16, parent.width() - self.width() - 24),
                      max(16, parent.height() - self.height() - 44))
        self.raise_()
        self.show()
        self._timer.start(ms)


class Segmented(QWidget):
    changed = pyqtSignal(str)

    def __init__(self, items: list[tuple[str, str]], parent=None) -> None:
        super().__init__(parent)
        from PyQt5.QtWidgets import QButtonGroup, QPushButton
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for key, label in items:
            b = QPushButton(label)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.group.addButton(b)
            lay.addWidget(b)
            self.buttons[key] = b
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
        if items:
            self.buttons[items[0][0]].setChecked(True)

    def set_current(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)


class EmptyState(QFrame):
    def __init__(self, text: str = "暂无数据", hint: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 36, 20, 36)
        lay.setSpacing(8)
        icon = QLabel("◌")
        icon.setAlignment(Qt.AlignCenter)
        icon.setStyleSheet(f"color:{COL['text3']}; font-size:30px;")
        lab = QLabel(text)
        lab.setAlignment(Qt.AlignCenter)
        lab.setStyleSheet(f"color:{COL['text2']}; font-size:13px;")
        lay.addWidget(icon)
        lay.addWidget(lab)
        if hint:
            h = QLabel(hint)
            h.setAlignment(Qt.AlignCenter)
            h.setWordWrap(True)
            h.setStyleSheet(f"color:{COL['text3']}; font-size:12px;")
            lay.addWidget(h)


class DetailRow(QWidget):
    def __init__(self, label: str, value: str = "—", color: str | None = None,
                 mono: bool = True, parent=None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 1, 0, 1)
        lay.setSpacing(8)
        self.lab = QLabel(label)
        self.lab.setStyleSheet(f"color:{COL['text3']}; font-size:12px;")
        self.val = QLabel(value)
        self.val.setStyleSheet(
            f"color:{color or COL['text']};"
            f"font-family:{FONT_NUM if mono else FONT_UI}; font-size:12px;")
        self.val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.val.setWordWrap(False)
        self.val.setMinimumWidth(0)
        lay.addWidget(self.lab, 0)
        lay.addStretch(1)
        lay.addWidget(self.val, 1)

    def set(self, value: str, color: str | None = None) -> None:
        self.val.setText(value)
        if color and color != getattr(self, "_color", None):
            self._color = color
            self.val.setStyleSheet(
                f"color:{color}; font-family:{FONT_NUM}; font-size:12px;")


class MiniSpark(QWidget):
    """极简走势条，用于表格行内或卡片角标。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.values: list[float] = []
        self.color = COL["cyan"]
        self.setFixedSize(72, 26)

    def set_data(self, values: list[float], color: str | None = None) -> None:
        self.values = [float(v) for v in values if v is not None]
        self.color = color or COL["cyan"]
        self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if len(self.values) < 2:
            return
        lo, hi = min(self.values), max(self.values)
        span = (hi - lo) or 1.0
        w, h = self.width() - 2, self.height() - 4
        path = QPainterPath()
        for i, v in enumerate(self.values):
            x = 1 + i / (len(self.values) - 1) * w
            y = 2 + h - (v - lo) / span * h
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        p.setPen(QPen(QColor(self.color), 1.4))
        p.drawPath(path)
