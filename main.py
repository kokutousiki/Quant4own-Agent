"""QUANT 个人量化终端 · 桌面端入口。

    python main.py            # 带控制台
    pythonw.exe main.py       # 无控制台（桌面快捷方式用这个）

依赖：PyQt5、pandas、numpy、pyarrow（行情缓存）。行情走公开接口，无需账号。
"""
from __future__ import annotations

import os
import sys
import traceback

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

os.environ.setdefault("PYTHONUTF8", "1")


def _fatal(message: str) -> None:
    """无控制台（pythonw）启动失败时，至少留下日志并弹窗，而不是静默退出。"""
    try:
        log_dir = os.path.join(BASE, "logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "startup-error.log"), "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            0, message[-900:] + "\n\n详细日志：logs\\startup-error.log",
            "QUANT 启动失败", 0x10)
    except Exception:
        pass


def main() -> int:
    try:
        from quant.ui.app import run
        return run()
    except Exception:
        _fatal(traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
