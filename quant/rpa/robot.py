"""下单机器人：把订单变成键盘输入，打进券商 PC 客户端。

以通达信内核为例（金长江财智版属于通达信内核）：

    21   闪电买入        23   闪电卖出        221  普通买入
    223  普通卖出        20   交易委托        22   撤单

流程：唤出买入窗口 → 输入代码 → 回车 → 输入价格 → Tab → 输入数量 → 回车 → 回车确认

字段顺序因券商定制而异，所以序列写成模板，可在配置里改：
    {code} {ENTER} {price} {TAB} {shares} {ENTER} {WAIT:600} {ENTER}
支持占位：{code} {shares} {price} {ENTER} {TAB} {ESC} {WAIT:毫秒} {HOTKEY:21}
"""
from __future__ import annotations

import re
import time

from . import keys
from .keys import Abort, Guard, clear_field, find_window, focus, foreground_title, tap, type_text

DEFAULT_TEMPLATES = {
    # 金长江（通达信内核）实测流程：
    #   主窗口输代码+回车选股 → 21+回车 唤出「闪电买入」（代码/价格自动带出、价格锁定、焦点在数量）
    #   → {CLEAR} 清空数量框（客户端会记住上次的数量）→ 输数量 → 回车提交（提交后可能再有确认框）
    "tdx_buy": "{code}{ENTER}{WAIT:1200}{HOTKEY:21}{ENTER}{WAIT:1500}{CLEAR}{shares}{ENTER}{WAIT:900}{ENTER}",
    "tdx_sell": "{code}{ENTER}{WAIT:1200}{HOTKEY:23}{ENTER}{WAIT:1500}{CLEAR}{shares}{ENTER}{WAIT:900}{ENTER}",
}

_TOKEN = re.compile(r"\{(code|shares|price|ENTER|TAB|ESC|CLEAR|WAIT:\d+|HOTKEY:\d+)\}")


def render(template: str, order: dict) -> str:
    """把模板摊开成人类可读的按键序列（用于演练预览）。"""
    code = str(order["code"])
    shares = str(int(order["shares"]))
    price = f"{float(order['price']):.3f}"

    def repl(m: re.Match) -> str:
        tok = m.group(1)
        if tok == "code":
            return code
        if tok == "shares":
            return shares
        if tok == "price":
            return price
        if tok == "ENTER":
            return "⏎"
        if tok == "TAB":
            return "⇥"
        if tok == "ESC":
            return "Esc"
        if tok == "CLEAR":
            return "⌫清空"
        if tok.startswith("WAIT:"):
            return f"[等{tok[5:]}ms]"
        if tok.startswith("HOTKEY:"):
            return f"[热键{tok[7:]}]"
        return tok

    return _TOKEN.sub(repl, template)


def play(template: str, order: dict, guard: Guard, live: bool = False,
         log=None) -> None:
    """执行模板。live=False 时只打印不发送。"""
    said = log or (lambda msg: None)
    code = str(order["code"])
    shares = str(int(order["shares"]))
    price = f"{float(order['price']):.3f}"
    parts = _TOKEN.findall(template)
    for tok in parts:
        guard.check()
        if tok == "code":
            if live:
                type_text(code)
            said(f"输入代码 {code}")
        elif tok == "shares":
            if live:
                type_text(shares)
            said(f"输入数量 {shares}")
        elif tok == "price":
            if live:
                type_text(price)
            said(f"输入价格 {price}")
        elif tok == "ENTER":
            if live:
                tap(keys.VK_RETURN)
            said("回车")
        elif tok == "TAB":
            if live:
                tap(keys.VK_TAB)
            said("Tab")
        elif tok == "ESC":
            if live:
                tap(keys.VK_ESCAPE)
            said("Esc")
        elif tok == "CLEAR":
            if live:
                clear_field()
            said("清空输入框")
        elif tok.startswith("WAIT:"):
            ms = int(tok[5:])
            if live:
                time.sleep(ms / 1000.0)
            said(f"等待 {ms}ms")
        elif tok.startswith("HOTKEY:"):
            seq = tok[7:]
            if live:
                for ch in seq:
                    _tap_digit(ch)
            said(f"热键 {seq}")
        if live:
            time.sleep(0.03)


def _tap_digit(ch: str) -> None:
    vk = 0x30 + int(ch)
    tap(vk)


def _template(hotkey: str, field_order: str = "price_first") -> str:
    """实测：闪电买入窗口的代码与价格都是自动带出的，只需清空并填数量。"""
    return (f"{{code}}{{ENTER}}{{WAIT:1200}}{{HOTKEY:{hotkey}}}{{ENTER}}{{WAIT:1500}}"
            f"{{CLEAR}}{{shares}}{{ENTER}}{{WAIT:900}}{{ENTER}}")


class OrderRobot:
    """对外接口：给订单，按模板逐笔下单。"""

    def __init__(self, cfg: dict | None = None) -> None:
        r = (cfg or {}).get("rpa", {}) if cfg else {}
        self.title_keyword = r.get("title") or "金长江"
        self.field_order = r.get("field_order") or "price_first"
        self.buy_template = r.get("buy_template") or _template("21", self.field_order)
        self.sell_template = r.get("sell_template") or _template("23", self.field_order)

    def set_field_order(self, order: str) -> None:
        """切换委托窗口的字段顺序（通达信默认 代码→价格→数量）。"""
        self.field_order = order
        self.buy_template = _template("21", order)
        self.sell_template = _template("23", order)

    # ---------------------------------------------------------- 环境
    def detect(self) -> dict:
        hwnd = find_window(self.title_keyword, timeout=1.0)
        from .keys import window_title
        return {"found": bool(hwnd), "hwnd": hwnd,
                "title": window_title(hwnd) if hwnd else "",
                "keyword": self.title_keyword}

    def focus_client(self) -> bool:
        hwnd = find_window(self.title_keyword, timeout=2.0)
        return focus(hwnd) if hwnd else False

    # ---------------------------------------------------------- 下单
    def preview(self, orders: list[dict]) -> list[str]:
        out = []
        for o in orders:
            tpl = self.buy_template if o["side"] == "buy" else self.sell_template
            out.append(f"{o.get('name', o['code'])} {o['side']} {o['shares']}股 → "
                       f"{render(tpl, o)}")
        return out

    def run(self, orders: list[dict], live: bool = False, confirm=None,
            log=None, stop_flag=None) -> dict:
        """逐笔执行。confirm(order)->bool 决定是否继续；stop_flag()->bool 中途停止。

        返回里带 results（逐笔结果），调用方据此只更新真正发出去的订单——
        早先按「前 N 笔」推断，一旦中间有跳过就会把没发的订单也标成已报单。
        """
        said = log or (lambda msg: None)
        hwnd = find_window(self.title_keyword, timeout=2.0)
        pid = keys.window_pid(hwnd) if hwnd else 0
        guard = Guard(self.title_keyword, pid=pid, enabled=live)
        if live and not pid:
            said("找不到客户端窗口，放弃下单")
            return {"done": 0, "skipped": 0, "failed": 1, "live": live,
                    "results": [{"code": o.get("code"), "side": o.get("side"),
                                 "ok": False, "reason": "找不到客户端窗口"}
                                for o in orders]}
        done = skipped = failed = 0
        results: list[dict] = []
        for idx, o in enumerate(orders, 1):
            if stop_flag and stop_flag():
                said("已停止")
                break
            tpl = self.buy_template if o["side"] == "buy" else self.sell_template
            said(f"[{idx}/{len(orders)}] {o.get('name', o['code'])} "
                 f"{'买入' if o['side'] == 'buy' else '卖出'} {o['shares']}股 @ {o['price']}")
            said(f"   序列 {render(tpl, o)}")
            if live:
                if confirm and not confirm(o):
                    said("   跳过")
                    skipped += 1
                    results.append({"code": o.get("code"), "side": o.get("side"),
                                    "ok": False, "reason": "人工跳过"})
                    continue
                # 必须先把券商客户端切到前台：否则按键会打进当前窗口，
                # 而且 Guard 会立刻以「前台换了程序」中止
                if not self.focus_client():
                    said("   切不到客户端窗口（可能被最小化或被别的程序挡住），跳过")
                    failed += 1
                    results.append({"code": o.get("code"), "side": o.get("side"),
                                    "ok": False, "reason": "切不到客户端窗口"})
                    continue
                try:
                    guard.check()
                except Abort as exc:
                    said(f"   {exc}")
                    failed += 1
                    results.append({"code": o.get("code"), "side": o.get("side"),
                                    "ok": False, "reason": str(exc)})
                    break
            try:
                play(tpl, o, guard, live=live, log=None)
                done += 1
                results.append({"code": o.get("code"), "side": o.get("side"),
                                "ok": True, "reason": "已发送（柜台结果未知）"})
            except Abort as exc:
                said(f"   {exc}")
                failed += 1
                results.append({"code": o.get("code"), "side": o.get("side"),
                                "ok": False, "reason": str(exc)})
                break
            except Exception as exc:  # noqa: BLE001
                said(f"   出错：{exc}")
                failed += 1
                results.append({"code": o.get("code"), "side": o.get("side"),
                                "ok": False, "reason": str(exc)})
        return {"done": done, "skipped": skipped, "failed": failed,
                "live": live, "results": results}
