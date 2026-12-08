"""把主窗口各页面渲染成 PNG（用演示账本，不影响真实账本）。

    python tools/screenshot.py                # 全部页面
    python tools/screenshot.py overview       # 只截某页
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ["QUANT_NO_BOOT"] = "1"
os.environ.setdefault("QUANT_DB", str(ROOT / "data" / "demo.db"))

from PyQt5.QtWidgets import QApplication

from quant.backtest.engine import BacktestEngine
from quant.live.engine import Engine
from quant.ui.main_window import MainWindow
from quant.ui.theme import apply_theme

OUT = ROOT / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)

app = QApplication(sys.argv)
apply_theme(app)
eng = Engine()
bt = BacktestEngine(eng.cfg, eng.hub).run("steady", "2019-01-01", eng.as_of(), 100000)

win = MainWindow(eng)
win.resize(1440, 900)
win.show()
app.processEvents()
page = win._pages["backtest"]
page.ensure_built()
page._last = bt
page._render(bt)

keys = sys.argv[1:] or ["overview", "positions", "universe", "decisions", "orders",
                        "lessons", "backtest", "logs", "settings"]
for k in keys:
    win._nav_click(k)
    app.processEvents()
    app.processEvents()
    path = OUT / f"{k}.png"
    win.grab().save(str(path))
    print("saved", path)
