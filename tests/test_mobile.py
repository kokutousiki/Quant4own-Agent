"""手机端随身看：HTTP 服务、鉴权、payload 结构。"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QUANT_DB", str(ROOT / "data" / "smoke.db"))

from quant.live.engine import Engine
from quant.web.server import MobileServer

TOKEN = "test-token-123"


def get(url: str, timeout: float = 60.0) -> tuple[int, bytes, str]:
    """客户端超时给到 60 秒。

    全新克隆（`data/cache` 为空）时，第一次 `/api/summary` 会在请求线程里现拉
    指数日线，实测约 7 秒；用 5 秒会误报 `TimeoutError`，而不是真的服务挂了。
    缓存落盘后单次请求回到毫秒级。
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "")


def with_server():
    eng = Engine()
    srv = MobileServer(eng, token=TOKEN, port=18765, bind="127.0.0.1")
    ok, info = srv.start()
    assert ok, info
    base = f"http://127.0.0.1:{srv.port}"
    return eng, srv, base


def test_health_without_token() -> None:
    eng, srv, base = with_server()
    try:
        code, body, _ = get(f"{base}/api/health")
        assert code == 200 and json.loads(body)["ok"], body
    finally:
        srv.stop()


def test_token_required() -> None:
    eng, srv, base = with_server()
    try:
        code, _, _ = get(f"{base}/api/summary?p=steady")
        assert code == 401, code
        code2, _, _ = get(f"{base}/?t=wrong")
        assert code2 == 401, code2
    finally:
        srv.stop()


def test_summary_payload() -> None:
    eng, srv, base = with_server()
    try:
        code, body, ctype = get(f"{base}/api/summary?p=steady&t={TOKEN}")
        assert code == 200, code
        assert "application/json" in ctype
        d = json.loads(body)
        for key in ("ok", "as_of", "nav", "cash", "positions", "orders", "decision",
                    "nav_series", "equity_ratio", "quotes_live"):
            assert key in d, key
        assert d["ok"] is True
        assert isinstance(d["positions"], list)
        for p in d["positions"]:
            assert {"code", "name", "shares", "last", "pnl", "weight"} <= set(p), p
        # 未知 profile 要回落到第一个
        code2, body2, _ = get(f"{base}/api/summary?p=nope&t={TOKEN}")
        assert code2 == 200
        assert json.loads(body2)["profile"] in eng.profiles()
    finally:
        srv.stop()


def test_page_and_manifest() -> None:
    eng, srv, base = with_server()
    try:
        code, body, ctype = get(f"{base}/?t={TOKEN}")
        assert code == 200 and "text/html" in ctype
        html = body.decode("utf-8")
        assert "QUANT" in html and "api/summary" in html
        for elem in ("nav", "posList", "rationale", "spark", "err", "decSrc"):
            assert f'id="{elem}"' in html, elem
        code2, body2, _ = get(f"{base}/manifest.json?t={TOKEN}")
        assert code2 == 200 and json.loads(body2)["name"]
    finally:
        srv.stop()


def test_lan_url_shape() -> None:
    eng, srv, base = with_server()
    try:
        url = srv.url
        assert url.startswith("http://127.0.0.1:") and TOKEN in url
    finally:
        srv.stop()


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"手机端测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
