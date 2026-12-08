"""下单机器人：把订单变成键盘输入，打进券商 PC 客户端。

    :: 1) 先自检（往记事本里打字，验证键盘注入可用）
    python tools\\order_robot.py --selftest

    :: 2) 演练：只把每笔订单复制到剪贴板并打印按键序列，不发送
    python tools\\order_robot.py --profile aggressive_lf

    :: 3) 真实发送（危险，需逐笔确认 + 窗口标题匹配）
    python tools\\order_robot.py --profile aggressive_lf --live --title "金长江" --i-understand

安全设计：
  · 默认演练，绝不发送按键
  · --live 必须同时给 --i-understand，且每笔要在控制台输入 yes
  · 发送前校验前台窗口标题；不符则中止
  · 每一步按键之间检查窗口是否被切走，切走立刻停
"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

user32 = ctypes.windll.user32

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_RETURN = 0x0D
VK_TAB = 0x09
VK_ESCAPE = 0x1B
VK_CONTROL = 0x11
VK_S = 0x53


class Abort(RuntimeError):
    pass


# ------------------------------------------------------------------ 基础
def foreground_title() -> str:
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def find_window(substr: str, timeout: float = 8.0) -> int:
    """按标题包含关系找窗口（记事本标题是「文件 - 记事本」，不能精确匹配）。"""
    hwnds: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        if substr.lower() in buf.value.lower():
            hwnds.append(hwnd)
        return True

    end = time.time() + timeout
    while time.time() < end:
        hwnds.clear()
        user32.EnumWindows(_cb, 0)
        if hwnds:
            return hwnds[0]
        time.sleep(0.3)
    return 0


def _key(vk: int, up: bool = False) -> None:
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)


def tap(vk: int, hold: float = 0.02) -> None:
    _key(vk, False)
    time.sleep(hold)
    _key(vk, True)


def type_char(ch: str) -> None:
    """用 Unicode 注入，避开输入法/键盘布局差异。"""
    for up in (False, True):
        user32.keybd_event(0, ord(ch), KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0)
        time.sleep(0.005)


def type_text(text: str, delay: float = 0.03) -> None:
    for ch in text:
        type_char(ch)
        time.sleep(delay)


class Guard:
    """键盘注入期间的窗口守卫：窗口一切走就中止。"""

    def __init__(self, title: str, strict: bool = True) -> None:
        self.title = title
        self.strict = strict
        self.aborted = False

    def check(self) -> None:
        if not self.strict:
            return
        cur = foreground_title()
        if self.title and self.title not in cur:
            self.aborted = True
            raise Abort(f"前台窗口变成了「{cur}」，已中止（要求标题包含「{self.title}」）")


# ------------------------------------------------------------------ 序列
def run_sequence(order: dict, guard: Guard, live: bool, profile: str) -> None:
    code, shares, price = order["code"], int(order["shares"]), float(order["price"])
    print(f"   代码 {code}  数量 {shares}  价格 {price:.3f}")
    print(f"   按键序列: 输入 {code} → Enter → 输入 {shares} → Tab → 输入 {price:.3f} → Enter → Enter(确认)")
    if not live:
        print("   [演练] 未发送任何按键")
        return
    guard.check()
    type_text(code)
    guard.check()
    time.sleep(0.05)
    tap(VK_RETURN)
    time.sleep(0.70)                      # 等委托窗口弹出
    guard.check()
    type_text(str(shares))
    guard.check()
    tap(VK_TAB)
    time.sleep(0.10)
    type_text(f"{price:.3f}")
    guard.check()
    time.sleep(0.10)
    tap(VK_RETURN)
    time.sleep(0.60)                      # 等确认框
    guard.check()
    tap(VK_RETURN)
    time.sleep(0.80)
    print("   已发送（请在客户端核对是否成交/是否报错）")


# ------------------------------------------------------------------ 自检
def selftest() -> int:
    print("自检：启动记事本 → 注入文本 → Ctrl+S → 读回文件")
    tmp = Path(os.environ.get("TEMP", ".")) / f"quant_rpa_{int(time.time())}.txt"
    tmp.write_text("", encoding="utf-8")
    proc = subprocess.Popen(["notepad.exe", str(tmp)])
    hwnd = find_window(tmp.name)
    if not hwnd:
        print("   [x] 没找到记事本窗口")
        proc.kill()
        return 1
    time.sleep(0.8)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.9)
    if tmp.name not in foreground_title():
        print(f"   [!] 前台窗口是「{foreground_title()}」，仍尝试注入")
    text = "512170 0.318 800"
    type_text(text)
    time.sleep(0.3)
    _key(VK_CONTROL, False)
    tap(VK_S)
    _key(VK_CONTROL, True)
    time.sleep(1.2)
    proc.terminate()
    time.sleep(0.5)
    got = tmp.read_text(encoding="utf-8", errors="replace").strip()
    ok = got == text
    print(f"   写入: {text!r}")
    print(f"   读回: {got!r}")
    print("   [√] 键盘注入可用" if ok else "   [x] 注入失败（可能被安全软件拦截）")
    try:
        tmp.unlink()
    except Exception:
        pass
    return 0 if ok else 2


# ------------------------------------------------------------------ 主流程
def load_orders(profile: str) -> list[dict]:
    from quant.live.engine import Engine
    eng = Engine()
    if profile not in eng.profiles():
        raise SystemExit(f"profile 不存在或未启用：{profile}")
    orders = [o for o in eng.store.open_orders(profile) if o["status"] == "pending"]
    return [{"code": o["code"], "name": o.get("name") or o["code"],
             "side": o["side"], "shares": o["shares"], "price": o["price"]} for o in orders]


def main() -> int:
    ap = argparse.ArgumentParser(description="QUANT · 下单机器人（键盘注入）")
    ap.add_argument("--selftest", action="store_true", help="往记事本打字，验证注入可用")
    ap.add_argument("--profile", default="", help="组合，默认取第一个启用的")
    ap.add_argument("--title", default="", help="目标窗口标题关键字，如「金长江」「通达信」「同花顺」")
    ap.add_argument("--live", action="store_true", help="真的发送按键（默认只演练）")
    ap.add_argument("--i-understand", action="store_true", dest="understand",
                    help="确认你知道这是真人钱")
    ap.add_argument("--max", type=int, default=5, help="最多处理几笔")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    from quant.live.engine import Engine
    eng = Engine()
    profile = args.profile or eng.profiles()[0]
    orders = load_orders(profile)[: args.max]
    if not orders:
        print("没有待执行订单（status=pending）。先在程序里生成决策并点「执行待下单」。")
        return 0

    live = args.live
    if live and not args.understand:
        print("[x] --live 必须同时给 --i-understand")
        return 2
    if live and not args.title:
        print("[x] --live 必须给 --title（目标窗口标题关键字）")
        return 2

    print(f"组合 {profile} · 待执行 {len(orders)} 笔 · 模式 {'真实发送' if live else '演练'}")
    if live:
        print(f"目标窗口标题必须包含：{args.title}")
        print("3 秒后开始，请先把委托窗口切到前台（Ctrl+C 可中断）")
        for i in (3, 2, 1):
            print(f"  {i}…", flush=True)
            time.sleep(1)
    guard = Guard(args.title, strict=live)

    for idx, o in enumerate(orders, 1):
        print(f"\n[{idx}/{len(orders)}] {o['name']} {o['side']}")
        if live:
            try:
                guard.check()
            except Abort as exc:
                print(f"   {exc}")
                return 3
            ans = input("   把窗口切到委托界面后输入 yes 回车（其它键跳过）：").strip().lower()
            if ans != "yes":
                print("   已跳过")
                continue
        try:
            run_sequence(o, guard, live, profile)
        except Abort as exc:
            print(f"   {exc}")
            return 3

    print("\n完成。回到程序「订单」页点「按现价成交」或「回填成交」把成交记进账本。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
