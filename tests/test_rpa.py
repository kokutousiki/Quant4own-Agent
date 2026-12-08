"""下单机器人（单测，不发送真实按键）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quant.rpa import DEFAULT_TEMPLATES, OrderRobot, render
from quant.rpa.robot import _template

ORDER_BUY = {"code": "512170", "name": "医疗ETF", "side": "buy", "shares": 800, "price": 0.318}
ORDER_SELL = {"code": "512880", "name": "证券ETF", "side": "sell", "shares": 400, "price": 0.943}


def test_render_contains_fields() -> None:
    txt = render(DEFAULT_TEMPLATES["tdx_buy"], ORDER_BUY)
    assert "512170" in txt and "800" in txt, txt
    assert "热键21" in txt
    assert "⏎" in txt


def test_sell_uses_other_hotkey() -> None:
    txt = render(DEFAULT_TEMPLATES["tdx_sell"], ORDER_SELL)
    assert "热键23" in txt and "512880" in txt


def test_template_selects_code_then_quantity() -> None:
    """实测流程：先输代码选股，再按热键唤出窗口，只填数量（价格由客户端自动带出）。"""
    r = OrderRobot({"rpa": {}})
    txt = render(r.buy_template, ORDER_BUY)
    assert txt.index("512170") < txt.index("热键21") < txt.index("800")
    assert "0.318" not in txt, "价格不应盲打，交给客户端自动带出"


def test_preview_lines() -> None:
    r = OrderRobot({"rpa": {"title": "金长江"}})
    lines = r.preview([ORDER_BUY, ORDER_SELL])
    assert len(lines) == 2 and "医疗ETF" in lines[0]


def test_dry_run_does_not_send() -> None:
    r = OrderRobot({"rpa": {"title": "金长江"}})
    logs: list[str] = []
    res = r.run([ORDER_BUY, ORDER_SELL], live=False, log=logs.append)
    assert res["done"] == 2 and res["failed"] == 0 and res["live"] is False, res
    # 逐笔结果必须与传入订单一一对应，调用方据此只更新真正发出去的订单
    assert [x["code"] for x in res["results"]] == ["512170", "512880"], res["results"]
    assert all(x["ok"] for x in res["results"]), res["results"]
    assert any("512170" in x for x in logs)


def test_templates_clear_field_before_typing() -> None:
    """客户端会记住上次数量（实测残留 150），输入前必须先清空。"""
    r = OrderRobot({"rpa": {}})
    txt = render(r.buy_template, ORDER_BUY)
    assert "⌫清空" in txt, txt
    assert txt.index("⌫清空") < txt.index("800"), txt

    cfg_tpl = "{code}{ENTER}{CLEAR}{price}{TAB}{CLEAR}{shares}{ENTER}"
    out = render(cfg_tpl, ORDER_BUY)
    assert out.count("⌫清空") == 2, out


def test_clear_is_noop_in_dry_run() -> None:
    """演练模式不能真的发 Ctrl+A/Delete。"""
    r = OrderRobot({"rpa": {}})
    logs: list[str] = []
    res = r.run([ORDER_BUY], live=False, log=logs.append)
    assert res["done"] == 1
    assert any("清空" in x for x in logs), logs


def test_detect_missing_window() -> None:
    r = OrderRobot({"rpa": {"title": "不存在的窗口关键字ZZZ"}})
    st = r.detect()
    assert st["found"] is False


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"下单机器人测试通过（{len(tests)} 项，未发送真实按键）")


if __name__ == "__main__":
    run()
