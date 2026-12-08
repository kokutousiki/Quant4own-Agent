"""公开新闻抓取与情绪打分。

只取公开标题/摘要，用关键词规则打分（代码算数、LLM 不参与），缓存到本地，
不向任何外部服务发送账户、持仓或身份信息。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
from datetime import date
from pathlib import Path

from ..config import DATA_DIR
from ..util import BUS, today_cn
from . import sources

POS_WORDS = ["利好", "上涨", "大涨", "获批", "突破", "增持", "扩产", "超预期", "回暖", "新高",
             "放量", "补贴", "降息", "降准", "复苏", "订单", "中标", "创新高", "加码", "提速",
             "提升", "增长", "景气", "提振", "支持", "放宽", "投产", "签约"]
NEG_WORDS = ["下跌", "大跌", "亏损", "减持", "处罚", "调查", "下调", "风险", "暴跌", "违约",
             "降价", "过剩", "退市", "制裁", "冲击", "低于预期", "承压", "缩水", "警示", "收紧",
             "回落", "低迷", "抛售", "停牌", "立案", "亏损扩大", "裁员"]

_TAG = re.compile(r"<[^>]+>")


def _clean(s: str) -> str:
    return _TAG.sub("", s or "").strip()


def score_text(text: str) -> float:
    t = text or ""
    pos = sum(t.count(w) for w in POS_WORDS)
    neg = sum(t.count(w) for w in NEG_WORDS)
    total = pos + neg
    if total == 0:
        return 0.0
    return round((pos - neg) / total, 3)


class NewsHub:
    def __init__(self, cache_dir: Path | dict | None = None, cfg: dict | None = None) -> None:
        # 兼容 NewsHub(cfg) 这种写法：第一个位置参数若是 dict，按 cfg 处理。
        # 否则 dict 会被当成缓存目录，self.dir.mkdir 直接 AttributeError（真踩过）。
        if isinstance(cache_dir, dict) and cfg is None:
            cache_dir, cfg = None, cache_dir
        self.dir = Path(cache_dir) if cache_dir else (DATA_DIR / "news")
        self.dir.mkdir(parents=True, exist_ok=True)
        self._mem: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._last = 0.0
        # 配了 Tavily/Serper key 就用真搜索 API，否则回退内置接口
        self._api = None
        self.api_status = "未配置搜索 API"
        if cfg:
            try:
                from .search_api import build_search
                self._api, self.api_status = build_search(cfg, "auto")
            except Exception as exc:  # noqa: BLE001
                self._api, self.api_status = None, f"搜索 API 初始化失败：{exc}"

    def _cache_path(self, day: str) -> Path:
        return self.dir / f"{day}.json"

    def _load_day(self, day: str) -> dict:
        key = f"_day:{day}"
        with self._lock:
            if key in self._mem:
                return self._mem[key]
        p = self._cache_path(day)
        data: dict = {}
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        with self._lock:
            self._mem[key] = data
        return data

    def _save_day(self, day: str, data: dict) -> None:
        try:
            self._cache_path(day).write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
        except Exception:
            pass

    def _fetch(self, keyword: str, limit: int = 8) -> list[dict]:
        # 优先走配置好的搜索 API（Tavily/Serper），拿不到再回退内置接口
        if self._api is not None:
            try:
                from datetime import date, timedelta
                today = date.today()
                rows = self._api.search_range(keyword, today - timedelta(days=1), today)
                if rows:
                    rows.sort(key=lambda r: r.get("date", ""), reverse=True)
                    return [{
                        "title": _clean(r["title"]),
                        "summary": _clean(r.get("snippet") or "")[:120],
                        "date": r.get("date", ""),
                        "media": r.get("media", ""),
                    } for r in rows[:limit]]
            except Exception as exc:  # noqa: BLE001
                BUS.warn(f"搜索 API 抓取失败({keyword})，回退内置接口：{exc}")
        wait = 0.5 - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        param = {
            "uid": "", "keyword": keyword, "type": ["cmsArticleWebOld"],
            "client": "web", "clientType": "web", "clientVersion": "curr",
            "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "default",
                                           "pageIndex": 1, "pageSize": limit}},
        }
        url = ("https://search-api-web.eastmoney.com/search/jsonp?cb=x&param="
               + urllib.parse.quote(json.dumps(param, ensure_ascii=False, separators=(",", ":"))))
        raw = sources.http_get(url, timeout=10, retries=1, referer="https://so.eastmoney.com/")
        raw = raw.strip()
        if raw.startswith("x("):
            raw = raw[2:-1]
        payload = json.loads(raw)
        items = ((payload.get("result") or {}).get("cmsArticleWebOld")) or []
        out = []
        for it in items[:limit]:
            out.append({
                "title": _clean(it.get("title", "")),
                "summary": _clean(it.get("content", ""))[:120],
                "date": it.get("date", ""),
                "media": it.get("mediaName", ""),
            })
        return out

    def for_code(self, code: str, name: str, day: str | None = None) -> dict:
        day = day or today_cn().isoformat()
        today = today_cn().isoformat()
        cached = self._load_day(day)
        if code in cached:
            return cached[code]
        if day != today:
            # 历史日期绝不能用「此刻的新闻」回填——那是未来函数，
            # 会把今天的利好写进一个月前的快照里，任何复盘都失真。
            # 只有当天真实抓取过的新闻才允许保留archived 结果。
            return {"sentiment": 0.0, "event": "", "headlines": [],
                    "source": "unavailable", "n": 0, "captured_for": day}
        result = {"sentiment": 0.0, "event": "", "headlines": [], "source": "unavailable", "n": 0}
        try:
            items = self._fetch(name or code, 8)
            if items:
                texts = " ".join(i["title"] + " " + i["summary"] for i in items)
                sents = [score_text(i["title"] + " " + i["summary"]) for i in items]
                weights = list(range(len(sents), 0, -1))  # 越新权重越高
                wsum = sum(weights) or 1
                sentiment = round(sum(s * w for s, w in zip(sents, weights)) / wsum, 3)
                result = {
                    "sentiment": sentiment,
                    "event": items[0]["title"][:60],
                    "headlines": [i["title"] for i in items[:5]],
                    "source": (self._api.name if self._api is not None else "eastmoney"),
                    "n": len(items),
                    "text_len": len(texts),
                    "captured_for": day,
                    "captured_at": today_cn().isoformat(),
                }
        except Exception as exc:  # noqa: BLE001
            BUS.warn(f"新闻抓取失败 {code} {name}: {exc}")
            result["source"] = "unavailable"
        cached[code] = result
        self._save_day(day, cached)
        return result
