"""UI 侧性能基线：页面刷新、表格重建、图表重绘。"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["QUANT_NO_BOOT"] = "1"
os.environ["QUANT_DB"] = str(ROOT / "data" / "demo.db")

from PyQt5.QtWidgets import QApplication
from quant.live.engine import Engine
from quant.ui.main_window import MainWindow
from quant.ui.theme import apply_theme

app = QApplication(sys.argv)
apply_theme(app)
eng = Engine()
win = MainWindow(eng)
win.resize(1440, 900)
win.show()
app.processEvents()

for key in ["overview", "positions", "universe", "decisions", "orders", "lessons", "settings"]:
    page = win._pages[key]
    page.ensure_built()
    page.refresh(); app.processEvents()
    t0 = time.perf_counter()
    page.refresh()
    app.processEvents()
    dt = (time.perf_counter() - t0) * 1000
    print(f"page.refresh({key:<10}) {dt:7.1f} ms")

# 图表重绘
from PyQt5.QtGui import QPixmap
u = win._pages["universe"]
pm = QPixmap(900, 320)
t0 = time.perf_counter()
for _ in range(10):
    u.chart.render(pm)
print(f"candle render              {(time.perf_counter()-t0)*100:7.1f} ms")
o = win._pages["overview"]
t0 = time.perf_counter()
for _ in range(10):
    o.chart.render(pm)
print(f"line render                {(time.perf_counter()-t0)*100:7.1f} ms")

# 切换页面总耗时
t0 = time.perf_counter()
for _ in range(5):
    win._nav_click("overview")
    win._nav_click("universe")
    win._nav_click("positions")
app.processEvents()
print(f"nav switch x3 x5           {(time.perf_counter()-t0)*1000:7.1f} ms")
