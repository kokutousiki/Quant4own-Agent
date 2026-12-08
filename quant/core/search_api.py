"""联网搜索接入层：Tavily / Serper（可插拔），用于历史新闻抓取与逐日归档。

设计要点：
- **没有 key 不报错**：`build_search()` 返回 (None, 原因)，调用方回退到内置分页接口。
- 两家都按「月窗口」检索：单次搜索有结果数上限，按月切窗口才能覆盖长区间。
- 统一把结果规整成 {title, url, date(YYYY-MM-DD), media, snippet, source}，
  日期解析失败（如 "2 days ago"）则按相对天数回算，解析不出就丢弃（宁可少，不要错）。
- 网络/额度错误只记原因并返回空列表，绝不让研究流程崩在某个主题上。

用法：
    cfg = load_config()
    api, why = build_search(cfg, "auto")
    if api:
        items = api.history("半导体ETF", "2026-01-01")
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta


def _post_json(url: str, body: dict, headers: dict, timeout: float = 25) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


_REL = re.compile(r"(\d+)\s*(day|hour|week|month|year)", re.I)


def parse_date(raw: str, today: date | None = None) -> str:
    """把 '2026-11-27'、'2026-11-27T10:00:00'、'3 days ago' 统一成 YYYY-MM-DD。"""
    today = today or date.today()
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.match(r"(\d{4})/(\d{1,2})/(\d{1,2})", s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    low = s.lower()
    rel = _REL.search(low)
    if rel:
        n, unit = int(rel.group(1)), rel.group(2).lower()
        days = {"day": 1, "hour": 0, "week": 7, "month": 30, "year": 365}[unit] * n
        return (today - timedelta(days=days)).isoformat()
    return ""


def _month_windows(start: str, end: date) -> list[tuple[date, date]]:
    """把 [start, end] 切成按月对齐的窗口。"""
    try:
        cur = datetime.strptime(start[:10], "%Y-%m-%d").date()
    except Exception:  # noqa: BLE001
        cur = end - timedelta(days=365)
    out = []
    while cur <= end:
        nxt = date(cur.year + (cur.month == 12), (cur.month % 12) + 1, 1)
        out.append((cur, min(nxt - timedelta(days=1), end)))
        cur = nxt
    return out


class SearchProvider:
    name = ""
    label = ""

    def __init__(self, cfg: dict) -> None:
        sc = (cfg.get("search") or {})
        self.sc = sc
        sec = sc.get(self.name) or {}
        self.endpoint = sec.get("endpoint") or ""
        self.timeout = float(sc.get("timeout_sec", 25))
        self.max_results = int(sc.get("max_results", 20))
        self.rate = float(sc.get("rate_limit_sec", 1.0))
        self.key = (sec.get("api_key") or "").strip()
        if not self.key:
            import os
            self.key = (os.environ.get(sec.get("api_key_env") or "") or "").strip()

    # ---- 子类实现
    def _raw_search(self, query: str, start: date, end: date) -> list[dict]:
        raise NotImplementedError

    def available(self) -> tuple[bool, str]:
        if not self.key:
            return False, f"{self.name} 未配置 API Key"
        if not self.endpoint:
            return False, f"{self.name} 未配置 endpoint"
        return True, "ok"

    # ---- 公共
    def search_range(self, keyword: str, start: date, end: date) -> list[dict]:
        try:
            rows = self._raw_search(keyword, start, end)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:160]
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"{self.name} HTTP {exc.code}: {body}") from exc
        out = []
        for r in rows:
            d = parse_date(r.get("_date_raw") or "")
            title = (r.get("_title") or "").strip()
            if not d or not title:
                continue
            out.append({"title": title, "url": r.get("_url") or "",
                        "date": d, "media": r.get("_media") or "",
                        "snippet": (r.get("_snippet") or "")[:200],
                        "source": self.name})
        return out

    def history(self, keyword: str, cutoff: str, log=None) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for start, end in _month_windows(cutoff, date.today()):
            try:
                rows = self.search_range(keyword, start, end)
            except Exception as exc:  # noqa: BLE001
                if log:
                    log(f"    {keyword} {start}~{end} 失败: {exc}")
                rows = []
            for r in rows:
                if r["date"] < cutoff[:10] or r["title"] in seen:
                    continue
                seen.add(r["title"])
                out.append(r)
            time.sleep(self.rate)
        return out


class TavilySearch(SearchProvider):
    name = "tavily"
    label = "Tavily"

    def _raw_search(self, query: str, start: date, end: date) -> list[dict]:
        body = {
            "api_key": self.key,
            "query": query,
            "search_depth": "advanced",
            "topic": "news",
            "max_results": self.max_results,
            "include_answer": False,
            "include_raw_content": False,
            # 新版支持日期区间；老版会忽略未知字段，不会报错
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        payload = _post_json(self.endpoint or "https://api.tavily.com/search",
                             body, {}, self.timeout)
        rows = []
        for r in (payload.get("results") or []):
            rows.append({"_title": r.get("title"), "_url": r.get("url"),
                         "_date_raw": r.get("published_date") or r.get("date") or "",
                         "_media": r.get("source") or "",
                         "_snippet": r.get("content") or ""})
        return rows


class SerperSearch(SearchProvider):
    name = "serper"
    label = "Serper (Google News)"

    def _raw_search(self, query: str, start: date, end: date) -> list[dict]:
        # Google 的 tbs 日期格式是 MM/DD/YYYY
        tbs = "cdr:1,cd_min:%02d/%02d/%d,cd_max:%02d/%02d/%d" % (
            start.month, start.day, start.year, end.month, end.day, end.year)
        body = {"q": query, "num": min(self.max_results, 100), "tbs": tbs}
        payload = _post_json(self.endpoint or "https://google.serper.dev/news",
                             body, {"X-API-KEY": self.key}, self.timeout)
        rows = []
        for r in (payload.get("news") or payload.get("organic") or []):
            rows.append({"_title": r.get("title"), "_url": r.get("link"),
                         "_date_raw": r.get("date") or "",
                         "_media": r.get("source") or "",
                         "_snippet": r.get("snippet") or ""})
        return rows


PROVIDERS = {"tavily": TavilySearch, "serper": SerperSearch}


def build_search(cfg: dict, provider: str = "auto") -> tuple[SearchProvider | None, str]:
    """返回 (provider, 说明)。没有可用 key 时返回 (None, 原因)，调用方回退分页接口。"""
    sc = cfg.get("search") or {}
    provider = (provider or "auto").lower()
    if provider == "eastmoney":
        return None, "按配置使用内置分页接口"
    order = [provider] if provider in PROVIDERS else ["tavily", "serper"]
    if provider == "auto":
        pref = (sc.get("provider") or "auto").lower()
        order = [pref] + [p for p in ("tavily", "serper") if p != pref] \
            if pref in PROVIDERS else ["tavily", "serper"]
    reasons = []
    for name in order:
        cls = PROVIDERS.get(name)
        if not cls:
            continue
        api = cls(cfg)
        ok, why = api.available()
        if ok:
            return api, f"使用 {api.label}"
        reasons.append(why)
    return None, "；".join(reasons) or "未配置搜索 API"


def status(cfg: dict) -> dict:
    """给设置页/自检用：各 provider 是否可用。"""
    out = {}
    for name, cls in PROVIDERS.items():
        api = cls(cfg)
        ok, why = api.available()
        out[name] = {"available": ok, "message": why,
                     "endpoint": api.endpoint or "(默认)"}
    return out
