"""标的池页：特征表 + K 线 + 入场过滤明细。"""
from __future__ import annotations

from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ...core import features, indicators as ta, pool
from ..theme import COL
from ..widgets import Card, CandleChart, DataTable, DetailRow, pct
from .base import BasePage


def _short_filter(text: str) -> str:
    text = text.split("(")[0]
    return text.replace("非多头排列", "非多头排列").replace("20日年化波动≥", "波动≥")[:12]


class UniversePage(BasePage):
    title = "标的池"
    subtitle = "特征、动量与入场过滤"
    key = "universe"

    def build(self) -> None:
        self._rows: list[dict] = []
        self._sel = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(13)

        bar = QHBoxLayout()
        self.hint = QLabel("—")
        self.hint.setObjectName("sub")
        bar.addWidget(self.hint)
        bar.addStretch(1)
        self.btn_update = QPushButton("更新行情")
        bar.addWidget(self.btn_update)
        root.addLayout(bar)

        table_card = Card("池内标的", "点击行查看 K 线与过滤详情")
        self.table = DataTable([("标的", 150), ("代码", 76), ("现价", 74), ("涨跌", 74),
                                ("20日", 74), ("60日", 78), ("波动20", 70), ("MA20", 76),
                                ("MA60", 76), ("相对强度", 82), ("评分", 72), ("状态", 150)],
                               stretch_last=False)
        self.table.selection_changed.connect(self._on_select)
        table_card.add(self.table, 1)
        root.addWidget(table_card, 5)

        bottom = QHBoxLayout()
        bottom.setSpacing(13)
        chart_card = Card("K 线", "")
        self.chart = CandleChart()
        chart_card.add(self.chart, 1)
        bottom.addWidget(chart_card, 3)

        detail_card = Card("特征明细")
        self.rows: dict[str, DetailRow] = {}
        for key, label in [("close", "现价"), ("pct", "当日涨跌"), ("ret20", "20 日收益"),
                           ("ret60", "60 日收益"), ("vol20", "20 日年化波动"),
                           ("rel", "相对沪深300"), ("ma20", "MA20"), ("ma60", "MA60"),
                           ("amount", "20 日均成交额"), ("volr", "5/20 量比"),
                           ("score", "打分")]:
            r = DetailRow(label)
            self.rows[key] = r
            detail_card.add(r)
        self.filter_label = QLabel("—")
        self.filter_label.setWordWrap(True)
        self.filter_label.setStyleSheet(f"color:{COL['text2']}; font-size:11px;")
        detail_card.add(self.filter_label)
        detail_card.body().addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        scroll.setWidget(detail_card)
        bottom.addWidget(scroll, 2)
        root.addLayout(bottom, 4)

        self.btn_update.clicked.connect(self._update)

    # ------------------------------------------------------------ refresh
    def refresh(self) -> None:
        try:
            rows = self.app.engine.universe_rows(self.app.profile)
        except Exception as exc:  # noqa: BLE001
            self.app.toast(f"读取标的池失败：{exc}", "error")
            return
        self._rows = rows
        data, colors = [], []
        for r in rows:
            if not r.get("ok"):
                data.append([r.get("name", r["code"]), r["code"], "—", "—", "—", "—", "—",
                             "—", "—", "—", "—", "数据不足"])
                colors.append([COL["text3"]] * 12)
                continue
            if r.get("held"):
                status = f"持仓 {r['held_shares']:,} 股"
                sc = COL["accent"]
            elif r.get("cooling_until"):
                status = f"冷却至 {r['cooling_until']}"
                sc = COL["warn"]
            elif not r.get("filters"):
                status = "可入场" if self.app.profile == "aggressive_lf" else "动量前二"
                sc = COL["cyan"]
            else:
                status = _short_filter(r["filters"][0])
                sc = COL["text3"]
            data.append([r["name"], r["code"], f"{r['last']:.3f}", pct(r["pct_chg"]),
                         pct(r["ret20"]), pct(r["ret60"]), pct(r["vol20"], 1, sign=False),
                         f"{r['ma20']:.3f}", f"{r['ma60']:.3f}", pct(r["rel_strength"]),
                         f"{r['score']:+.3f}", status])
            colors.append([COL["text"], COL["text3"], COL["text"],
                           COL["up"] if r["pct_chg"] >= 0 else COL["down"],
                           COL["up"] if r["ret20"] >= 0 else COL["down"],
                           COL["up"] if r["ret60"] >= 0 else COL["down"],
                           COL["text2"], COL["text2"], COL["text2"],
                           COL["up"] if r["rel_strength"] >= 0 else COL["down"],
                           COL["text"], sc])
        self.table.set_rows(data, colors, align_right={2, 3, 4, 5, 6, 7, 8, 9, 10})
        idx = self.app.engine.hub.status()
        regime = features.regime_cn(
            self.app.engine.dashboard(self.app.profile).get("regime", "unknown"))
        self.hint.setText(
            f"{pool.label(self.app.engine.cfg, self.app.profile)} · {len(rows)} 只 · "
            f"市场状态 {regime} · 数据 {idx.get('latest_date') or '—'}")
        if rows and not self._sel:
            self.table.selectRow(0)
            self._sel = rows[0]["code"]
        self._update_chart()

    # ------------------------------------------------------------ events
    def _on_select(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        i = rows[0].row()
        if 0 <= i < len(self._rows):
            self._sel = self._rows[i]["code"]
            self._update_chart(self._rows[i])

    def _update_chart(self, row: dict | None = None) -> None:
        code = self._sel
        if not code:
            return
        if row is None:
            row = next((r for r in self._rows if r["code"] == code), None)
        if not row:
            return
        try:
            df = self.app.engine.hub.bars(code)
        except Exception:
            return
        close = df["close"].astype(float)
        ma20 = ta.sma(close, 20)
        ma60 = ta.sma(close, 60)
        bars = []
        for i in range(max(0, len(df) - 160), len(df)):
            d = df.index[i]
            bars.append({
                "date": d.strftime("%Y-%m-%d"), "open": float(df["open"].iloc[i]),
                "high": float(df["high"].iloc[i]), "low": float(df["low"].iloc[i]),
                "close": float(close.iloc[i]), "volume": float(df["volume"].iloc[i]),
                "ma20": float(ma20.iloc[i]) if ma20.iloc[i] == ma20.iloc[i] else None,
                "ma60": float(ma60.iloc[i]) if ma60.iloc[i] == ma60.iloc[i] else None,
            })
        self.chart.set_data(bars, f"{row['name']} {code}")

        self.rows["close"].set(f"{row['last']:.3f}")
        self.rows["pct"].set(pct(row["pct_chg"]),
                             COL["up"] if row["pct_chg"] >= 0 else COL["down"])
        self.rows["ret20"].set(pct(row["ret20"]),
                               COL["up"] if row["ret20"] >= 0 else COL["down"])
        self.rows["ret60"].set(pct(row["ret60"]),
                               COL["up"] if row["ret60"] >= 0 else COL["down"])
        self.rows["vol20"].set(pct(row["vol20"], 1, sign=False),
                               COL["warn"] if row["vol20"] > 0.40 else COL["text"])
        self.rows["rel"].set(pct(row["rel_strength"]),
                             COL["up"] if row["rel_strength"] >= 0 else COL["down"])
        self.rows["ma20"].set(f"{row['ma20']:.3f}", COL["cyan"] if row["above_ma20"] else COL["down"])
        self.rows["ma60"].set(f"{row['ma60']:.3f}", COL["orange"] if row["above_ma60"] else COL["down"])
        self.rows["amount"].set(f"{row['amount20'] / 1e8:.2f} 亿")
        self.rows["volr"].set(f"{row['vol_ratio']:.2f}")
        self.rows["score"].set(f"{row['score']:+.3f}")
        fails = row.get("filters") or []
        if row.get("held"):
            self.filter_label.setText("当前持仓中。")
        elif not fails:
            self.filter_label.setText("满足全部入场条件。")
        else:
            self.filter_label.setText("未通过：" + "；".join(fails))

    def _update(self) -> None:
        eng = self.app.engine
        self.app.run_bg("market", lambda: eng.update_market(),
                        lambda r: (self.toast(
                            f"行情更新完成：更新 {len(r['updated'])}，跳过 {len(r['skipped'])}", "ok"),
                            self.refresh(), self.app.refresh_all()),
                        busy="更新行情")
