"""单实例守卫：避免快捷方式被双击两次开出两个实例、两个调度器。

判定用 Windows 命名互斥体，不再依赖「pid 文件 + 探活」。原因：
- 进程被强杀（os._exit / 任务管理器 / 崩溃）时 pid 文件会残留；
- Windows 会把旧 pid 复用给**别的**进程，探活于是返回「还活着」，
  程序就永远提示「已经在运行」，实际什么都没在跑。
互斥体由内核持有，进程退出（含崩溃）自动释放，不存在僵尸状态。
pid 文件仍然会写，但只用于展示与排障，不参与判定。
"""
from __future__ import annotations

import atexit
import ctypes
import os

from ..config import DATA_DIR

PID_FILE = DATA_DIR / "quant.pid"
MUTEX_NAME = "Local\\QuantTerminal_SingleInstance"
ERROR_ALREADY_EXISTS = 183
STILL_ACTIVE = 259

_kernel32 = None
_handle = None
if os.name == "nt":
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:  # pragma: no cover - 仅非 Windows/受限环境
        _kernel32 = None


def _pid_alive(pid: int) -> bool:
    """兜底用的进程探活（只在互斥体不可用时使用）。"""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _acquire_mutex() -> bool | None:
    """True=拿到锁，False=已有实例在跑，None=本环境不支持（退回 pid 文件）。"""
    global _handle
    if _kernel32 is None:
        return None
    try:
        handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return None
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            _kernel32.CloseHandle(handle)
            return False
        _handle = handle
        return True
    except Exception:  # pragma: no cover
        return None


def _release_mutex() -> None:
    global _handle
    if _handle and _kernel32 is not None:
        try:
            _kernel32.CloseHandle(_handle)
        except Exception:
            pass
        _handle = None


def _acquire_pidfile() -> bool:
    for _ in range(2):
        try:
            fd = os.open(str(PID_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            try:
                pid = int(PID_FILE.read_text(encoding="utf-8").strip() or 0)
            except Exception:
                pid = 0
            if pid and pid != os.getpid() and _pid_alive(pid):
                return False
            try:
                PID_FILE.unlink()
            except Exception:
                return True
        except Exception:
            return True
    return True


def acquire() -> bool:
    """拿到进程锁返回 True；已有实例在跑返回 False。"""
    state = _acquire_mutex()
    if state is False:
        return False
    if state is None and not _acquire_pidfile():
        return False
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass
    atexit.register(release)
    return True


def release() -> None:
    _release_mutex()
    try:
        if PID_FILE.exists():
            pid = int(PID_FILE.read_text(encoding="utf-8").strip() or 0)
            if pid == os.getpid():
                PID_FILE.unlink()
    except Exception:
        pass
