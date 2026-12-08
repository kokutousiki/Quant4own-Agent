"""后台任务生命周期测试：任务结束后 Worker 必须等线程真正结束才释放。

回归点：曾经在 done 回调里就 pop 掉 Worker，导致 QThread 在运行收尾时被析构，
进程直接 fail-fast 退出（Windows 事件日志 0xc0000409 / Qt5Core）。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from quant.ui.tasks import TaskManager

app = QApplication.instance() or QApplication([])


def test_worker_released_after_finish() -> None:
    tm = TaskManager()
    got = []
    tm.run("k", lambda: 42, on_done=got.append)
    for _ in range(200):
        app.processEvents()
        if got:
            break
        time.sleep(0.01)
    assert got == [42], got
    for _ in range(200):          # 等 finished 信号把引用放掉
        app.processEvents()
        if not tm.is_running("k"):
            break
        time.sleep(0.01)
    assert not tm.is_running("k"), "任务结束后 Worker 仍挂在表里"


def test_same_key_rerun() -> None:
    tm = TaskManager()
    seen = []
    for i in range(3):
        ok = tm.run("same", lambda v=i: v, on_done=seen.append)
        assert ok, "同名 key 在上一轮结束后应可再次启动"
        for _ in range(200):
            app.processEvents()
            if len(seen) > i:
                break
            time.sleep(0.01)
        for _ in range(100):
            app.processEvents()
            time.sleep(0.005)
    assert seen == [0, 1, 2], seen


def test_error_path_does_not_leak() -> None:
    tm = TaskManager()
    errs = []

    def boom():
        raise RuntimeError("boom")

    tm.run("err", boom, on_error=lambda m, tb: errs.append(m))
    for _ in range(300):
        app.processEvents()
        if errs:
            break
        time.sleep(0.01)
    assert errs and "boom" in errs[0]
    for _ in range(200):
        app.processEvents()
        if not tm.is_running("err"):
            break
        time.sleep(0.01)
    assert not tm.is_running("err")


def test_stop_all_keeps_reference() -> None:
    tm = TaskManager()

    def slow():
        time.sleep(0.6)
        return "done"

    tm.run("slow", slow)
    tm.stop_all(timeout_ms=50)          # 不够它跑完 → 应该进保活列表
    assert len(TaskManager._ORPHANS) >= 1, "未结束的线程必须保活，否则退出时崩溃"


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"后台任务测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
