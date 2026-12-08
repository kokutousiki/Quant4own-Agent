"""搜索 API 接入层与统计检验的回归测试（用本地 mock，不需要真 key）。"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant.config import load_config  # noqa: E402
from quant.core import search_api  # noqa: E402

STATE: dict = {}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        STATE["path"] = self.path
        STATE["headers"] = dict(self.headers)
        STATE["body"] = body
        if "tavily" in self.path:
            payload = {"results": [
                {"title": "A", "url": "u1", "published_date": "2026-11-20T10:00:00",
                 "content": "x", "source": "s1"},
                {"title": "B", "url": "u2", "published_date": "3 days ago",
                 "content": "y", "source": "s2"},
                {"title": "", "url": "u3", "published_date": "2026-11-19"},  # 无标题应丢弃
            ]}
        else:
            payload = {"news": [
                {"title": "C", "link": "u4", "date": "2026/11/18", "source": "s3",
                 "snippet": "z"},
            ]}
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):  # noqa: D102
        pass


def start_server() -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_parse_date_variants() -> None:
    today = date(2026, 11, 28)
    assert search_api.parse_date("2026-11-27", today) == "2026-11-27"
    assert search_api.parse_date("2026-11-27T09:30:00", today) == "2026-11-27"
    assert search_api.parse_date("2026/11/5", today) == "2026-11-05"
    assert search_api.parse_date("3 days ago", today) == "2026-11-25"
    assert search_api.parse_date("2 weeks ago", today) == "2026-11-14"
    assert search_api.parse_date("garbage", today) == ""
    assert search_api.parse_date("", today) == ""


def test_month_windows_cover_range() -> None:
    ws = search_api._month_windows("2026-01-15", date(2026, 3, 10))
    assert ws[0][0] == date(2026, 1, 15)
    assert ws[-1][1] == date(2026, 3, 10)
    assert len(ws) == 3
    # 区间连续、不重叠
    for (s1, e1), (s2, _e2) in zip(ws, ws[1:]):
        assert (s2 - e1).days == 1


def test_tavily_parsing_and_cutoff() -> None:
    srv, url = start_server()
    try:
        cfg = load_config()
        cfg["search"]["tavily"]["endpoint"] = url + "/tavily"
        cfg["search"]["tavily"]["api_key"] = "k-test"
        cfg["search"]["rate_limit_sec"] = 0
        api = search_api.TavilySearch(cfg)
        ok, why = api.available()
        assert ok, why
        items = api.search_range("半导体ETF", date(2026, 11, 1), date(2026, 11, 30))
        assert len(items) == 2, items                      # 无标题的 u3 被丢弃
        assert {i["title"] for i in items} == {"A", "B"}
        assert all(i["source"] == "tavily" for i in items)
        # 请求体应带上日期区间
        assert STATE["body"]["start_date"] == "2026-11-01"
        assert STATE["body"]["end_date"] == "2026-11-30"

        got = api.history("半导体ETF", "2026-11-21")
        assert [g["title"] for g in got] == ["B"], got     # A 早于 cutoff 被过滤
    finally:
        srv.shutdown()


def test_serper_parsing_and_header() -> None:
    srv, url = start_server()
    try:
        cfg = load_config()
        cfg["search"]["serper"]["endpoint"] = url + "/serper"
        cfg["search"]["serper"]["api_key"] = "k-test"
        cfg["search"]["rate_limit_sec"] = 0
        api = search_api.SerperSearch(cfg)
        items = api.search_range("军工ETF", date(2026, 11, 1), date(2026, 11, 30))
        assert len(items) == 1 and items[0]["title"] == "C"
        assert items[0]["date"] == "2026-11-18"
        hdrs = {k.lower(): v for k, v in STATE["headers"].items()}
        assert hdrs.get("x-api-key") == "k-test", hdrs
        assert "cd_min:11/01/2026" in STATE["body"]["tbs"]
    finally:
        srv.shutdown()


def test_missing_key_degrades_gracefully() -> None:
    cfg = load_config()
    for name in ("tavily", "serper"):
        cfg["search"][name]["api_key"] = ""
        cfg["search"][name]["api_key_env"] = "QUANT_TEST_NO_SUCH_KEY"
    os.environ.pop("QUANT_TEST_NO_SUCH_KEY", None)
    api, why = search_api.build_search(cfg, "auto")
    assert api is None and why
    assert "未配置" in why
    st = search_api.status(cfg)
    assert st["tavily"]["available"] is False


def test_newshub_accepts_cfg_as_first_positional() -> None:
    """回归：Engine 曾写 NewsHub(cfg)，dict 被当成目录 → AttributeError，程序起不来。"""
    import tempfile
    from quant.core.news import NewsHub

    cfg = load_config()
    hub = NewsHub(cfg)                    # 位置参数传 dict
    assert hub.dir.name == "news", hub.dir
    assert hub.dir.exists()
    hub2 = NewsHub(cfg=cfg)               # 关键字传
    assert hub2.dir == hub.dir
    hub3 = NewsHub(Path(tempfile.mkdtemp(prefix="quant-news-")), cfg)   # 两个都传
    assert hub3.dir.exists() and hub3.dir != hub.dir, hub3.dir


def test_newshub_uses_search_api_when_configured() -> None:
    """程序自身的每日抓取也要走搜索 API（而不是只在我的会话里用）。"""
    import tempfile
    from quant.core.news import NewsHub

    srv, url = start_server()
    try:
        cfg = load_config()
        cfg["search"]["tavily"]["endpoint"] = url + "/tavily"
        cfg["search"]["tavily"]["api_key"] = "k-test"
        cfg["search"]["rate_limit_sec"] = 0
        hub = NewsHub(Path(tempfile.mkdtemp(prefix="quant-news-")), cfg)
        assert hub._api is not None, hub.api_status
        res = hub.for_code("512480", "半导体ETF")
        assert res["source"] == "tavily", res["source"]
        assert res["headlines"] and res["headlines"][0] in {"A", "B"}, res
        assert res.get("captured_for"), res
    finally:
        srv.shutdown()


def test_tool_still_imports_with_stats_module() -> None:
    """工具已改为复用 tools/news_stats.py，这里只验证它能被加载（统计细节由 test_news_stats 覆盖）。"""
    path = ROOT / "tools" / "news_llm_study.py"
    spec = importlib.util.spec_from_file_location("news_llm_study", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    assert hasattr(mod, "study") and hasattr(mod, "fetch")
    assert hasattr(mod, "_verdict")


def run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"搜索接入与统计测试通过（{len(tests)} 项）")


if __name__ == "__main__":
    run()
