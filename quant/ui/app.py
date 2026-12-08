"""应用入口：初始化 Qt、引擎与主窗口。"""
from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import traceback
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QMessageBox

from .. import config as cfgmod
from ..live.engine import Engine
from ..util import BUS, ensure_utf8_stdio
from .main_window import MainWindow
from .theme import apply_theme

BASE = Path(__file__).resolve().parents[2]
_CRASH_FILE = None


def _install_crash_hooks() -> None:
    """原生崩溃（Qt fail-fast / 越界）也要留下 Python 栈，否则只能翻事件日志。"""
    global _CRASH_FILE
    try:
        log_dir = BASE / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        _CRASH_FILE = open(log_dir / "crash.log", "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_CRASH_FILE, all_threads=True)
    except Exception:
        pass

    def _thread_hook(args) -> None:  # noqa: ANN001
        name = getattr(args.thread, "name", "?")
        BUS.error(f"后台线程 {name} 抛异常: {args.exc_value}")
        if _CRASH_FILE:
            try:
                _CRASH_FILE.write(f"\n=== 线程 {name} 异常 ===\n")
                traceback.print_exception(args.exc_type, args.exc_value,
                                          args.exc_traceback, file=_CRASH_FILE)
            except Exception:
                pass

    threading.excepthook = _thread_hook


def _excepthook(exc_type, exc, tb) -> None:
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    BUS.error(f"未捕获异常: {exc}")
    if _CRASH_FILE:
        try:
            _CRASH_FILE.write("\n=== 主线程未捕获异常 ===\n" + text)
        except Exception:
            pass
    try:
        QMessageBox.critical(None, "运行异常", f"{exc}\n\n详细信息见 logs/ 目录。")
    except Exception:
        pass
    sys.stderr.write(text)


def _hard_exit(code: int) -> None:
    """跳过 Qt/Python 析构直接退出。

    Qt5Core 在解释器销毁阶段遇到"已落后的 QObject / 未结束的线程"会断言并
    fail-fast（Windows 事件日志里就是 0xc0000409 / BEX64）。落盘已在
    MainWindow.closeEvent 完成，这里直接结束进程。
    """
    try:
        for h in logging.getLogger().handlers:
            h.flush()
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream:
                stream.flush()
        except Exception:
            pass
    os._exit(int(code) if isinstance(code, int) else 0)


def _notify_already_running() -> None:
    """已有实例时的提示。

    无显示环境（offscreen / 任务计划程序 / 远程会话）下 QMessageBox 会直接
    触发 access violation，**try/except 拦不住**（那是原生崩溃），
    所以必须先判断平台，绝不能先弹框再兜底。
    """
    hint = "QUANT 已经在运行（另一个实例持有单实例锁）"
    try:
        if QApplication.platformName() == "offscreen":
            print(hint, file=sys.stderr)
            return
        QMessageBox.information(None, "QUANT 个人量化终端",
                                "程序已经在运行了。\n\n请从任务栏切换到已打开的窗口。")
    except Exception:  # noqa: BLE001
        print(hint, file=sys.stderr)


def run(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    _install_crash_hooks()
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(argv or sys.argv)

    from .single_instance import acquire, release
    if not acquire():
        _notify_already_running()
        return 0

    app.setApplicationName("QUANT 个人量化终端")
    app.setApplicationDisplayName("QUANT · 个人量化终端")
    apply_theme(app)
    sys.excepthook = _excepthook

    cfg = cfgmod.load_config()
    engine = Engine(cfg)
    win = MainWindow(engine)
    win.show()
    BUS.info("QUANT 终端已启动", mode=cfg.get("mode"), broker=engine.broker.label)
    auto = os.environ.get("QUANT_AUTOCLOSE")
    if auto:
        from PyQt5.QtCore import QTimer
        if os.environ.get("QUANT_AUTOCLOSE_CLOSE"):
            QTimer.singleShot(int(float(auto) * 1000), win.close)   # 走真实的关窗路径
        else:
            QTimer.singleShot(int(float(auto) * 1000), app.quit)
    code = app.exec_()
    try:
        engine.store.close()      # 走 app.quit() 路径时 closeEvent 不会触发，这里补一次
    except Exception:
        pass
    try:
        release()
    except Exception:
        pass
    _hard_exit(code)
    return code
