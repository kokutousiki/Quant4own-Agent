"""Windows 键盘注入与窗口定位（无第三方依赖）。"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_RETURN = 0x0D
VK_TAB = 0x09
VK_ESCAPE = 0x1B
VK_CONTROL = 0x11
VK_SPACE = 0x20
VK_DELETE = 0x2E


class Abort(RuntimeError):
    pass


def foreground_title() -> str:
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def find_window(substr: str, timeout: float = 5.0) -> int:
    """按标题包含关系找可见窗口。"""
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        if substr.lower() in buf.value.lower():
            found.append(hwnd)
        return True

    end = time.time() + timeout
    while time.time() < end:
        found.clear()
        user32.EnumWindows(_cb, 0)
        if found:
            return found[0]
        time.sleep(0.2)
    return 0


def focus(hwnd: int) -> bool:
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    try:
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.35)
    return user32.GetForegroundWindow() == hwnd


def _key(vk: int, up: bool = False) -> None:
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)


def tap(vk: int, hold: float = 0.02) -> None:
    _key(vk, False)
    time.sleep(hold)
    _key(vk, True)


def type_char(ch: str) -> None:
    for up in (False, True):
        user32.keybd_event(0, ord(ch), KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0)
        time.sleep(0.004)


def type_text(text: str, delay: float = 0.03) -> None:
    for ch in text:
        type_char(ch)
        time.sleep(delay)


def clear_field() -> None:
    """清空当前输入框：Ctrl+A 然后 Delete。

    券商客户端会记住上一次的委托数量（实测见过数量框里留着 150，直接提交就被
    「校验委托买入单位」打回）。盲打之前必须先清空，否则输入会拼到旧值上。
    """
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    time.sleep(0.02)
    tap(ord("A"))
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.02)
    tap(VK_DELETE)
    time.sleep(0.05)


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


class Guard:
    """每一步之前检查前台窗口：必须仍是同一个进程（含它自己的弹窗）。"""

    def __init__(self, keyword: str = "", pid: int = 0, enabled: bool = True) -> None:
        self.keyword = keyword
        self.pid = pid
        self.enabled = enabled

    def check(self) -> None:
        if not self.enabled:
            return
        hwnd = user32.GetForegroundWindow()
        if self.pid:
            if window_pid(hwnd) != self.pid:
                raise Abort(f"前台窗口换成了别的程序（「{window_title(hwnd)}」），已中止")
            return
        cur = window_title(hwnd)
        if self.keyword and self.keyword not in cur:
            raise Abort(f"前台窗口变成了「{cur}」，已中止")
