"""后台任务：把耗时的行情/LLM/回测放到线程里，UI 不卡。"""
from __future__ import annotations

import inspect
import traceback
from typing import Any, Callable

from PyQt5.QtCore import QObject, QThread, pyqtSignal

from ..util import BUS


class Worker(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str, str)
    progressed = pyqtSignal(int, int, str)

    def __init__(self, fn: Callable, *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs

    def _progress(self, i: int, total: int, label: str = "") -> None:
        self.progressed.emit(int(i), int(total), str(label))

    def run(self) -> None:
        try:
            kwargs = dict(self.kwargs)
            try:
                params = inspect.signature(self.fn).parameters
                if "progress" in params:
                    kwargs["progress"] = self._progress
            except (TypeError, ValueError):
                pass
            result = self.fn(*self.args, **kwargs)
            self.done.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc), traceback.format_exc())


class TaskManager(QObject):
    # 退出时仍在跑的线程留在这里，避免被 GC 掉触发
    # "QThread: Destroyed while thread is still running" → Qt fail-fast(0xc0000409)
    _ORPHANS: list = []

    busy = pyqtSignal(bool, str)
    progress = pyqtSignal(int, int, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._workers: dict[str, Worker] = {}

    def is_running(self, key: str) -> bool:
        return key in self._workers

    def run(self, key: str, fn: Callable, *args: Any,
            on_done: Callable[[Any], None] | None = None,
            on_error: Callable[[str, str], None] | None = None,
            on_progress: Callable[[int, int, str], None] | None = None,
            **kwargs: Any) -> bool:
        if key in self._workers:
            return False
        w = Worker(fn, *args, **kwargs)
        self._workers[key] = w

        def _finished() -> None:
            # 关键：等线程真正结束（finished 信号）再放开引用。
            # 之前在 done 里就 pop，任务一结束 QThread 的最后一个引用消失，
            # 线程还在收尾就被析构 → Qt 直接 fail-fast（事件日志 0xc0000409）
            obj = self._workers.get(key)
            if obj is w:
                self._workers.pop(key, None)
            if not self._workers:
                self.busy.emit(False, "")

        def _ok(res: Any) -> None:
            if on_done:
                on_done(res)

        def _err(msg: str, tb: str) -> None:
            if on_error:
                on_error(msg, tb)

        w.done.connect(_ok)
        w.failed.connect(_err)
        w.finished.connect(_finished)
        if on_progress:
            w.progressed.connect(on_progress)
        self.busy.emit(True, key)
        w.start()
        return True

    def stop_all(self, timeout_ms: int = 3000) -> None:
        """退出前等线程收尾，避免 QThread destroyed while running 崩溃。"""
        stragglers = []
        for w in list(self._workers.values()):
            try:
                w.requestInterruption()
                if not w.wait(timeout_ms):
                    stragglers.append(w)
            except Exception:
                stragglers.append(w)
        self._workers.clear()
        for w in stragglers:
            for sig in ("done", "failed", "progressed"):
                try:
                    getattr(w, sig).disconnect()
                except Exception:
                    pass
            TaskManager._ORPHANS.append(w)      # 保活到进程结束
        if stragglers:
            BUS.warn(f"退出时仍有 {len(stragglers)} 个后台线程未结束，已保活")
